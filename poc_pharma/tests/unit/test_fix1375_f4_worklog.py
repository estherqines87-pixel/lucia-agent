# ruff: noqa: N802
"""（tenant） 的复现改写成锁：删账户不清 AI 工作日志里的个人资料旧值、老板点「撤销」会把旧资料写回已去标识的账号（修之前
红、修之后绿）。全部替身·不连库。

- 删账户当场连带 + 每天补删：这个人「改个人资料」那几条的撤销参数（旧资料原文·加密）清空、不再可撤销；日志行本身留着；
- 撤销个人资料改动：目标账号已停用 / 已删除（去标识）/ 状态读不到 → 不写回。
"""
from __future__ import annotations

import inspect
import json
from typing import Any

import pytest

from poc_pharma.shared import account_lifecycle, field_crypto, user_profile
from poc_pharma.shared import ai_worklog as w

BEFORE = {"display_name": "李小明", "about": "负责华东区，手机 13800001111", "instructions": "叫我小明"}


@pytest.fixture
def be(monkeypatch):
    from cryptography.fernet import Fernet
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    monkeypatch.setattr(w, "enabled", lambda: True)
    b = w.use_memory()
    yield b
    w.use_pg()
    field_crypto._reset_for_test()


async def _record(uid: int = 5) -> int:
    lid = await w.record(1, "update_my_profile", actor="system", actor_uid=uid, owner_uid=uid, summary="个人资料已改：显示名",
                         why="本人在对话里要求", basis="平台规则", undo=("profile_restore", {"uid": uid, "fields": BEFORE}),
                         level="mid")
    assert lid is not None
    return int(lid)


async def test_删账户连带清掉撤销参数里的旧资料_日志行留着_不能再撤销(be, monkeypatch) -> None:
    lid, other = await _record(5), await _record(6)
    assert json.loads(field_crypto.decrypt(be.rows[lid]["undo_args"]))["fields"] == BEFORE     # 前提：旧资料原文在里面
    assert await w.forget_user(5) == 1
    row = be.rows[lid]
    assert row["undo_args"] == "" and row["undo_status"] == "none" and row["undo_until"] is None
    assert row["summary"] == "个人资料已改：显示名"                     # 日志这一行（做了什么）是企业的留痕，照旧在
    assert be.rows[other]["undo_status"] == "open" and be.rows[other]["undo_args"]             # 别人的不动
    assert await w.forget_user(5) == 0                                 # 幂等
    wrote: dict[str, Any] = {}

    async def _upd(uid: int, fields: dict[str, Any]) -> dict[str, Any]:
        wrote.update(uid=uid, fields=dict(fields))
        return {}
    monkeypatch.setattr(user_profile, "update_profile", _upd)
    with pytest.raises(w.WorklogError):                                # 老板在「可撤销的自动操作」里点这一条：已不可撤销
        await w.undo({"user_id": 1, "enterprise_id": 1, "role": "boss"}, lid)
    assert wrote == {}


async def test_删账户流程与每天补删都接上了() -> None:
    src = inspect.getsource(account_lifecycle)
    assert "ai_worklog.forget_user(uid)" in src                        # 删除当场
    assert ("worklog", "ai_worklog", "forget_user") in account_lifecycle._COMPENSATE_STEPS   # 每天补删
    assert '"worklog": 0' in inspect.getsource(account_lifecycle.compensate_once)
    assert "profile_restore" in w.PERSONAL_UNDO_KINDS


@pytest.mark.parametrize("state,ok", [("active", True), ("gone", False), ("unknown", False)])
async def test_撤销个人资料改动_账号已停用或已删除或读不到状态_不写回(be, monkeypatch, state: str, ok: bool) -> None:
    lid = await _record(5)                                             # 没走到连带清理（例如那一步失败了、补删还没来）
    wrote: dict[str, Any] = {}

    async def _upd(uid: int, fields: dict[str, Any]) -> dict[str, Any]:
        wrote.update(uid=uid, fields=dict(fields))
        return {}

    async def _state(uid: int) -> str:
        return state
    monkeypatch.setattr(user_profile, "update_profile", _upd)
    monkeypatch.setattr(w, "_account_state", _state)
    boss = {"user_id": 1, "enterprise_id": 1, "role": "boss"}
    if ok:
        assert (await w.undo(boss, lid))["ok"] is True and wrote == {"uid": 5, "fields": BEFORE}
    else:
        with pytest.raises(w.WorklogError):
            await w.undo(boss, lid)
        assert wrote == {}                                             # 旧资料没有被写回已去标识的账号
        assert be.rows[lid]["undo_status"] == "failed"


@pytest.mark.parametrize("row,want", [
    ({"account": "13800001111", "status": "active"}, "active"),
    ({"account": "deleted-5-ab12cd34", "status": "disabled"}, "gone"),   # 删账户去标识后的样子
    ({"account": "13800001111", "status": "disabled"}, "gone"),          # 停用的账号
    (None, "gone"),
])
async def test_账号状态判定(monkeypatch, row: Any, want: str) -> None:
    import poc_pharma.db.db_client as dbc

    class _Conn:
        async def fetchrow(self, q: str, *a: Any) -> Any:
            assert "FROM app_users WHERE user_id=$1" in q and a == (5,)
            return row

    class _CM:
        async def __aenter__(self) -> Any:
            return _Conn()

        async def __aexit__(self, *a: Any) -> bool:
            return False
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM())
    assert await w._account_state(5) == want

    def _down() -> Any:
        raise RuntimeError("db down")
    monkeypatch.setattr(dbc, "get_connection", _down)
    assert await w._account_state(5) == "unknown"                      # 读不到：不当成正常账号


async def test_真库那句只动这个人名下带个人资料的撤销参数(monkeypatch) -> None:
    sqls: list[tuple[str, tuple[Any, ...]]] = []

    class _Conn:
        async def execute(self, q: str, *a: Any) -> str:
            sqls.append((q, a))
            return "UPDATE 2"

    class _CM:
        async def __aenter__(self) -> Any:
            return _Conn()

        async def __aexit__(self, *a: Any) -> bool:
            return False

    class _Pg(w._PgBackend):
        async def _conn(self) -> Any:
            return _CM()

        async def _ready(self, conn: Any) -> None:
            return None
    assert await _Pg().forget_personal(5, w.PERSONAL_UNDO_KINDS) == 2
    q, a = sqls[-1]
    assert q.startswith("UPDATE ai_work_log SET undo_args = '', undo_until = NULL")
    assert "undo_kind = ANY($2::text[])" in q and "(actor_uid = $1 OR owner_uid = $1)" in q
    assert a == (5, ["profile_restore"])
    assert "DELETE" not in q                                           # 日志行不删（企业的留痕）
