"""Argus · 个人信息到期提醒 + 一键删除（D）。

三类「放久了该删」的个人信息（保存期限都是**可配置的默认值·待法务确认**）：
  resume  没录用候选人的简历：决定是「淘汰」或从没决定过、入库超过 ARGUS_RETAIN_RESUME_DAYS（默认 180 天·待法务确认）、
          姓名 / 联系方式 / 简历正文 / 原件还在；
  staff   离职（停用）员工的资料：status='disabled'、账号还没去标识（不是 deleted- 开头）、停用超过
          ARGUS_RETAIN_STAFF_DAYS（默认 365 天·待法务确认·按最后登录或建档时间算）；老板 / 服务商账号永不算；
  chat    超过保存期的聊天记录：企业没设保存期（convo_retention_days=0 = 永久）时，最后一条消息超过
          ARGUS_RETAIN_CHAT_DAYS（默认 730 天·待法务确认）的会话（设了保存期的企业由 conversation_store.purge_expired 自己删）。

检查「ret.expired」每天一次：每类有到期的 → 一条 low（只在安全值守页显示）；每月最多推一次汇总（medium·事件型自动归档）。
删除只能经老板在安全值守页点「一键删除」→ 确认卡（sys_actions_api 的确认卡 + 再验身）→ 执行 `purge()`；走现有路径：
resume → 去标识（清空姓名 / 联系方式 / 简历正文 / 原件 / 文件名，保留分数·与 resume_screener.cleanup_expired 同一张表）；
staff → account_lifecycle.execute_deletion（现有删除账户去标识）；chat → 删除会话（与 conversation_store.purge_expired
同形 SQL·消息随级联删除）；审计起同一截止时间、同一范围连带删对话中枢整段记录与前情摘要（hub_transcript）、对话里同事
生成的文件（upload_vault）、整理记忆生成的摘要。中央多租户：只看 / 只删本企业的（简历经批次表的企业号；账号、会话按企
业号）；归属不明 → 什么都不做。
"""
from __future__ import annotations

import os
import time
from typing import Any

from poc_pharma.shared import argus

KINDS = ("resume", "staff", "chat")
KIND_CN = {"resume": "没录用候选人的简历", "staff": "离职员工的资料", "chat": "超过保存期的聊天记录"}
TITLE = "有个人信息过了保存期"
SUMMARY_TITLE = "个人信息保存期提醒"
# 默认保存期（天）——**待法务确认**（不同地区法规要求不同；客户可在 .env 改）
_DEFAULTS = {"resume": 180, "staff": 365, "chat": 730}
_ENV = {"resume": "ARGUS_RETAIN_RESUME_DAYS", "staff": "ARGUS_RETAIN_STAFF_DAYS", "chat": "ARGUS_RETAIN_CHAT_DAYS"}
_SUMMARY_EVERY = 30 * 86400


def retain_days(kind: str) -> int:
    """某类的保存期（天）。写坏 / ≤0 → 默认值（待法务确认）。"""
    try:
        v = int(str(os.getenv(_ENV[kind], "")).strip() or _DEFAULTS[kind])
    except (KeyError, ValueError):
        return _DEFAULTS.get(kind, 365)
    return v if v > 0 else _DEFAULTS[kind]


async def _multi() -> bool:
    from poc_pharma.shared import tenant
    return await tenant.is_multi_tenant()


def _iso(v: Any) -> str | None:
    try:
        return v.isoformat() if v is not None else None
    except Exception:  # noqa: BLE001
        return None


# ── 每一类：查到期的（返回 ids / 条数 / 最早一条）────────────────────────────────
async def _resume_rows(conn: Any, eid: int | None, multi: bool) -> list[dict[str, Any]]:
    days = retain_days("resume")
    pii = ("(COALESCE(c.name_enc,'')<>'' OR COALESCE(c.contact_enc,'')<>'' OR COALESCE(c.resume_text_enc,'')<>'' "
           "OR c.raw_file_enc IS NOT NULL)")
    ent = ""
    args: list[Any] = [days]
    if multi:
        if eid is None:
            return []
        args.append(int(eid))
        ent = f" AND b.enterprise_id = ${len(args)}"
    base = ("SELECT c.id, c.created_at FROM resume_candidates c JOIN resume_batches b ON b.id = c.batch_id "
            f"WHERE c.created_at < now() - ($1::int || ' days')::interval AND {pii}{ent}")
    try:
        rows = await conn.fetch(base + " AND COALESCE(c.decision,'') <> 'interview' ORDER BY c.created_at LIMIT 5000",
                                *args)
    except Exception:  # noqa: BLE001 - 老库还没有「决定」这一列 = 从没决定过 → 全都算没录用
        rows = await conn.fetch(base + " ORDER BY c.created_at LIMIT 5000", *args)
    return [dict(r) for r in rows]


async def _staff_rows(conn: Any, eid: int | None, multi: bool) -> list[dict[str, Any]]:
    days = retain_days("staff")
    ent = ""
    args: list[Any] = [days]
    if multi:
        if eid is None:
            return []
        args.append(int(eid))
        ent = f" AND enterprise_id = ${len(args)}"
    # 起点 = 停用时间：账号表没有停用时间这一列，取审计里「停用员工」那一条（employee_disabled·target_user=账号号）的最后时
    # 间。审计里找不到停用记录的人宁可不算（不按最后登录 / 建档时间猜）。
    sql = ("SELECT u.user_id, a.at FROM app_users u JOIN ("
           "SELECT (fields->>'target_user')::int AS uid, max(ts) AS at FROM audit_log "
           "WHERE event='employee_disabled' AND fields->>'target_user' ~ '^[0-9]{1,9}$' GROUP BY 1) a "
           "ON a.uid = u.user_id WHERE COALESCE(u.status,'active')='disabled' "
           "AND COALESCE(u.role,'default') NOT IN ('boss','vendor') AND COALESCE(u.account,'') NOT LIKE 'deleted-%' "
           "AND a.at < now() - ($1::int || ' days')::interval")
    rows = await conn.fetch(sql + ent.replace("enterprise_id", "u.enterprise_id") + " ORDER BY 2 LIMIT 2000", *args)
    return [dict(r) for r in rows]


async def _chat_retention_set(conn: Any, eid: int | None, multi: bool) -> bool:
    """企业自己设过保存期（>0）→ 由 conversation_store.purge_expired 管，Argus 不重复提醒。"""
    try:
        if multi:
            v = await conn.fetchval("SELECT convo_retention_days FROM enterprise_settings WHERE enterprise_id=$1",
                                    int(eid) if eid is not None else -1)
        else:
            v = await conn.fetchval("SELECT MAX(convo_retention_days) FROM enterprise_settings")
        return int(v or 0) > 0
    except Exception:  # noqa: BLE001 - 没这张表 = 没设过
        return False


async def _chat_rows(conn: Any, eid: int | None, multi: bool) -> list[dict[str, Any]]:
    if multi and eid is None:
        return []
    if await _chat_retention_set(conn, eid, multi):
        return []
    from poc_pharma.shared import tenant
    args: list[Any] = [retain_days("chat")]
    flt = tenant.tenant_and(eid, args)
    rows = await conn.fetch(
        "SELECT id, last_at AS at FROM conversations WHERE last_at < now() - ($1::int || ' days')::interval"
        f"{flt} ORDER BY last_at LIMIT 20000", *args)
    return [dict(r) for r in rows]


_ROWS = {"resume": _resume_rows, "staff": _staff_rows, "chat": _chat_rows}


async def _collect(eid: int | None) -> dict[str, list[dict[str, Any]]] | None:
    """{kind: 到期的行}；库连不上 → None（判不了）。单类查失败（表不存在）→ 那类当 0 条。"""
    multi = await _multi()
    if multi and eid is None:
        return {k: [] for k in KINDS}
    try:
        from poc_pharma.db import db_client
        out: dict[str, list[dict[str, Any]]] = {}
        async with db_client.get_connection() as conn:
            for k in KINDS:
                try:
                    out[k] = await _ROWS[k](conn, eid, multi)
                except Exception:  # noqa: BLE001 - 这张表还没有（从没用过简历筛选等）
                    out[k] = []
        return out
    except Exception:  # noqa: BLE001
        return None


async def summary(eid: Any) -> dict[str, dict[str, Any]]:
    """{kind: {"count": n, "days": 保存期, "oldest": iso|None, "label": 中文名}}（给安全值守页与体检报告）。"""
    e = _eid(eid)
    rows = await _collect(e) or {k: [] for k in KINDS}
    out: dict[str, dict[str, Any]] = {}
    for k in KINDS:
        rs = rows.get(k) or []
        stamps: list[Any] = [r.get("created_at") or r.get("at") for r in rs if (r.get("created_at") or r.get("at"))]
        oldest = min(stamps) if stamps else None
        out[k] = {"count": len(rs), "days": retain_days(k), "oldest": _iso(oldest), "label": KIND_CN[k]}
    return out


def _eid(eid: Any) -> int | None:
    try:
        return int(eid) if eid is not None else None
    except (TypeError, ValueError):
        return None


# ── 检查 ──────────────────────────────────────────────────────────────────────
@argus.check("ret.expired", category="privacy", every=86400, label="个人信息到期")
async def check_expired(ctx: argus.Ctx) -> list[argus.Finding] | None:
    rows = await _collect(ctx.eid)
    if rows is None:
        return None
    found: list[argus.Finding] = []
    parts: list[str] = []
    for k in KINDS:
        n = len(rows.get(k) or [])
        if not n:
            continue
        parts.append(f"{KIND_CN[k]} {n} 条（保存期 {retain_days(k)} 天）")
        found.append(argus.Finding(
            code="ret.expired", key=f"ret.expired:{k}", severity="low", title=TITLE,
            detail=f"{KIND_CN[k]}有 {n} 条超过保存期（{retain_days(k)} 天），可以在安全值守页一键删除（删除前会让您再确认一次）。",
            params={"kind": k, "count": n, "days": retain_days(k)}))
    if parts:
        last = float(await ctx.mem_get("ret.summary_pushed", 0) or 0)
        if ctx.now - last >= _SUMMARY_EVERY:
            month = time.strftime("%Y%m", time.localtime(ctx.now))
            found.append(argus.Finding(
                code="ret.expired", key=f"ret.expired:summary:{month}", severity="medium", title=SUMMARY_TITLE,
                detail="这些个人信息已过保存期：" + "；".join(parts) + "。请到安全值守页看一眼，确认后一键删除。",
                params={"kinds": [k for k in KINDS if rows.get(k)]}, ttl=_SUMMARY_EVERY))
            await ctx.mem_set("ret.summary_pushed", ctx.now)
    return found


# ── 删除（只经确认卡调用）─────────────────────────────────────────────────────────
def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


async def _purge_resume(conn: Any, ids: list[int]) -> int:
    if not ids:
        return 0
    res = await conn.execute(
        "UPDATE resume_candidates SET name_enc = '', contact_enc = '', resume_text_enc = '', raw_file_enc = NULL, "
        "file_name = '已清除', result_json = jsonb_strip_nulls(jsonb_build_object("
        "'score', result_json->'score', 'match_level', result_json->'match_level', 'status', result_json->'status')) "
        "WHERE id = ANY($1::bigint[])", ids)   # 分数记录只留分数类字段，其余（姓名·联系方式·评语·经历要点）整体清空
    return _n(res)


async def _purge_chat(conn: Any, ids: list[int]) -> int:
    if not ids:
        return 0
    return _n(await conn.execute("DELETE FROM conversations WHERE id = ANY($1::bigint[])", ids))


async def _purge_chat_related(eid: int | None, multi: bool) -> dict[str, int]:
    """「一键删除超保存期聊天」的连带（原来只删 conversations，对话中枢的整段记录 / 前情摘要、对话里同事生成的文件、整理记忆
    生成的摘要原样留着）。同一截止时间（chat 保存期天数）、同一范围（多租户＝本企业；单租户＝本机全部·与上面删
    conversations 不分企业同口径）。每样各自 fail-soft。返回各删了多少。"""
    days = retain_days("chat")
    scope = eid if multi else None
    out = {"hub": 0, "outputs": 0, "digests": 0}
    if multi and eid is None:
        return out
    try:
        from poc_pharma.shared import hub_transcript
        out["hub"] = int(await hub_transcript.purge_expired_for(scope, days) or 0)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import upload_vault
        out["outputs"] = int(await upload_vault.purge_outputs_for(scope, days) or 0)
    except Exception:  # noqa: BLE001
        pass
    try:   # 业务视图里的渠道往来 / 对话抽出的事实 / 渠道身份按同一截止时间一起删（单租户 = 本机那家企业）
        from poc_pharma.shared import omni_link, tenant
        ent = eid if multi else await tenant.own_eid()
        if ent is not None:
            await omni_link.purge_expired_for(int(ent), days)
    except Exception:  # noqa: BLE001
        pass
    try:   # 摘要是派生数据（可重新整理）：覆盖起点早于截止时间的、没写覆盖范围的都清
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            out["digests"] = _n(await conn.execute(
                "DELETE FROM conversation_digests WHERE ($1::int IS NULL OR enterprise_id = $1) "
                "AND (covered_from IS NULL OR covered_from < now() - make_interval(days => $2))", scope, int(days)))
    except Exception:  # noqa: BLE001 - 没这张表（从没整理过）
        pass
    return out


def _n(res: Any) -> int:
    try:
        return int(str(res).split()[-1])
    except Exception:  # noqa: BLE001
        return 0


async def purge(eid: int | None, kind: str, *, by: str) -> dict[str, Any]:
    """删除 / 去标识一类到期的个人信息（只由确认卡执行）。返回 {ok, kind, count, done}。删除前后都写审计。"""
    if kind not in KINDS:
        return {"ok": False, "error": "没有这一类"}
    e = _eid(eid)
    if await _multi() and e is None:
        return {"ok": False, "error": "无法确认所属企业，什么都没删"}
    rows = (await _collect(e) or {}).get(kind) or []
    col = "user_id" if kind == "staff" else "id"
    ids = [int(r[col]) for r in rows if r.get(col) is not None]
    _audit("argus_purge_begin", kind=kind, count=len(ids), by=str(by or "")[:60], eid=e)
    done = 0
    try:
        if kind == "staff":
            from poc_pharma.shared import account_lifecycle
            for uid in ids:
                try:
                    if await account_lifecycle.execute_deletion(int(uid)):
                        done += 1
                except Exception:  # noqa: BLE001 - 一个人删失败不影响其他人
                    continue
        elif ids:
            from poc_pharma.db import db_client
            async with db_client.get_connection() as conn:
                done = await (_purge_resume(conn, ids) if kind == "resume" else _purge_chat(conn, ids))
        if kind == "chat":   # 连带：对话中枢记录 / 生成的文件 / 摘要（同截止时间·同范围）
            related = await _purge_chat_related(e, await _multi())
            _audit("argus_purge_related", kind=kind, eid=e, **related)
    except Exception as exc:  # noqa: BLE001
        _audit("argus_purge_done", kind=kind, count=done, by=str(by or "")[:60], eid=e, ok=False,
               err=type(exc).__name__)
        return {"ok": False, "kind": kind, "count": len(ids), "done": done, "error": "这次没删完，请稍后再试"}
    _audit("argus_purge_done", kind=kind, count=done, by=str(by or "")[:60], eid=e, ok=True)
    try:   # 删完马上复查一遍（页面与提醒立刻跟上）
        ctx = await argus.make_ctx(e)
        if ctx is not None:
            await argus.run_round(e, force=True, only=("ret.expired",))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "kind": kind, "count": len(ids), "done": done, "label": KIND_CN[kind]}


__all__ = ["KINDS", "KIND_CN", "check_expired", "purge", "retain_days", "summary"]
