# ruff: noqa: N802
"""删账号连带清 CRM 回写留痕里的经办人——行为锁。

口径：`crm_writes` 是企业级留痕（写了什么、写没写成）→ 记录本身保留，只去掉个人标识（by_uid / chat_id）；
他起草了还没确认的卡作废；幂等；表没有 / 库不通不抛；接进当场连带（execute_deletion）与每天补删（_COMPENSATE_STEPS）。
"""
from __future__ import annotations

import contextlib
import inspect
import re
from typing import Any

import pytest

from poc_pharma.shared import account_lifecycle as al
from poc_pharma.shared import crm_store as store


class _Conn:
    """只认 crm_store.SQL_FORGET_WRITES 这一句的小替身：按同一口径在内存里改行。"""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.sql: list[str] = []

    async def execute(self, sql: str, *args: Any) -> str:
        self.sql.append(sql)
        assert sql == store.SQL_FORGET_WRITES
        uid, pat = int(args[0]), re.compile(str(args[1]))
        n = 0
        for r in self.rows:
            if r["by_uid"] == uid or pat.search(r["chat_id"]):
                r["by_uid"], r["chat_id"] = None, ""
                if r["status"] == "proposed":
                    r["status"] = "cancelled"
                n += 1
        return f"UPDATE {n}"


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Any:
    rows = [
        {"id": 1, "by_uid": 20, "chat_id": "dash:7:20:c1", "status": "done", "payload": {"body": "客户说二季度加单"}},
        {"id": 2, "by_uid": 20, "chat_id": "dash:7:20:c2", "status": "proposed", "payload": {"body": "x"}},
        {"id": 3, "by_uid": 21, "chat_id": "dash:7:21:c1", "status": "proposed", "payload": {"body": "y"}},
        {"id": 4, "by_uid": 120, "chat_id": "dash:7:120:c1", "status": "done", "payload": {}},   # 账号 120 ≠ 20
        {"id": 5, "by_uid": 200, "chat_id": "dash:20:200:c1", "status": "done", "payload": {}},  # 企业 20 ≠ 账号 20
    ]
    conn = _Conn(rows)

    @contextlib.asynccontextmanager
    async def _gc() -> Any:
        yield conn
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _gc)

    async def _ensure(c: Any) -> None:
        return None
    monkeypatch.setattr(store, "ensure", _ensure)
    return conn


async def test_去掉经办人与会话号_记录保留_没确认的作废_幂等(db: Any) -> None:
    assert await store.forget_user(20) == 2
    by = {r["id"]: r for r in db.rows}
    assert len(db.rows) == 5, "企业级留痕一条都不删"
    assert by[1]["by_uid"] is None and by[1]["chat_id"] == "" and by[1]["status"] == "done"
    assert by[1]["payload"] == {"body": "客户说二季度加单"}, "写了什么照旧留着"
    assert by[2]["status"] == "cancelled", "他起草了没确认的卡作废"
    assert by[3] == {"id": 3, "by_uid": 21, "chat_id": "dash:7:21:c1", "status": "proposed", "payload": {"body": "y"}}
    assert by[4]["by_uid"] == 120 and by[4]["chat_id"] == "dash:7:120:c1", "账号 120 不能被账号 20 连带"
    assert by[5]["by_uid"] == 200 and by[5]["chat_id"] == "dash:20:200:c1", "会话号里的企业号 20 不算账号 20"
    assert await store.forget_user(20) == 0, "再跑一遍什么都不动（补删循环每天来一次）"


async def test_只去标识不删行_语句里没有DELETE() -> None:
    sql = store.SQL_FORGET_WRITES
    assert sql.startswith("UPDATE crm_writes SET by_uid=NULL, chat_id=''") and "DELETE" not in sql.upper()
    assert "payload" not in sql and "error" not in sql, "不动留痕内容"


async def test_表没有或库不通_不抛_返回0(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import db_client

    def _boom() -> Any:
        raise RuntimeError("no db")
    monkeypatch.setattr(db_client, "get_connection", _boom)
    assert await store.forget_user(20) == 0


async def test_作废后_原发起人也确认不了(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """去标识后 by_uid 为空：执行处「只认发起人」那一关（int(by_uid or -1) != 自己）一定过不去。"""
    await store.forget_user(20)
    w = next(r for r in db.rows if r["id"] == 2)
    assert int(w.get("by_uid") or -1) != 20 and w["status"] != "proposed"
    from poc_pharma.shared import crm_writeback as cw
    src = inspect.getsource(cw)
    assert 'int(w.get("by_uid") or -1) != int(user.get("user_id") or -2)' in src and 'w.get("status") != "proposed"' in src


def test_接进删账号连带清理_当场与每天补删() -> None:
    src = inspect.getsource(al.execute_deletion)
    assert "crm_store.forget_user(uid)" in src
    assert ("crm", "crm_store", "forget_user") in al._COMPENSATE_STEPS
    assert '"crm": 0' in inspect.getsource(al.compensate_once), "补删统计要有 crm 这一项（否则 out[key] += 抛 KeyError 被吞掉）"
