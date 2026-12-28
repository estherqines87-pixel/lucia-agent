"""建库向导：分类解析/路由/价格红线(价格不入KB)/确认入库/幂等/容错。

钉死：①空→error ②分类存draft出预览 ③确认:对外→concierge_kb·对内→internal·FAQ进资产
④机密/业务数据/人设口径不入KB(价格在此挡住) ⑤幂等 ⑥坏JSON保守归对内 ⑦decisions可改scope。
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest

from poc_pharma.shared import kb_wizard as kw


@pytest.fixture(autouse=True)
def _fast_lock(monkeypatch):
    async def _ok(eid):
        return True

    async def _noop(eid):
        return None
    monkeypatch.setattr(kw, "_acquire_lock", _ok)
    monkeypatch.setattr(kw, "_release_lock", _noop)


class FakeConn:
    def __init__(self, *, fetchval=None, fetchrow=None, fetch=None, execute_ret="UPDATE 1"):
        self._fetchval = list(fetchval or [])
        self._fetchrow = list(fetchrow or [])
        self._fetch = list(fetch or [])
        self.execute_ret = execute_ret
        self.executed: list[tuple] = []

    async def fetchval(self, sql, *a):
        return self._fetchval.pop(0) if self._fetchval else None

    async def fetchrow(self, sql, *a):
        return self._fetchrow.pop(0) if self._fetchrow else None

    async def fetch(self, sql, *a):
        return self._fetch.pop(0) if self._fetch else []

    async def execute(self, sql, *a):
        self.executed.append((sql, a))
        return self.execute_ret


def _patch_conn(monkeypatch, conn) -> None:
    @asynccontextmanager
    async def fake():
        yield conn
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake)


class FakeBlock:
    def __init__(self, t):
        self.type = "text"
        self.text = t


class FakeResp:
    def __init__(self, t):
        self.content = [FakeBlock(t)]


class FakeClient:
    def __init__(self, reply):
        self.reply = reply

        class _M:
            async def create(_s, **k):  # noqa: ANN001
                return FakeResp(self.reply)
        self.messages = _M()


# ---------------- 解析 ----------------

def test_parse_干净JSON() -> None:
    p = kw._parse('{"scope":"对外公开","sensitive":false,"summary":"公司简介","faqs":[{"q":"你们是谁","a":"X药企"}],"reason":"对外"}')
    assert p["scope"] == "对外公开" and len(p["faqs"]) == 1


def test_parse_带围栏() -> None:
    p = kw._parse('```json\n{"scope":"对内","faqs":[]}\n```')
    assert p["scope"] == "对内"


def test_parse_坏JSON_保守归对内() -> None:
    p = kw._parse("胡言乱语不是JSON")
    assert p["scope"] == "对内" and p["faqs"] == []


def test_parse_非法scope_归对内() -> None:
    p = kw._parse('{"scope":"乱写的"}')
    assert p["scope"] == "对内"


# ---------------- propose ----------------

async def test_空资料_报错(monkeypatch) -> None:
    r = await kw.propose([], anthropic_client=FakeClient("{}"))
    assert "error" in r


async def test_分类存draft出预览(monkeypatch) -> None:
    conn = FakeConn(fetchval=[42])
    _patch_conn(monkeypatch, conn)
    c = FakeClient('{"scope":"对外公开","sensitive":false,"summary":"简介","faqs":[{"q":"a","a":"b"}],"reason":"r"}')
    r = await kw.propose([{"name": "公司介绍", "text": "我们是一家药企"}], anthropic_client=c)
    assert r["job_id"] == 42 and len(r["preview"]) == 1
    assert r["preview"][0]["scope"] == "对外公开" and r["preview"][0]["will_ingest"] is True


async def test_分析中_提示稍候(monkeypatch) -> None:
    async def _busy(eid):
        return False
    monkeypatch.setattr(kw, "_acquire_lock", _busy)
    r = await kw.propose([{"name": "x", "text": "y"}], anthropic_client=FakeClient("{}"))
    assert "note" in r


# ---------------- confirm 入库 ----------------

def _confirm_conn(props):
    job_row = {"status": "draft", "enterprise_id": 1}
    prop_row = {"proposals_enc": "plain:v1:" + json.dumps(props, ensure_ascii=False),
                "status": "draft", "enterprise_id": 1}
    return FakeConn(fetchrow=[job_row, prop_row])


async def test_确认入库_对外对内入_业务价格不入(monkeypatch) -> None:
    props = [
        {"name": "公司介绍", "scope": "对外公开", "text": "我们是X药企", "faqs": [{"q": "谁", "a": "X"}], "sensitive": False},
        {"name": "价目表", "scope": "业务数据", "text": "阿莫西林 ¥30", "faqs": [], "sensitive": True},
        {"name": "SOP", "scope": "对内", "text": "下单流程一二三", "faqs": [], "sensitive": False},
    ]
    conn = _confirm_conn(props)
    _patch_conn(monkeypatch, conn)
    ingested, faqs = [], {"n": 0}

    async def _fake_ingest(scope, name, text, **k):
        ingested.append(scope)
        return {"chunks": 1}

    async def _fake_save(**k):
        faqs["n"] += 1
        return {"ok": True}
    import poc_pharma.db.team_assets as ta
    import poc_pharma.shared.knowledge_base as kb
    monkeypatch.setattr(kb, "ingest_document", _fake_ingest)
    monkeypatch.setattr(ta, "save_team_asset_db", _fake_save)
    r = await kw.confirm(5, enterprise_id=1, confirmed_by="boss")
    assert r["ingested"] == 2                      # 对外+对内 入，价目表(业务数据)未入
    assert set(ingested) == {"concierge_kb", "internal"}   # 价格那篇不在
    assert faqs["n"] == 1                          # 对外那篇的 FAQ 进了团队资产
    assert any("status='done'" in s for s, _ in conn.executed)


async def test_确认_decisions改scope生效(monkeypatch) -> None:
    props = [{"name": "某资料", "scope": "对内", "text": "正文", "faqs": [], "sensitive": False}]
    conn = _confirm_conn(props)
    _patch_conn(monkeypatch, conn)
    ingested = []

    async def _fake_ingest(scope, name, text, **k):
        ingested.append(scope)
        return {"chunks": 1}
    import poc_pharma.shared.knowledge_base as kb
    monkeypatch.setattr(kb, "ingest_document", _fake_ingest)
    # 管理员把它改成"机密"→不入
    r = await kw.confirm(5, enterprise_id=1, decisions=[{"name": "某资料", "scope": "机密", "include": True}])
    assert r["ingested"] == 0 and ingested == []


async def test_确认已完成_幂等(monkeypatch) -> None:
    conn = FakeConn(fetchrow=[{"status": "done", "enterprise_id": 1}])
    _patch_conn(monkeypatch, conn)
    r = await kw.confirm(5, enterprise_id=1)
    assert r.get("already") is True


async def test_确认不存在_报错(monkeypatch) -> None:
    conn = FakeConn(fetchrow=[None])
    _patch_conn(monkeypatch, conn)
    r = await kw.confirm(9, enterprise_id=1)
    assert "error" in r
