"""经验沉淀引擎。

把"销冠的隐性经验 + 客户互动数据"提炼成 Agent 能用的【洞察 / 话术 / 避坑】。
流程：喂成交+流失记录 → Claude 出【转化洞察报告 + 可沉淀条目】→ 老板看预览确认 →
沉淀（报告进经验知识库·条目进团队资产，Agent 可检索复用）。

价格红线正交：报告/条目出口过 `filter_rx_price`；报告仅内部、加密存。
人确认门：`analyze` 只生成 draft，`confirm_report` 才真沉淀。防手抖：Redis 锁（同 memory_digest）。
LLM 失败：返回错误、不落 draft，可重试。
"""
from __future__ import annotations

import json
import os
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

_MAX_RECORDS = int(os.getenv("EXPERIENCE_MAX_RECORDS", "200"))   # 成交/流失各最多取几条
_PER_RECORD_CLIP = 1500                                          # 每条记录字数上限
_DEADLINE = float(os.getenv("EXPERIENCE_DEADLINE", "120"))
_KB_SCOPE = os.getenv("EXPERIENCE_KB_SCOPE", "internal")         # 沉淀进哪个对内 KB scope

_SYS = content_text("knowledge.experience_sys")


def _engine_model() -> str:
    from poc_pharma.shared.model_registry import default_model, effective_model
    return effective_model(default_model())


async def _acquire_lock(enterprise_id: int | None) -> bool:
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        return bool(await r.set(f"experience:lock:{enterprise_id}", "1", nx=True, ex=600))
    except Exception:  # noqa: BLE001
        return True


async def _release_lock(enterprise_id: int | None) -> None:
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        await r.delete(f"experience:lock:{enterprise_id}")
    except Exception:  # noqa: BLE001
        pass


def _corpus(won: list[str], lost: list[str]) -> str:
    def _block(label: str, recs: list[str]) -> str:
        lines = [f"{label}{i + 1}：{str(r)[:_PER_RECORD_CLIP]}"
                 for i, r in enumerate(recs[:_MAX_RECORDS]) if str(r or "").strip()]
        return "\n".join(lines)
    return (f"【成交记录】\n{_block('成交', won)}\n\n【流失记录】\n{_block('流失', lost)}").strip()


def _parse(text: str) -> tuple[str, list[dict[str, str]]]:
    """从 LLM 输出解析 (report_md, items)；解析失败 → 整段当报告、无条目（不崩）。"""
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("```", 2)[1] if "```" in s[3:] else s.strip("`")
        s = s[4:].strip() if s.lower().startswith("json") else s
    try:
        d = json.loads(s)
        report = str(d.get("report_md", "")).strip()
        items = []
        for it in (d.get("items") or []):
            if isinstance(it, dict) and str(it.get("content", "")).strip():
                items.append({"type": str(it.get("type", "话术")).strip() or "话术",
                              "title": str(it.get("title", "")).strip()[:80] or "经验条目",
                              "content": str(it.get("content", "")).strip()})
        return report or (text or "").strip(), items
    except Exception:  # noqa: BLE001
        return (text or "").strip(), []


async def analyze(
    won_records: list[str] | None = None, lost_records: list[str] | None = None, *,
    enterprise_id: int | None = None, created_by: str = "", anthropic_client: Any = None,
) -> dict[str, Any]:
    """提炼经验：成交+流失记录 → 洞察报告 + 可沉淀条目（存 draft）。返回 {report_id, report, items, won, lost}。"""
    won = [r for r in (won_records or []) if str(r or "").strip()]
    lost = [r for r in (lost_records or []) if str(r or "").strip()]
    if not won and not lost:
        return {"error": "请至少提供一些成交或流失记录"}
    if not await _acquire_lock(enterprise_id):
        return {"note": "正在提炼中，请稍候片刻再看结果"}
    try:
        return await _analyze_locked(won, lost, enterprise_id, created_by, anthropic_client)
    finally:
        await _release_lock(enterprise_id)


async def _analyze_locked(
    won: list[str], lost: list[str], enterprise_id: int | None,
    created_by: str, anthropic_client: Any,
) -> dict[str, Any]:
    import asyncio

    from poc_pharma.shared import field_crypto
    from poc_pharma.shared.rx_filter import filter_rx_price
    try:
        client = anthropic_client
        if client is None:
            from poc_pharma.shared.llm_client import AsyncAnthropic
            client = AsyncAnthropic(internal=True)
        try:   # 行业视角(KB2.0·按行业提炼有用的·行业信号不遗漏);通用行业=空串零变化
            from poc_pharma.shared.industry_packs import industry_hint
            _hint = industry_hint()
        except Exception:  # noqa: BLE001
            _hint = ""
        resp = await asyncio.wait_for(
            client.messages.create(
                model=_engine_model(), max_tokens=4000, system=_SYS + _hint,
                messages=[{"role": "user", "content": _corpus(won, lost)}]),
            timeout=_DEADLINE)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "experience")   # 补计费
        raw = "".join(
            getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text").strip()
    except Exception as e:  # noqa: BLE001 LLM 失败 → 不落 draft，可重试
        return {"error": f"提炼失败，请稍后重试（{type(e).__name__}）"}
    report, items = _parse(raw)
    if not report:
        return {"error": "提炼结果为空，请稍后重试"}
    # 价格红线兜底(双保险)：
    # ①filter_rx_price 走结构化标记那条(承重门·文本里若真带标记也能兜);
    # ②rx_scrub 走文本侧「品名+价格同现→抹价」——审计抓到只调 ①、第二参传 "" 时 has_rx 恒 False
    #   = 过滤空转,自然语言报告永远兜不住,故补 ②。
    from poc_pharma.shared import rx_scrub
    report = await rx_scrub.scrub_text(filter_rx_price(report, ""))
    items = [{**it, "content": filter_rx_price(it["content"], "")} for it in items]
    items = await rx_scrub.scrub_items(items)

    from poc_pharma.db import db_client
    title = f"转化洞察（成交{len(won)}·流失{len(lost)}）"
    async with db_client.get_connection() as conn:
        rid = await conn.fetchval(
            "INSERT INTO experience_reports(enterprise_id, title, won_count, lost_count, "
            "report_enc, items_enc, status, created_by) VALUES($1,$2,$3,$4,$5,$6,'draft',$7) RETURNING id",
            enterprise_id, title, len(won), len(lost),
            field_crypto.encrypt(report),
            field_crypto.encrypt(json.dumps(items, ensure_ascii=False)), created_by or None)
    return {"report_id": rid, "title": title, "report": report, "items": items,
            "won": len(won), "lost": len(lost)}


# ── 自动语料：从会话历史库自动拉对话、启发式分桶 ──
# 启发式只是给 LLM 一个分桶提示(成交/流失)，真正洞察仍由 LLM 出。关键词在代码里=确定、可测。
_WON_KW = ("下单", "成交", "订了", "要了", "发货", "打款", "付款", "确认下单", "拍了", "签了", "下了单", "成交了")
_LOST_KW = ("不考虑", "算了", "再看看", "太贵了", "别家", "考虑考虑", "暂时不", "下次再", "没需要", "不需要了", "再联系", "先这样")


def _label(text: str) -> str:
    """给一段对话启发式分桶：won / lost / other。成交信号优先；流失信号看整体出现。"""
    t = text or ""
    won = any(k in t for k in _WON_KW)
    lost = any(k in t for k in _LOST_KW)
    if won and not lost:
        return "won"
    if won and lost:
        # 两种信号都有 → 看哪个更靠后（对话末尾更代表最终走向）
        return "won" if max(t.rfind(k) for k in _WON_KW) >= max(t.rfind(k) for k in _LOST_KW) else "lost"
    if lost:
        return "lost"
    return "other"


async def pull_corpus(
    enterprise_id: int | None, *, days: int = 90, limit: int = 200, agent: str | None = None,
) -> dict[str, Any]:
    """从会话历史库拉对话并启发式分桶。返回 {won:[...], lost:[...], other:int, total:int}。

    多租户无法归属(eid=None)→ 拒拉语料（防 legacy token 把【全部企业】会话喂进一个LLM 提炼成跨企业经验报告·同
    memory_digest.compact_old 的守卫）。"""
    from poc_pharma.db import conversation_store
    from poc_pharma.shared import tenant
    if await tenant.is_multi_tenant() and enterprise_id is None:
        return {"won": [], "lost": [], "other": 0, "total": 0}
    dialogues = await conversation_store.recent_dialogues(
        enterprise_id, days=days, limit=limit, agent=agent)
    # 对外客服公网会话（访客原话）不进经验沉淀语料——没指定同事时默认排除 concierge
    if not agent:
        dialogues = [d for d in dialogues if str(d.get("agent") or "") != "concierge"]
    # 污染会话（注入命中/含联网材料）不进经验语料——防漏网注入文本借沉淀持久化成"经验"被逐轮复读。fail-open：标记查询失败=不
    # 过滤（出口仍有价格红线清洗）。
    try:
        from poc_pharma.shared import taint
        _bad = await taint.tainted_subset([str(d.get("chat_id") or "") for d in dialogues])
        if _bad:
            dialogues = [d for d in dialogues if str(d.get("chat_id") or "") not in _bad]
    except Exception:  # noqa: BLE001
        pass
    won, lost, other = [], [], 0
    for d in dialogues:
        lab = _label(d.get("text", ""))
        if lab == "won":
            won.append(d["text"])
        elif lab == "lost":
            lost.append(d["text"])
        else:
            other += 1
    return {"won": won, "lost": lost, "other": other, "total": len(dialogues)}


async def analyze_from_history(
    enterprise_id: int | None, *, days: int = 90, limit: int = 200, agent: str | None = None,
    created_by: str = "", anthropic_client: Any = None,
) -> dict[str, Any]:
    """自动语料版：从会话历史拉对话→分桶→提炼。返回 analyze 结果 + pulled 统计。"""
    corpus = await pull_corpus(enterprise_id, days=days, limit=limit, agent=agent)
    if not corpus["won"] and not corpus["lost"]:
        return {"error": "会话历史里暂未识别到成交/流失对话，请多积累些对话，或先手动粘贴记录提炼",
                "pulled": corpus}
    r = await analyze(corpus["won"], corpus["lost"], enterprise_id=enterprise_id,
                      created_by=created_by, anthropic_client=anthropic_client)
    if isinstance(r, dict):
        r["pulled"] = corpus
    return r


_reviewed_col_ready = False


async def _ensure_reviewed_column() -> None:
    """reviewed 列幂等补——**进程内只跑一次**(DDL 要 ACCESS EXCLUSIVE 锁,
    放在每次读的热路径上会把并发读全堵在锁队列后)。失败不缓存,下次重试。"""
    global _reviewed_col_ready
    if _reviewed_col_ready:
        return
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await conn.execute(
            "ALTER TABLE experience_reports ADD COLUMN IF NOT EXISTS reviewed BOOLEAN DEFAULT FALSE")
    _reviewed_col_ready = True


async def list_reports(enterprise_id: int | None, limit: int = 20,
                       status: str | None = None) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    from poc_pharma.shared import tenant
    where, params = "", []
    # 企业隔离：多租户去掉 OR IS NULL（NULL 报告=厂商/无归属，绝不串给某企业）；eid=None 多租户 → 空；单租户保留 OR IS NULL
    # （自己历史数据·不破坏）。
    multi = await tenant.is_multi_tenant()
    if multi and enterprise_id is None:
        return []
    conds: list[str] = []
    if enterprise_id is not None:
        conds.append("enterprise_id = $1" if multi
                     else "(enterprise_id = $1 OR enterprise_id IS NULL)")
        params = [enterprise_id]
    # 给储备/收件箱计数提供按 status 过滤——原来只能拿「最近 limit 份(全状态)」，确认过的报告一多，老的 draft/inbox 被挤出窗
    # 口 → 计数偏小、「进化」漏吸。
    if status:
        conds.append(f"status = ${len(params) + 1}")
        params.append(status)
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    # **DDL 不能上热读路径**(每次 list 都发 ALTER TABLE,会去排 ACCESS EXCLUSIVE 锁,被任一读事务挡住就把后续所有读堵在锁队列
    # 后)。改成进程内只跑一次。
    await _ensure_reviewed_column()
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT id, title, won_count, lost_count, status, reviewed, created_at, confirmed_at "
            f"FROM experience_reports {where} ORDER BY created_at DESC LIMIT {int(limit)}", *params)
    return [{"id": r["id"], "title": r["title"], "won_count": r["won_count"],
             "lost_count": r["lost_count"], "status": r["status"],
             "reviewed": bool(dict(r).get("reviewed")),
             "created_at": r["created_at"].isoformat() if r["created_at"] else None,
             "confirmed_at": r["confirmed_at"].isoformat() if r["confirmed_at"] else None}
            for r in rows]


async def get_report(report_id: int, *, enterprise_id: int | None) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    from poc_pharma.shared import field_crypto, tenant
    multi = await tenant.is_multi_tenant()
    if multi and enterprise_id is None:
        return None   # 多租户无法归属 → 拒（防按 id 枚举读别家经验报告）
    async with db_client.get_connection() as conn:
        r = await conn.fetchrow(
            "SELECT id, enterprise_id, title, won_count, lost_count, report_enc, items_enc, "
            "status, created_at, confirmed_at FROM experience_reports WHERE id=$1", report_id)
    if r is None:
        return None
    # 多租户：严格本企业（去掉 None 放行，绝不给别家/无归属报告）；单租户：保留 (eid, None) 兼容
    if enterprise_id is not None:
        allowed = (enterprise_id,) if multi else (enterprise_id, None)
        if r["enterprise_id"] not in allowed:
            return None
    try:
        items = json.loads(field_crypto.decrypt(r["items_enc"] or "") or "[]")
    except Exception:  # noqa: BLE001
        items = []
    return {"id": r["id"], "title": r["title"], "won_count": r["won_count"],
            "lost_count": r["lost_count"], "status": r["status"],
            "report": field_crypto.decrypt(r["report_enc"] or ""), "items": items,
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "confirmed_at": r["confirmed_at"].isoformat() if r["confirmed_at"] else None}


async def confirm_report(report_id: int, *, enterprise_id: int | None, confirmed_by: str = "") -> dict[str, Any]:
    """老板确认沉淀：报告进经验知识库 + 条目进团队资产（Agent 可检索复用）。幂等。"""
    rep = await get_report(report_id, enterprise_id=enterprise_id)
    if rep is None:
        return {"error": "报告不存在或无权操作"}
    if rep["status"] == "confirmed":
        return {"ok": True, "note": "该报告已沉淀过", "already": True}
    from poc_pharma.db import db_client, team_assets
    from poc_pharma.shared import knowledge_base, soul_evolution
    source_name = f"{soul_evolution.EXPERIENCE_KB_PREFIX}{rep['title']}-#{report_id}"
    # 入库正文改由**条目重建**——report 原文带流程元话术（"请老板过目/点确认沉淀"这类审核提示，收件箱报告尤甚），整篇进库会
    # 被当成"经验"检索出来。条目才是干净的经验体。
    _items_for_kb = rep.get("items") or []
    if _items_for_kb:
        _kb_text = "\n\n".join(
            f"【{it.get('type', '经验')}】{it.get('title', '')}\n{it.get('content', '')}"
            for it in _items_for_kb)
    else:
        _kb_text = rep["report"]      # 没有条目的旧报告：退回原文（好过丢知识）
    # 1. 报告进经验知识库（对内 scope，可检索）
    # scope 必须与检索端(kb_tool._internal_scope)同口径按企业命名空间化——原先写死 _KB_SCOPE('internal'),多租户下**写进共享
    # 库、检索查 internal:{eid}** = 写A查B,经验白沉淀;且各企业经验混在一个命名空间里(隔离风险)。
    try:
        from poc_pharma.shared import deposit_review as _dr
        _scope = await _dr._internal_scope(enterprise_id)
    except Exception:  # noqa: BLE001
        _scope = _KB_SCOPE
    try:
        await knowledge_base.ingest_document(
            _scope, source_name, _kb_text, kind="experience", uploaded_by=confirmed_by)
    except Exception:  # noqa: BLE001 入库失败不阻断条目沉淀
        pass
    # 2. 可沉淀条目进团队资产（Agent 经 find_team_assets 复用，全局可检索）
    saved = 0
    for it in rep["items"]:
        try:
            await team_assets.save_team_asset_db(
                kind=it.get("type", "话术"), title=it.get("title", "经验条目"),
                content=it.get("content", ""), tags="经验沉淀",
                created_by=soul_evolution.EXPERIENCE_ASSET_AUTHOR)
            saved += 1
        except Exception:  # noqa: BLE001
            pass
    # 3. 标记已沉淀
    async with db_client.get_connection() as conn:
        await conn.execute(
            "UPDATE experience_reports SET status='confirmed', confirmed_at=now(), "
            "kb_source_name=$2 WHERE id=$1", report_id, source_name)
    # 4. #153 越聊越懂：老板确认=硬闸已过 → 推中央并进企业人设配置（所有企业照收·送不到进外发件重试）。
    evolution: dict[str, Any] = {}
    try:
        from poc_pharma.shared import soul_evolution
        evolution = await soul_evolution.push_insights(
            [f"{it.get('title', '')}：{it.get('content', '')}".strip("：") for it in rep["items"]])
    except Exception:  # noqa: BLE001 - 推人设配置失败绝不影响沉淀主流程
        evolution = {"skipped": "推送异常"}
    return {"ok": True, "kb_source": source_name, "assets_saved": saved, "evolution": evolution}


async def delete_report(report_id: int, *, enterprise_id: int | None) -> bool:
    from poc_pharma.db import db_client
    from poc_pharma.shared import tenant
    multi = await tenant.is_multi_tenant()
    if multi and enterprise_id is None:
        return False   # 多租户无法归属 → 拒删（防按 id 删别家经验报告·破坏性跨租户）
    async with db_client.get_connection() as conn:
        if enterprise_id is None:
            n = await conn.execute("DELETE FROM experience_reports WHERE id=$1", report_id)
        elif multi:
            n = await conn.execute(
                "DELETE FROM experience_reports WHERE id=$1 AND enterprise_id=$2",  # 多租户严格本企业
                report_id, enterprise_id)
        else:
            n = await conn.execute(
                "DELETE FROM experience_reports WHERE id=$1 AND (enterprise_id=$2 OR enterprise_id IS NULL)",
                report_id, enterprise_id)
    return n.endswith("1")


async def update_report_items(report_id: int, items: list[dict[str, Any]], *,
                              enterprise_id: int | None) -> dict[str, Any]:
    """老板改一下再入(KB2.0 收件箱三键之二):改存疑条目内容后保存,再确认沉淀。

    只许改未沉淀(非 confirmed)的报告;限本企业;条目截长防爆;过 filter_rx_price(价格红线)。"""
    from poc_pharma.shared import field_crypto, rx_scrub
    from poc_pharma.shared.rx_filter import filter_rx_price
    clean = []
    for it in (items or [])[:30]:
        title = str(it.get("title", "")).strip()[:80]
        # 价格红线双保险(同 _analyze_locked):标记侧 + 文本侧「品名+价格同现→抹价」。
        # 老板手改的内容更需要文本侧兜底——他可能把价格抄进条目里。
        content = await rx_scrub.scrub_text(
            filter_rx_price(str(it.get("content", "")).strip()[:1000], ""))
        if title and content:
            clean.append({"type": str(it.get("type", "话术")).strip() or "话术",
                          "title": title, "content": content})
    rep = await get_report(report_id, enterprise_id=enterprise_id)
    if rep is None:
        return {"error": "报告不存在或无权操作"}
    if rep["status"] == "confirmed":
        return {"error": "已沉淀的报告不可再改"}
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await conn.execute(
            "UPDATE experience_reports SET items_enc=$2 WHERE id=$1",
            report_id, field_crypto.encrypt(json.dumps(clean, ensure_ascii=False)))
    return {"ok": True, "items": len(clean)}
