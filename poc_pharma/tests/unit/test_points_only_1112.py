"""计费只按积分（「改成按照积分吧」开工）——后端行为锁。

只按积分消耗。这里锁四件事（每条撤掉修复必红）：
① **从没买过的企业现在也能用**；
② 这些能力每次使用都扣积分——重点是原来漏了的那一路（手动「提炼经验」没钉计费上下文，
   托管多租户中央一分没扣），以及联网按次搜索（本地 usage_tracker / 中央网关 _meter 两处都计）；
③ 只拆「付费档位」：安全 / 权限 / 价格红线 / 封禁·停用 / 透支封顶 一个都没放开（逐个断言）；
④ 前端三语扫描在 test_points_only_ui_1112、服务方后台在 test_points_only_vendor_1112。
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import dashboard_api
from poc_pharma.shared import points, soul_evolution, usage_tracker

BACK = Path(__file__).resolve().parents[2]
_FORBIDDEN = re.compile(r"服务费|进化包|买断|首月免费|2999|美元|USD|\$|tokens?\b|claude|opus|sonnet|anthropic",
                        re.IGNORECASE)
_SQL = re.compile(r"\b(SELECT|FROM|WHERE|UPDATE|INSERT|SET|RETURNING)\b")


# ═══════════════ ① 原来付费的能力：没买过的企业现在也能用 ═══════════════

async def test_付费门函数恒放开_任何部署形态() -> None:
    for env in ({}, {"SOUL_REMOTE_URL": "https://llm.example.com"}, {"SOUL_TOKEN": "t"}):
        with pytest.MonkeyPatch.context() as mp:
            mp.delenv("SOUL_REMOTE_URL", raising=False)
            mp.delenv("SOUL_TOKEN", raising=False)
            for k, v in env.items():
                mp.setenv(k, v)
            assert await soul_evolution.experience_allowed() is True
            assert await soul_evolution.research_allowed() is True


def test_原付费端点不再调用付费门() -> None:
    """经验沉淀三件（提炼/过一遍/进化）、主题页重蒸、深研两端点、建长期目标：都不再看付费档位。"""
    for fn in (dashboard_api.experience_analyze, dashboard_api.evolution_sweep, dashboard_api.evolution_evolve,
               dashboard_api.kb_topic_page_action, dashboard_api.kb_research, dashboard_api.kb_research_stream,
               dashboard_api.goals_create):
        src = inspect.getsource(fn)
        for gate in ("experience_allowed", "research_allowed", "_evolution_gate", "_research_gate"):
            assert gate not in src, (fn.__name__, gate)
    from poc_pharma.shared import deep_research, kb_tool, memory_router, team_asset_tool
    for fn in (deep_research.deep_research_tool, deep_research.research, kb_tool.search_knowledge_base,
               memory_router._src_experience, team_asset_tool.find_team_assets):
        src = inspect.getsource(fn)
        assert "experience_allowed" not in src and "research_allowed" not in src, fn.__name__


async def test_没买过深研的企业_飞书工具口照常开跑(monkeypatch) -> None:
    from poc_pharma.shared import deep_research

    async def _research(q, scope, **k):
        return {"answer": "结论", "sources": ["a.pdf"], "sub_queries": [q]}

    monkeypatch.setattr(deep_research, "research", _research)
    monkeypatch.setattr(soul_evolution, "research_allowed", lambda: (_ for _ in ()).throw(AssertionError("不该再问")))
    r = await deep_research.deep_research_tool("县域市场怎么打", chat_id="dash:7:c1")
    assert r.get("answer") == "结论" and "error" not in r


# ═══════════════ ② 每次使用都扣积分（重点：原来漏的那几路） ═══════════════

def _fake_resp(in_t: int, out_t: int, searches: int = 0) -> Any:
    usage = SimpleNamespace(input_tokens=in_t, output_tokens=out_t, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0,
                            server_tool_use=SimpleNamespace(web_search_requests=searches))
    return SimpleNamespace(usage=usage, model="claude-opus-4-8")


async def test_提炼经验_原来漏计费_现在按本企业扣_托管多租户也扣(monkeypatch) -> None:
    """原 bug：/experience/analyze 没调 _set_billing_ctx → operator/chat_id 双空 → usage_tracker 走后台任务分支，
    托管（多租户中央）`own_eid` 为空 = 一分没扣。现在钉成 dash:{企业}，_persist 拿到 ent_fallback=企业号。"""
    from poc_pharma.shared import experience_engine, operator_context
    from poc_pharma.shared.kb_tool import current_chat_id
    monkeypatch.setattr(points, "is_projection_client", lambda: False)

    async def _ok(eid):
        return {"ok": True, "balance": 1000}

    monkeypatch.setattr(points, "points_state", _ok)
    seen: dict[str, Any] = {}

    async def _persist(op, agent, in_t, out_t, cache_r, pts=0, cost_micro=0, model="", cache_w=0, ent_fallback=0):
        seen.update(op=op, ent=ent_fallback, pts=pts)

    monkeypatch.setattr(usage_tracker, "_persist", _persist)

    async def _analyze(won, lost, enterprise_id=None, created_by=""):
        usage_tracker.record(_fake_resp(2000, 800), "experience")   # 提炼那次模型调用（真实路径走 log_cache_usage）
        await asyncio.sleep(0)
        return {"ok": True}

    monkeypatch.setattr(experience_engine, "analyze", _analyze)
    tok_c, tok_o = current_chat_id.set(""), operator_context.current_operator.set("")
    try:
        await dashboard_api.experience_analyze(
            dashboard_api.ExperienceAnalyzeBody(won_text="成交了", lost_text=""),
            {"enterprise_id": 7, "role": "boss", "account": "boss"})
        await asyncio.sleep(0)
    finally:
        current_chat_id.reset(tok_c)
        operator_context.current_operator.reset(tok_o)
    assert seen.get("ent") == 7 and seen.get("pts", 0) > 0


async def test_dash企业归户_多租户下照扣到这一家(monkeypatch) -> None:
    """ent_fallback 有值 → deduct_points(企业, reason=usage_deduct_dash)，不看是不是多租户（不会错扣别家）。"""
    monkeypatch.setattr(points, "is_projection_client", lambda: False)
    calls: list[tuple] = []

    async def _deduct(eid, pts, reason="", note=""):
        calls.append((eid, pts, reason))
        return True

    monkeypatch.setattr(points, "deduct_points", _deduct)

    @contextlib.asynccontextmanager
    async def _cm(*a, **k):
        class _C:
            async def execute(self, *a):
                return "OK"
        yield _C()

    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _cm)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    await usage_tracker._persist("", "experience", 100, 50, 0, pts=42, ent_fallback=7)
    assert calls == [(7, 42, "usage_deduct_dash")]


async def test_联网按次搜索_本地入账另计(monkeypatch) -> None:
    """深研联网 lane 与日常联网查：usage_tracker 把 server_tool_use.web_search_requests 按次另计——买断取消后不计=每次搜索白送。"""
    monkeypatch.setattr(points, "is_projection_client", lambda: False)
    got: list[int] = []

    async def _persist(op, agent, in_t, out_t, cache_r, pts=0, cost_micro=0, model="", **k):
        got.append(pts)

    monkeypatch.setattr(usage_tracker, "_persist", _persist)
    usage_tracker.record(_fake_resp(1000, 300, searches=0), "deep_research_web")
    usage_tracker.record(_fake_resp(1000, 300, searches=3), "deep_research_web")
    await asyncio.sleep(0)
    assert got[1] - got[0] == points.points_for_web_searches(3) > 0


def test_原付费能力都钉了计费上下文_深研联网lane入账() -> None:
    """直跑模型的端点全部 _set_billing_ctx（按本企业入账）；深研联网结果回主 loop 后经 log_cache_usage 入账。"""
    for fn in (dashboard_api.experience_analyze, dashboard_api.evolution_sweep, dashboard_api.evolution_evolve,
               dashboard_api.kb_topic_page_action, dashboard_api.kb_research, dashboard_api.kb_research_stream):
        assert "_set_billing_ctx(user)" in inspect.getsource(fn), fn.__name__
    from poc_pharma.shared import deep_research
    assert 'log_cache_usage(_web_resp, "deep_research_web")' in inspect.getsource(deep_research.research)


# ═══════════════ ③ 只拆付费档位：安全 / 权限 / 价格红线 / 封禁·停用 / 透支封顶 一个没放开 ═══════════════

async def test_透支封顶_积分闸照拦_用真实points_state判定(monkeypatch) -> None:
    """欠过透支上限（缓冲窗还没到点）→ points_state.ok=False → 新放开的端点 402（X-QK-402: points）。"""
    import datetime as dt
    monkeypatch.setattr(points, "is_projection_client", lambda: False)
    monkeypatch.setenv("POINTS_OVERDRAFT_CAP", "20000")
    future = dt.datetime.now(dt.UTC) + dt.timedelta(hours=3)

    class _C:
        async def fetchrow(self, sql, *a):
            return {"points_balance": -20001, "points_grace_until": future}

    @contextlib.asynccontextmanager
    async def _cm(*a, **k):
        yield _C()

    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _cm)
    assert (await points.points_state(7))["ok"] is False
    with pytest.raises(HTTPException) as ei:
        await dashboard_api._points_gate({"enterprise_id": 7})
    assert ei.value.status_code == 402 and ei.value.headers == {"X-QK-402": "points"}
    for fn in (dashboard_api.experience_analyze, dashboard_api.evolution_evolve, dashboard_api.kb_research,
               dashboard_api.kb_research_stream, dashboard_api.goals_create):
        assert "await _points_gate(user)" in inspect.getsource(fn), fn.__name__
    # /ask 入口那道积分硬停闸（飞书 / 对话中枢里用深研、续跑长期目标走这里）照旧
    sb = (BACK / "shared" / "service_base.py").read_text(encoding="utf-8")
    assert "if await _blocked_by_points(request.operator" in sb


def test_权限门_端点角色依赖不变_RBAC深研不进只读() -> None:
    """RBAC/能力设置：老板专属的仍老板专属、深研仍只给业务角色；普通员工 / 海外陌生人照旧用不了深研。"""
    def _dep(fn: Any) -> Any:
        return inspect.signature(fn).parameters["user"].default.dependency

    for fn in (dashboard_api.experience_analyze, dashboard_api.evolution_sweep, dashboard_api.evolution_evolve,
               dashboard_api.goals_create, dashboard_api.my_available_evolutions, dashboard_api.apply_evolution,
               dashboard_api.renew_request):
        assert _dep(fn) is dashboard_api._boss_only, fn.__name__
    for fn in (dashboard_api.kb_research, dashboard_api.kb_research_stream):
        assert _dep(fn) is dashboard_api._biz_viewer, fn.__name__
    assert _dep(dashboard_api.redeem_cdk) is dashboard_api._boss_only_stepup
    from poc_pharma.shared import rbac
    assert "deep_research" not in rbac._READONLY and "deep_research" not in rbac._STRANGER_TOOLS
    default = rbac.ROLE_TOOLS["default"]
    assert default != rbac._ALL and "deep_research" not in default


def test_价格红线_放开的检索与深研链路里价格红线兜底一处没少() -> None:
    from poc_pharma.shared import deep_research, kb_tool, topic_pages
    kb = inspect.getsource(kb_tool.search_knowledge_base)
    assert "_RX_KB_NOTE" in kb and "is_prescription" in kb           # 检索命中片 Rx 名+价 → 结构化标记
    dr = inspect.getsource(deep_research.research)
    assert "filter_rx_price" in dr and "rx_marker" in dr              # 深研答案过价格红线
    assert "_sanitize" in inspect.getsource(topic_pages.upsert_page)  # 主题页落库前抹价


# ═══════════════ ④ 客户可见的后端文字 / 积分账户接口：只有积分口径 ═══════════════

def _literals(path: Path, func_names: set[str]) -> list[str]:
    """取指定函数体里的字符串字面量（跳过 docstring——那是写给开发看的、出厂剥掉）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in func_names:
            doc = ast.get_docstring(node, clean=False)
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.value != doc:
                    out.append(sub.value)
    return out


def test_客户可见后端文字_无付费档位与技术口径() -> None:
    picks = {
        BACK / "dashboard_api.py": {"my_subscription", "renew_request", "redeem_cdk", "_points_gate",
                                    "experience_analyze", "evolution_sweep", "evolution_evolve",
                                    "kb_topic_page_action", "kb_research", "kb_research_stream", "goals_create",
                                    "my_available_evolutions", "apply_evolution"},
        BACK / "shared" / "points.py": {"redeem_cdk", "recent_ledger", "_public_reason"},
        BACK / "shared" / "evolution.py": {"apply_for_enterprise", "available_for_enterprise"},
        BACK / "shared" / "soul_evolution.py": {"push_insights"},
        BACK / "shared" / "webauth.py": {"get_enterprise_subscription"},
        BACK / "shared" / "points_reminder.py": {"_message", "check_and_remind"},
    }
    bad: list[str] = []
    for path, names in picks.items():
        for s in _literals(path, names):
            if _FORBIDDEN.search(s) and not _SQL.search(s):   # SQL 片段里的 $1 占位不是美元
                bad.append(f"{path.name}: {s[:60]}")
    assert not bad, "\n".join(bad)
    assert "_POINTS_EXHAUSTED_MSG" in inspect.getsource(dashboard_api._points_gate)
    assert not _FORBIDDEN.search(dashboard_api._POINTS_EXHAUSTED_MSG)
    assert not any(_FORBIDDEN.search(v) for v in points._REASON_PUBLIC.values())


async def test_积分账户接口_返回里没有月费进化包买断(monkeypatch) -> None:
    from poc_pharma.shared import webauth

    async def _sub(eid):
        return {"enterprise_id": eid, "name": "安康", "billing": "points", "points_balance": 5000,
                "points_ok": True, "points_in_grace": False, "points_grace_until": None}

    async def _st(eid):
        return {"balance": 5000, "ok": True, "in_grace": False, "grace_until": None}

    async def _ledger(eid, limit=50):
        return [{"delta": -12, "reason": "AI 用量", "balance_after": 5000, "note": "Aria·销售 服务", "at": None}]

    class _C:
        async def fetchrow(self, *a):
            return {"industry": ""}

    @contextlib.asynccontextmanager
    async def _cm(*a, **k):
        yield _C()

    monkeypatch.setattr(webauth, "get_enterprise_subscription", _sub)
    monkeypatch.setattr(points, "is_projection_client", lambda: False)
    monkeypatch.setattr(points, "points_state", _st)
    monkeypatch.setattr(points, "recent_ledger", _ledger)
    monkeypatch.setattr(dashboard_api.db_client, "get_connection", _cm)
    d = await dashboard_api.my_subscription({"enterprise_id": 1, "role": "boss"})
    assert d["billing"] == "points" and d["points_balance"] == 5000 and d["points_ok"] is True
    blob = json.dumps(d, ensure_ascii=False)
    for gone in ("service_fee_cny", "packs", "evolution_pack", "research_pack", "entitlement",
                 "pay_state", "paid_until", "trial"):
        assert gone not in blob, gone
    assert not _FORBIDDEN.search(blob)
    # 普通员工：积分区整块留空（账本=经营数据，只给老板/经理）
    staff = await dashboard_api.my_subscription({"enterprise_id": 1, "role": "default"})
    assert staff["points_balance"] is None and staff["points_ledger"] == []
    assert not any(str(k).startswith("points") for k in staff["subscription"])


# ═══════════════ 档位机器本身删干净（留着=还能「卖」已取消的 SKU） ═══════════════
