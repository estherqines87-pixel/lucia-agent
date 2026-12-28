"""正规迁移框架：发现排序 + 校验和 + 状态(applied/pending/changed) + 应用记账。

取代零散 upgrade 脚本：有顺序、有记录、事务化、可重复跑。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from poc_pharma.db import migrate


def test_discover_有序且含0001() -> None:
    files = migrate._discover()
    names = [p.name for p in files]
    assert "0001_conversation_history.sql" in names
    assert names == sorted(names)               # 按文件名升序
    assert all(p.name.endswith(".sql") for p in files)


def test_checksum_确定且短() -> None:
    a = migrate._checksum("CREATE TABLE x();")
    b = migrate._checksum("CREATE TABLE x();")
    c = migrate._checksum("CREATE TABLE y();")
    assert a == b and a != c and len(a) == 16


class _Conn:
    def __init__(self, applied_rows):
        self.applied_rows = applied_rows
        self.executed: list[str] = []

    async def execute(self, sql, *a):
        self.executed.append(sql)
        return "OK"

    async def fetch(self, sql, *a):
        return self.applied_rows

    @asynccontextmanager
    async def transaction(self):
        yield


def _patch(monkeypatch, conn) -> None:
    @asynccontextmanager
    async def fake():
        yield conn
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake)


async def test_status_全新库_全pending(monkeypatch) -> None:
    _patch(monkeypatch, _Conn([]))             # schema_migrations 空 → 都没跑过
    rows = await migrate.status()
    assert rows and all(r["state"] == "pending" for r in rows)


async def test_status_跑过的_applied(monkeypatch) -> None:
    # 把 0001 标成已跑且校验和一致
    files = migrate._discover()
    f = next(p for p in files if p.name == "0001_conversation_history.sql")
    cs = migrate._checksum(f.read_text(encoding="utf-8"))
    _patch(monkeypatch, _Conn([{"version": f.name, "checksum": cs}]))
    rows = await migrate.status()
    state = {r["version"]: r["state"] for r in rows}
    assert state["0001_conversation_history.sql"] == "applied"


async def test_migrate_应用未跑的_记账(monkeypatch) -> None:
    conn = _Conn([])                            # 啥都没跑过
    _patch(monkeypatch, conn)
    res = await migrate.migrate()
    assert "0001_conversation_history.sql" in res["applied"]
    # 真执行路径：建表 SQL + INSERT schema_migrations 都 execute 过
    assert any("schema_migrations" in s for s in conn.executed)


async def test_migrate_baseline_只标记不执行(monkeypatch) -> None:
    conn = _Conn([])
    _patch(monkeypatch, conn)
    res = await migrate.migrate(baseline=True)
    assert any("baseline-marked" in x for x in res["applied"])
    # baseline 不跑建表 DDL（只 ON CONFLICT 标记）→ 没有 CREATE TABLE conversations
    assert not any("CREATE TABLE conversations" in s for s in conn.executed)
