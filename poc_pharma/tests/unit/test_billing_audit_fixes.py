"""修复钉子——收入线，数字反例直接入测试。

S1: 缓存写(cache_creation)按 1.25×输入价计费——审计反例:Opus in=400/out=700/cache_w=8000
    修前只收 59 分(¥0.59)而成本 ¥1.50=净亏；修后应收 211 分。
    【改口径·】211/59 是按 15/75/1.5 算的——那是 Opus 4/4.1 的官方价，现役 4.8 官方是 5/25/0.5（缓存写 6.25）：同一笔用
    量 4.8 改为 71 分（不带缓存写 20 分·成本 ¥0.50 仍是净亏反例）；原反例数字仍按 4.1（旧价档）锁着，缓存写必须计费这
    条结论不变。S2: Dashboard 未绑飞书(operator空) → 按 chat_id dash:{eid} 回退扣企业。M1: points 列只记**真扣到的**——
    未归属/扣分失败落 0，报表 billed 不再虚增。L4: 充值只收正数。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

from poc_pharma.shared import model_registry, points, usage_tracker
from poc_pharma.shared.operator_context import current_operator


def test_缓存写计费_审计反例211分(monkeypatch) -> None:
    # T1：计费真值下沉中央后代码默认=中性占位→显式钉真值验数学
    monkeypatch.setenv("POINTS_USD_CNY", "7.2")
    monkeypatch.setenv("POINTS_TOKEN_MARKUP", "1.4")
    monkeypatch.setenv("POINTS_YUAN_PER_POINT", "0.01")
    # 改口径：现役 Opus 4.8 官方 in $5/M, out $25/M, cache_write=1.25×5=$6.25/M（原写死 15/75=老 Opus 4 价）
    cost = points.cost_usd_for_usage("claude-opus-4-8", 400, 700, 0, 8000)
    assert abs(cost - 0.0695) < 1e-9          # (400×5+700×25+8000×6.25)/1e6
    pts = points.points_for_usage("claude-opus-4-8", 400, 700, 0, 8000)
    assert pts == 71                           # ceil(0.0695×7.2×1.4/0.01)=ceil(70.056)
    assert points.points_for_usage("claude-opus-4-8", 400, 700) == 20   # 不带缓存写只收 20=净亏反例仍成立
    # 原审计反例数字（Opus 4/4.1 旧价档 in $15/M, out $75/M, cache_write $18.75/M）：仍是 211 / 59
    legacy = "claude-opus-4-1-20250805"
    assert abs(points.cost_usd_for_usage(legacy, 400, 700, 0, 8000) - 0.2085) < 1e-9
    assert points.points_for_usage(legacy, 400, 700, 0, 8000) == 211
    assert points.points_for_usage(legacy, 400, 700) == 59


def test_缓存写单价_默认1_25倍输入价(monkeypatch) -> None:
    monkeypatch.delenv("MODEL_COST_OPUS_CACHEW", raising=False)
    # 改口径：4.8 官方输入 $5 → 缓存写 $6.25（原 15×1.25 是老 Opus 4 价）
    assert model_registry.cache_write_per_mtok("claude-opus-4-8") == 5.0 * 1.25
    monkeypatch.setenv("MODEL_COST_HAIKU_CACHEW", "9.9")
    assert model_registry.cache_write_per_mtok("claude-haiku-4-5") == 9.9


async def test_充值只收正数() -> None:
    r = await points.recharge(1, -50000)
    assert r.get("error")                      # 必须拒
    r2 = await points.recharge(1, 0)
    assert r2.get("error")


async def test_record_把缓存写透传给persist(monkeypatch) -> None:
    captured: dict = {}

    async def fake_persist(operator, agent, in_t, out_t, cache_r, pts=0, cost_micro=0,
                           model="", cache_w=0, ent_fallback=0):
        captured.update(cache_w=cache_w, pts=pts, ent_fallback=ent_fallback)

    monkeypatch.setattr(usage_tracker, "_persist", fake_persist)
    resp = SimpleNamespace(model="claude-opus-4-8", usage=SimpleNamespace(
        input_tokens=400, output_tokens=700, cache_read_input_tokens=0,
        cache_creation_input_tokens=8000))
    tok = current_operator.set("ou_x")
    try:
        usage_tracker.record(resp, "sales")
        # _spawn 是真 task：让它跑完
        import asyncio as _a
        await _a.sleep(0)
    finally:
        current_operator.reset(tok)
    assert captured["cache_w"] == 8000
    assert captured["pts"] == 71               # 积分含缓存写（按 4.8 官方价·原 211 是老 Opus 4 价）


def test_dash会话解析企业id(monkeypatch) -> None:
    from poc_pharma.shared.kb_tool import current_chat_id
    tok = current_chat_id.set("dash:7:3:main")
    try:
        assert usage_tracker._dash_eid() == 7
    finally:
        current_chat_id.reset(tok)
    tok2 = current_chat_id.set("oc_feishu_group")
    try:
        assert usage_tracker._dash_eid() == 0   # 非 dash 会话不回退
    finally:
        current_chat_id.reset(tok2)


class _Conn:
    def __init__(self, sink):
        self.sink = sink

    async def execute(self, sql, *args):
        self.sink.append((sql, args))


@asynccontextmanager
async def _fake_conn(sink):
    yield _Conn(sink)


async def test_persist_未归属points落0_真扣落真值(monkeypatch) -> None:
    from poc_pharma.db import db_client
    rows: list = []
    monkeypatch.setattr(db_client, "get_connection", lambda: _fake_conn(rows))

    async def _dedu_ok(op, pts, note=""):   # 扣分带用途
        return True

    async def _dedu_eid(eid, pts, reason="usage_deduct", note=""):
        return True

    monkeypatch.setattr(points, "deduct_for_operator", _dedu_ok)
    monkeypatch.setattr(points, "deduct_points", _dedu_eid)
    # ① operator 真扣上 → points 列=真扣值
    await usage_tracker._persist("ou_a", "sales", 10, 20, 0, pts=59, cost_micro=100, model="opus")
    ins = [a for (q, a) in rows if "INSERT INTO vendor_usage" in q][-1]
    # INSERT 末尾多了 enterprise_id 列——points 是倒数第 3 个、成本倒数第 2 个、企业号最后一个
    assert ins[-3] == 59                        # points 参数（倒数第3个）
    assert ins[-1] is None                      # 有发起人的行企业号不写（服务方后台按 open_id 归企业）
    # ② 系统调用（无 operator 无 dash 回退）→ points 落 0（报表 billed 不虚增）
    rows.clear()
    await usage_tracker._persist("", "cockpit", 10, 20, 0, pts=59, cost_micro=100, model="opus")
    ins2 = [a for (q, a) in rows if "INSERT INTO vendor_usage" in q][-1]
    assert ins2[-3] == 0
    assert ins2[-2] == 100                      # 成本照记（真实成本账）
    # ③ Dashboard 未绑（operator 空但有 dash eid）→ 按企业扣、points=真扣值
    rows.clear()
    await usage_tracker._persist("", "sales", 10, 20, 0, pts=59, cost_micro=100,
                                 model="opus", ent_fallback=7)
    ins3 = [a for (q, a) in rows if "INSERT INTO vendor_usage" in q][-1]
    assert ins3[-3] == 59
    assert ins3[-1] == 7 and ins3[1] == "dash:7"   # 企业号写进行里、operator 记 dash:{企业}（托管多家不再撞行）


async def test_persist_扣分失败points落0(monkeypatch) -> None:
    from poc_pharma.db import db_client
    rows: list = []
    monkeypatch.setattr(db_client, "get_connection", lambda: _fake_conn(rows))

    async def _dedu_fail(op, pts, note=""):
        return False                            # 库抖/查不到企业=没扣上

    monkeypatch.setattr(points, "deduct_for_operator", _dedu_fail)
    await usage_tracker._persist("ou_a", "sales", 10, 20, 0, pts=59, cost_micro=100, model="opus")
    ins = [a for (q, a) in rows if "INSERT INTO vendor_usage" in q][-1]
    assert ins[-3] == 0                         # 没扣上就不算 billed（诚实对账）
