"""会话历史库 L1。

定位：Redis 热缓存(chat_memory·L0)只为「当前这轮聊得快」，7 天就过期=只是缓存淘汰；
**真正的永久底账在这里**（Postgres，可查、可备份、内容加密、按职位可见、企业自定留存）。

写入：挂在 `chat_memory.append` 这唯一咽喉里（fire-and-forget），覆盖全部 6 个 Agent，
不改任何 Agent 的 ask 签名。任何异常都吞掉——绝不因为「存底账」拖垮给用户的回复。

会话分段：一次「会话」= (chat_id, agent) 下间隔不超过 CONVO_SESSION_GAP_HOURS 的连续对话
（早上聊一段、下午聊一段 = 两次会话，列表更好看）。

价格红线正交：入库的 user/assistant 文本已是 worker 过滤后的安全文本（assistant 经 filter_rx_price）；
本模块只搬运 + 加密 + 落库，永不碰价格逻辑。
内容列 = field_crypto 加密后的密文（配了 CONVO_ENC_KEY 则真加密，否则明文带标记+告警）。

留存 / 删除：
- 留多久 = 企业自定（enterprise_settings.convo_retention_days，0=永久不删）。
- 谁能看 = 老板全看 / 经理看本企业但看不到老板的 / 其余只看自己。「是谁的」按 user_id（网页账号）认，open_id 兜底（原
  来只认 open_id——老板没绑飞书时 operator 为空，经理就能看到老板全部对话·没绑飞书的员工反过来看不到自己的历史）。
  user_id 从可信会话号 `dash:{eid}:{uid}:…` 取，网页身份线兜底；加列前的旧行在查询里现解析会话号，不用回填。
- 删除权(PIPL) = 会话**硬删**（delete_conversation / delete_by_operator）；档案/审计脱敏在各自模块（Phase 3）。
- 删除账户连带删这个人的会话与他在渠道里说的轮次（wipe_user·account_lifecycle 调）；界面删会话连带删老底账里同一会话号
  的轮次（forget_hub_convs·chat-sync 墓碑调），删掉之后才收尾的那一轮不再落库（record_turn 查hub_conv_deleted）；覆盖
  到的摘要一并清。
"""
from __future__ import annotations

import os
from typing import Any

_GAP_HOURS = float(os.getenv("CONVO_SESSION_GAP_HOURS", "6"))
_TITLE_CLIP = 40
_CLIP = 8000   # 单条入库上限（比热缓存的 2000 大：底账要尽量留全）


def _enabled() -> bool:
    from poc_pharma.shared.feature_flags import ff
    return ff("CONVO_ARCHIVE", default=True)


async def _resolve_enterprise(conn: Any, operator: str) -> int | None:
    """operator open_id → enterprise_id（绑定了才有）。查不到/出错 → None（归未归属）。"""
    if not operator:
        return None
    try:
        row = await conn.fetchrow(
            "SELECT enterprise_id FROM app_users WHERE feishu_open_id=$1", operator)
        return row["enterprise_id"] if row else None
    except Exception:  # noqa: BLE001
        return None


def _dash_parts(chat_id: str | None) -> list[str] | None:
    """`dash:{eid}:{uid}:…`（或 Esther 转达派生的 `relay:dash:…`）拆段；不是这个形状 → None。"""
    c = chat_id or ""
    if c.startswith("relay:"):
        c = c[len("relay:"):]
    if not c.startswith("dash:"):
        return None
    return c.split(":")


def _eid_from_chat_id(chat_id: str | None) -> int | None:
    """从 Dashboard 派生的 chat_id `dash:{eid}:{uid}` 解析可信企业 ID。
    这个 chat_id 由后端从登录会话生成、前端不可伪造，故是企业归属的可信来源——
    优先于反查 operator（杜绝「未绑 open_id → enterprise_id NULL → 跨企业串」泄漏）。
    Esther 替老板转达时的 `relay:dash:…` 同样认（由服务端从老板的会话派生）。"""
    parts = _dash_parts(chat_id)
    if parts and len(parts) >= 3 and parts[1].isdigit():
        return int(parts[1])
    return None


def _uid_from_chat_id(chat_id: str | None) -> int | None:
    """同上，取第三段的账号号（`dash:{eid}:{uid}:…`）。`dash:{eid}:goal:…`/`:sys` 这类后台会话没有 → None。"""
    parts = _dash_parts(chat_id)
    if parts and len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit() and len(parts[2]) <= 18:
        return int(parts[2])
    return None


# SQL 侧「这条会话是谁的账号」：新行直接用 user_id 列；加列前的旧行按会话号现解析（同 _uid_from_chat_id）。
# 对外客服 Ann 的会话号是访客侧会话，绝不拿它认人。
_UID_SQL = ("(CASE WHEN agent = 'concierge' THEN user_id ELSE COALESCE(user_id, "
            "NULLIF(substring(chat_id from '^(?:relay:)?dash:[0-9]+:([0-9]{1,18})(?::|$)'), '')::bigint) END)")

_COLS_DONE = False


async def _ensure_cols(conn: Any) -> None:
    """懒加 user_id 列。失败不抛——查询端会因缺列走异常兜底（列表空），下次再试。"""
    global _COLS_DONE
    if _COLS_DONE:
        return
    try:
        await conn.execute("ALTER TABLE conversations ADD COLUMN IF NOT EXISTS user_id BIGINT")
        # 评估后保留普通建法（不改 CONCURRENTLY）：conversations 是「一个会话一行」（消息在chat_messages），客户机上通常几千到
        # 几万行，首次建索引是毫秒到百毫秒级的写锁；CONCURRENTLY 不能在事务里跑、失败会留下无效索引而 IF NOT EXISTS 以后永远跳
        # 过它。真遇到超大库，运维可先手工 CREATE INDEX CONCURRENTLY 同名索引，这里就直接跳过。
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conv_uid ON conversations(user_id, last_at DESC)")
        _COLS_DONE = True
    except Exception:  # noqa: BLE001
        pass


def _web_uid_ctx() -> int | None:
    try:
        from poc_pharma.shared.operator_context import get_web_uid
        w = (get_web_uid() or "").strip()
        return int(w) if w.isdigit() and len(w) <= 18 else None
    except Exception:  # noqa: BLE001
        return None


async def record_turn(agent: str, chat_id: str | None, user_text: str, assistant_text: str) -> None:
    """记一轮对话到永久底账。fire-and-forget：任何异常静默放弃，绝不影响回复。"""
    if not _enabled() or not chat_id:
        return
    u = (user_text or "").strip()
    a = (assistant_text or "").strip()
    if not u or not a:   # 空对不入库（与 chat_memory 同口径，避免半截）
        return
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import field_crypto
        from poc_pharma.shared.operator_context import get_operator
        operator = get_operator() or ""
        # 记下「这是谁的对话」的账号号——可信会话号优先，网页身份线兜底；对外客服不认会话号
        uid = (None if agent == "concierge" else _uid_from_chat_id(chat_id)) or _web_uid_ctx()
        async with db_client.get_connection() as conn:
            await _ensure_cols(conn)
            if agent != "concierge" and await _hub_conv_deleted(conn, chat_id):
                return   # 用户已在界面删掉的对话中枢会话：删之后才收尾的那一轮不再落老底账
            # 找当前会话：(chat_id, agent) 下最近一条，且间隔未超 gap → 续上；否则开新会话
            row = await conn.fetchrow(
                "SELECT id, last_at FROM conversations WHERE chat_id=$1 AND agent=$2 "
                "ORDER BY last_at DESC LIMIT 1", chat_id, agent)
            conv_id: int
            if row is not None:
                gap = await conn.fetchval(
                    "SELECT EXTRACT(EPOCH FROM (now() - $1::timestamptz))", row["last_at"])
                fresh = float(gap or 0) <= _GAP_HOURS * 3600
            else:
                fresh = False
            if row is not None and fresh:
                conv_id = row["id"]
            else:
                # 可信企业 ID 优先来自 chat_id（Dashboard 派生·不可伪造），否则反查 operator。
                # 对外客服公网面的 chat_id 是访客侧可见的会话号，绝不拿它派生企业（只按本机归属）。
                ent = None if agent == "concierge" else _eid_from_chat_id(chat_id)
                if ent is None:
                    ent = await _resolve_enterprise(conn, operator)
                if ent is None and uid is not None:   # 没绑飞书的网页账号：按账号表认企业
                    try:
                        ent = await conn.fetchval("SELECT enterprise_id FROM app_users WHERE user_id=$1", uid)
                    except Exception:  # noqa: BLE001
                        ent = None
                if _COLS_DONE:
                    conv_id = await conn.fetchval(
                        "INSERT INTO conversations(enterprise_id, chat_id, agent, operator, title, user_id) "
                        "VALUES($1,$2,$3,$4,$5,$6) RETURNING id",
                        ent, chat_id, agent, operator or None,
                        field_crypto.encrypt(u[:_TITLE_CLIP]), uid)
                else:   # 加列没成功（权限/老库）：照旧写，查询端按会话号现解析
                    conv_id = await conn.fetchval(
                        "INSERT INTO conversations(enterprise_id, chat_id, agent, operator, title) "
                        "VALUES($1,$2,$3,$4,$5) RETURNING id",
                        ent, chat_id, agent, operator or None,
                        field_crypto.encrypt(u[:_TITLE_CLIP]))
            # 两条消息 + 会话计数/时间更新（一个事务）
            async with conn.transaction():
                await conn.executemany(
                    "INSERT INTO chat_messages(conversation_id, role, content_enc, operator) "
                    "VALUES($1,$2,$3,$4)",
                    [(conv_id, "user", field_crypto.encrypt(u[:_CLIP]), operator or None),
                     (conv_id, "assistant", field_crypto.encrypt(a[:_CLIP]), operator or None)])
                await conn.execute(
                    "UPDATE conversations SET msg_count=msg_count+2, last_at=now() WHERE id=$1",
                    conv_id)
    except Exception:  # noqa: BLE001 底账写失败绝不影响主链路
        pass


def _can_see_all(role: str) -> bool:
    return role in ("boss", "vendor")


# 组织架构：**经理收窄为只看自己的聊天原文**，老板保持现状（看本企业全部）。原来经理能看本企业除老板以外所有人的会话全
# 文（「看本组」）——与「上级看不到下属和 AI 的聊天原文」冲突。现在经理与其他角色同一条路：只看自己的（账号号是自己 或
# open_id 是自己）。上级看团队只看工作元数据（team/overview）。


def _uid_int(user_id: Any) -> int | None:
    try:
        return int(user_id) if user_id is not None and str(user_id).strip() != "" else None
    except (TypeError, ValueError):
        return None


async def list_conversations(
    *, role: str, open_id: str, enterprise_id: int | None,
    days: int = 90, agent: str | None = None, limit: int = 50, offset: int = 0,
    user_id: Any = None,
) -> list[dict[str, Any]]:
    """列历史会话（按最近活跃倒序）。权限：老板/厂商看全企业；其余（含经理·4 收窄）只看自己（账号号=自己 或 operator=自己
    open_id）。标题已解密供展示，内容点进去才解密。
    """
    from poc_pharma.db import db_client
    from poc_pharma.shared import field_crypto
    uid = _uid_int(user_id)
    where = ["last_at >= now() - ($1::int || ' days')::interval"]
    params: list[Any] = [int(days)]
    if role == "vendor":
        pass   # 厂商跨企业总控，不做企业过滤
    elif role == "boss" and enterprise_id is not None:
        params.append(enterprise_id)
        where.append(f"enterprise_id = ${len(params)}")   # 老板只看本企业（去掉 NULL 放行·杜绝串企业）
    else:
        mine: list[str] = []
        if uid is not None:
            params.append(uid)
            mine.append(f"{_UID_SQL} = ${len(params)}")
        if open_id:
            params.append(open_id)
            mine.append(f"operator = ${len(params)}")
        if not mine:
            return []   # 认不出是谁（无账号号也无 open_id）→ 看不到任何（安全默认）
        where.append("(" + " OR ".join(mine) + ")")
    if agent:
        params.append(agent)
        where.append(f"agent = ${len(params)}")
    params.extend([int(limit), int(offset)])
    sql = (
        f"SELECT id, agent, operator, title, msg_count, started_at, last_at "
        f"FROM conversations WHERE {' AND '.join(where)} "
        f"ORDER BY last_at DESC LIMIT ${len(params) - 1} OFFSET ${len(params)}")
    async with db_client.get_connection() as conn:
        await _ensure_cols(conn)
        rows = await conn.fetch(sql, *params)
    return [{
        "id": r["id"], "agent": r["agent"], "operator": r["operator"],
        "title": field_crypto.decrypt(r["title"] or ""),
        "msg_count": r["msg_count"],
        "started_at": r["started_at"].isoformat() if r["started_at"] else None,
        "last_at": r["last_at"].isoformat() if r["last_at"] else None,
    } for r in rows]


async def get_conversation(
    conv_id: int, *, role: str, open_id: str, enterprise_id: int | None, user_id: Any = None,
) -> dict[str, Any] | None:
    """取一次会话的全文（解密）。无权 / 不存在 → None。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import field_crypto
    uid = _uid_int(user_id)
    async with db_client.get_connection() as conn:
        await _ensure_cols(conn)
        conv = await conn.fetchrow(
            f"SELECT id, agent, operator, enterprise_id, title, started_at, last_at, {_UID_SQL} AS owner_uid "
            "FROM conversations WHERE id=$1", conv_id)
        if conv is None:
            return None
        owner_uid = conv.get("owner_uid")
        if role == "vendor":
            pass   # 厂商跨企业总控
        elif role == "boss":
            # 老板只看本企业（按编号直取也校验归属·杜绝 IDOR 枚举串企业）
            if enterprise_id is None or conv["enterprise_id"] != enterprise_id:
                return None
        else:   # 经理（4 收窄）与普通员工只能看自己的（账号号是自己，或 open_id 是自己）
            by_uid = uid is not None and owner_uid is not None and int(owner_uid) == uid
            by_oid = bool(open_id) and conv["operator"] == open_id
            if not (by_uid or by_oid):
                return None
        msgs = await conn.fetch(
            "SELECT role, content_enc, created_at FROM chat_messages "
            "WHERE conversation_id=$1 ORDER BY id", conv_id)
    return {
        "id": conv["id"], "agent": conv["agent"], "operator": conv["operator"],
        "title": field_crypto.decrypt(conv["title"] or ""),
        "started_at": conv["started_at"].isoformat() if conv["started_at"] else None,
        "messages": [{
            "role": m["role"], "content": field_crypto.decrypt(m["content_enc"] or ""),
            "at": m["created_at"].isoformat() if m["created_at"] else None,
        } for m in msgs],
    }


# ── 批量取对话（供经验沉淀引擎自动拉语料）──
async def recent_dialogues(
    enterprise_id: int | None, *, days: int = 90, limit: int = 200, agent: str | None = None,
) -> list[dict[str, Any]]:
    """取最近的会话(成段解密)，供经验引擎自动分析。企业范围内、boss/系统级（不做按人过滤）。

    返回 [{id, agent, last_at, text}]，text = 「用户：… / AI：…」整段对话（截断防 token 爆）。
    """
    from poc_pharma.db import db_client
    from poc_pharma.shared import field_crypto
    where = ["last_at >= now() - ($1::int || ' days')::interval"]
    params: list[Any] = [int(days)]
    if enterprise_id is not None:
        params.append(enterprise_id)
        where.append(f"enterprise_id = ${len(params)}")   # 严格本企业（去 NULL 放行·经验引擎不跨企业取语料）
    if agent:
        params.append(agent)
        where.append(f"agent = ${len(params)}")
    params.append(int(limit))
    async with db_client.get_connection() as conn:
        convs = await conn.fetch(
            f"SELECT id, chat_id, agent, last_at FROM conversations WHERE {' AND '.join(where)} "
            f"ORDER BY last_at DESC LIMIT ${len(params)}", *params)
        if not convs:
            return []
        ids = [c["id"] for c in convs]
        msgs = await conn.fetch(
            "SELECT conversation_id, role, content_enc FROM chat_messages "
            "WHERE conversation_id = ANY($1::bigint[]) ORDER BY conversation_id, id", ids)
    by_conv: dict[int, list[str]] = {}
    for m in msgs:
        line = ("用户：" if m["role"] == "user" else "AI：") + field_crypto.decrypt(m["content_enc"] or "")
        by_conv.setdefault(m["conversation_id"], []).append(line)
    out = []
    for c in convs:
        text = "\n".join(by_conv.get(c["id"], []))[:2000]
        if text.strip():
            out.append({"id": c["id"], "chat_id": c["chat_id"], "agent": c["agent"],
                        "last_at": c["last_at"].isoformat() if c["last_at"] else None, "text": text})
    return out


# ── 留存设置（企业自定）──
async def get_settings(enterprise_id: int | None) -> dict[str, Any]:
    """读企业留存设置；没有则给默认（永久不删、按职位可见）。"""
    default = {"convo_retention_days": 0, "history_visibility": "role", "archive_after_days": 90}
    if enterprise_id is None:
        return default
    from poc_pharma.db import db_client
    try:
        async with db_client.get_connection() as conn:
            r = await conn.fetchrow(
                "SELECT convo_retention_days, history_visibility, archive_after_days "
                "FROM enterprise_settings WHERE enterprise_id=$1", enterprise_id)
        return dict(r) if r else default
    except Exception:  # noqa: BLE001
        return default


async def set_settings(
    enterprise_id: int, *, convo_retention_days: int | None = None,
    history_visibility: str | None = None, archive_after_days: int | None = None,
) -> dict[str, Any]:
    """老板改企业留存设置（upsert）。仅传的字段被更新。"""
    from poc_pharma.db import db_client
    cur = await get_settings(enterprise_id)
    rd = cur["convo_retention_days"] if convo_retention_days is None else max(0, int(convo_retention_days))
    vis = history_visibility or cur["history_visibility"]
    ar = cur["archive_after_days"] if archive_after_days is None else max(0, int(archive_after_days))
    async with db_client.get_connection() as conn:
        await conn.execute(
            "INSERT INTO enterprise_settings(enterprise_id, convo_retention_days, "
            "history_visibility, archive_after_days, updated_at) VALUES($1,$2,$3,$4, now()) "
            "ON CONFLICT (enterprise_id) DO UPDATE SET convo_retention_days=$2, "
            "history_visibility=$3, archive_after_days=$4, updated_at=now()",
            enterprise_id, rd, vis, ar)
    return {"convo_retention_days": rd, "history_visibility": vis, "archive_after_days": ar}


# ── 删除（PIPL·会话硬删·连派生摘要一起清=被遗忘权彻底）──
# 加固：删原文若不连「整理记忆」生成的摘要一起清，被删人信息可能残留在摘要里→PIPL 不彻底。摘要是派生数据、可随时重新生
# 成，故删除时连相关摘要一并清掉（宁可多清，安全优先）。
async def delete_conversation(conv_id: int, *, enterprise_id: int | None) -> bool:
    """硬删一次会话（CASCADE 连消息）+ 清可能含其内容的摘要。限本企业范围（防越权）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        conv = await conn.fetchrow(
            "SELECT enterprise_id, last_at FROM conversations WHERE id=$1", conv_id)
        if conv is None:
            return False
        if enterprise_id is not None and conv["enterprise_id"] not in (enterprise_id, None):
            return False   # 越权：不属于本企业
        async with conn.transaction():
            await conn.execute("DELETE FROM conversations WHERE id=$1", conv_id)
            # 清覆盖了这次会话时间点的摘要（同企业范围）——摘要可重新生成
            await conn.execute(
                "DELETE FROM conversation_digests WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                "AND covered_from <= $2 AND covered_to >= $2",
                conv["enterprise_id"], conv["last_at"])
    return True


async def delete_by_operator(open_id: str, *, enterprise_id: int | None) -> int:
    """PIPL 定向删除：硬删某人(open_id)全部会话 + 清本企业全部摘要（可能含此人·摘要可重生成）。返回删的会话数。"""
    if not open_id:
        return 0
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        async with conn.transaction():
            if enterprise_id is None:
                r = await conn.execute("DELETE FROM conversations WHERE operator=$1", open_id)
            else:
                r = await conn.execute(
                    "DELETE FROM conversations WHERE operator=$1 AND "
                    "(enterprise_id=$2 OR enterprise_id IS NULL)", open_id, enterprise_id)
            # 此人可能被归纳进该企业任一摘要 → 全清（可重新生成）
            await conn.execute(
                "DELETE FROM conversation_digests WHERE enterprise_id IS NOT DISTINCT FROM $1",
                enterprise_id)
    try:
        return int(r.split()[-1])
    except Exception:  # noqa: BLE001
        return 0


# ── 删除账户 / 界面删会话 连带老底账──
# 原来删账户只去标识账号行、删了对话中枢的新记录（hub_transcript）；这里的老底账（conversations / chat_messages /
# conversation_digests）原文全留着，老板「历史会话」照样点得开；界面删会话也只删了新记录。现在两条都连带删这里。
_HUB_CHAT_RE = "^(relay:)?dash:{e}:{u}(:|$)"


def _hub_chat_ids(eid: int, uid: int, conv: str) -> list[str]:
    """一个对话中枢会话在老底账里的会话号：本人那条 + Esther 替他转达时派生的 relay: 那条。"""
    base = f"dash:{int(eid)}:{int(uid)}:{conv}"
    return [base, "relay:" + base]


async def _hub_conv_deleted(conn: Any, chat_id: str) -> bool:
    """这个会话号是不是用户已在界面删掉的对话中枢会话（hub_conv_deleted 永久记录）。不是这种会话号 / 表还没有 → False。"""
    c = chat_id[len("relay:"):] if chat_id.startswith("relay:") else chat_id
    try:
        from poc_pharma.shared import hub_transcript
        p = hub_transcript.parse(c)
        if p is None:
            return False
        v = await conn.fetchval(
            "SELECT 1 FROM hub_conv_deleted WHERE user_id=$1 AND conv_id=$2 AND enterprise_id=$3", p[1], p[2], p[0])
        return v is not None
    except Exception:  # noqa: BLE001 - 表还没建（从没删过会话）等：当没删
        return False


async def _clear_digests(conn: Any, eid: int | None, lo: Any, hi: Any) -> None:
    """清掉时间上覆盖了被删内容的摘要（派生数据·可重新生成·宁可多清）；没写覆盖范围的摘要一并清。"""
    if lo is None or hi is None:
        return
    await conn.execute(
        "DELETE FROM conversation_digests WHERE ($1::int IS NULL OR enterprise_id IS NOT DISTINCT FROM $1) "
        "AND (covered_from IS NULL OR covered_to IS NULL OR (covered_from <= $3 AND covered_to >= $2))", eid, lo, hi)


def _span(rows: Any, lo: Any = None, hi: Any = None) -> tuple[Any, Any]:
    for r in rows or []:
        a, b = r.get("lo"), r.get("hi")
        if a is not None and (lo is None or a < lo):
            lo = a
        if b is not None and (hi is None or b > hi):
            hi = b
    return lo, hi


async def wipe_user(conn: Any, uid: int, eid: Any = None, open_id: str = "") -> int:
    """删除账户连带（account_lifecycle 在自己的事务里调；每步子事务隔离，表 / 列不存在就跳过那一步）：
      ① 这个人自己的会话整段删——账号号是他（新行看 user_id 列；老行按 `dash:{企业}:{账号}:…` 会话号现解析，
         含 Esther 替他转达的 relay:dash:…；与「历史会话」认本人同一个判法 _UID_SQL）；
      ② 飞书 / 企业微信等渠道里他说的那几轮（chat_messages.operator=他的 open_id）删掉——群里别人的轮次留着；
         只剩空壳的会话删掉；留下的会话「发起人」清空、标题（他说的第一句）清掉；
      ③ 时间上覆盖了被删内容的摘要清掉（可重新生成）。返回删掉的会话数。"""
    u = int(uid)
    e = int(eid) if eid is not None else None
    lo = hi = None
    n = 0
    scope = "($2::int IS NULL OR enterprise_id IS NULL OR enterprise_id = $2)"
    rows: Any = None
    try:
        async with conn.transaction():
            await _ensure_cols(conn)
            rows = await conn.fetch(
                f"DELETE FROM conversations WHERE {_UID_SQL} = $1 AND {scope} "
                "RETURNING started_at AS lo, last_at AS hi", u, e)
    except Exception:  # noqa: BLE001 - 老库没有 user_id 列：只按会话号认
        rows = None
    if rows is None:
        try:
            async with conn.transaction():
                rows = await conn.fetch(
                    "DELETE FROM conversations WHERE agent <> 'concierge' AND chat_id ~ $1 "
                    "AND ($2::int IS NULL OR enterprise_id IS NULL OR enterprise_id = $2) "
                    "RETURNING started_at AS lo, last_at AS hi",
                    _HUB_CHAT_RE.format(e="[0-9]+", u=u), e)
        except Exception:  # noqa: BLE001
            rows = []
    n += len(rows or [])
    lo, hi = _span(rows, lo, hi)
    oid = str(open_id or "").strip()
    if oid:
        try:
            async with conn.transaction():
                sc = "($2::int IS NULL OR c.enterprise_id IS NULL OR c.enterprise_id = $2)"
                got = await conn.fetch(
                    "WITH gone AS (DELETE FROM chat_messages m USING conversations c WHERE m.conversation_id = c.id "
                    f"AND m.operator = $1 AND {sc} RETURNING m.created_at) "
                    "SELECT min(created_at) AS lo, max(created_at) AS hi FROM gone", oid, e)
                lo, hi = _span(got, lo, hi)
                empty = await conn.fetch(
                    f"DELETE FROM conversations c WHERE c.operator = $1 AND {sc} "
                    "AND NOT EXISTS (SELECT 1 FROM chat_messages m WHERE m.conversation_id = c.id) "
                    "RETURNING started_at AS lo, last_at AS hi", oid, e)
                n += len(empty or [])
                lo, hi = _span(empty, lo, hi)
                await conn.execute(f"UPDATE conversations c SET operator = NULL, title = NULL WHERE c.operator = $1 AND {sc}",
                                   oid, e)
        except Exception:  # noqa: BLE001
            pass
    try:
        async with conn.transaction():
            await _clear_digests(conn, e, lo, hi)
    except Exception:  # noqa: BLE001
        pass
    return n


async def forget_hub_convs(eid: Any, uid: Any, items: list[tuple[str, float]]) -> int:
    """界面删会话（对话同步的删除墓碑·与 hub_transcript.forget_convs 同一份 [(会话号, 删除毫秒)]）→ 老底账里这些会话号
    （本人那条 + 转达 relay: 那条）在删除时刻之前的轮次删掉，只剩空壳的会话删掉，覆盖到的摘要清掉。
    返回删掉的消息条数；失败 → -1（调用方下次推送再试）。永不抛。"""
    try:
        if eid is None or uid is None or not items:
            return 0
        chats: list[str] = []
        cuts: list[float] = []
        for conv, ms in items:
            for c in _hub_chat_ids(int(eid), int(uid), str(conv)):
                chats.append(c)
                cuts.append(float(ms))
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            async with conn.transaction():
                got = await conn.fetchrow(
                    "WITH d AS (SELECT * FROM unnest($1::text[], $2::double precision[]) AS d(chat, ms)), "
                    "gone AS (DELETE FROM chat_messages m USING conversations c, d WHERE m.conversation_id = c.id "
                    "AND c.chat_id = d.chat AND (c.enterprise_id IS NULL OR c.enterprise_id = $3) "
                    "AND m.created_at <= to_timestamp(d.ms / 1000.0) RETURNING m.created_at) "
                    "SELECT count(*) AS n, min(created_at) AS lo, max(created_at) AS hi FROM gone",
                    chats, cuts, int(eid))
                await conn.execute(
                    "DELETE FROM conversations c WHERE c.chat_id = ANY($1::text[]) "
                    "AND (c.enterprise_id IS NULL OR c.enterprise_id = $2) "
                    "AND NOT EXISTS (SELECT 1 FROM chat_messages m WHERE m.conversation_id = c.id)", chats, int(eid))
                n = int(got["n"] or 0) if got else 0
                if n:
                    await _clear_digests(conn, int(eid), got["lo"], got["hi"])
        return n
    except Exception as exc:  # noqa: BLE001
        print(f"[conversation_store] 按会话删老底账失败(下次推送再试): {type(exc).__name__}")
        return -1


async def forget_users(pairs: list[tuple[int, Any]]) -> int:
    """补偿（account_lifecycle 每天一趟）：已去标识账号（deleted- 开头）名下还残留的老底账会话再删一遍（open_id 当时已清，
    只按账号号认）。返回删掉的会话数；失败 → 0。永不抛。"""
    n = 0
    if not pairs:
        return 0
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            for uid, eid in pairs:
                async with conn.transaction():
                    n += await wipe_user(conn, int(uid), eid)
    except Exception as exc:  # noqa: BLE001
        print(f"[conversation_store] 删除账户补偿失败(明天再试): {type(exc).__name__}")
    return n


async def purge_expired() -> int:
    """按各企业 convo_retention_days(>0) 清掉过期会话（0=永久不删，跳过）。返回删除会话数。

    定时任务每天调一次（默认所有企业 0=永久，所以默认零删除）。
    """
    from poc_pharma.db import db_client
    deleted = 0
    try:
        async with db_client.get_connection() as conn:
            ents = await conn.fetch(
                "SELECT enterprise_id, convo_retention_days FROM enterprise_settings "
                "WHERE convo_retention_days > 0")
            for e in ents:
                r = await conn.execute(
                    "DELETE FROM conversations WHERE enterprise_id=$1 AND "
                    "last_at < now() - ($2::int || ' days')::interval",
                    e["enterprise_id"], int(e["convo_retention_days"]))
                try:
                    deleted += int(r.split()[-1])
                except Exception:  # noqa: BLE001
                    pass
        # 对话中枢的整段对话记录（hub_transcript）按同一保留期一起清（连带覆盖了被删轮次的前情摘要）
        try:
            from poc_pharma.shared import hub_transcript
            for e in ents:
                await hub_transcript.purge_expired_for(int(e["enterprise_id"]), int(e["convo_retention_days"]))
        except Exception:  # noqa: BLE001
            pass
        # 对话里同事生成的文件（upload_vault·origin=output·默认 90 天）跟对话一起按企业保留期清
        try:
            from poc_pharma.shared import upload_vault
            for e in ents:
                await upload_vault.purge_outputs_for(int(e["enterprise_id"]), int(e["convo_retention_days"]))
        except Exception:  # noqa: BLE001
            pass
        # 业务视图里的渠道往来 / 对话抽出的事实 / 渠道身份按同一保留期一起删（按天删·shared/omni_link）
        try:
            from poc_pharma.shared import omni_link
            for e in ents:
                await omni_link.purge_expired_for(int(e["enterprise_id"]), int(e["convo_retention_days"]))
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass
    return deleted
