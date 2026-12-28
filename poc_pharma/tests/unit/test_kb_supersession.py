"""取代链+遗忘分区回归锁(KB2.0·定案v2-B1)。

锁死契约:
1. 三条检索路 + 自测出题 SQL 必含 `superseded IS NOT TRUE`——遗忘分区永不命中(定案硬约束)。
2. 判定按内容不按文件名;LLM 只认候选∩返回(防幻觉名);拿不准/失败 → 不标记(宁可留旧不错杀)。
3. mark/restore 同事务改 sources+chunks 两表;FF 关=零行为;无事件循环=静默跳过。
"""
from __future__ import annotations

import contextlib
import inspect
import json

import pytest

from poc_pharma.shared import kb_supersession as sup
from poc_pharma.shared import knowledge_base as kb

# ---------- 契约锁:检索/出题 SQL 必须过滤遗忘分区 ----------

def test_all_search_paths_filter_superseded() -> None:
    """三条检索路的 SQL 源码必须带遗忘分区过滤——谁改掉谁红。"""
    for fn in (kb._search_array, kb._search_pgvector, kb._recall_by_exact_tokens):
        assert "superseded IS NOT TRUE" in inspect.getsource(fn), fn.__name__


def test_self_test_skips_superseded() -> None:
    from poc_pharma.shared import kb_self_test
    assert "superseded IS NOT TRUE" in inspect.getsource(kb_self_test.generate_questions)


def test_schema_has_supersession_columns() -> None:
    ddl = kb._schema_sql()
    assert "superseded_by" in ddl and "superseded_at" in ddl
    assert "ADD COLUMN IF NOT EXISTS superseded" in ddl  # 存量库幂等补列


# ---------- 假连接(记录 SQL·喂预设行) ----------

class _Conn:
    def __init__(self, fetch_map: dict | None = None) -> None:
        self.executed: list[tuple[str, tuple]] = []
        self.fetch_map = fetch_map or {}

    async def execute(self, sql: str, *args):
        self.executed.append((sql, args))

    async def fetch(self, sql: str, *args):
        for key, rows in self.fetch_map.items():
            if key in sql:
                return rows
        return []

    async def fetchrow(self, sql: str, *args):
        rows = await self.fetch(sql, *args)
        return rows[0] if rows else None

    async def fetchval(self, sql: str, *args):
        row = await self.fetchrow(sql, *args)
        if row is None:
            return None
        try:
            return next(iter(row.values())) if isinstance(row, dict) else row[0]
        except Exception:  # noqa: BLE001
            return None

    def transaction(self):
        @contextlib.asynccontextmanager
        async def _tx():
            yield self
        return _tx()


def _patch_conn(monkeypatch: pytest.MonkeyPatch, conn: _Conn) -> None:
    @contextlib.asynccontextmanager
    async def _get(dsn=None):
        yield conn
    monkeypatch.setattr(sup, "get_connection", _get)


# ---------- mark / restore / list ----------

async def test_mark_superseded_updates_both_tables(monkeypatch) -> None:
    conn = _Conn()
    _patch_conn(monkeypatch, conn)
    res = await sup.mark_superseded("c1", "价格政策v1.docx", "最终定稿2.docx")
    assert res["ok"] and res["by"] == "最终定稿2.docx"
    sqls = [s for s, _ in conn.executed]
    assert any("UPDATE kb_sources SET superseded_by" in s for s in sqls)
    assert any("UPDATE kb_chunks SET superseded=TRUE" in s for s in sqls)


async def test_restore_clears_both_tables(monkeypatch) -> None:
    conn = _Conn()
    _patch_conn(monkeypatch, conn)
    res = await sup.restore_source("c1", "价格政策v1.docx")
    assert res["ok"]
    sqls = [s for s, _ in conn.executed]
    assert any("superseded_by=''" in s and "superseded_at=NULL" in s for s in sqls)
    assert any("superseded=FALSE" in s for s in sqls)


async def test_list_forgotten_only_superseded(monkeypatch) -> None:
    conn = _Conn({"superseded_at IS NOT NULL": [
        {"source_name": "旧价目", "superseded_by": "新价目", "superseded_at": None, "chunk_count": 3}]})
    _patch_conn(monkeypatch, conn)
    rows = await sup.list_forgotten("c1")
    assert rows and rows[0]["source_name"] == "旧价目"


# ---------- 预筛(嵌入相似·本地零 token) ----------

async def test_prefilter_no_candidates_means_no_llm(monkeypatch) -> None:
    """互不相关的文档(余弦低)→ 预筛空 → 全程不喊 LLM。"""
    conn = _Conn({
        "chunk_idx=0 LIMIT 1": [{"embedding": [1.0, 0.0]}],
        "DISTINCT ON (c.source_name)": [{"source_name": "别的主题", "embedding": [0.0, 1.0]}],  # 余弦=0
    })
    _patch_conn(monkeypatch, conn)
    called = []
    monkeypatch.setattr(sup, "_confirm", lambda *a, **k: called.append(1))
    res = await sup.check_after_ingest("c1", "新文档.docx")
    assert res == {"candidates": 0, "superseded": []} and not called


async def test_prefilter_excludes_already_superseded() -> None:
    """预筛 SQL 必须排除已在遗忘分区的(别拿死人当候选)。"""
    assert "superseded IS NOT TRUE" in inspect.getsource(sup._similar_candidates)


# ---------- LLM 确认(内容判定·防幻觉·fail-safe) ----------

class _FakeMsg:
    def __init__(self, text: str) -> None:
        self.content = [type("B", (), {"type": "text", "text": text})()]


class _FakeClient:
    def __init__(self, reply: str) -> None:
        self._reply = reply
        self.messages = self

    async def create(self, **kwargs):
        self._last = kwargs
        return _FakeMsg(self._reply)


async def test_confirm_only_accepts_candidate_names() -> None:
    """LLM 回了不在候选里的名字(幻觉)→ 丢弃;在候选里的 → 采纳。文件名两边完全不同=内容判定。"""
    client = _FakeClient(json.dumps({"supersede": ["价格政策v1.docx", "幻觉出来的.pdf"]}))
    hit = await sup._confirm("最终定稿2.docx", "2026年新价格政策全文…",
                             [{"name": "价格政策v1.docx", "text": "2024年旧价格政策…"}],
                             client=client)
    assert hit == ["价格政策v1.docx"]


async def test_confirm_garbage_json_raises_and_check_swallows(monkeypatch) -> None:
    """LLM 回垃圾 → check_after_ingest 整链吞掉,不标记不炸。"""
    conn = _Conn({
        "chunk_idx=0 LIMIT 1": [{"embedding": [1.0, 0.0]}],
        "DISTINCT ON (c.source_name)": [{"source_name": "同主题旧版", "embedding": [1.0, 0.0]}],
        "ORDER BY chunk_idx LIMIT 3": [{"text": "内容"}],
    })
    _patch_conn(monkeypatch, conn)

    async def _bad_confirm(*a, **k):
        raise ValueError("garbage")
    monkeypatch.setattr(sup, "_confirm", _bad_confirm)
    res = await sup.check_after_ingest("c1", "新文档.docx")
    assert res == {"error": "check_failed", "superseded": []}
    assert not any("superseded=TRUE" in s for s, _ in conn.executed)  # 没标记


async def test_check_marks_confirmed_old_version(monkeypatch) -> None:
    """全链正向:预筛命中 → LLM 确认 → 旧版进遗忘分区。"""
    conn = _Conn({
        "chunk_idx=0 LIMIT 1": [{"embedding": [1.0, 0.1]}],
        "DISTINCT ON (c.source_name)": [{"source_name": "价格政策v1.docx", "embedding": [1.0, 0.1]}],
        "ORDER BY chunk_idx LIMIT 3": [{"text": "价格政策内容"}],
    })
    _patch_conn(monkeypatch, conn)

    async def _yes(*a, **k):
        return ["价格政策v1.docx"]
    monkeypatch.setattr(sup, "_confirm", _yes)
    res = await sup.check_after_ingest("c1", "最终定稿2.docx")
    assert res["superseded"] == ["价格政策v1.docx"]
    assert any("superseded=TRUE" in s for s, _ in conn.executed)


# ---------- FF / fire-and-forget ----------

async def test_ff_off_is_noop(monkeypatch) -> None:
    monkeypatch.setenv("FF_KB_SUPERSESSION", "0")
    res = await sup.check_after_ingest("c1", "x.docx")
    assert res == {"skipped": "ff_off"}


def test_fire_check_no_loop_is_silent(monkeypatch) -> None:
    monkeypatch.delenv("FF_KB_SUPERSESSION", raising=False)
    sup.fire_check("c1", "x.docx")   # 同步上下文无事件循环 → 不抛
