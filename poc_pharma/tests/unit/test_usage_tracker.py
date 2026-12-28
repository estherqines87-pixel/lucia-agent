"""厂商用量归因测试：token 落库 + 按企业聚合排行 + 估算花费。

可靠性正交：record() 绝不抛、绝不影响回复；价格红线正交：只统计 token/次数，无价格/原文。
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from poc_pharma.shared import points, usage_tracker
from poc_pharma.shared.operator_context import current_operator


def _resp(in_t=0, out_t=0, cache_r=0, model="claude-opus-4-8"):
    return SimpleNamespace(model=model, usage=SimpleNamespace(
        input_tokens=in_t, output_tokens=out_t, cache_read_input_tokens=cache_r))


# ── record(): 抽 token + 模型 + 按 operator fire-and-forget 落库（带按模型算好的积分/成本）──
async def test_record_persists_with_operator(monkeypatch):
    captured = {}

    async def fake_persist(operator, agent, in_t, out_t, cache_r, pts=0, cost_micro=0, model="", **kw):
        captured.update(operator=operator, agent=agent, in_t=in_t, out_t=out_t,
                        cache_r=cache_r, pts=pts, cost_micro=cost_micro, model=model)

    monkeypatch.setattr(usage_tracker, "_persist", fake_persist)
    tok = current_operator.set("ou_sales")
    try:
        usage_tracker.record(_resp(in_t=100, out_t=50, cache_r=20), "sales")
        await asyncio.sleep(0)        # 让 fire-and-forget 任务跑完
    finally:
        current_operator.reset(tok)
    assert captured["operator"] == "ou_sales" and captured["agent"] == "sales"
    assert (captured["in_t"], captured["out_t"], captured["cache_r"]) == (100, 50, 20)
    # 扣分=本次真实成本(按所用模型 Opus)×1.4；成本=同模型真账；model 家族落库
    assert captured["pts"] == points.points_for_usage("claude-opus-4-8", 100, 50, 20) > 0
    assert captured["cost_micro"] > 0 and captured["model"] == "opus"


async def test_record_noop_when_no_tokens(monkeypatch):
    called = {"n": 0}

    async def fake_persist(*a):
        called["n"] += 1

    monkeypatch.setattr(usage_tracker, "_persist", fake_persist)
    usage_tracker.record(_resp(), "sales")        # 全 0 → 不落库
    usage_tracker.record(SimpleNamespace(usage=None), "sales")  # 无 usage → 不落库
    await asyncio.sleep(0)
    assert called["n"] == 0


def test_record_never_raises():
    # 无运行中 loop（脚本场景）/ 怪响应 → 绝不抛
    usage_tracker.record(_resp(in_t=10), "sales")
    usage_tracker.record(object(), "x")


# ── record_image(): 出图按 token 落库 model='image'(token 进 in/out 列) + 扣分 ──
async def test_record_image_real_usage(monkeypatch):
    # 真实 usage（产品图单张 API 返回 token）→ 直接用真实 token
    captured = {}

    async def fake_persist(operator, agent, in_t, out_t, cache_r, pts=0, cost_micro=0, model="", **kw):
        captured.update(operator=operator, agent=agent, pts=pts, cost_micro=cost_micro, model=model,
                        tokens=(in_t, out_t, cache_r))

    monkeypatch.setattr(usage_tracker, "_persist", fake_persist)
    tok = current_operator.set("ou_sales")
    try:
        usage_tracker.record_image("sales", in_tokens=130, out_tokens=1056)
        await asyncio.sleep(0)
    finally:
        current_operator.reset(tok)
    assert captured["model"] == "image" and captured["tokens"] == (130, 1056, 0)
    assert captured["pts"] == points.points_for_image_usage(130, 1056) > 0
    assert captured["cost_micro"] > 0 and captured["operator"] == "ou_sales"


async def test_record_image_estimates_when_no_usage(monkeypatch):
    # 无真实 usage（企业视觉 skill 拿不到）→ 按 size/quality×count 估图像 token
    captured = {}

    async def fake_persist(operator, agent, in_t, out_t, cache_r, pts=0, cost_micro=0, model="", **kw):
        captured.update(tokens=(in_t, out_t, cache_r), pts=pts, model=model)

    monkeypatch.setattr(usage_tracker, "_persist", fake_persist)
    tok = current_operator.set("ou_sales")
    try:
        usage_tracker.record_image("sales", count=3, size="1536x864", quality="medium")
        await asyncio.sleep(0)
    finally:
        current_operator.reset(tok)
    assert captured["model"] == "image"
    assert captured["tokens"][1] == points.image_output_tokens_for("1536x864", "medium") * 3
    assert captured["pts"] > 0


def test_record_image_noop_and_never_raises(monkeypatch):
    called = {"n": 0}

    async def fake_persist(*a, **k):
        called["n"] += 1

    monkeypatch.setattr(usage_tracker, "_persist", fake_persist)
    usage_tracker.record_image("sales", count=0)    # 0 张·无 token → 不落库
    usage_tracker.record_image("sales", count=-2)   # 负数 → 不落库
    assert called["n"] == 0


# ── est_cost：相对排序用的粗估，输入越多花费越高 ──
def test_est_cost_monotonic():
    assert usage_tracker.est_cost_usd(0, 0, 0) == 0.0
    assert usage_tracker.est_cost_usd(1_000_000, 0, 0) > 0
    # 输出比输入贵
    assert usage_tracker.est_cost_usd(0, 1_000_000, 0) > usage_tracker.est_cost_usd(1_000_000, 0, 0)


# ── usage_by_enterprise：聚合 + 按花费降序 + 归企业 ──
async def test_usage_by_enterprise_aggregates_and_ranks(monkeypatch):
    fake_rows = [
        {"eid": 1, "calls": 10, "in_t": 1000, "out_t": 200, "cache_r": 50,
         "pts": 30, "cost_micro": 2000},                                          # 小户
        {"eid": 2, "calls": 80, "in_t": 50000, "out_t": 30000, "cache_r": 4000,
         "pts": 9000, "cost_micro": 900000},                                      # 花钱大户
        {"eid": None, "calls": 5, "in_t": 300, "out_t": 100, "cache_r": 0,
         "pts": 8, "cost_micro": 600},                                            # 系统/未归属
    ]

    class _Conn:
        async def fetch(self, *a, **k):
            return fake_rows

    @asynccontextmanager
    async def fake_conn():
        yield _Conn()

    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake_conn)

    res = await usage_tracker.usage_by_enterprise(days=30)
    assert len(res) == 3
    # 花钱大户排第一（按 est_cost 降序）
    assert res[0]["enterprise_id"] == 2
    assert res[0]["total_tokens"] == 80000 and res[0]["calls"] == 80
    assert res[0]["points"] == 9000               # 企业实扣积分(挂牌价·随用量落库)
    assert res[0]["est_cost_usd"] == 0.9          # 取存储的真实成本(900000 微美元)
    # 字段齐全（含积分/成本/计费/利润）+ 价格红线正交（无价格原文，只 token/次数/积分/钱）
    assert set(res[0]) == {"enterprise_id", "calls", "in_tokens", "out_tokens",
                           "cache_read_tokens", "total_tokens", "points", "est_cost_usd",
                           "billed_usd", "profit_usd"}
    # 策略B：计费=积分×锚点(与模型无关)、利润=计费−真实成本(差价)
    top = res[0]
    assert top["billed_usd"] == usage_tracker.billed_usd_from_points(top["points"])
    assert top["profit_usd"] == round(top["billed_usd"] - top["est_cost_usd"], 4)
    # 未归属企业保留（enterprise_id=None）
    assert any(r["enterprise_id"] is None for r in res)


def test_billed_profit_math(monkeypatch):
    # 策略B：计费按积分(挂牌价)折钱；利润=计费−真实成本。
    # T1：计费真值下沉中央→显式钉真值(锚点0.01·汇率7.2)验数学
    monkeypatch.setenv("POINTS_YUAN_PER_POINT", "0.01")
    monkeypatch.setenv("POINTS_USD_CNY", "7.2")
    # 7200 积分 × ¥0.01 ÷ 7.2汇率 = $10 计费
    assert usage_tracker.billed_usd_from_points(7200) == 10.0
    # 成本 $4 → 利润 = 10 − 4 = $6
    assert usage_tracker.profit_usd_from(4.0, 7200) == 6.0


async def test_member_agent_usage_fills_all_5_agents(monkeypatch):
    # 只有 sales 有用量 → 应补全 6 个 Agent(其余 0)， Ann/Nova/小秘 不消失
    mrows = [{"eid": 1, "name": "李鑫镒", "role": "sales", "calls": 10, "tokens": 5000, "pts": 7000}]
    arows = [{"eid": 1, "agent": "sales", "calls": 10, "tokens": 5000, "pts": 7000}]

    class _Conn:
        def __init__(self):
            self.n = 0

        async def fetch(self, *a, **k):
            self.n += 1
            return mrows if self.n == 1 else arows

    @asynccontextmanager
    async def fake_conn():
        yield _Conn()

    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    out = await usage_tracker.member_agent_usage(30)
    agents = {a["agent"] for a in out[1]["agents"]}
    assert agents == {"sales", "client", "cockpit", "orchestrator", "concierge", "secretary"}  # 全 6 个(含小秘)
    assert out[1]["agents"][0]["agent"] == "sales"          # 有用量的排前
    assert all(a["tokens"] == 0 for a in out[1]["agents"] if a["agent"] != "sales")


async def test_usage_timeseries(monkeypatch):
    from datetime import date
    fake_rows = [
        {"day": date(2026, 6, 20), "eid": 1, "calls": 5, "tokens": 1000},
        {"day": date(2026, 6, 21), "eid": 1, "calls": 8, "tokens": 2000},
        {"day": date(2026, 6, 21), "eid": None, "calls": 2, "tokens": 300},
    ]

    class _Conn:
        async def fetch(self, *a, **k):
            return fake_rows

    @asynccontextmanager
    async def fake_conn():
        yield _Conn()

    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    s = await usage_tracker.usage_timeseries(days=14)
    assert len(s["1"]) == 2 and s["1"][0]["day"] == "2026-06-20"      # 企业1 两天的曲线
    assert s["none"][0]["tokens"] == 300                              # 未归属归到 'none'
