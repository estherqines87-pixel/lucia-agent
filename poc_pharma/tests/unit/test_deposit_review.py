"""沉淀多轮审核+「过一遍/进化」回归锁(KB2.0·定案v2)。

锁死契约:
1. **fail-to-human**:审核链任何失败 → 全部条目转收件箱(unsure),绝不"审核挂了当过了"。
2. 两轮不同视角(独立复核+交叉核对),任一轮 unsure → 收件箱;全 pass → 储备。
3. sweep 拆分:通过条目留原报告(draft=储备),存疑另立 inbox 报告(收件箱)。
4. evolve:只吸收 draft 储备,inbox 不动(等老板);空储备诚实报错。
5. 端点买断门控:未开通 → 402(server-authoritative·fail-closed)。
"""
from __future__ import annotations

import inspect
import json

from poc_pharma.shared import deposit_review as dr

_ITEMS = [
    {"type": "话术", "title": "老客户先问售后", "content": "老客户聊单先主动讲售后政策"},
    {"type": "避坑", "title": "报价后要跟进", "content": "报价后48小时内必须回访"},
]


class _FakeMsg:
    def __init__(self, text: str) -> None:
        self.content = [type("B", (), {"type": "text", "text": text})()]


class _Client:
    """按调用顺序吐预设回复(第2轮/第3轮各一次)。"""

    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.messages = self

    async def create(self, **kw):
        return _FakeMsg(self._replies.pop(0))


def _verdicts(*pairs: tuple[str, str]) -> str:
    return json.dumps({"verdicts": [
        {"idx": i, "verdict": v, "reason": r} for i, (v, r) in enumerate(pairs)]})


# ---------- review_items ----------

async def test_all_pass_goes_to_reserve() -> None:
    c = _Client([_verdicts(("pass", ""), ("pass", "")),
                 _verdicts(("pass", ""), ("pass", ""))])
    r = await dr.review_items(_ITEMS, [], client=c)
    assert len(r["passed"]) == 2 and not r["unsure"] and r["reviewed"]


async def test_any_round_unsure_goes_to_inbox() -> None:
    """第2轮过了、第3轮说和已有经验矛盾 → 该条转收件箱并带原因。"""
    c = _Client([_verdicts(("pass", ""), ("pass", "")),
                 _verdicts(("pass", ""), ("unsure", "与已沉淀「报价慢跟进」矛盾"))])
    r = await dr.review_items(_ITEMS, ["报价慢跟进"], client=c)
    assert len(r["passed"]) == 1
    assert len(r["unsure"]) == 1 and "矛盾" in r["unsure"][0]["reason"]


async def test_review_failure_is_fail_to_human() -> None:
    """LLM 挂/回垃圾 → 全部 unsure(reviewed=False),绝不当过了。"""
    c = _Client(["垃圾输出不是JSON"])
    r = await dr.review_items(_ITEMS, [], client=c)
    assert not r["passed"] and len(r["unsure"]) == 2 and not r["reviewed"]
    assert all("老板" in u["reason"] for u in r["unsure"])


async def test_incomplete_verdicts_also_fail_to_human() -> None:
    """LLM 漏判某条(verdicts 缺 idx) → 整轮判失败 → 全转人工。"""
    c = _Client([json.dumps({"verdicts": [{"idx": 0, "verdict": "pass"}]})])  # 缺 idx=1
    r = await dr.review_items(_ITEMS, [], client=c)
    assert not r["passed"] and len(r["unsure"]) == 2


async def test_empty_items_noop() -> None:
    r = await dr.review_items([], [], client=None)
    assert r == {"passed": [], "unsure": [], "reviewed": True}


# ---------- sweep 拆分 / evolve ----------

async def test_sweep_splits_reserve_and_inbox(monkeypatch) -> None:
    async def _fake_analyze(eid, **kw):
        return {"report_id": 7, "title": "转化洞察", "items": list(_ITEMS)}
    monkeypatch.setattr("poc_pharma.shared.experience_engine.analyze_from_history", _fake_analyze)

    async def _fake_review(items, titles, client=None):
        return {"passed": [items[0]], "unsure": [{**items[1], "reason": "拿不准"}], "reviewed": True}
    monkeypatch.setattr(dr, "review_items", _fake_review)
    calls = []

    async def _fake_split(rid, eid, passed, unsure):
        calls.append((rid, len(passed), len(unsure)))
    monkeypatch.setattr(dr, "_split_report", _fake_split)

    async def _titles(eid):
        return []
    monkeypatch.setattr(dr, "_existing_titles", _titles)
    r = await dr.sweep(1)
    assert r["ok"] and r["passed"] == 1 and r["unsure"] == 1
    assert calls == [(7, 1, 1)]


async def test_evolve_absorbs_only_drafts(monkeypatch) -> None:
    async def _reports(eid, limit=100, status=None):
        # C后:「进化」只吸**三轮全过**(reviewed=True)的 draft
        return [{"id": 1, "status": "draft", "reviewed": True}, {"id": 2, "status": "inbox"},
                {"id": 3, "status": "confirmed"}]
    monkeypatch.setattr("poc_pharma.shared.experience_engine.list_reports", _reports)
    confirmed = []

    async def _confirm(rid, *, enterprise_id, confirmed_by=""):
        confirmed.append(rid)
        return {"ok": True, "assets_saved": 2}
    monkeypatch.setattr("poc_pharma.shared.experience_engine.confirm_report", _confirm)
    r = await dr.evolve_all(1, confirmed_by="boss")
    assert confirmed == [1]          # 只吸 draft;inbox 等老板、confirmed 不重复
    assert r["reports_absorbed"] == 1 and r["assets_saved"] == 2


async def test_evolve_empty_reserve_honest_error(monkeypatch) -> None:
    async def _reports(eid, limit=100, status=None):
        return [{"id": 2, "status": "inbox"}]
    monkeypatch.setattr("poc_pharma.shared.experience_engine.list_reports", _reports)
    r = await dr.evolve_all(1)
    assert "储备" in r.get("error", "")


# ---------- 端点门控契约 ----------

async def test_endpoints_points_gate_not_buyout(monkeypatch) -> None:
    """计费只按积分：原锁「sweep/evolve 必须过买断门·未开通 403」改写——买断门取消，换积分闸：积分用尽 → 402 + X-QK-402:
    points（前端按积分不足提示、不弹全屏）；积分够 → 放行；判定层炸 → 放行（与 /ask 的 _blocked_by_points 同一
    fail-open 口径）；只预告（estimate）不过闸。"""
    import pytest
    from fastapi import HTTPException

    import poc_pharma.dashboard_api as api
    from poc_pharma.shared import points
    for fn in (api.evolution_sweep, api.evolution_evolve):
        src = inspect.getsource(fn)
        assert "_points_gate(user)" in src and "_evolution_gate" not in src
    sweep = inspect.getsource(api.evolution_sweep)
    assert sweep.index("if body.estimate:") < sweep.index("_points_gate(user)")   # 预告不扣也不拦
    monkeypatch.setattr(points, "is_projection_client", lambda: False)

    async def _broke(eid):
        return {"ok": False, "balance": -30000, "in_grace": False}
    monkeypatch.setattr(points, "points_state", _broke)
    with pytest.raises(HTTPException) as ei:
        await api._points_gate({"enterprise_id": 7})
    assert ei.value.status_code == 402 and ei.value.headers == {"X-QK-402": "points"}

    async def _ok(eid):
        return {"ok": True, "balance": 500}
    monkeypatch.setattr(points, "points_state", _ok)
    await api._points_gate({"enterprise_id": 7})       # 不抛

    async def _boom(eid):
        raise RuntimeError("db down")
    monkeypatch.setattr(points, "points_state", _boom)
    await api._points_gate({"enterprise_id": 7})       # fail-open


def test_points_gate_uses_points_state_single_authority() -> None:
    """积分闸只认 points.points_state（透支封顶唯一判定处）；投射客户机交给中央网关 402（不拿本地幽灵钱包拦人）。"""
    import poc_pharma.dashboard_api as api
    # 判定搬到不抛版本 _points_ok（周报这类打开页面就触发的用它安静跳过），_points_gate 只调它再抛 402
    src = inspect.getsource(api._points_ok)
    assert "points.points_state(" in src and "is_projection_client()" in src
    assert "if not await _points_ok(user):" in inspect.getsource(api._points_gate)
    assert not hasattr(api, "_evolution_gate") and not hasattr(api, "_research_gate")


# ---------- 行业视角(按行业检索有用的·不遗漏行业信号) ----------

def test_industry_hint_per_industry(monkeypatch) -> None:
    from poc_pharma.shared import industry_packs as ip
    monkeypatch.setenv("JINNANG_INDUSTRY", "edu_training")
    assert "教育培训" in ip.industry_hint() and "续费" in ip.industry_hint()
    monkeypatch.setenv("JINNANG_INDUSTRY", "pharma_wholesale")
    assert "医药健康" in ip.industry_hint() and "合规" in ip.industry_hint()
    monkeypatch.setenv("JINNANG_INDUSTRY", "generic_business")
    assert ip.industry_hint() == ""   # 通用=空串零变化


async def test_review_prompts_carry_industry(monkeypatch) -> None:
    """审核两轮的 system 必须带行业提示(设了行业时)。"""
    monkeypatch.setenv("JINNANG_INDUSTRY", "pharma_wholesale")
    systems = []

    class _Cap:
        def __init__(self):
            self.messages = self

        async def create(self, **kw):
            systems.append(kw.get("system", ""))
            return _FakeMsg(_verdicts(("pass", ""), ("pass", "")))
    await dr.review_items(_ITEMS, [], client=_Cap())
    assert len(systems) == 2 and all("医药健康" in s for s in systems)


def test_distill_and_analyze_wired_to_industry() -> None:
    """说明见下方代码。"""
    from poc_pharma.shared import experience_engine, topic_pages
    assert "industry_hint" in inspect.getsource(experience_engine._analyze_locked)
    assert "industry_hint" in inspect.getsource(topic_pages.distill_topic)
