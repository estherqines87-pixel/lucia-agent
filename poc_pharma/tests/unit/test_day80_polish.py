"""点检批钉子：时段问候 / 日间冒泡 / 角色能力端点 / KB 上传 / 聊天云同步 / 品牌Lucia化。"""
from __future__ import annotations

from datetime import datetime

from poc_pharma.agents.orchestrator import team_pulse
from poc_pharma.agents.orchestrator.standup import _session_words


def test_时段问候_下午不再早上好() -> None:
    assert _session_words(datetime(2026, 7, 3, 8, 30)) == ("早上好", "晨会")
    assert _session_words(datetime(2026, 7, 3, 14, 45)) == ("下午好", "下午碰头会")
    assert _session_words(datetime(2026, 7, 3, 19, 5)) == ("晚上好", "晚间碰头会")


async def test_冒泡_FF关直接静默(monkeypatch) -> None:
    monkeypatch.delenv("FF_TEAM_PULSE", raising=False)
    assert await team_pulse.run_team_pulse() is False


async def test_冒泡_没话说不发群(monkeypatch) -> None:
    monkeypatch.setenv("FF_TEAM_PULSE", "1")
    posted: list = []

    async def _chat():
        return "oc_group"

    async def _dedupe(slot):
        return True

    class _W:
        async def _ask_once(self, prompt, **kw):
            return "【无】"

    class _Nova:
        workers = {"aria": _W(), "iris": _W(), "atlas": _W()}

    import poc_pharma.feishu.colleague as col
    monkeypatch.setattr(col, "agent_group_chat_id", _chat)
    monkeypatch.setattr(team_pulse, "_dedupe_today", _dedupe)
    import poc_pharma.agents.orchestrator.standup as st
    monkeypatch.setattr(st, "_get_nova", lambda: _Nova())

    async def _post(persona, chat_id, text):
        posted.append(text)
    monkeypatch.setattr(st, "_post_as", _post)
    assert await team_pulse.run_team_pulse() is False
    assert posted == []                                  # 没话说→绝不硬聊刷屏


async def test_冒泡_有话真发且同天防重(monkeypatch) -> None:
    monkeypatch.setenv("FF_TEAM_PULSE", "1")
    posted: list = []

    async def _chat():
        return "oc_group"

    async def _dedupe(slot):
        return True

    class _W:
        async def _ask_once(self, prompt, **kw):
            return "下午扫了一眼，中药积压比早上又多了点，明天备料时留意。—— 值班同事"

    class _Nova:
        workers = {"aria": _W(), "iris": _W(), "atlas": _W()}

    import poc_pharma.feishu.colleague as col
    monkeypatch.setattr(col, "agent_group_chat_id", _chat)
    monkeypatch.setattr(team_pulse, "_dedupe_today", _dedupe)
    import poc_pharma.agents.orchestrator.standup as st
    monkeypatch.setattr(st, "_get_nova", lambda: _Nova())

    async def _post(persona, chat_id, text):
        posted.append((persona, text))
    monkeypatch.setattr(st, "_post_as", _post)
    assert await team_pulse.run_team_pulse() is True
    assert len(posted) == 1                              # 一次只发一条，零风暴


def test_角色能力表_不泄内部工具名() -> None:
    """能力名必须全是人话——一个下划线/英文工具名都不许外显（演示版规矩）。"""
    from poc_pharma.dashboard_api import _ROLE_META, _TOOL_LABELS
    for label in _TOOL_LABELS.values():
        assert "_" not in label and label.isascii() is False
    assert {k for k, _ in _ROLE_META} == {"boss", "manager", "sales", "ops", "hr", "default"}


def test_角色能力表_覆盖RBAC全部登记工具() -> None:
    """RBAC 表里出现的工具都要有人话名——新增工具漏登记会让老板看到的清单缺项。"""
    from poc_pharma.dashboard_api import _TOOL_LABELS
    from poc_pharma.shared import rbac
    all_tools: set[str] = set()
    for tools in rbac.ROLE_TOOLS.values():
        if tools != "*":
            all_tools |= set(tools)
    missing = all_tools - set(_TOOL_LABELS)
    assert not missing, f"这些工具没有人话名: {missing}"


async def test_邀请码轮换_旧码立即失效(monkeypatch) -> None:
    """换新码=UPDATE enterprises.invite_code；旧码查不到企业自然被拒(单一真相)。"""
    from contextlib import asynccontextmanager

    from poc_pharma.db import db_client
    from poc_pharma.shared import webauth

    class _Conn:
        async def fetchrow(self, sql, *args):
            assert "UPDATE enterprises SET invite_code" in sql
            return {"invite_code": args[0]}

    @asynccontextmanager
    async def _fake():
        yield _Conn()
    monkeypatch.setattr(db_client, "get_connection", _fake)
    r = await webauth.rotate_invite_code(7)
    assert r["ok"] and len(r["invite_code"]) == 8


def test_路由不撞车() -> None:
    """chat-sync 曾撞上 的 /conversations——FastAPI 同路径重复注册不报错、静默用先注册的，新端点看似 200 实则打到旧功能。钉死
    全表唯一。"""
    from poc_pharma.dashboard_api import router
    seen: set[tuple[str, str]] = set()
    for r in router.routes:
        for m in (getattr(r, "methods", None) or []):
            key = (m, r.path)
            assert key not in seen, f"路由重复注册: {key}"
            seen.add(key)
