"""主题页蒸馏层回归锁(KB2.0·定案v2)。

锁死契约:
1. 写侧价格红线清洗:Rx 品名+价格同现 → 价格数字抹成合规占位(OTC 不受影响)。
2. 读路径:主题名出现在问题里才回页;poor 页跳过;任何失败 → None(回退原始检索)。
3. kb_tool 注入:未买断(gated)绝不读主题页(封存口径与经验沉淀一致);读挂了检索照常。
4. 蒸馏失败 → 页面不变,不炸主链路。
"""
from __future__ import annotations

import contextlib
import inspect

import pytest

from poc_pharma.shared import topic_pages as tp


class _Conn:
    def __init__(self, fetch_rows: list | None = None) -> None:
        self.executed: list[tuple[str, tuple]] = []
        self.fetch_rows = fetch_rows or []

    async def execute(self, sql: str, *args):
        self.executed.append((sql, args))

    async def fetch(self, sql: str, *args):
        return self.fetch_rows

    def transaction(self):
        @contextlib.asynccontextmanager
        async def _tx():
            yield self
        return _tx()


def _patch(monkeypatch: pytest.MonkeyPatch, conn: _Conn) -> None:
    @contextlib.asynccontextmanager
    async def _get(dsn=None):
        yield conn
    monkeypatch.setattr(tp, "get_connection", _get)
    monkeypatch.setattr(tp, "_schema_ready", False)


# ---------- 价格红线清洗(写侧) ----------

async def test_upsert_scrubs_rx_price(monkeypatch) -> None:
    """Rx 品名+价格同现 → 价格抹成占位;写进库的是清洗后的内容。"""
    conn = _Conn()
    _patch(monkeypatch, conn)

    async def _rx_names():
        return {"阿莫西林"}
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _rx_names)
    await tp.upsert_page("c1", "阿莫西林胶囊", "阿莫西林胶囊,协议价:12.5元,需处方。")
    stored = next(a for s, a in conn.executed if "INSERT INTO kb_topic_pages" in s)
    assert "12.5" not in stored[2] and "【依规不显示】" in stored[2]


async def test_upsert_keeps_otc_price(monkeypatch) -> None:
    """OTC(不在 Rx 名单)价格不动——别把正常主题页误杀。"""
    conn = _Conn()
    _patch(monkeypatch, conn)

    async def _rx_names():
        return {"阿莫西林"}
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _rx_names)
    await tp.upsert_page("c1", "维生素C片", "维生素C片,零售价:29元,100片/瓶。")
    stored = next(a for s, a in conn.executed if "INSERT INTO kb_topic_pages" in s)
    assert "29" in stored[2]


# ---------- 读路径(匹配/回退) ----------

async def test_match_page_by_topic_in_query(monkeypatch) -> None:
    conn = _Conn([{"topic": "维生素C片", "content": "一页讲清", "source_names": "a.pdf"}])
    _patch(monkeypatch, conn)
    page = await tp.match_page("c1", "维生素C片能给小孩吃吗")
    assert page and page["topic"] == "维生素C片"
    assert await tp.match_page("c1", "跟这页无关的问题") is None


async def test_match_page_failure_returns_none(monkeypatch) -> None:
    """DB 挂了 → None(回退原始检索),绝不抛。"""
    @contextlib.asynccontextmanager
    async def _boom(dsn=None):
        raise RuntimeError("db down")
        yield
    monkeypatch.setattr(tp, "get_connection", _boom)
    monkeypatch.setattr(tp, "_schema_ready", False)
    assert await tp.match_page("c1", "维生素C片") is None


def test_match_page_sql_only_ok_quality() -> None:
    """poor 页跳过=SQL 只取 quality='ok'(回退原始检索的契约)。"""
    assert "quality='ok'" in inspect.getsource(tp.match_page)


# ---------- 蒸馏(fail-safe) ----------

async def test_distill_no_material_skips(monkeypatch) -> None:
    async def _empty_search(chat_id, q, top_k=8):
        return []
    monkeypatch.setattr("poc_pharma.shared.knowledge_base.search", _empty_search)
    res = await tp.distill_topic("c1", "不存在的主题")
    assert res == {"ok": False, "skipped": "no_material"}


async def test_distill_llm_failure_safe(monkeypatch) -> None:
    async def _hits(chat_id, q, top_k=8):
        return [{"source_name": "a.pdf", "text": "内容", "chunk_idx": 0, "score": 1.0}]
    monkeypatch.setattr("poc_pharma.shared.knowledge_base.search", _hits)

    class _BadClient:
        class messages:  # noqa: N801
            @staticmethod
            async def create(**kw):
                raise RuntimeError("llm down")
    res = await tp.distill_topic("c1", "主题", client=_BadClient())
    assert res == {"ok": False, "error": "distill_failed"}


# ---------- kb_tool 注入(门控+回退契约锁) ----------

def test_kb_tool_topic_page_no_paid_gate_and_failsafe() -> None:
    """计费只按积分：原锁「未买断绝不读主题页(封存)」改写——主题页对所有企业照常读。"""
    from poc_pharma.shared import kb_tool
    src = inspect.getsource(kb_tool.search_knowledge_base)
    assert "gated" not in src and "experience_allowed" not in src
    assert "topic_page = None" in src        # 失败回退
    assert "match_page" in src


async def test_kb_tool_injects_page_when_allowed(monkeypatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _allowed():
        return True
    monkeypatch.setattr("poc_pharma.shared.soul_evolution.experience_allowed", _allowed)

    async def _search(sc, q, top_k=5):
        return [{"source_name": "a.pdf", "text": "原文片", "chunk_idx": 0, "score": 1.0,
                 "vector_score": 1.0}]
    monkeypatch.setattr(kb_tool.kb, "search", _search)

    async def _page(sc, q):
        return {"topic": "维生素C片", "content": "主题页正文", "source_names": "a.pdf"}
    monkeypatch.setattr("poc_pharma.shared.topic_pages.match_page", _page)

    async def _no_rx():
        return set()
    monkeypatch.setattr(kb_tool, "_rx_product_names", _no_rx)
    res = await kb_tool.search_knowledge_base("维生素C片怎么卖", chat_id="scopeX")
    assert res.get("topic_page", {}).get("topic") == "维生素C片"
    assert "主题页" in res["formatted"] and "原文命中片段" in res["formatted"]


async def test_kb_tool_page_even_if_gate_patched_false(monkeypatch) -> None:
    """原锁「未买断：页封存不读」改写：就算有人把 experience_allowed 改回 False，主题页照常读、检索照常。"""
    from poc_pharma.shared import kb_tool

    async def _denied():
        return False
    monkeypatch.setattr("poc_pharma.shared.soul_evolution.experience_allowed", _denied)

    async def _search(sc, q, top_k=5):
        return [{"source_name": "a.pdf", "text": "原文片", "chunk_idx": 0, "score": 1.0,
                 "vector_score": 1.0}]
    monkeypatch.setattr(kb_tool.kb, "search", _search)
    called = []

    async def _page(sc, q):
        called.append(1)
        return {"topic": "t", "content": "x", "source_names": ""}
    monkeypatch.setattr("poc_pharma.shared.topic_pages.match_page", _page)

    async def _no_rx():
        return set()
    monkeypatch.setattr(kb_tool, "_rx_product_names", _no_rx)
    res = await kb_tool.search_knowledge_base("维生素C片", chat_id="scopeX")
    assert called and res.get("topic_page", {}).get("topic") == "t"
    assert res["hits"]
