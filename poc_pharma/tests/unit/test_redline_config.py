"""价格红线企业可配：企业只能"多保护"、不能"少保护"。

铁律钉死：①默认3类恒在 sensitive_categories ②叠加企业项生效 ③删不掉系统默认
④删得掉企业叠加 ⑤刷新失败仍保默认(价格红线不破)。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from poc_pharma.shared import rx_categories as rx

_DEFAULTS = {"受管制品类", "敏感品类", "管制品类"}


class FakeConn:
    def __init__(self, *, fetch=None):
        self._fetch = list(fetch or [])
        self.executed: list[tuple] = []

    async def execute(self, sql, *a):
        self.executed.append((sql, a))
        return "OK"

    async def fetch(self, sql, *a):
        return self._fetch.pop(0) if self._fetch else []


def _patch(monkeypatch, conn) -> None:
    @asynccontextmanager
    async def fake():
        yield conn
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake)


def test_默认3类恒在() -> None:
    rx._extra = set()
    assert _DEFAULTS <= rx.sensitive_categories()


def test_叠加企业项_默认仍在() -> None:
    rx._extra = {"某企业特管品"}
    s = rx.sensitive_categories()
    assert "某企业特管品" in s and _DEFAULTS <= s
    rx._extra = set()


async def test_add_term_生效(monkeypatch) -> None:
    rx._extra = set()
    _patch(monkeypatch, FakeConn())
    r = await rx.add_term("特殊管控品", added_by="boss")
    assert r["ok"] and "特殊管控品" in rx.sensitive_categories()
    rx._extra = set()


async def test_删不掉系统默认() -> None:
    r = await rx.remove_term("受管制品类")
    assert "error" in r and "受管制品类" in rx.sensitive_categories()   # 仍受保护


async def test_删得掉企业叠加(monkeypatch) -> None:
    rx._extra = {"某企业特管品"}
    _patch(monkeypatch, FakeConn())
    r = await rx.remove_term("院内制剂")
    assert r["ok"] and "院内制剂" not in rx.sensitive_categories()
    assert _DEFAULTS <= rx.sensitive_categories()   # 默认不受影响


async def test_刷新失败_仍保默认(monkeypatch) -> None:
    rx._extra = {"旧项"}

    @asynccontextmanager
    async def boom():
        raise RuntimeError("db down")
        yield
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", boom)
    await rx.refresh_extra()   # 不抛
    assert _DEFAULTS <= rx.sensitive_categories()   # 默认恒在=价格红线不破
    rx._extra = set()


async def test_refresh_从DB加载(monkeypatch) -> None:
    rx._extra = set()
    _patch(monkeypatch, FakeConn(fetch=[[{"term": "院内制剂"}, {"term": "试验用药"}]]))
    await rx.refresh_extra()
    s = rx.sensitive_categories()
    assert "院内制剂" in s and "试验用药" in s and _DEFAULTS <= s
    rx._extra = set()
