"""全系统时间戳批·C 组：记忆层与知识库的时间感（全做）。

锁三件：
- C1 L5 客户画像注入带「画像更新于 …」，超过 PROFILE_STALE_DAYS 没更新 → 明说可能过时；
- C2 kb_sources 加 last_hit_at/hit_count（schema.sql 与 knowledge_base 双落）；检索命中后一次 SELECT
  贴时间元数据 + fire-and-forget 一次 UPDATE 记命中；kb_tool 给过期资料标题后加「上传于…·一年多没人查过」；
  列表端点带 last_hit_at/hit_count；全程 fail-soft；价格红线标记（hits 的 text）不受加的文字影响；
- C3 L12 冷库条目带 ts，召回两路打分乘 0.5**(age/半衰期)、召回条数不变、片段前带日期，存前过价格红线一字不动。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import time
from datetime import datetime, timedelta
from typing import Any

import pytest

from poc_pharma.shared import clock, kb_tool
from poc_pharma.shared import knowledge_base as kb
from poc_pharma.shared import memory_router as mr

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _ago(days: float) -> datetime:
    return clock.now_local() - timedelta(days=days)


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    mr._SOURCES.clear()
    mr._ARCHIVE.clear()
    mr._archive_put = None
    mr._archive_get = None
    mr._DEFAULTS_WIRED = False
    mr._MEM.set("")
    for k in ("PROFILE_STALE_DAYS", "KB_STALE_DAYS", "KB_HIT_TRACKING", "MEMORY_RECALL_HALFLIFE_DAYS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MEMORY_RECALL_VECTOR", "0")
    yield
    mr._SOURCES.clear()
    mr._ARCHIVE.clear()
    mr._archive_put = None
    mr._archive_get = None
    mr._MEM.set("")


# ───────────────────────── C1 客户画像注入带日期 ─────────────────────────
def test_c1_profile_stamp_fresh_has_date_no_stale_phrase():
    ts = _ago(5)
    s = mr._profile_stamp(ts)
    assert s == f"（画像更新于 {ts.strftime('%Y-%m-%d')}）"
    assert "过时" not in s


def test_c1_profile_stamp_stale_appends_warning():
    s = mr._profile_stamp(_ago(95))
    assert "画像更新于 " in s
    assert "·已 3 个月没更新，可能过时，用前核实）" in s


def test_c1_profile_stamp_threshold_env_and_boundary(monkeypatch):
    assert "过时" not in mr._profile_stamp(_ago(90))          # 默认 90：刚好 90 天不算过时（> 才算）
    monkeypatch.setenv("PROFILE_STALE_DAYS", "3")
    assert "·已 5 天没更新" in mr._profile_stamp(_ago(5))     # 阈值 env 可配


def test_c1_profile_stamp_missing_or_odd_is_empty():
    assert mr._profile_stamp(None) == ""
    assert mr._profile_stamp("2026-01-01") == ""              # 异形值不炸、不标


async def test_c1_src_customer_injects_stamp(monkeypatch):
    from poc_pharma.db import customer_profile

    ts = _ago(120)

    async def _load(name, eid=None):
        return {"customer_name": name, "institution_type": "连锁药店", "scale_tier": "中",
                "updated_at": ts}

    monkeypatch.setattr(customer_profile, "load_profile", _load)
    scope = mr.resolve_scope(chat_id="c1", customer_id="张三药房")
    out = await mr._src_customer(scope, "")
    assert out.startswith(f"客户「张三药房」画像（画像更新于 {ts.strftime('%Y-%m-%d')}·已 4 个月没更新，可能过时，用前核实）：")
    assert "机构类型：连锁药店" in out and "规模档：中" in out


async def test_c1_src_customer_without_updated_at_unchanged(monkeypatch):
    """旧行为兜底：画像没带 updated_at（异常/假数据）→ 注入文本逐字节老样子。"""
    from poc_pharma.db import customer_profile

    async def _load(name, eid=None):
        return {"customer_name": name, "institution_type": "医院"}

    monkeypatch.setattr(customer_profile, "load_profile", _load)
    out = await mr._src_customer(mr.resolve_scope(chat_id="c1", customer_id="协和"), "")
    assert out == "客户「协和」画像：机构类型：医院"


async def test_c1_get_profile_returns_updated_at():
    """load_profile/get_profile 返回里带 updated_at（SELECT * 原样回·无需加列）。"""
    from poc_pharma.db import customer_profile

    ts = _ago(1)

    class _Conn:
        async def fetchrow(self, sql, *a):
            assert "SELECT *" in sql
            return {"customer_name": a[0], "institution_type": "诊所", "updated_at": ts}

    prof = await customer_profile.get_profile(_Conn(), "李四诊所")
    assert prof and prof["updated_at"] == ts


# ───────────────────────── C2 资料命中时间与过期提示 ─────────────────────────
def test_c2_schema_double_landing():
    ddl = kb._schema_sql()
    assert "last_hit_at  TIMESTAMPTZ" in ddl and "hit_count    INT DEFAULT 0" in ddl
    assert "ALTER TABLE kb_sources ADD COLUMN IF NOT EXISTS last_hit_at TIMESTAMPTZ;" in ddl
    assert "ALTER TABLE kb_sources ADD COLUMN IF NOT EXISTS hit_count INT DEFAULT 0;" in ddl
    sql = (ROOT / "db" / "schema.sql").read_text(encoding="utf-8")
    seg = sql.split("CREATE TABLE IF NOT EXISTS kb_sources", 1)[1].split(");", 1)[0]
    assert "last_hit_at" in seg and "hit_count" in seg


class _KbConn:
    """假连接：chunks 检索 + kb_sources 元数据 SELECT + 记命中 UPDATE；可按需让某类 SQL 抛。"""

    def __init__(self, store: dict, *, boom: set[str] | None = None):
        self.store = store
        self.boom = boom or set()
        self.sqls: list[tuple[str, tuple]] = []

    async def fetch(self, sql: str, *args):
        self.sqls.append((sql, args))
        if "FROM kb_chunks WHERE chat_id" in sql:
            return [c for c in self.store["chunks"] if c["chat_id"] == args[0]]
        if "FROM kb_sources" in sql:
            if "meta" in self.boom:
                raise RuntimeError("meta boom")
            chat, names = args
            return [dict(s) for s in self.store["sources"]
                    if s["chat_id"] == chat and s["source_name"] in names]
        return []

    async def execute(self, sql: str, *args):
        self.sqls.append((sql, args))
        if sql.startswith("UPDATE kb_sources") and "last_hit_at" in sql:
            if "touch" in self.boom:
                raise RuntimeError("touch boom")
            chat, names = args
            for s in self.store["sources"]:
                if s["chat_id"] == chat and s["source_name"] in names:
                    s["last_hit_at"] = clock.now_local()
                    s["hit_count"] = (s.get("hit_count") or 0) + 1
        return "UPDATE 1"


def _kb_store(created: datetime, last_hit: datetime | None = None) -> dict:
    return {
        "sources": [
            {"chat_id": "chatA", "source_name": "退货手册.pdf", "created_at": created,
             "last_hit_at": last_hit, "hit_count": 0},
            {"chat_id": "chatA", "source_name": "物流说明.pdf", "created_at": created,
             "last_hit_at": last_hit, "hit_count": 0},
            {"chat_id": "chatB", "source_name": "退货手册.pdf", "created_at": created,
             "last_hit_at": None, "hit_count": 0},   # 别家同名资料：绝不被 chatA 的命中碰到
        ],
        "chunks": [
            {"chunk_id": 1, "chat_id": "chatA", "source_name": "退货手册.pdf", "chunk_idx": 0,
             "text": "七天退货", "embedding": [1.0, 0.0]},
            {"chunk_id": 2, "chat_id": "chatA", "source_name": "物流说明.pdf", "chunk_idx": 0,
             "text": "退货后物流", "embedding": [0.8, 0.2]},
        ],
    }


@pytest.fixture
def fake_kb(monkeypatch):
    holder: dict[str, Any] = {}

    def _bind(store: dict, boom: set[str] | None = None) -> _KbConn:
        conn = _KbConn(store, boom=boom)
        holder["conn"] = conn

        @contextlib.asynccontextmanager
        async def _cm(dsn=None):
            yield conn

        monkeypatch.setattr(kb, "get_connection", _cm)
        return conn

    monkeypatch.setattr(kb, "embed_query", lambda q: [1.0, 0.0])
    monkeypatch.setattr(kb, "_schema_ready", True)
    from poc_pharma.shared import reranker
    monkeypatch.setattr(reranker, "should_rerank", lambda q: False)
    return _bind


async def _flush_bg():
    if kb._BG_TASKS:
        await asyncio.gather(*list(kb._BG_TASKS), return_exceptions=True)


async def test_c2_search_attaches_meta_and_touches_once(fake_kb):
    created = _ago(400)
    store = _kb_store(created)
    conn = fake_kb(store)
    hits = await kb.search("chatA", "退货", top_k=5)
    assert hits and all(h["chat_id"] == "chatA" for h in hits)
    assert all(h["created_at"] == created and h["last_hit_at"] is None for h in hits)
    assert all(h["hit_count"] == 0 for h in hits)          # 贴的是这次命中之前的值
    await _flush_bg()
    touches = [(s, a) for s, a in conn.sqls if s.startswith("UPDATE kb_sources")]
    assert len(touches) == 1                                 # 一次批量 UPDATE，不逐条
    assert "ANY($2::text[])" in touches[0][0] and touches[0][1][0] == "chatA"
    assert sorted(touches[0][1][1]) == ["物流说明.pdf", "退货手册.pdf"]
    by = {(s["chat_id"], s["source_name"]): s for s in store["sources"]}
    assert by[("chatA", "退货手册.pdf")]["hit_count"] == 1 and by[("chatA", "退货手册.pdf")]["last_hit_at"]
    assert by[("chatB", "退货手册.pdf")]["hit_count"] == 0 and by[("chatB", "退货手册.pdf")]["last_hit_at"] is None


async def test_c2_meta_or_touch_failure_is_soft(fake_kb):
    store = _kb_store(_ago(400))
    fake_kb(store, boom={"meta", "touch"})
    hits = await kb.search("chatA", "退货", top_k=5)
    assert hits and "created_at" not in hits[0]              # 元数据读不到 → 不标注，检索照常
    await _flush_bg()                                        # 记命中失败也不冒泡
    assert all((s.get("hit_count") or 0) == 0 for s in store["sources"])


async def test_c2_hit_tracking_kill_switch(fake_kb, monkeypatch):
    monkeypatch.setenv("KB_HIT_TRACKING", "0")
    store = _kb_store(_ago(400))
    conn = fake_kb(store)
    hits = await kb.search("chatA", "退货", top_k=5)
    await _flush_bg()
    assert hits and "created_at" not in hits[0]
    assert not any("kb_sources" in s for s, _ in conn.sqls)   # 零触碰 kb_sources


def test_c2_age_note_rules(monkeypatch):
    old = _ago(400)
    date = old.astimezone(clock.tz()).strftime("%Y-%m-%d")
    assert kb_tool._age_note({"created_at": old}) == f"（上传于 {date}·一年多没人查过，可能过时）"
    assert kb_tool._age_note({"created_at": old, "last_hit_at": _ago(10)}) == ""      # 近期有人查过
    assert kb_tool._age_note({"created_at": old, "last_hit_at": _ago(380)}) == (     # 上次查也太久
        f"（上传于 {date}·一年多没人查过，可能过时）")
    assert kb_tool._age_note({"created_at": _ago(100)}) == ""                        # 没到一年
    assert kb_tool._age_note({"created_at": _ago(800)}).endswith("·2 年多没人查过，可能过时）")
    assert kb_tool._age_note({}) == "" and kb_tool._age_note({"created_at": "x"}) == ""
    monkeypatch.setenv("KB_STALE_DAYS", "30")
    assert kb_tool._age_note({"created_at": _ago(100)}).endswith("·3 个月没人查过，可能过时）")


def test_c2_format_hits_unchanged_without_note():
    assert kb.format_hits([{"source_name": "手册.pdf", "chunk_idx": 2, "text": "七天退货"}]) == (
        "【资料：手册.pdf #2】七天退货")
    out = kb.format_hits([{"source_name": "手册.pdf", "chunk_idx": 2, "text": "七天退货",
                           "age_note": "（上传于 2025-06-01·一年多没人查过，可能过时）"}])
    assert out == "【资料：手册.pdf（上传于 2025-06-01·一年多没人查过，可能过时） #2】七天退货"


async def test_c2_kb_tool_formatted_carries_note_and_rx_marker_untouched(monkeypatch):
    old = _ago(400)
    date = old.astimezone(clock.tz()).strftime("%Y-%m-%d")

    async def fake_search(chat_id, query, top_k=5):
        return [
            {"source_name": "政策.pdf", "chunk_idx": 0, "text": "七天无理由退货", "score": 0.9,
             "created_at": old, "last_hit_at": None, "hit_count": 0, "chat_id": chat_id},
            {"source_name": "新品.pdf", "chunk_idx": 1, "text": "新品上市", "score": 0.5,
             "created_at": _ago(3), "last_hit_at": None, "hit_count": 0, "chat_id": chat_id},
        ]

    async def _no_rx():
        return set()

    monkeypatch.setattr(kb_tool.kb, "search", fake_search)
    monkeypatch.setattr(kb_tool, "_rx_product_names", _no_rx)
    out = await kb_tool.search_knowledge_base("退货", "kefu_scope")
    assert f"【资料：政策.pdf（上传于 {date}·一年多没人查过，可能过时） #0】七天无理由退货" in out["formatted"]
    assert "【资料：新品.pdf #1】新品上市" in out["formatted"]      # 新资料不带提示
    assert out["hits"][0] == {"source": "政策.pdf", "text": "七天无理由退货", "score": 0.9}
    json.dumps(out, ensure_ascii=False)                            # 工具返回体可序列化（datetime 不外漏）
    assert "is_prescription" not in out                            # 加的日期文字不触发价格红线标记


async def test_c2_kb_tool_rx_marker_still_fires_with_note(monkeypatch):
    """价格红线正交：Rx 品名+价同片 → is_prescription 照标（标记看 hits 的 text，与标题后的提示无关）。"""
    async def fake_search(chat_id, query, top_k=5):
        return [{"source_name": "价目.pdf", "chunk_idx": 0, "text": "阿莫西林 协议价：¥38", "score": 0.9,
                 "created_at": _ago(400), "last_hit_at": None, "hit_count": 0}]

    async def _rx():
        return {"阿莫西林"}

    monkeypatch.setattr(kb_tool.kb, "search", fake_search)
    monkeypatch.setattr(kb_tool, "_rx_product_names", _rx)
    out = await kb_tool.search_knowledge_base("阿莫西林", "kefu_scope")
    assert out.get("is_prescription") is True and out.get("compliance_note")
    assert "一年多没人查过" in out["formatted"]


async def test_c2_list_sources_selects_new_columns(monkeypatch):
    seen: list[str] = []

    class _Conn:
        async def fetch(self, sql, *a):
            seen.append(sql)
            return []

    @contextlib.asynccontextmanager
    async def _cm(dsn=None):
        yield _Conn()

    monkeypatch.setattr(kb, "get_connection", _cm)
    monkeypatch.setattr(kb, "_schema_ready", True)
    await kb.list_sources("chatA")
    assert seen and "last_hit_at, hit_count" in seen[0] and "WHERE chat_id=$1" in seen[0]


async def test_c2_dashboard_kb_sources_endpoint_exposes_hit_fields(monkeypatch):
    from poc_pharma import dashboard_api as d

    hit = _ago(2)

    async def _scope(q, user=None):
        return "internal"

    async def _list(sc):
        return [{"source_name": "a.pdf", "chunk_count": 3, "sensitivity": "internal",
                 "created_at": _ago(400), "last_hit_at": hit, "hit_count": 7},
                {"source_name": "b.pdf", "chunk_count": 1, "sensitivity": "internal",
                 "created_at": _ago(1), "last_hit_at": None, "hit_count": None}]   # 旧库无列形态

    async def _orig(sc):
        return set()

    monkeypatch.setattr(d, "_kb_scope", _scope)
    monkeypatch.setattr(d, "_kb_orig_names", _orig)
    monkeypatch.setattr(kb, "list_sources", _list)
    out = await d.kb_list_sources(scope="", user={"role": "boss"})
    a, b = out["sources"]
    assert a["last_hit_at"] == hit.isoformat() and a["hit_count"] == 7
    assert b["last_hit_at"] is None and b["hit_count"] == 0


# ───────────────────────── C3 遗忘召回时间衰减 ─────────────────────────
def test_c3_decode_entry_carries_ts():
    assert mr._decode_entry({"t": "a", "ts": 1700000000.5})["ts"] == 1700000000.5
    assert mr._decode_entry(json.dumps({"t": "b", "ts": 1700000000}))["ts"] == 1700000000.0
    assert mr._decode_entry("纯文本")["ts"] is None
    assert mr._decode_entry({"t": "c", "ts": 0.0})["ts"] is None          # 旧占位 0 视为未知
    assert mr._decode_entry({"t": "d", "ts": "x"})["ts"] is None
    assert mr._decode_entry({"t": "e", "ts": True})["ts"] is None


def test_c3_decay_curve_and_env(monkeypatch):
    now = clock.now_local().timestamp()
    assert mr._decay(now) == pytest.approx(1.0, abs=1e-3)
    assert mr._decay(now - 90 * 86400) == pytest.approx(0.5, abs=1e-3)
    assert mr._decay(now - 180 * 86400) == pytest.approx(0.25, abs=1e-3)
    assert mr._decay(None) == pytest.approx(0.5, abs=1e-9)              # 无 ts=一个半衰期前
    assert mr._decay(now + 86400) == pytest.approx(1.0, abs=1e-9)       # 未来钳 0 天
    monkeypatch.setenv("MEMORY_RECALL_HALFLIFE_DAYS", "10")
    assert mr._decay(now - 10 * 86400) == pytest.approx(0.5, abs=1e-3)
    monkeypatch.setenv("MEMORY_RECALL_HALFLIFE_DAYS", "junk")
    assert mr._halflife_days() == 90.0


async def test_c3_archive_redis_payload_always_json_with_ts_and_scrubbed():
    store: dict[str, list[str]] = {}

    async def _put(k, v):
        store.setdefault(k, []).insert(0, v)

    async def _get(k):
        return store.get(k, [])

    mr.set_archive_backend(_put, _get)
    scope = mr.resolve_scope(chat_id="c9")
    before = time.time()
    await mr.archive(scope, "阿莫西林 is_prescription 协议价：¥38")
    d = json.loads(store["None:c9"][0])
    assert d["ts"] >= before and "e" not in d                       # 向量关：无嵌入也 JSON 带 ts
    assert "¥38" not in d["t"] and "38" not in d["t"]               # 存前过价格红线一字不动（整条被合规话术替换）
    await mr.archive(scope, "客户偏好季度结算周期")
    d2 = json.loads(store["None:c9"][0])
    assert d2["t"] == "客户偏好季度结算周期" and d2["ts"] >= before
    hits = await mr.recall(scope, "季度结算", k=3)
    assert hits and hits[0] == f"（{clock.today_str()}）客户偏好季度结算周期"


async def test_c3_recall_newer_first_keyword_path_and_count_unchanged():
    now = time.time()
    mr._ARCHIVE["None:c1"] = [
        {"t": "张总要复购维生素礼盒 旧", "ts": now - 200 * 86400},
        {"t": "张总要复购维生素礼盒 新", "ts": now - 1 * 86400},
        {"t": "张总要复购维生素礼盒 中", "ts": now - 60 * 86400},
        {"t": "完全无关 foobar", "ts": now},
    ]
    scope = mr.resolve_scope(chat_id="c1")
    hits = await mr.recall(scope, "张总 复购 维生素礼盒", k=2)
    assert len(hits) == 2                                           # 召回条数不变
    assert hits[0].endswith(" 新") and hits[1].endswith(" 中")       # 同样相关 → 新的排前
    assert all("foobar" not in h for h in hits)                      # 新但不相关的照样不召回
    new_date = datetime.fromtimestamp(now - 86400, clock.tz()).strftime("%Y-%m-%d")
    assert hits[0].startswith(f"（{new_date}）")


async def test_c3_recall_old_relevant_still_recalled_and_no_prefix_without_ts():
    mr._ARCHIVE["None:c2"] = [{"t": "老客户王总喜欢月结"}, {"t": "无关 abc", "ts": time.time()}]
    hits = await mr.recall(mr.resolve_scope(chat_id="c2"), "王总 月结", k=3)
    assert hits == ["老客户王总喜欢月结"]                            # 无 ts：不带日期、仍可召回


async def test_c3_recall_vector_path_decays_too(monkeypatch):
    monkeypatch.setenv("MEMORY_RECALL_VECTOR", "1")

    async def _fake_embed(text, *, query=False):
        return [1.0, 0.0]

    monkeypatch.setattr(mr, "_try_embed", _fake_embed)
    now = time.time()
    mr._ARCHIVE["None:cv"] = [
        {"t": "上月物流配送改成了隔日达（旧）", "e": [1.0, 0.0], "ts": now - 300 * 86400},
        {"t": "物流配送改成当日达（新）", "e": [1.0, 0.0], "ts": now - 2 * 86400},
    ]
    hits = await mr.recall(mr.resolve_scope(chat_id="cv"), "送货时效怎么样", k=2)
    assert len(hits) == 2 and "当日达" in hits[0] and "隔日达" in hits[1]
    assert hits[0].startswith("（") and hits[0][11] == "）"             # 「（YYYY-MM-DD）」前缀


async def test_c3_assemble_l12_fragment_carries_date(monkeypatch):
    monkeypatch.setenv("FF_MEMORY_ROUTER", "1")
    scope = mr.resolve_scope(chat_id="c3")
    await mr.archive(scope, "李经理关注的是配送时效")
    out = await mr.assemble("sales", scope, intent="default", query="配送时效")
    assert f"【遗忘召回】（{clock.today_str()}）李经理关注的是配送时效" in out
