"""知识库（Tier-2 RAG）：员工/老板「传一堆资料 → 以后反复问」。

链路：文档文本 → 语义切片（段落/标题感知 + 重叠）→ 每片补上下文（来源+标题）→ 本地嵌入
→ 存进现有 Postgres（kb_sources/kb_chunks，向量存 REAL[]）。检索 = 关键词 + 向量混合。

设计取舍：
- 单企业内部语料规模小 → 暴力余弦足够，**不引 pgvector**（不动正在跑的库镜像，零基建风险）；
  上规模后再加 pgvector 索引（Phase 2b）。
- 嵌入走本地 fastembed（`embeddings.py`），数据不出境（价格红线）。
- 切片/排序是纯函数，可单测；DB I/O 薄封装，复用 db_client 连接池。

价格红线：知识库只存「文档原文片段」，输出仍由各 Agent 的 filter_rx_price 在回复侧兜底；
检索结果交给 Agent 当资料用，处方药价该 0 还是 0。
"""

from __future__ import annotations

import asyncio
import os
import re

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared.embeddings import (
    EMBED_DIM,
    EMBED_MODEL,
    embed_query,
    embed_texts,
    rank_by_cosine,
    to_vector_literal,
)

CHUNK_SIZE = int(os.getenv("KB_CHUNK_SIZE", "500"))       # 每片目标字数
CHUNK_OVERLAP = int(os.getenv("KB_CHUNK_OVERLAP", "80"))  # 相邻片重叠字数（连续性）
MAX_CHUNKS_PER_DOC = int(os.getenv("KB_MAX_CHUNKS", "400"))

# ── kb_sources.kind 的语义分组（单一真相·上线闸/统计口径都从这里取）──
# 上线闸③ 曾用 `kind='file'` 当"人传的资料"，而真实入库口径有 7 种：人传的：file（Dashboard/飞书上传）、wizard + FAQ（
#   建库向导）、media（音视频转写）、image（图片）、concierge_kb（对客库灌库）
#   AI 自己沉淀的：research（深度研究）、experience（经验沉淀）
# 只认 file → 用建库向导/音视频建的库 n_src=0 → 闸③ 恒红「测的不是当前知识库」，重跑无效
#（而向导正是 readiness 提示里推荐的建库方式）。判定方向必须反过来：**排除 AI 沉淀件**，
# 而不是只保留一种。新增入口默认落进"人传"这一侧，不会再静默漏判。
AI_DEPOSIT_KINDS: tuple[str, ...] = ("research", "experience")


def human_kind_sql(col: str = "kind") -> str:
    """「这是人传的资料」的 SQL 谓词（供上线闸/统计复用，避免各写各的口径）。"""
    lst = ", ".join(f"'{k}'" for k in AI_DEPOSIT_KINDS)
    return f"COALESCE({col},'file') NOT IN ({lst})"
KB_SEARCH_SCAN = int(os.getenv("KB_SEARCH_SCAN", "2000")) # array 后端单次检索最多扫多少片（封顶）
KW_BOOST = float(os.getenv("KB_KW_BOOST", "0.08"))        # 普通关键词命中加权（轻推）
# 编号/文号精确命中强加权：默认 1.0=不低于余弦上限——用户报出编号=意图明确,含该编号的片**永不被无关高分片挤出池**;多片同
# 含编号时再由向量分/二审分高下。
KW_EXACT_BOOST = float(os.getenv("KB_KW_EXACT_BOOST", "1.0"))
_RERANK_TOPN = int(os.getenv("KB_RERANK_TOPN", "20"))     # 二审复核前先粗召回的候选数
# 存储/检索后端：array=REAL[]+Python 暴力余弦（默认，任何 Postgres 都行，零基建）；
# pgvector=vector 类型 + HNSW 近邻索引（上规模才需，要 pgvector/pgvector 镜像 + 跑迁移脚本）。
KB_BACKEND = os.getenv("KB_BACKEND", "array").strip().lower()


def _embedding_ddl() -> str:
    """按后端给出 kb_chunks.embedding 列定义 + 可选扩展/索引 DDL。"""
    if KB_BACKEND == "pgvector":
        return (
            f"    embedding    vector({EMBED_DIM}) NOT NULL,\n",
            "CREATE EXTENSION IF NOT EXISTS vector;\n",
            "CREATE INDEX IF NOT EXISTS idx_kb_chunks_vec "
            "ON kb_chunks USING hnsw (embedding vector_cosine_ops);\n",
        )
    return ("    embedding    REAL[] NOT NULL,\n", "", "")


def _schema_sql() -> str:
    col, ext, vidx = _embedding_ddl()
    return (
        f"{ext}"
        "CREATE TABLE IF NOT EXISTS kb_sources (\n"
        "    source_id    SERIAL PRIMARY KEY,\n"
        "    chat_id      VARCHAR(80) NOT NULL,\n"
        "    source_name  VARCHAR(300) NOT NULL,\n"
        "    kind         VARCHAR(20) DEFAULT 'file',\n"
        "    uploaded_by  VARCHAR(80) DEFAULT '',\n"
        "    chunk_count  INT DEFAULT 0,\n"
        "    sensitivity  VARCHAR(16) DEFAULT 'internal',\n"  # public/internal/confidential(机密=Agent检索不到)
        "    superseded_by VARCHAR(300) DEFAULT '',\n"        # 取代链(KB2.0):被哪篇新资料取代
        "    superseded_at TIMESTAMPTZ,\n"                    # 非空=在遗忘分区(冷库·检索不命中·可捞回)
        "    last_hit_at  TIMESTAMPTZ,\n"                     # 时间感(C2):最近一次被检索命中·NULL=从没人查过
        "    hit_count    INT DEFAULT 0,\n"                   # 时间感(C2):累计命中次数(只增·fire-and-forget)
        "    created_at   TIMESTAMPTZ DEFAULT NOW()\n"
        ");\n"
        "CREATE INDEX IF NOT EXISTS idx_kb_sources_chat ON kb_sources(chat_id);\n"
        "CREATE TABLE IF NOT EXISTS kb_chunks (\n"
        "    chunk_id     SERIAL PRIMARY KEY,\n"
        "    source_id    INT NOT NULL,\n"
        "    chat_id      VARCHAR(80) NOT NULL,\n"
        "    source_name  VARCHAR(300) NOT NULL,\n"
        "    chunk_idx    INT NOT NULL,\n"
        "    text         TEXT NOT NULL,\n"
        "    sensitivity  VARCHAR(16) DEFAULT 'internal',\n"  # 同 source·检索按它过滤(机密不回)
        "    superseded   BOOLEAN DEFAULT FALSE,\n"           # 取代链:TRUE=遗忘分区,检索永不命中
        f"{col}"
        "    created_at   TIMESTAMPTZ DEFAULT NOW()\n"
        ");\n"
        "CREATE INDEX IF NOT EXISTS idx_kb_chunks_chat ON kb_chunks(chat_id);\n"
        f"{vidx}"
        # 存量库幂等补列(线上老表没有新列·ADD COLUMN IF NOT EXISTS 重复跑零伤害)
        "ALTER TABLE kb_sources ADD COLUMN IF NOT EXISTS superseded_by VARCHAR(300) DEFAULT '';\n"
        "ALTER TABLE kb_sources ADD COLUMN IF NOT EXISTS superseded_at TIMESTAMPTZ;\n"
        "ALTER TABLE kb_chunks ADD COLUMN IF NOT EXISTS superseded BOOLEAN DEFAULT FALSE;\n"
        "ALTER TABLE kb_sources ADD COLUMN IF NOT EXISTS last_hit_at TIMESTAMPTZ;\n"
        "ALTER TABLE kb_sources ADD COLUMN IF NOT EXISTS hit_count INT DEFAULT 0;\n"
    )


_schema_ready = False


# ============== 纯逻辑：语义切片 + 补上下文 ==============

def _split_unit(line: str, limit: int) -> list[str]:
    """把一行切成 <=limit 的单元：先按句末标点断句，仍超长再硬切。绝不丢字。"""
    line = line.strip()
    if not line:
        return []
    if len(line) <= limit:
        return [line]
    pieces = [p for p in re.split(r"(?<=[。！？!?；;])", line) if p.strip()]
    out: list[str] = []
    for p in pieces:
        p = p.strip()
        if len(p) <= limit:
            out.append(p)
        else:  # 一句话还超长（无标点的长串）→ 硬切
            out.extend(p[i:i + limit] for i in range(0, len(p), limit))
    return out


def chunk_text(
    text: str, source_name: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP
) -> list[dict]:
    """把文档切成语义片。每片含 raw（原文，给人看）+ contextual（带来源/标题，拿去嵌入）。

    规则：按行→断句成单元→按 chunk_size 打包、相邻片重叠 overlap 字（连续性）。
    markdown「# 标题」更新上下文标题并写进后续片，但**标题行本身也保留进内容，绝不丢字**。
    """
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    chunks: list[dict] = []
    heading = ""
    buf = ""

    def _flush() -> None:
        nonlocal buf
        raw = buf.strip()
        if raw:
            ctx = f"【{source_name}】"
            if heading:
                ctx += f"〔{heading}〕"
            chunks.append({"raw": raw, "contextual": ctx + raw})
        buf = ""

    for line in text.split("\n"):
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):  # 仅 markdown 显式标题更新上下文（保守，不误判正文）
            heading = s.lstrip("# ").strip()
        for u in _split_unit(s, chunk_size):
            if buf and len(buf) + len(u) + 1 > chunk_size:
                tail = buf[-overlap:] if overlap else ""
                _flush()
                buf = tail
            buf += u + "\n"
    _flush()

    chunks = chunks[:MAX_CHUNKS_PER_DOC]
    for i, c in enumerate(chunks):
        c["idx"] = i
    return chunks


def _keywords(query: str) -> list[str]:
    """从查询里抠出用于关键词命中的词（按标点/空格切，留 2 字以上）。"""
    parts = re.split(r"[\s,，。;；:：、!！?？()（）\[\]【】\"'`]+", query or "")
    return [p for p in parts if len(p) >= 2]


# 编号/文号/型号类精确 token：字母数字混合、≥4 位（如 H20056881 / NX-7200G / BLG-2024-10g）。
# 中文连写句里也抠得出（"批准文号H20056881是什么"——标点切分对这种连写无能为力）。
_CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_./*]{3,}")


def _exact_tokens(query: str) -> list[str]:
    """精确 token（编号/文号/型号/规格）：向量分不清数字串,这类命中必须强加权+保召回。
    纯数字短串（年份/数量）留 5 位以上才算,防「2024」这类误伤。"""
    out: list[str] = []
    for m in _CODE_RE.finditer(query or ""):
        tok = m.group(0)
        if tok.isdigit() and len(tok) < 5:
            continue
        out.append(tok)
    return list(dict.fromkeys(out))


def format_hits(hits: list[dict]) -> str:
    """把命中片拼成给 Agent 当资料的文本块。

    `age_note`（可选·kb_tool 按资料上传/命中时间算出的过期提示）紧跟资料标题后；没有就逐字节老样子。
    """
    return "\n\n".join(
        f"【资料：{h['source_name']}{h.get('age_note') or ''} #{h['chunk_idx']}】{h['text']}" for h in hits
    )


# ============== DB I/O（薄封装，复用连接池） ==============

async def ensure_kb_schema() -> None:
    """建表（幂等，进程内只跑一次）。按 KB_BACKEND 选 REAL[] 或 vector 列。"""
    global _schema_ready
    if _schema_ready:
        return
    async with get_connection() as conn:
        await conn.execute(_schema_sql())
    _schema_ready = True
    _spawn_reembed_check()


# ============== 嵌入模型切换自愈（多语种批） ==============
# 换 EMBED_MODEL（如 bge-small-zh 512 维 → multilingual-e5-large 1024 维）后，库里旧向量
# 与新查询维度不符：rank_by_cosine 会把它们跳过（不崩），等这里后台重嵌完自然归队；
# 过渡期关键词检索路照常兜底，客户无感。绝不要求人工重灌。

_REEMBED_STARTED = False


def _spawn_reembed_check() -> None:
    """fire-and-forget 起后台重嵌自检（进程一次）。无事件循环（同步测试）→ 静默跳过。"""
    global _REEMBED_STARTED
    if _REEMBED_STARTED or os.getenv("KB_REEMBED", "1").strip().lower() not in ("1", "true"):
        return
    _REEMBED_STARTED = True
    try:
        t = asyncio.get_running_loop().create_task(_reembed_stale())
        _SYNC_TASKS.add(t)
        t.add_done_callback(_SYNC_TASKS.discard)
    except Exception:  # noqa: BLE001 - 无循环 → 本进程不跑（下个有循环的进程会跑）
        _REEMBED_STARTED = False


async def _reembed_stale() -> None:
    """把维度≠当前 EMBED_DIM 的旧向量分批重嵌（每批 64·批间歇 2s 防挤兑 CPU）。

    - 重嵌文本 =【source_name】+text，与入库 contextual 同构（切片期的滚动小标题没存库，
      重建时缺这一段——影响极小，诚实记录）。
    - 多容器并发无锁：每批前重查 WHERE，别人已更新的行不再命中，天然收敛，重复窗口仅一批。
    - pgvector 后端列维度是建表定死的，自动改列有毁数据风险 → 只提示人工迁移，不动。
    - 任何异常静默退出：这是自愈补丁，绝不反过来影响主链路。
    """
    try:
        if KB_BACKEND == "pgvector":
            async with get_connection() as conn:
                n = await conn.fetchval("SELECT COUNT(*) FROM kb_chunks")
            if n:
                print(f"[kb] ⚠ 嵌入模型={EMBED_MODEL}({EMBED_DIM}维)·pgvector 列维度固定，"
                      "如刚切过模型请人工重建 kb_chunks（array 后端才支持自动重嵌）")
            return
        total = 0
        while True:
            async with get_connection() as conn:
                rows = await conn.fetch(
                    "SELECT chunk_id, source_name, text FROM kb_chunks "
                    "WHERE COALESCE(array_length(embedding,1),0) != $1 LIMIT 64", EMBED_DIM)
            if not rows:
                break
            texts = [f"【{r['source_name']}】{r['text']}" for r in rows]
            vecs = await asyncio.to_thread(embed_texts, texts)
            if not vecs or len(vecs[0]) != EMBED_DIM:
                # EMBED_DIM 与模型实际输出对不上（配置错）——继续跑=死循环，果断停并大声说
                print(f"[kb] ✗ 重嵌中止：模型 {EMBED_MODEL} 实际输出 "
                      f"{len(vecs[0]) if vecs else 0} 维 ≠ EMBED_DIM={EMBED_DIM}，请核对 env")
                return
            async with get_connection() as conn:
                for r, v in zip(rows, vecs):
                    await conn.execute(
                        "UPDATE kb_chunks SET embedding=$1 WHERE chunk_id=$2", v, r["chunk_id"])
            total += len(rows)
            await asyncio.sleep(2)
        if total:
            print(f"[kb] 嵌入模型切换自愈完成：重嵌 {total} 片 → {EMBED_MODEL}（{EMBED_DIM} 维）")
    except Exception:  # noqa: BLE001
        pass


_SYNC_TASKS: set = set()   # 持引用防 GC（照 usage_tracker._TASKS 口径）


def _notify_change(action: str, chat_id: str, source_name: str, **meta: object) -> None:
    """入库/删除/改密级后同步「多维表格镜像 + 记忆层流水」。

    fire-and-forget：镜像/流水任何失败都只吞掉，绝不阻断/污染入库主链路；
    无事件循环（同步测试上下文）→ 直接跳过。
    """
    async def _work() -> None:
        try:
            from poc_pharma.shared import kb_changes
            await kb_changes.record(action, source_name, scope=chat_id)
        except Exception:  # noqa: BLE001
            pass
        try:
            from poc_pharma.feishu import kb_board
            if action == "ingest":
                await kb_board.mirror_ingest(
                    chat_id, source_name, kind=str(meta.get("kind", "file")),
                    sensitivity=str(meta.get("sensitivity", "internal")),
                    chunks=int(meta.get("chunks", 0) or 0),
                    uploaded_by=str(meta.get("uploaded_by", "")))
            elif action == "delete":
                await kb_board.mirror_delete(chat_id, source_name)
            elif action == "sensitivity":
                await kb_board.mirror_sensitivity(
                    chat_id, source_name, str(meta.get("sensitivity", "internal")))
        except Exception:  # noqa: BLE001
            pass

    try:
        t = asyncio.get_running_loop().create_task(_work())
        _SYNC_TASKS.add(t)
        t.add_done_callback(_SYNC_TASKS.discard)
    except Exception:  # noqa: BLE001 - 无循环/异常 → 不同步，主链路照走
        pass


async def ingest_document(
    chat_id: str, source_name: str, text: str, *, kind: str = "file", uploaded_by: str = "",
    sensitivity: str = "internal",
) -> dict:
    """把一篇文档切片+嵌入+入库。同 (chat_id, source_name) 重传即覆盖（幂等）。

    sensitivity：public/internal=Agent 可检索；**confidential=机密·Agent 检索不到**（只 Dashboard 可见）。
    """
    # 注入防护（防线4·投毒文档面）：文档进 KB 前扫描；判恶意→把注入片段中和再切片入库（日后被 RAG 检索命中也不会把注入原文
    # 当指令喂给 Agent）。价格红线正交，扫描/告警恒开、拦截受 FF 控。
    try:
        from poc_pharma.shared import injection_guard
        from poc_pharma.shared.feature_flags import ff
        verdict = await injection_guard.inspect(text, source=f"kb_ingest:{source_name}")
        if verdict.blocked() and ff("INJECTION_GUARD") and injection_guard.enforce_for("kb_ingest"):
            text = injection_guard.neutralize(text)
    except Exception:  # noqa: BLE001 防护绝不反噬入库主链路
        pass
    # 对客库入库安全闸(KB2.0):目标是对客 scope → 扫价格/内部词,命中拒入并如实列问题(堵"人为把内部资料传进对客库"的口子);内
    # 部库照常。FF_EXTERNAL_KB_GUARD 默认开。
    try:
        from poc_pharma.shared import external_kb_guard
        _issues = external_kb_guard.check_for_scope(chat_id, text)
    except Exception:  # noqa: BLE001 闸自身故障不拦内部链路(对客 seed 有内容测试兜底)
        _issues = []
    if _issues:
        return {"source_id": None, "chunks": 0, "skipped": "external_guard", "issues": _issues}
    chunks = chunk_text(text, source_name)
    if not chunks:
        return {"source_id": None, "chunks": 0, "skipped": "empty"}
    # 入库完整性：切片必须覆盖原文每一个字符。丢字 → 当成失败退回，**绝不静默入库半篇**（上线闸① 会因此拦住，老板会看到这一
    # 份是红的）。
    try:
        from poc_pharma.shared import ingest_integrity
        cov = ingest_integrity.coverage(text, chunks)
        if not cov["ok"]:
            return {"source_id": None, "chunks": 0, "skipped": "incomplete",
                    "issues": [ingest_integrity.describe(cov)], "coverage": cov}
    except Exception:  # noqa: BLE001 校验自身故障不拦入库（宁可入库，也不因校验器 bug 卡死建库）
        pass
    sens = sensitivity if sensitivity in ("public", "internal", "confidential") else "internal"
    # 红线「机密」级联：资料里出现了标为机密的红线词 → 这篇自动升机密（AI 检索不到，只后台可见）。**只升不降**。
    if sens != "confidential":
        try:
            from poc_pharma.shared import redline_levels
            _cterms = await redline_levels.confidential_terms()
            if _cterms and any(t and t in text for t in _cterms):
                sens = "confidential"
        except Exception:  # noqa: BLE001 分级读不到 → 维持原密级（价格红线恒生效，不受影响）
            pass
    await ensure_kb_schema()
    # 嵌入是 CPU 重活，丢线程池，别堵事件循环
    vectors = await asyncio.to_thread(embed_texts, [c["contextual"] for c in chunks])
    pg = KB_BACKEND == "pgvector"
    insert_sql = (
        "INSERT INTO kb_chunks(source_id, chat_id, source_name, chunk_idx, text, sensitivity, embedding) "
        "VALUES($1,$2,$3,$4,$5,$6,$7" + ("::vector)" if pg else ")")
    )
    _overwrote = False
    async with get_connection() as conn:
        async with conn.transaction():
            await conn.execute(
                "DELETE FROM kb_chunks WHERE chat_id=$1 AND source_name=$2", chat_id, source_name
            )
            _del = await conn.execute(
                "DELETE FROM kb_sources WHERE chat_id=$1 AND source_name=$2", chat_id, source_name
            )
            # asyncpg 返回 "DELETE n"——n>0 = 同名覆盖重传（官方推荐的更新方式）。
            # 拿不到状态串（测试假连接等）按「非覆盖」处理：宁可少失效也不误伤。
            _overwrote = bool(_del) and not str(_del).endswith(" 0")
            source_id = await conn.fetchval(
                "INSERT INTO kb_sources(chat_id, source_name, kind, uploaded_by, chunk_count, sensitivity) "
                "VALUES($1,$2,$3,$4,$5,$6) RETURNING source_id",
                chat_id, source_name, kind, uploaded_by, len(chunks), sens,
            )
            for c, v in zip(chunks, vectors):
                emb = to_vector_literal(v) if pg else v  # pgvector 收字面量串，array 收 list
                await conn.execute(
                    insert_sql, source_id, chat_id, source_name, c["idx"], c["raw"], sens, emb
                )
    # 第13轮红⑥：同名覆盖重传后**必须失效旧主题页**——原来只有取代/删除/转机密三处会失效，
    # 「改了文件重传」这条最自然的更新路径不触发：冻结的旧价/旧政策仍以「权威页」身份
    # 排在新原文前面，直到「进化」轮转到这页（每次最多 5 页）。失败不阻断入库主链路。
    if _overwrote:
        try:
            from poc_pharma.shared import topic_pages
            await topic_pages.invalidate_by_source(chat_id, source_name)
        except Exception:  # noqa: BLE001
            pass
    _notify_change("ingest", chat_id, source_name, kind=kind, sensitivity=sens,
                   chunks=len(chunks), uploaded_by=uploaded_by)
    # 取代链判定(KB2.0·fire-and-forget):嵌入预筛零成本,撞同主题才喊 LLM 确认;失败/无循环静默跳过,绝不阻断入库主链路。
    # (自噬):AI 自产的沉淀件(经验/研究)**不发起**取代判定——同类沉淀内容天然相似,会把上一份经验、甚至客户真实上传的资料判成
    # 「旧版」推进遗忘分区。候选池侧也做了对称排除。
    if kind not in ("experience", "research"):
        try:
            from poc_pharma.shared import kb_supersession
            kb_supersession.fire_check(chat_id, source_name)
        except Exception:  # noqa: BLE001
            pass
    return {"source_id": source_id, "chunks": len(chunks), "sensitivity": sens}


def _split_for_ingest(text: str, max_chars: int) -> list[str]:
    """把超长文档按行边界切成几卷，每卷都在切片上限之内（尽量不在句中断开）。"""
    body = (text or "").replace("\r\n", "\n")
    if len(body) <= max_chars:
        return [body]
    parts: list[str] = []
    buf: list[str] = []
    size = 0
    for line in body.split("\n"):
        ln = len(line) + 1
        if size + ln > max_chars and buf:
            parts.append("\n".join(buf))
            buf, size = [], 0
        if ln > max_chars:                       # 单行就超长 → 硬切
            if buf:
                parts.append("\n".join(buf))
                buf, size = [], 0
            for i in range(0, len(line), max_chars):
                parts.append(line[i:i + max_chars])
            continue
        buf.append(line)
        size += ln
    if buf:
        parts.append("\n".join(buf))
    return [p for p in parts if p.strip()]


async def ingest_document_whole(
    chat_id: str, source_name: str, text: str, *, kind: str = "file", uploaded_by: str = "",
    sensitivity: str = "internal",
) -> dict:
    """整篇入库，**超长自动分卷**——。

    原来超过切片上限（默认 400 片）的文档会被**静默截断**，后半篇整段丢失却报"入库成功"。
    现在：先试整篇，若完整性校验说被截断，就按行边界拆成《原名(第N部分)》分别入库，
    每卷各自过完整性校验；**任何一卷不完整 → 整篇算失败**（绝不入库半篇当成功）。
    """
    r = await ingest_document(chat_id, source_name, text, kind=kind,
                              uploaded_by=uploaded_by, sensitivity=sensitivity)
    if r.get("skipped") != "incomplete" or not (r.get("coverage") or {}).get("truncated"):
        return r
    # 每卷容量：切片有重叠，**每片实际只推进 (CHUNK_SIZE - OVERLAP) 字**，按 CHUNK_SIZE 算会
    # 拆得不够、卷内仍被截断（实测踩过）。再留 15% 余量。
    per = max(int(MAX_CHUNKS_PER_DOC * max(CHUNK_SIZE - CHUNK_OVERLAP, 1) * 0.85), CHUNK_SIZE * 10)
    parts = _split_for_ingest(text, per)
    if len(parts) <= 1:
        return r
    # 原来分卷后每卷各判各的机密红线词——词只出现在第 3 卷时，其余卷照样按「内部」入库、AI 检索得到、段落背景还会把这些卷送
    # 云端。现在分卷前对**全文**判一次：命中 → 所有卷统一机密（只升不降·与单篇入库同口径）。
    sensitivity = await _series_sensitivity(text, sensitivity)
    # 幂等覆盖是按**精确 source_name** 删旧的，而分卷名里嵌了总卷数（`原名(第i部分/共N)`）。同一份资料修订后重传若卷数由 5
    # 变 4，5 个旧卷名与 4 个新卷名全不相等 → 旧版本整篇留在库里与新版并存，AI 会检索到过期内容；这份资料以前作为单篇入过库
    # 的话，那条旧的（还是被静默截断的）也永远删不掉。故：先按前缀把这份资料的**所有历史形态**清干净，再写新卷。
    # ①LIKE 通配符必须转义——资料名里含 _ 或 % 时会匹配到**别份资料**并删掉；
    # ②原来是"先删后写"，中途任一卷失败旧版本就已经没了 → 改成**先写新卷、成功后再清残留**。
    _esc = source_name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    total, names, issues = 0, [], []
    vol_sens: dict[str, str] = {}                 # 每卷入库后实际的密级
    for i, p in enumerate(parts, 1):
        nm = f"{source_name}(第{i}部分/共{len(parts)})"
        pr = await ingest_document(chat_id, nm, p, kind=kind, uploaded_by=uploaded_by,
                                   sensitivity=sensitivity)
        # 兜底：万一这一卷仍被截断（切片参数被改过/内容极端），就地再拆一次，绝不带着截断入库
        if (pr.get("coverage") or {}).get("truncated"):
            for j, q in enumerate(_split_for_ingest(p, per // 2), 1):
                nm2 = f"{source_name}(第{i}-{j}部分)"
                pr2 = await ingest_document(chat_id, nm2, q, kind=kind,
                                            uploaded_by=uploaded_by, sensitivity=sensitivity)
                if pr2.get("skipped") or not pr2.get("chunks"):
                    issues += [str(x) for x in (pr2.get("issues") or [])] or [f"{nm2} 入库失败"]
                    continue
                total += int(pr2.get("chunks") or 0)
                names.append(nm2)
                vol_sens[nm2] = str(pr2.get("sensitivity") or sensitivity)
            continue
        if pr.get("skipped") or not pr.get("chunks"):
            issues += [str(x) for x in (pr.get("issues") or [])] or [f"{nm} 入库失败"]
            continue
        total += int(pr.get("chunks") or 0)
        names.append(nm)
        vol_sens[nm] = str(pr.get("sensitivity") or sensitivity)
    if issues or not names:
        return {"source_id": None, "chunks": 0, "skipped": "incomplete", "issues": issues,
                "parts": names}
    # 兜底：哪一卷入库时自己升了机密（红线词缓存刚好在两卷之间刷新等）→ 整个系列一起机密，绝不一半机密一半内部
    if sensitivity != "confidential" and "confidential" in vol_sens:
        sensitivity = "confidential"
        for nm in names:
            if vol_sens.get(nm) != "confidential":
                try:
                    await _set_sensitivity_one(chat_id, nm, "confidential")
                except Exception:  # noqa: BLE001 改不动的卷：段落背景复查时还会按整个系列判机密（不上云）
                    pass
    # 新卷已全部写好 → 现在才清掉这份资料的历史形态（上一次的旧卷数 / 更早的单篇版本）。
    # 失败也不要紧：新内容已经在库里了，最坏是多留几条旧的，绝不会出现"新旧都没有"。
    try:
        async with get_connection() as conn:
            async with conn.transaction():
                for tbl in ("kb_chunks", "kb_sources"):
                    await conn.execute(
                        f"DELETE FROM {tbl} WHERE chat_id=$1 AND (source_name=$2 OR "
                        "(source_name LIKE $3 ESCAPE '\\' AND source_name <> ALL($4::text[])))",
                        chat_id, source_name, f"{_esc}(第%部分%", names)
    except Exception:  # noqa: BLE001
        pass
    return {"source_id": None, "chunks": total, "parts": names, "sensitivity": sensitivity,
            "note": f"资料较长，已自动拆成 {len(names)} 部分入库（内容一字不少）"}


async def _series_sensitivity(text: str, sensitivity: str) -> str:
    """分卷前对全文判一次机密红线词（只升不降）：命中 → confidential，所有卷统一用它。读不到 → 维持原密级（与单篇入库同口径）。"""
    sens = sensitivity if sensitivity in ("public", "internal", "confidential") else "internal"
    if sens == "confidential":
        return sens
    try:
        from poc_pharma.shared import redline_levels
        _cterms = await redline_levels.confidential_terms()
        if _cterms and any(t and t in text for t in _cterms):
            return "confidential"
    except Exception:  # noqa: BLE001 分级读不到 → 维持原密级（价格红线恒生效，不受影响）
        pass
    return sens


# 超长资料自动分卷后的卷名（ingest_document_whole：`原名(第i部分/共N)`，就地再拆的 `原名(第i-j部分)`）
_SERIES_RE = re.compile(r"^(?P<base>.+)\(第\d+(?:-\d+)?部分(?:/共\d+)?\)$", re.S)
_SQL_SERIES = ("SELECT source_name, COALESCE(sensitivity, 'internal') AS sensitivity FROM kb_sources "
               "WHERE chat_id=$1 AND (source_name=$2 OR source_name LIKE $3 ESCAPE '\\')")


def series_base(source_name: str) -> str | None:
    """分卷卷名 → 原资料名；不是分卷卷名 → None。"""
    m = _SERIES_RE.match(source_name or "")
    return m.group("base") if m else None


def _like_esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def series_members(conn: object, chat_id: str, source_name: str) -> list[tuple[str, str]]:
    """同一份资料的各卷（含同名原篇）：[(资料名, 密级)]。不是分卷资料、也没有分卷 → 只有它自己（或空）。"""
    base = series_base(source_name) or source_name
    rows = await conn.fetch(_SQL_SERIES, chat_id, base, f"{_like_esc(base)}(第%部分%")  # type: ignore[attr-defined]
    out: list[tuple[str, str]] = []
    for r in rows or []:
        nm = str(r["source_name"] or "")
        if nm == base or series_base(nm) == base:
            out.append((nm, str(r["sensitivity"] or "internal")))
    return out


async def _set_sensitivity_one(chat_id: str, source_name: str, sensitivity: str) -> dict:
    """只改这一个资料名（不带系列）——分卷入库兜底用。"""
    return await set_sensitivity(chat_id, source_name, sensitivity, series=False)


async def set_sensitivity(chat_id: str, source_name: str, sensitivity: str, *, series: bool = True) -> dict:
    """改一篇资料的密级（KB 管理页）：confidential=标机密→Agent 立即检索不到(不用删)。

    超长资料是按卷入库的（`原名(第i部分/共N)`）——原来只改点中的那一卷，其余卷照样能检索、照样送去写段落背景。现在改任
    何一卷（或同名原篇）= **整个系列一起改**（series=False 只改这一个名字）。不是分卷资料 = 与原来一样只改这一篇。"""
    sens = sensitivity if sensitivity in ("public", "internal", "confidential") else "internal"
    await ensure_kb_schema()
    names = [source_name]
    if series:
        try:
            async with get_connection() as conn:
                names = [nm for nm, _ in await series_members(conn, chat_id, source_name)] or [source_name]
        except Exception:  # noqa: BLE001 查不到系列 → 至少改点中的这一篇
            names = [source_name]
        if source_name not in names:
            names.insert(0, source_name)
    total, counted = 0, True
    async with get_connection() as conn:
        async with conn.transaction():
            for nm in names:
                await conn.execute("UPDATE kb_sources SET sensitivity=$3 WHERE chat_id=$1 AND source_name=$2",
                                   chat_id, nm, sens)
                r = await conn.execute("UPDATE kb_chunks SET sensitivity=$3 WHERE chat_id=$1 AND source_name=$2",
                                       chat_id, nm, sens)
                try:
                    total += int(str(r).rsplit(" ", 1)[-1])
                except ValueError:
                    counted = False
    # 转机密 → 主题页同步停用(机密=Agent 检索不到,主题页副本不能成为绕过口);
    # 转回 public/internal 则恢复。同上,失败不阻断改密级主链路。
    for nm in names:
        try:
            from poc_pharma.shared import topic_pages
            if sens == "confidential":
                await topic_pages.invalidate_by_source(chat_id, nm)
            else:
                await topic_pages.revalidate_by_source(chat_id, nm)
        except Exception:  # noqa: BLE001
            pass
        _notify_change("sensitivity", chat_id, nm, sensitivity=sens)
    out: dict = {"ok": True, "sensitivity": sens}
    if counted:
        out["updated_chunks"] = total
    if len(names) > 1:
        out["series"] = list(names)
    return out


async def list_sources(chat_id: str) -> list[dict]:
    """某会话已入库的资料清单（kb_admin CLI / 未来知识库管理页用）。"""
    await ensure_kb_schema()
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT source_id, source_name, kind, uploaded_by, chunk_count, sensitivity, created_at, "
            "superseded_by, superseded_at, "   # 取代链状态(遗忘分区标识·管理页展示)
            "last_hit_at, hit_count "          # 时间感(C2):最近命中/累计命中(管理页「多久没人查」)
            "FROM kb_sources WHERE chat_id=$1 ORDER BY source_id DESC",
            chat_id,
        )
    return [dict(r) for r in rows]


async def delete_source(chat_id: str, source_name: str) -> dict:
    """彻底删除一篇资料（删除权）：传错机密文件的处置通道。

    原状知识库只进不出（仅同名覆盖）——员工误传含机密/PII 的文件后无法处置，
    PIPL 删除权与 SOC2 数据处置都过不去。chunks+source 同事务原子删。
    """
    await ensure_kb_schema()
    async with get_connection() as conn:
        async with conn.transaction():
            chunks_status = await conn.execute(
                "DELETE FROM kb_chunks WHERE chat_id=$1 AND source_name=$2",
                chat_id, source_name,
            )
            src_status = await conn.execute(
                "DELETE FROM kb_sources WHERE chat_id=$1 AND source_name=$2",
                chat_id, source_name,
            )
        # 删的是「新版」时，被它压进遗忘分区的旧版要自动回役——否则新版删了、旧版还躺冷库，这条知识从检索里整个消失且两头都看不
        # 见。失败不阻断删除。
        try:
            _orph = await conn.fetch(
                "SELECT source_name FROM kb_sources WHERE chat_id=$1 AND superseded_by=$2 "
                "AND superseded_at IS NOT NULL", chat_id, source_name)
        except Exception:  # noqa: BLE001
            _orph = []
    restored: list[str] = []
    for _r in _orph:
        try:
            from poc_pharma.shared import kb_supersession
            await kb_supersession.restore_source(chat_id, _r["source_name"])
            restored.append(_r["source_name"])
        except Exception:  # noqa: BLE001
            continue

    def _n(status: str) -> int:  # asyncpg execute 返回 "DELETE 3" 这类状态串
        try:
            return int(str(status).rsplit(" ", 1)[-1])
        except ValueError:
            return 0

    # 主题页联动(审计红级·PIPL 删除权):删了资料,基于它蒸的主题页副本必须同时停用,否则老板以为删干净了、AI 还在引用那份内容。
    # 失败不阻断删除主链路。
    try:
        from poc_pharma.shared import topic_pages
        await topic_pages.invalidate_by_source(chat_id, source_name)
    except Exception:  # noqa: BLE001
        pass
    # 段落背景（kb_contextual）：云端为这份资料写的各段背景一并删（失败不阻断删除；后台每轮也清无主残留）
    try:
        from poc_pharma.shared import kb_contextual
        await kb_contextual.forget(chat_id, source_name)
    except Exception:  # noqa: BLE001
        pass
    _notify_change("delete", chat_id, source_name)
    try:   # 音视频的时间索引连带删
        from poc_pharma.shared import media_time_index
        await media_time_index.forget(chat_id, source_name)
        # 修复收尾：时间索引按「原资料名」整份存（分卷后分不出哪段属于哪一卷）——删掉任意一卷就把原名那份一起删，否则被删那一卷
        # 的讲话 / 画面文字照样搜得到（保守：其余卷的时间索引也没了·索引本来就是尽力而为）
        _base = series_base(source_name)
        if _base:
            await media_time_index.forget(chat_id, _base)
    except Exception:  # noqa: BLE001
        pass
    out = {"deleted_sources": _n(src_status), "deleted_chunks": _n(chunks_status)}
    if restored:
        out["restored"] = restored
        out["note"] = ("删除的是新版资料，被它取代的旧版已自动恢复检索："
                       + "、".join(f"《{n}》" for n in restored)
                       + "——如旧版也不要了，请一并删除")
    return out


async def get_source_content(chat_id: str, source_name: str) -> dict:
    """读一篇资料的全文（KB 管理页授权查看·Fix4）：**含机密**(给已鉴权的 boss 看)。

    这让"机密=Agent 检索不到、但 Dashboard 可见"成真——机密资料屏蔽出 Agent 检索后，
    老板仍能在管理页查看核对。仅供 boss 端点调用，不进任何 Agent 检索路径。
    """
    await ensure_kb_schema()
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT chunk_idx, text, sensitivity FROM kb_chunks "
            "WHERE chat_id=$1 AND source_name=$2 ORDER BY chunk_idx", chat_id, source_name)
    return {"source_name": source_name,
            "sensitivity": rows[0]["sensitivity"] if rows else "internal",
            "text": "\n\n".join(r["text"] for r in rows),
            "chunks": len(rows)}


async def clear_scope(chat_id: str) -> dict:
    """清空一个 scope 下全部资料（KB 管理页「换新」）：换新知识库前先清旧。"""
    await ensure_kb_schema()
    async with get_connection() as conn:
        async with conn.transaction():
            c = await conn.execute("DELETE FROM kb_chunks WHERE chat_id=$1", chat_id)
            s = await conn.execute("DELETE FROM kb_sources WHERE chat_id=$1", chat_id)

    def _n(st: str) -> int:
        try:
            return int(str(st).rsplit(" ", 1)[-1])
        except ValueError:
            return 0
    try:   # 段落背景（kb_contextual）随库一起清掉（失败不阻断；后台每轮也清无主残留）
        from poc_pharma.shared import kb_contextual
        await kb_contextual.forget_scope(chat_id)
    except Exception:  # noqa: BLE001
        pass
    _notify_change("clear", chat_id, "")
    try:   # 整个库清了，音视频的时间索引一起清
        from poc_pharma.shared import media_time_index
        await media_time_index.forget(chat_id)
    except Exception:  # noqa: BLE001
        pass
    return {"deleted_sources": _n(s), "deleted_chunks": _n(c)}


def _finish_hits(cands: list[dict], query: str, top_k: int) -> list[dict]:
    """对候选片做分层关键词加权 + 排序 + 取 top_k（两后端共用，保证混合检索语义一致）。

    分层加权：普通词（"批准文号"这类）命中只轻推 KW_BOOST——它对同类干扰片人人有份、没有区分度；**精确 token**（编号/文
    号/型号）命中给强加权 KW_EXACT_BOOST——向量对数字串无区分力（60 篇同类干扰实测三种问法全灭），必须由代码保它进二审
    池。"""
    kws = _keywords(query)
    exact = _exact_tokens(query)
    for c in cands:
        text_low = c["text"].lower()
        c["kw_hit"] = any(k in c["text"] for k in kws)
        c["exact_hit"] = any(t.lower() in text_low for t in exact)
        c["score"] = round(c["vector_score"]
                           + (KW_EXACT_BOOST if c["exact_hit"] else 0.0)
                           + (KW_BOOST if c["kw_hit"] else 0.0), 4)
    cands.sort(key=lambda h: -h["score"])
    return cands[:top_k]


async def _search_array(chat_id: str, qv: list[float]) -> list[dict]:
    """array 后端：拉作用域内所有片，Python 暴力余弦（单企业语料够用）。"""
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT chunk_id, source_name, chunk_idx, text, embedding "
            "FROM kb_chunks WHERE chat_id=$1 AND sensitivity <> 'confidential' "  # 机密不进 Agent 检索
            "AND superseded IS NOT TRUE "   # 遗忘分区(被取代旧版)永不命中·KB2.0
            "ORDER BY chunk_id LIMIT $2",
            chat_id, KB_SEARCH_SCAN,
        )
    if not rows:
        return []
    ranked = rank_by_cosine(qv, [list(r["embedding"]) for r in rows])
    return [{
        "chunk_id": rows[i]["chunk_id"], "source_name": rows[i]["source_name"],
        "chunk_idx": rows[i]["chunk_idx"], "text": rows[i]["text"],
        "vector_score": round(float(s), 4),
    } for i, s in ranked]


async def _search_pgvector(chat_id: str, qv: list[float], limit: int) -> list[dict]:
    """pgvector 后端：HNSW 近邻索引取 top-N（<=> 余弦距离），上规模也快。"""
    qlit = to_vector_literal(qv)
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT chunk_id, source_name, chunk_idx, text, "
            "1 - (embedding <=> $2::vector) AS vscore "
            "FROM kb_chunks WHERE chat_id=$1 AND sensitivity <> 'confidential' "  # 机密不进 Agent 检索
            "AND superseded IS NOT TRUE "   # 遗忘分区永不命中·KB2.0
            "ORDER BY embedding <=> $2::vector LIMIT $3",
            chat_id, qlit, limit,
        )
    return [{
        "chunk_id": r["chunk_id"], "source_name": r["source_name"],
        "chunk_idx": r["chunk_idx"], "text": r["text"],
        "vector_score": round(float(r["vscore"]), 4),
    } for r in rows]


async def _recall_by_exact_tokens(chat_id: str, query: str, limit: int = 20) -> list[dict]:
    """关键词召回腿（双路召回）：按精确 token（编号/文号）ILIKE 直捞候选片。

    pgvector 后端只取向量 top-N——编号类查询向量分低,目标片根本进不了候选池,加权无从谈起。
    这一路保证「文本里真含这个编号的片」必进池,与向量路合并去重后共进分层加权+二审。
    密级铁律与向量路一致:机密(confidential)不进 Agent 检索。无精确 token → 空(零开销)。"""
    tokens = _exact_tokens(query)[:3]
    if not tokens:
        return []
    out: list[dict] = []
    try:
        async with get_connection() as conn:
            for tok in tokens:
                rows = await conn.fetch(
                    "SELECT chunk_id, source_name, chunk_idx, text FROM kb_chunks "
                    "WHERE chat_id=$1 AND sensitivity <> 'confidential' AND text ILIKE $2 "
                    "AND superseded IS NOT TRUE "   # 遗忘分区永不命中·KB2.0
                    "ORDER BY chunk_id LIMIT $3",
                    chat_id, f"%{tok}%", limit,
                )
                out.extend({"chunk_id": r["chunk_id"], "source_name": r["source_name"],
                            "chunk_idx": r["chunk_idx"], "text": r["text"],
                            "vector_score": 0.0} for r in rows)
    except Exception:  # noqa: BLE001 - 关键词腿失败不影响向量路（少一路召回,不炸检索）
        return []
    return out


def _merge_candidates(vec: list[dict], kw: list[dict]) -> list[dict]:
    """两路召回合并去重（按 chunk_id·向量路优先保留其 vector_score）。"""
    seen = {c["chunk_id"] for c in vec}
    return vec + [c for c in kw if c["chunk_id"] not in seen]


async def search(chat_id: str, query: str, top_k: int = 5) -> list[dict]:
    """混合检索（双路）：向量召回 + 精确 token 关键词召回 → 合并 → 分层加权 → 二审。

    后端由 KB_BACKEND 决定：array(默认,暴力余弦·候选=全量,关键词腿只在 pgvector 需要) /
    pgvector(HNSW 近邻索引,上规模快·补关键词召回腿防编号类查询漏召回)。
    两者都接同一分层加权收尾，混合检索语义一致。
    """
    query = (query or "").strip()
    if not query:
        return []
    await ensure_kb_schema()
    qv = await asyncio.to_thread(embed_query, query)
    if KB_BACKEND == "pgvector":
        cands = await _search_pgvector(chat_id, qv, top_k * 4)  # 多召回点，给关键词加权留空间
        cands = _merge_candidates(cands, await _recall_by_exact_tokens(chat_id, query))
    else:
        cands = await _search_array(chat_id, qv)
        # array 候选=全量(≤KB_SEARCH_SCAN)已含关键词命中片；超过扫描上限时同样补关键词腿保召回
        if len(cands) >= KB_SEARCH_SCAN:
            cands = _merge_candidates(cands, await _recall_by_exact_tokens(chat_id, query))
    # 二审复核：先按混合检索粗召回 top-N，再用交叉编码器精排出 top_k；二审不可用(没装/失败/关) → rerank 返回 None → 回落原
    # 混合排序。价格红线正交。
    from poc_pharma.shared import reranker
    if reranker.should_rerank(query):   # 简单短问法跳过二审省延迟
        pool = _finish_hits(cands, query, _RERANK_TOPN)
        reranked = await reranker.rerank(query, pool, top_k)
        if reranked is not None:
            return await _after_hits(chat_id, reranked)
    return await _after_hits(chat_id, _finish_hits(cands, query, top_k))


# ============== 时间感(全系统时间戳批)：资料命中时间 ==============
# 检索命中后两件事，全程 fail-soft（任何失败/慢都不许拖检索主路径）：
# ① 一次 SELECT 把来源的 created_at/last_hit_at/hit_count 贴到命中片上（kb_tool 据此在资料标题后
#    标「上传于…·一年多没人查过」）——先读再写，读到的是**这次命中之前**的最近命中时间；
# ② fire-and-forget 一次 UPDATE 批量记 last_hit_at=now()/hit_count+1（绝不逐条 await 在主路径里）。
# 多租户：沿用 chat_id(scope) 隔离，只碰本 scope 的来源行。KB_HIT_TRACKING=0 整体关闭（零变化）。
_BG_TASKS: set[asyncio.Task] = set()   # 持引用防 GC 把未完成的后台 task 吃掉


def _hit_tracking_on() -> bool:
    return (os.getenv("KB_HIT_TRACKING", "1") or "1").strip() != "0"


async def _touch_sources(chat_id: str, names: list[str]) -> None:
    """记一次命中：last_hit_at=now()、hit_count+1。后台 task 里跑·失败静默。"""
    try:
        async with get_connection() as conn:
            await conn.execute(
                "UPDATE kb_sources SET last_hit_at=NOW(), hit_count=COALESCE(hit_count,0)+1 "
                "WHERE chat_id=$1 AND source_name = ANY($2::text[])",
                chat_id, names,
            )
    except Exception:  # noqa: BLE001 - 记命中是旁路，绝不冒泡
        pass


def _spawn_touch(chat_id: str, names: list[str]) -> None:
    try:
        task = asyncio.get_running_loop().create_task(_touch_sources(chat_id, names))
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)
    except Exception:  # noqa: BLE001 - 没有运行中的 loop 等 → 本次不记
        pass


async def _after_hits(chat_id: str, hits: list[dict]) -> list[dict]:
    """命中后贴来源时间元数据 + 异步记命中。hits 原样返回（只多几个键）。"""
    if not hits:
        return hits
    for h in hits:
        h.setdefault("chat_id", chat_id)
    if not _hit_tracking_on():
        return hits
    names = sorted({str(h.get("source_name") or "") for h in hits} - {""})
    if not names:
        return hits
    try:
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT source_name, created_at, last_hit_at, hit_count FROM kb_sources "
                "WHERE chat_id=$1 AND source_name = ANY($2::text[])",
                chat_id, names,
            )
        meta: dict[str, dict] = {}
        for r in rows or []:
            try:
                meta[str(r["source_name"])] = {
                    "created_at": r.get("created_at"), "last_hit_at": r.get("last_hit_at"),
                    "hit_count": r.get("hit_count"),
                }
            except Exception:  # noqa: BLE001 - 假连接/异形行 → 跳过这行
                continue
        for h in hits:
            m = meta.get(str(h.get("source_name") or ""))
            if m:
                h.update(m)
    except Exception:  # noqa: BLE001 - 元数据读不到 → 不标注，检索照常
        pass
    _spawn_touch(chat_id, names)
    return hits


__all__ = [
    "EMBED_DIM",
    "EMBED_MODEL",       # 段落背景（kb_contextual）也按这几样换向量：同一个模型 / 连接 / 写法
    "chunk_text",
    "embed_texts",
    "ensure_kb_schema",
    "format_hits",
    "get_connection",
    "ingest_document",
    "search",
    "to_vector_literal",
]
