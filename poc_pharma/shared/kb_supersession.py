"""知识库取代链(supersession)+ 遗忘分区(KB2.0·定案 v2-B1)。

痛点:客户传《价格政策v2》,旧 v1 切块还在库里,检索命中旧的 → AI 拿作废政策答客户。
提示词救不了——检索发生在 LLM 看到内容之前,必须数据层动手。

三步(判断归 LLM,执行归代码):
1. 入库后自动判定:先用**已有嵌入做相似预筛**(本地零成本——800 份互不相关的文档不会烧 800 次 LLM),只有真撞上同主题候选才
   喊一次 LLM 确认。**按内容判定,绝不看文件名**(2026-07-24:《最终版-定稿2.docx》照样能取代《价格政策》)。
2. 数据层:旧文档标 superseded → **遗忘分区(冷库)**——正常检索永不命中(非降权);
   kb_sources.superseded_by/superseded_at 留痕,不删原文。
3. 检索层:knowledge_base 三条检索路 + 自测出题 SQL 全加 `superseded IS NOT TRUE`
   代码过滤(焊死,回归锁锁死)。

捞回(误判自救):restore_source 清标记 → 立刻回到正常检索;list_forgotten 列冷库。fail-safe:判定链任何一步失败 → 不标记、
不阻断入库(宁可留旧,不可错杀); LLM 只回高置信名单,拿不准的**一律不动**——低置信候选目前没有人工确认通道(收件箱只接沉淀
审核,不接取代判定),老板可在管理页手动作废/捞回兜底。价格红线正交:只动检索可见性,不碰价格/密级/rx_filter 任何逻辑。
FF_KB_SUPERSESSION 默认开(业务风险兜底);关掉 = 行为回到取代链上线前。
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared.content_pack import text as content_text

_SIM_THRESHOLD = float(os.getenv("KB_SUPERSEDE_SIM", "0.80"))  # 预筛余弦门槛
_MAX_CANDS = int(os.getenv("KB_SUPERSEDE_CANDS", "5"))         # 最多送几个候选给 LLM
_NEW_CLIP = 1500                                               # 新文档摘录字数
_OLD_CLIP = 500                                                # 每个候选摘录字数
_DEADLINE = float(os.getenv("KB_SUPERSEDE_DEADLINE", "30"))
_SEM = asyncio.Semaphore(3)   # 批量上传(zip 800 份)时限并发,别挤兑事件循环/LLM

_SYS = content_text("knowledge.supersession_sys")


def _on() -> bool:
    from poc_pharma.shared.feature_flags import ff
    return ff("KB_SUPERSESSION", default=True)


def _cos(a: list[float], b: list[float]) -> float:
    num = sum(x * y for x, y in zip(a, b))
    da = sum(x * x for x in a) ** 0.5
    db = sum(x * x for x in b) ** 0.5
    return num / (da * db) if da and db else 0.0


async def _head(conn: Any, chat_id: str, source_name: str, clip: int) -> str:
    """一篇资料的开头摘录(前几片拼起来截断)——给 LLM 判主题用。"""
    rows = await conn.fetch(
        "SELECT text FROM kb_chunks WHERE chat_id=$1 AND source_name=$2 "
        "ORDER BY chunk_idx LIMIT 3", chat_id, source_name)
    return "\n".join(r["text"] for r in rows)[:clip]


async def _similar_candidates(conn: Any, chat_id: str, source_name: str) -> list[str]:
    """嵌入预筛:新文档首片向量 vs 其他在役资料首片向量,余弦≥门槛才算候选。

    这一步全本地零 token——绝大多数上传(内容互不相关)在这里就结束,不进 LLM。

    (自噬):候选池排除 AI 自己产的沉淀件(kind in experience/research)。经验/研究沉淀走同一根 ingest 咽喉,而同类沉淀内容
    天然高度相似 →
    ①新一份经验把上一份判成「旧版」推进遗忘分区(**越沉淀越少**);
    ②沉淀件还可能把客户真实上传的资料判成旧版(**AI 写的东西吃掉人传的资料**)。"""
    new_row = await conn.fetchrow(
        "SELECT embedding FROM kb_chunks WHERE chat_id=$1 AND source_name=$2 "
        "AND chunk_idx=0 LIMIT 1", chat_id, source_name)
    if not new_row:
        return []
    new_vec = list(new_row["embedding"])
    others = await conn.fetch(
        "SELECT DISTINCT ON (c.source_name) c.source_name, c.embedding FROM kb_chunks c "
        "JOIN kb_sources s ON s.chat_id=c.chat_id AND s.source_name=c.source_name "
        "WHERE c.chat_id=$1 AND c.source_name<>$2 AND c.chunk_idx=0 "
        "AND c.superseded IS NOT TRUE "
        "AND COALESCE(s.kind,'') NOT IN ('experience','research') "   # 别拿 AI 沉淀件当候选
        "ORDER BY c.source_name, c.chunk_id", chat_id, source_name)
    scored = [(r["source_name"], _cos(new_vec, list(r["embedding"]))) for r in others]
    scored = [(n, s) for n, s in scored if s >= _SIM_THRESHOLD]
    scored.sort(key=lambda x: -x[1])
    return [n for n, _ in scored[:_MAX_CANDS]]


async def _confirm(new_name: str, new_text: str, cands: list[dict],
                   client: Any = None) -> list[str]:
    """LLM 确认:候选里哪些真被新文档取代。只认返回名单∩候选名单(防幻觉名)。

    Jev 先逐对判：有把握的对子直接定（是→取代·否→不取代），拿不准的对子才送大模型；全部有把握=零大模型调用。没接/出错
    → 全部走原路。"""
    sure_yes: list[str] = []
    try:
        from poc_pharma.shared.judge_slots import supersedes
        rest: list[dict] = []
        for c in cands:
            d = await supersedes(new_text[:_NEW_CLIP], c["text"][:_OLD_CLIP])
            if d is True:
                sure_yes.append(c["name"])
            elif d is None:
                rest.append(c)
        cands = rest
    except Exception:  # noqa: BLE001 判断层非承重
        sure_yes = []
    if not cands:
        return sure_yes
    if client is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        client = AsyncAnthropic(internal=True)   # 系统内部判定,非真人对话
    body = f"【新资料】\n{new_text[:_NEW_CLIP]}\n\n"
    for i, c in enumerate(cands, 1):
        body += f"【旧资料{i}:{c['name']}】\n{c['text'][:_OLD_CLIP]}\n\n"
    from poc_pharma.shared.model_registry import default_model, effective_model
    resp = await asyncio.wait_for(
        client.messages.create(
            model=effective_model(default_model()), max_tokens=300, system=_SYS,
            messages=[{"role": "user", "content": body}]),
        timeout=_DEADLINE)
    try:
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "kb_supersession")
    except Exception:  # noqa: BLE001
        pass
    raw = "".join(getattr(b, "text", "") for b in resp.content
                  if getattr(b, "type", "") == "text").strip()
    if raw.startswith("```"):
        raw = raw.split("```", 2)[1].lstrip("json").strip() if "```" in raw[3:] else raw.strip("`")
    names = json.loads(raw).get("supersede", [])
    allowed = {c["name"] for c in cands}
    return sure_yes + [str(n) for n in names if str(n) in allowed]


async def mark_superseded(chat_id: str, old_name: str, by_name: str) -> dict:
    """把一篇旧资料移入遗忘分区:source 记「被谁取代+时间」,chunks 打冷库标。不删原文。

    方向闸:自动链路(_confirm)天然不会自噬,但本函数还暴露给管理端点——自己取代自己/成环(A压B后又让B压A)会把两份都埋进冷
    库,谁都检索不到。这里挡死。
    """
    old_name, by_name = (old_name or "").strip(), (by_name or "").strip()
    if not old_name or not by_name or old_name == by_name:
        return {"error": "invalid", "note": "取代关系无效（资料名为空或自己取代自己）"}
    async with get_connection() as conn:
        cyc = await conn.fetchval(
            "SELECT superseded_by FROM kb_sources WHERE chat_id=$1 AND source_name=$2",
            chat_id, by_name)
        if (cyc or "") == old_name:
            return {"error": "cycle",
                    "note": f"「{by_name}」已被「{old_name}」取代，不能再反向取代（会互相埋掉）——"
                            "如属误判请先把前一次捞回"}
    async with get_connection() as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE kb_sources SET superseded_by=$3, superseded_at=NOW() "
                "WHERE chat_id=$1 AND source_name=$2", chat_id, old_name, by_name)
            await conn.execute(
                "UPDATE kb_chunks SET superseded=TRUE "
                "WHERE chat_id=$1 AND source_name=$2", chat_id, old_name)
    # 主题页联动失效(审计红级):基于该资料蒸的主题页立刻停用,否则作废内容仍以「权威页」身份被优先注入 → 取代链白做。失败不阻
    # 断主链路。
    try:
        from poc_pharma.shared import topic_pages
        await topic_pages.invalidate_by_source(chat_id, old_name)
    except Exception:  # noqa: BLE001
        pass
    _audit("supersede", chat_id, old_name, by=by_name)
    _mirror_status(chat_id, old_name, f"已作废(被「{by_name}」取代)")
    return {"ok": True, "superseded": old_name, "by": by_name}


async def restore_source(chat_id: str, source_name: str) -> dict:
    """从遗忘分区捞回(误判自救):清标记 → 立刻恢复正常检索。"""
    async with get_connection() as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE kb_sources SET superseded_by='', superseded_at=NULL "
                "WHERE chat_id=$1 AND source_name=$2", chat_id, source_name)
            await conn.execute(
                "UPDATE kb_chunks SET superseded=FALSE "
                "WHERE chat_id=$1 AND source_name=$2", chat_id, source_name)
    try:   # 捞回 → 依赖它的主题页对称恢复(下次蒸馏重建内容)
        from poc_pharma.shared import topic_pages
        await topic_pages.revalidate_by_source(chat_id, source_name)
    except Exception:  # noqa: BLE001
        pass
    _audit("restore", chat_id, source_name)
    _mirror_status(chat_id, source_name, "已入库")
    return {"ok": True, "restored": source_name}


async def list_forgotten(chat_id: str) -> list[dict]:
    """遗忘分区清单(管理页/CLI 用):谁、被谁取代、何时。"""
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT source_name, superseded_by, superseded_at, chunk_count "
            "FROM kb_sources WHERE chat_id=$1 AND superseded_at IS NOT NULL "
            "ORDER BY superseded_at DESC", chat_id)
    return [dict(r) for r in rows]


async def check_after_ingest(chat_id: str, source_name: str, client: Any = None) -> dict:
    """入库后的取代判定主入口(ingest_document 尾部 fire-and-forget 调)。

    任何一步失败 → 静默返回不标记(fail-safe:宁可库里留旧版,绝不误杀/阻断入库)。"""
    if not _on():
        return {"skipped": "ff_off"}
    async with _SEM:
        try:
            async with get_connection() as conn:
                cands = await _similar_candidates(conn, chat_id, source_name)
                if not cands:
                    return {"candidates": 0, "superseded": []}
                new_text = await _head(conn, chat_id, source_name, _NEW_CLIP)
                cand_docs = [{"name": n, "text": await _head(conn, chat_id, n, _OLD_CLIP)}
                             for n in cands]
            hit = await _confirm(source_name, new_text, cand_docs, client=client)
            for old in hit:
                await mark_superseded(chat_id, old, source_name)
            return {"candidates": len(cands), "superseded": hit}
        except Exception:  # noqa: BLE001 判定链失败=不标记,入库主链路无感
            return {"error": "check_failed", "superseded": []}


_TASKS: set = set()   # 持引用防 GC(照 knowledge_base._SYNC_TASKS 口径)


def fire_check(chat_id: str, source_name: str) -> None:
    """fire-and-forget 触发(ingest_document 尾部):无事件循环/FF 关 → 静默跳过。"""
    if not _on():
        return
    try:
        t = asyncio.get_running_loop().create_task(check_after_ingest(chat_id, source_name))
        _TASKS.add(t)
        t.add_done_callback(_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


def _mirror_status(chat_id: str, source_name: str, status: str) -> None:
    """飞书知识库镜像表状态同步(fire-and-forget)：老板在台账里也能看到「已作废/已捞回」。

    取代/捞回原来不进镜像——台账永远显示「已入库」，与检索真相不符。
    """
    async def _work() -> None:
        try:
            from poc_pharma.feishu import kb_board
            await kb_board.mirror_status(chat_id, source_name, status)
        except Exception:  # noqa: BLE001
            pass
    try:
        t = asyncio.get_running_loop().create_task(_work())
        _TASKS.add(t)
        t.add_done_callback(_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


def _audit(action: str, chat_id: str, source_name: str, **meta: object) -> None:
    """留痕(fire-and-forget):记进 kb_changes 流水,失败只吞。"""
    async def _work() -> None:
        try:
            from poc_pharma.shared import kb_changes
            await kb_changes.record(action, source_name, scope=chat_id)
        except Exception:  # noqa: BLE001
            pass
    try:
        t = asyncio.get_running_loop().create_task(_work())
        _TASKS.add(t)
        t.add_done_callback(_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


__all__ = [
    "check_after_ingest",
    "fire_check",
    "list_forgotten",
    "mark_superseded",
    "restore_source",
]
