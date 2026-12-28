"""知识库自测：按企业自己资料出题 + recall@k/MRR 计算 + 无资料报错。"""
from __future__ import annotations

from contextlib import asynccontextmanager

from poc_pharma.shared import kb_self_test as st


class FakeConn:
    def __init__(self, *, fetch=None):
        self._fetch = list(fetch or [])

    async def fetch(self, sql, *a):
        return self._fetch.pop(0) if self._fetch else []

    async def execute(self, sql, *a):
        return "OK"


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


async def test_出题_读企业资料生成(monkeypatch) -> None:
    conn = FakeConn(fetch=[[{"source_name": "产品手册", "body": "头孢说明书内容…"}]])
    _patch_conn(monkeypatch, conn)
    qs = await st.generate_questions("internal", n=10, anthropic_client=FakeClient('["头孢怎么用","头孢规格多大"]'))
    assert len(qs) == 2 and qs[0]["source"] == "产品手册" and qs[0]["q"] == "头孢怎么用"


async def test_出题_带围栏JSON(monkeypatch) -> None:
    conn = FakeConn(fetch=[[{"source_name": "S", "body": "x"}]])
    _patch_conn(monkeypatch, conn)
    qs = await st.generate_questions("internal", n=5, anthropic_client=FakeClient('```json\n["问1"]\n```'))
    assert len(qs) == 1 and qs[0]["q"] == "问1"


async def test_评测_recall与mrr(monkeypatch) -> None:
    import poc_pharma.shared.knowledge_base as kb

    async def _fake_search(scope, q, top_k=3):
        return {"找A": [{"source_name": "A"}],                       # rank1 命中
                "找B": [{"source_name": "X"}, {"source_name": "B"}]}.get(q, [])  # rank2 命中
    monkeypatch.setattr(kb, "search", _fake_search)
    qs = [{"q": "找A", "source": "A"}, {"q": "找B", "source": "B"}, {"q": "找C", "source": "C"}]
    r = await st.run_eval("internal", qs, top_k=3)
    assert r["n"] == 3 and r["hit"] == 2
    assert r["recall"] == round(2 / 3, 3)
    assert r["mrr"] == round((1.0 + 0.5 + 0.0) / 3, 3)   # A=1, B=1/2, C=0
    # misses 改成详情字典（题/期望来源/实际检索到了哪几篇），供前端展示未命中列表
    assert any(m.get("q") == "找C" and m.get("expected") == "C" for m in r["misses"])


async def test_自测_无资料报错(monkeypatch) -> None:
    async def _ok(eid):
        return True

    async def _noop(eid):
        return None

    async def _none(scope, **k):
        return []
    monkeypatch.setattr(st, "_lock", _ok)
    monkeypatch.setattr(st, "_release", _noop)
    monkeypatch.setattr(st, "generate_questions", _none)
    r = await st.self_test("internal", enterprise_id=1)
    assert "error" in r


async def test_自测_锁被占提示(monkeypatch) -> None:
    async def _busy(eid):
        return False
    monkeypatch.setattr(st, "_lock", _busy)
    r = await st.self_test("internal", enterprise_id=1)
    assert "note" in r
