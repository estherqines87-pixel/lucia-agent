"""知识库（Tier-2 RAG）test：切片/补上下文/余弦排序(纯函数) + ingest→search 端到端(假 DB+假嵌入)。

CI 不装 fastembed、不连真库：嵌入用确定性词袋假向量，DB 用内存假连接。
重点验证：切片带上下文、重传覆盖、检索能把「问退货→退货那片」排到最前（混合检索真生效）。
"""
from __future__ import annotations

import contextlib

import pytest

from poc_pharma.shared import knowledge_base as kb
from poc_pharma.shared.embeddings import rank_by_cosine

# ---------- 纯函数：切片 ----------

def test_chunk_basic_and_context() -> None:
    chunks = kb.chunk_text("退货政策\n七天无理由退货，需保持包装完整。", "客服手册.pdf")
    assert chunks, "应切出至少一片"
    # 标题进上下文、来源进上下文（补上下文生效）
    assert "客服手册.pdf" in chunks[0]["contextual"]
    assert "退货政策" in chunks[0]["contextual"]
    # raw 是给人看的原文，不带装饰
    assert "【" not in chunks[0]["raw"]


def test_chunk_long_text_splits_with_overlap() -> None:
    body = "甲" * 600 + "\n" + "乙" * 600
    chunks = kb.chunk_text(body, "x.txt", chunk_size=300, overlap=50)
    assert len(chunks) >= 3  # 1200 字按 300 切 → 多片
    assert all(len(c["raw"]) <= 300 + 60 for c in chunks)  # 大致受 chunk_size 约束


def test_chunk_empty_safe() -> None:
    assert kb.chunk_text("", "x") == []
    assert kb.chunk_text("   \n  \n", "x") == []


def test_keywords_extracts_meaningful_tokens() -> None:
    assert "退货" in kb._keywords("退货 政策 是什么")
    assert all(len(k) >= 2 for k in kb._keywords("a, 退货, 的"))  # 单字/标点丢掉


# ---------- 纯函数：余弦排序 ----------

def test_rank_by_cosine_orders_desc() -> None:
    q = [1.0, 0.0]
    cands = [[0.0, 1.0], [1.0, 0.0], [0.7, 0.7]]
    ranked = rank_by_cosine(q, cands)
    assert ranked[0][0] == 1  # 与 q 同向的排第一
    assert [i for i, _ in ranked] == [1, 2, 0]  # 完全同向 > 45° > 正交


def test_rank_by_cosine_empty() -> None:
    assert rank_by_cosine([1.0, 0.0], []) == []


def test_to_vector_literal() -> None:
    from poc_pharma.shared.embeddings import to_vector_literal
    assert to_vector_literal([0.5, -1.0, 2.0]) == "[0.500000,-1.000000,2.000000]"


def test_default_backend_is_array() -> None:
    """默认 array 后端——任何 Postgres 都能跑，不依赖 pgvector（零基建）。"""
    assert kb.KB_BACKEND == "array"
    col, ext, vidx = kb._embedding_ddl()
    assert "REAL[]" in col and ext == "" and vidx == ""


# ---------- 假 DB + 假嵌入：ingest → search 端到端 ----------

_VOCAB = ["退货", "价格", "物流", "发票", "保修"]


def _bag(text: str) -> list[float]:
    """确定性词袋向量：按 _VOCAB 里每个词出现次数。让"问退货"能召回"退货"那片。"""
    return [float(text.count(w)) for w in _VOCAB]


def _fake_embed_texts(texts: list[str]) -> list[list[float]]:
    return [_bag(t) for t in texts]


def _fake_embed_query(text: str) -> list[float]:
    return _bag(text)


class _FakeConn:
    """内存假连接：支持 execute/fetch/fetchval/transaction，够 knowledge_base 用。"""

    def __init__(self, store: dict) -> None:
        self.store = store

    async def execute(self, sql: str, *args):  # type: ignore[no-untyped-def]
        if sql.lstrip().upper().startswith("CREATE"):
            return
        if sql.startswith("DELETE FROM kb_chunks"):
            chat, name = args
            self.store["chunks"] = [c for c in self.store["chunks"]
                                    if not (c["chat_id"] == chat and c["source_name"] == name)]
        elif sql.startswith("DELETE FROM kb_sources"):
            chat, name = args
            self.store["sources"] = [s for s in self.store["sources"]
                                     if not (s["chat_id"] == chat and s["source_name"] == name)]
        elif sql.startswith("UPDATE kb_chunks") and "sensitivity" in sql:
            chat, name, sens = args  # set_sensitivity: $1=chat $2=name $3=sens
            n = 0
            for c in self.store["chunks"]:
                if c["chat_id"] == chat and c["source_name"] == name:
                    c["sensitivity"] = sens
                    n += 1
            return f"UPDATE {n}"
        elif sql.startswith("UPDATE kb_sources") and "sensitivity" in sql:
            chat, name, sens = args
            for s in self.store["sources"]:
                if s["chat_id"] == chat and s["source_name"] == name:
                    s["sensitivity"] = sens
            return "UPDATE 1"
        elif sql.startswith("INSERT INTO kb_chunks"):
            sid, chat, name, idx, text, sens, emb = args  # 加 sensitivity
            self.store["chunks"].append({
                "chunk_id": self.store["seq"] + 1, "source_id": sid, "chat_id": chat,
                "source_name": name, "chunk_idx": idx, "text": text,
                "sensitivity": sens, "embedding": list(emb),
            })
            self.store["seq"] += 1

    async def fetchval(self, sql: str, *args):  # type: ignore[no-untyped-def]
        if "INSERT INTO kb_sources" in sql:
            chat, name, kind, by, cnt, sens = args  # 加 sensitivity
            sid = len(self.store["sources"]) + 1
            self.store["sources"].append({"source_id": sid, "chat_id": chat, "source_name": name})
            return sid
        return None

    async def fetch(self, sql: str, *args):  # type: ignore[no-untyped-def]
        if "AND source_name=$2" in sql and "FROM kb_chunks" in sql:
            # get_source_content：按来源取全文，**含机密**(Fix4·授权查看不过滤)
            chat, name = args[0], args[1]
            return [c for c in self.store["chunks"]
                    if c["chat_id"] == chat and c["source_name"] == name]
        if "FROM kb_chunks WHERE chat_id" in sql:
            chat = args[0]
            # 镜像检索的"机密不回"过滤
            return [c for c in self.store["chunks"]
                    if c["chat_id"] == chat and c.get("sensitivity") != "confidential"]
        return []

    def transaction(self):  # type: ignore[no-untyped-def]
        @contextlib.asynccontextmanager
        async def _tx():
            yield self
        return _tx()


@pytest.fixture()
def fake_kb(monkeypatch: pytest.MonkeyPatch):
    store = {"sources": [], "chunks": [], "seq": 0}

    @contextlib.asynccontextmanager
    async def _fake_get_connection(dsn=None):  # type: ignore[no-untyped-def]
        yield _FakeConn(store)

    monkeypatch.setattr(kb, "get_connection", _fake_get_connection)
    monkeypatch.setattr(kb, "embed_texts", _fake_embed_texts)
    monkeypatch.setattr(kb, "embed_query", _fake_embed_query)
    monkeypatch.setattr(kb, "_schema_ready", False)
    return store


async def test_ingest_then_search_finds_right_chunk(fake_kb) -> None:
    # 三段各自够长 → 切成多片；检索"退货"应把退货那片排在物流/发票之前
    doc = (
        "退货政策。" + "退货" * 130 + "。\n"
        "物流时效。" + "物流" * 130 + "。\n"
        "发票说明。" + "发票" * 130 + "。"
    )
    res = await kb.ingest_document("chatA", "客服手册.pdf", doc)
    assert res["chunks"] >= 3  # 多片
    hits = await kb.search("chatA", "怎么退货", top_k=2)
    assert hits and hits[0]["source_name"] == "客服手册.pdf"
    # 命中片里"退货"占绝对优势（混合检索把对的那段排最前，而非物流/发票段）
    assert hits[0]["text"].count("退货") > hits[0]["text"].count("物流")


async def test_reingest_same_name_replaces(fake_kb) -> None:
    await kb.ingest_document("chatA", "doc.txt", "退货 旧内容")
    await kb.ingest_document("chatA", "doc.txt", "保修 新内容")
    # 同名重传应覆盖：库里只剩新内容、没有旧的
    texts = " ".join(c["text"] for c in fake_kb["chunks"])
    assert "新内容" in texts and "旧内容" not in texts


async def test_search_scoped_by_chat(fake_kb) -> None:
    await kb.ingest_document("chatA", "a.txt", "退货政策 A 群专属")
    await kb.ingest_document("chatB", "b.txt", "退货政策 B 群专属")
    hits = await kb.search("chatA", "退货", top_k=5)
    assert hits and all("A 群" in h["text"] or h["source_name"] == "a.txt" for h in hits)


async def test_密级_机密资料Agent检索不到(fake_kb) -> None:
    """密级：标了 confidential 的资料，Agent 检索一律不返回(只 Dashboard 可见)。"""
    await kb.ingest_document("chatA", "公开.txt", "退货政策公开版")
    await kb.ingest_document("chatA", "机密.txt", "退货内部成本机密", sensitivity="confidential")
    hits = await kb.search("chatA", "退货", top_k=5)
    names = {h["source_name"] for h in hits}
    assert "公开.txt" in names and "机密.txt" not in names   # 机密不回


async def test_密级_set_sensitivity改后即时生效(fake_kb) -> None:
    await kb.ingest_document("chatA", "x.txt", "退货政策内容")
    assert await kb.search("chatA", "退货", top_k=5)        # 默认 internal 能查到
    await kb.set_sensitivity("chatA", "x.txt", "confidential")
    hits = await kb.search("chatA", "退货", top_k=5)
    assert all(h["source_name"] != "x.txt" for h in hits)  # 标机密后查不到了


async def test_机密资料_Dashboard授权可查看(fake_kb) -> None:
    """Fix4：机密资料 Agent 检索不到，但老板在 Dashboard 仍可授权查看核对。"""
    await kb.ingest_document("chatA", "机密.txt", "内部成本与底价细节", sensitivity="confidential")
    assert all(h["source_name"] != "机密.txt" for h in await kb.search("chatA", "成本", top_k=5))  # Agent 查不到
    content = await kb.get_source_content("chatA", "机密.txt")   # 但授权查看拿得到全文
    assert "内部成本与底价细节" in content["text"] and content["sensitivity"] == "confidential"


async def test_search_empty_kb_returns_empty(fake_kb) -> None:
    assert await kb.search("nobody", "退货") == []


async def test_ingest_empty_doc_skipped(fake_kb) -> None:
    res = await kb.ingest_document("chatA", "blank.txt", "   ")
    assert res["chunks"] == 0 and res.get("skipped") == "empty"


def test_format_hits_readable() -> None:
    out = kb.format_hits([{"source_name": "手册.pdf", "chunk_idx": 2, "text": "七天退货"}])
    assert "手册.pdf" in out and "七天退货" in out


# ---------- search_knowledge_base 工具（contextvar 作用域） ----------

async def test_kb_tool_uses_contextvar_chat_id(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    # 内部 Agent 不传 chat_id → 搜「公司库 internal」+「本会话 chatX」两个 scope 合并。
    seen_scopes = []

    async def fake_search(chat_id, query, top_k=5):
        seen_scopes.append(chat_id)
        if chat_id == "chatX":  # 群专属资料命中
            return [{"source_name": "政策.pdf", "chunk_idx": 0, "text": "七天无理由退货", "score": 0.9}]
        return []               # 公司 internal 库这题没命中

    monkeypatch.setattr(kb_tool.kb, "search", fake_search)
    kb_tool.current_chat_id.set("chatX")
    out = await kb_tool.search_knowledge_base("怎么退货")
    assert "internal" in seen_scopes and "chatX" in seen_scopes  # 两个 scope 都搜了
    assert out["hits"] and "退货" in out["formatted"]


async def test_kb_tool_no_scope_returns_note(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    kb_tool.current_chat_id.set("")  # 无作用域
    out = await kb_tool.search_knowledge_base("怎么退货")
    assert out["hits"] == [] and out["note"]


def test_kb_tool_registered_in_all_workers() -> None:
    """3 个 worker 的工具表 + 分发都接了 search_knowledge_base。"""
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS
    from poc_pharma.agents.client.tool_runner import TOOL_DISPATCH as CLIENT_D
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS
    from poc_pharma.agents.cockpit.tool_runner import TOOL_DISPATCH as COCKPIT_D
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    from poc_pharma.agents.sales.tool_runner import TOOL_DISPATCH as SALES_D

    for tools, dispatch in ((SALES_TOOLS, SALES_D), (CLIENT_TOOLS, CLIENT_D), (COCKPIT_TOOLS, COCKPIT_D)):
        names = [t["name"] for t in tools]
        assert "search_knowledge_base" in names
        assert "search_knowledge_base" in dispatch
