"""飞书重接 4 bug 行为锁（换新飞书实战暴露）。

① 绑定 open_id 跨应用命名空间：绑定记录来源应用 + 中控优先抢锁 + 拉老板按来源应用用对 token。
② 配置助手跨租户孤儿：webhook 采集 tenant_key 对账，明知不一致 → 建群/建台账拒绝。
③ 群缓存双键混淆：互聊群统一走团队群真身（qk:feishu:team_chat_id），最近活跃仅兜底。
④ 拉人失败静默 +0：真实错误码必留痕（add_errors 返回 + 日志）。
"""
from __future__ import annotations

import contextlib
from typing import Any

import pytest

# ── bug① 绑定链 ────────────────────────────────────────────────


async def test_绑定任务_中控直抢_非中控等1秒5(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.main as m

    calls: dict[str, Any] = {}
    slept: dict[str, float] = {}

    async def _once(msg_id: str) -> bool:
        return True

    async def _do(route: Any, chat: str, oid: str, code: str, sap: str = "", **k: Any) -> None:
        calls["sap"] = sap

    async def _sleep(s: float) -> None:
        slept["s"] = s

    monkeypatch.setattr(m, "_claim_bind_once", _once)
    monkeypatch.setattr(m, "_do_feishu_bind", _do)
    monkeypatch.setattr(m.asyncio, "sleep", _sleep)

    await m._claim_bind_task({"name": "orchestrator"}, "oc", "ou1", "C1", "cli_nova", "m1")
    assert "s" not in slept, "中控必须零延迟抢锁"
    assert calls["sap"] == "cli_nova"

    await m._claim_bind_task({"name": "secretary"}, "oc", "ou1", "C2", "cli_sec", "m2")
    assert slept["s"] == 1.5, "非中控必须让 1.5s（群场景让中控先绑）"
    assert calls["sap"] == "cli_sec", "绑定来源应用必须透传"


async def test_bind_feishu_写入来源应用(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import db_client
    from poc_pharma.shared import webauth

    recorded: list[tuple[str, tuple[Any, ...]]] = []

    class _Conn:
        async def execute(self, sql: str, *a: Any) -> None:
            recorded.append((sql, a))

        async def fetchrow(self, sql: str, *a: Any) -> dict[str, Any]:
            recorded.append((sql, a))
            return {"user_id": 1, "account": "acc", "role": "boss", "name": "n",
                    "status": "active", "enterprise_id": 1}

        def transaction(self) -> Any:
            @contextlib.asynccontextmanager
            async def _t() -> Any:
                yield
            return _t()

    @contextlib.asynccontextmanager
    async def _get_conn() -> Any:
        yield _Conn()

    monkeypatch.setattr(db_client, "get_connection", _get_conn)
    monkeypatch.setattr(webauth, "_BIND_APP_COL_DONE", False)
    r = await webauth.bind_feishu("acc", "ou_x", "cli_src")
    assert r.get("ok")
    upd = [(s, a) for s, a in recorded if "feishu_bind_app_id" in s and "RETURNING" in s]
    assert upd, "绑定必须写 feishu_bind_app_id 列"
    assert "cli_src" in upd[0][1], "来源应用 app_id 必须真的入参"
    alters = [s for s, _ in recorded if "ADD COLUMN" in s and "feishu_bind_app_id" in s]
    assert alters, "首次绑定必须懒迁移新列（IF NOT EXISTS 幂等）"


async def test_拉老板_按绑定来源应用用token(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.feishu.client as fclient
    from poc_pharma.feishu import team_chat
    from poc_pharma.shared import http_client

    used: list[tuple[str, str]] = []

    class _Resp:
        def json(self) -> dict[str, Any]:
            return {"code": 0}

    class _Client:
        async def post(self, url: str, headers: Any = None, **kw: Any) -> _Resp:
            used.append((url, (headers or {}).get("Authorization", "")))
            return _Resp()

    class _FC:
        def __init__(self, app_id: str = "", **k: Any) -> None:
            self.app_id = app_id

        async def get_tenant_access_token(self) -> str:
            return f"tok_{self.app_id}"

    monkeypatch.setattr(http_client, "get_client", lambda: _Client())
    monkeypatch.setattr(fclient, "FeishuClient", _FC)

    async def _boss() -> list[tuple[str, str]]:
        return [("ou_boss", "cli_sec")]

    monkeypatch.setattr(team_chat, "_boss_open_ids", _boss)
    creds = {"orchestrator": {"app_id": "cli_nova", "app_secret": "s"},
             "secretary": {"app_id": "cli_sec", "app_secret": "s"}}
    bots, boss, bound, errs = await team_chat._add_members(
        {"Authorization": "Bearer tok_creator"}, "oc_x", creds, "orchestrator")
    assert boss == 1 and bound is True and not [e for e in errs if e.startswith("boss")]
    boss_calls = [h for u, h in used if "member_id_type=open_id" in u]
    assert boss_calls == ["Bearer tok_cli_sec"], "拉老板必须用绑定来源应用(秘书)的 token"

    # 来源应用已不在配置（换租户重建应用）→ 明确跳过 + 留痕，绝不拿错 token 打空炮
    async def _boss2() -> list[tuple[str, str]]:
        return [("ou_boss", "cli_gone")]

    monkeypatch.setattr(team_chat, "_boss_open_ids", _boss2)
    bots2, boss2, bound2, errs2 = await team_chat._add_members(
        {"Authorization": "Bearer tok_creator"}, "oc_x", creds, "orchestrator")
    assert boss2 == 0 and any(e == "boss_bind_app_missing:cli_gone" for e in errs2)


# ── bug② 租户对账 ──────────────────────────────────────────────


class _FakeRedis:
    def __init__(self, m: dict[str, str]) -> None:
        self.m = m

    async def get(self, k: str) -> str | None:
        return self.m.get(k)


async def test_租户对账_三态(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import feishu_provision as fp

    async def _creds() -> dict[str, Any]:
        return {"orchestrator": {"app_id": "cli_a", "app_secret": "s"},
                "sales": {"app_id": "cli_b", "app_secret": "s"}}

    monkeypatch.setattr(fp, "all_configured", _creds)

    async def _r_bad() -> _FakeRedis:
        return _FakeRedis({"qk:feishu:tenant:cli_a": "tkA", "qk:feishu:tenant:cli_b": "tkB"})

    monkeypatch.setattr(fp, "_get_redis", _r_bad)
    ok, det = await fp.tenant_consistency()
    assert ok is False and "tkA" in det and "tkB" in det, "两个已知租户不同=必须判不一致"

    async def _r_one() -> _FakeRedis:
        return _FakeRedis({"qk:feishu:tenant:cli_a": "tkA"})

    monkeypatch.setattr(fp, "_get_redis", _r_one)
    ok2, _ = await fp.tenant_consistency()
    assert ok2 is True, "只知道一个=校验不了宁可放行"

    async def _r_none() -> _FakeRedis:
        return _FakeRedis({})

    monkeypatch.setattr(fp, "_get_redis", _r_none)
    ok3, det3 = await fp.tenant_consistency()
    assert ok3 is True and det3 == "unverified"


async def test_建群_明知租户不一致_拒绝(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.feishu.client as fclient
    from poc_pharma.feishu import team_chat
    from poc_pharma.shared import feishu_provision as fp

    class _R:
        async def get(self, k: str) -> None:
            return None

    async def _r() -> _R:
        return _R()

    monkeypatch.setattr(team_chat, "_get_redis", _r)

    async def _creds() -> dict[str, Any]:
        return {"orchestrator": {"app_id": "cli_a", "app_secret": "s"}}

    monkeypatch.setattr(fp, "all_configured", _creds)

    async def _tc() -> tuple[bool, str]:
        return (False, "tkA≠tkB")

    monkeypatch.setattr(fp, "tenant_consistency", _tc)

    class _FC:
        def __init__(self, **k: Any) -> None:
            pass

        async def get_tenant_access_token(self) -> str:
            return "t"

    monkeypatch.setattr(fclient, "FeishuClient", _FC)
    r = await team_chat.ensure_team_chat()
    assert r["ok"] is False and str(r["error"]).startswith("tenant_mismatch"), \
        "明知跨租户还建群=孤儿群，必须拒绝"


async def test_建台账_明知租户不一致_拦截(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import feishu_provision as fp

    async def _apply() -> str:
        return ""

    async def _prim() -> tuple[str, str]:
        return ("cli_a", "s")

    async def _tc() -> tuple[bool, str]:
        return (False, "x≠y")

    monkeypatch.setattr(fp, "apply_ledger_token_env", _apply)
    monkeypatch.setattr(fp, "primary_credentials", _prim)
    monkeypatch.setattr(fp, "tenant_consistency", _tc)
    assert await fp.ensure_ledger_base() == "", "明知跨租户还建 base=孤儿 base，必须拦"


# ── bug③ 互聊群统一真身 ────────────────────────────────────────


async def test_互聊群_团队群真身优先_最近活跃仅兜底(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import colleague, team_chat

    monkeypatch.delenv("FEISHU_AGENT_GROUP_CHAT_ID", raising=False)

    async def _tid() -> str:
        return "oc_team"

    monkeypatch.setattr(team_chat, "team_chat_id", _tid)

    class _R:
        async def get(self, k: str) -> str:
            return "oc_drift"

    async def _r() -> _R:
        return _R()

    monkeypatch.setattr(colleague, "_get_redis", _r)
    assert await colleague.agent_group_chat_id() == "oc_team", "团队群真身必须压过最近活跃群"

    async def _tid_empty() -> str:
        return ""

    monkeypatch.setattr(team_chat, "team_chat_id", _tid_empty)
    assert await colleague.agent_group_chat_id() == "oc_drift", "团队群未建才允许兜底"

    monkeypatch.setenv("FEISHU_AGENT_GROUP_CHAT_ID", "oc_env")
    assert await colleague.agent_group_chat_id() == "oc_env", "env 显式指定永远最高"


# ── bug④ 拉人失败留痕 ──────────────────────────────────────────


async def test_拉人失败_错误码留痕不再静默(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import team_chat
    from poc_pharma.shared import http_client

    class _Resp:
        def json(self) -> dict[str, Any]:
            return {"code": 99992361, "msg": "cross app"}

    class _Client:
        async def post(self, url: str, **kw: Any) -> _Resp:
            return _Resp()

    monkeypatch.setattr(http_client, "get_client", lambda: _Client())

    async def _boss() -> list[tuple[str, str]]:
        return [("ou_boss", "")]

    monkeypatch.setattr(team_chat, "_boss_open_ids", _boss)
    creds = {"orchestrator": {"app_id": "cli_a", "app_secret": "s"},
             "sales": {"app_id": "cli_b", "app_secret": "s"}}
    bots, boss, bound, errs = await team_chat._add_members({}, "oc_x", creds, "orchestrator")
    assert bots == 0 and boss == 0 and bound is True
    assert any(e == "bots_add:99992361" for e in errs), "拉 bot 失败必须带真实 code"
    assert any(e == "boss_add:99992361" for e in errs), "拉老板失败必须带真实 code"
