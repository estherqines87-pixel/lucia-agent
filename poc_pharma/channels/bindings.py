"""对内模式绑定：网页「绑飞书」发的同一张认领码，在 WhatsApp/Telegram/Messenger/Instagram 发「绑定 <码>」也认。

写 app_users 的各通道身份列（迁移 0015 + schema.sql 基线 + 这里运行时幂等补列三保险——迁移不自动跑）：
  whatsapp_id（wa_id=手机号）/ telegram_id（user id）/ messenger_psid（主页内唯一）/ instagram_igsid。
一个平台身份只认一个账号：先从别处解绑再绑本账号（与 bind_wecom 同构）。

身份归因：已绑 → operator=该账号的飞书 open_id（绑过才有）+ web_uid=账号 user_id，RBAC/记忆/积分按该账号；没绑 → 见
base.unbound_policy()。列名只从白名单取，绝不拼外部输入。

钉钉 / LINE / Zalo / Slack / Teams 不再往 app_users 加列，统一记在 `channel_bindings` 表（迁移 0037 + schema.sql + 这
里 ddl_guard 自愈三保险）；对外接口（lookup / bind / unbind / do_bind）不变，按通道自动走「列」或「表」两条路。平台身
份只来自平台事件里带的用户编号，绝不调通讯录接口。
"""
from __future__ import annotations

import re
from typing import Any

from poc_pharma.channels import base

COLUMNS: dict[str, str] = {"whatsapp": "whatsapp_id", "telegram": "telegram_id",
                           "messenger": "messenger_psid", "instagram": "instagram_igsid"}
# 绑定时间：WhatsApp 身份就是手机号，号码会被运营商回收转给别人——绑定满 N 天要本人重新确认，用户换号（平台系统消息）则
# 立即解除旧号绑定。Telegram / Messenger / Instagram 的 id 是平台账号、不随号码走，不设期限。
BOUND_AT: dict[str, str] = {"whatsapp": "whatsapp_bound_at", "telegram": "telegram_bound_at",
                            "messenger": "messenger_bound_at", "instagram": "instagram_bound_at"}
_MAX_DAYS_DEFAULT: dict[str, int] = {"whatsapp": 180}
_BIND_RE = re.compile(r"^(?:绑定|绑定码|bind)\s*[:：]?\s*([A-Za-z0-9]{4,12})$", re.I)
_BARE_CODE_RE = re.compile(r"^[A-Za-z0-9]{6}$")
_DDL_DONE = False
# 新增通道走表（channel_bindings）。名单 = shared/im_channels.EXTRA。
from poc_pharma.shared.im_channels import EXTRA as TABLE_CHANNELS  # noqa: E402

TABLE_DDL = """
CREATE TABLE IF NOT EXISTS channel_bindings (
    channel   VARCHAR(24)  NOT NULL,
    ext_id    VARCHAR(160) NOT NULL,
    user_id   BIGINT       NOT NULL,
    bound_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (channel, ext_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_channel_bindings_user ON channel_bindings (channel, user_id);
"""
_TABLE_DONE = False


async def ensure_table(conn: Any) -> None:
    """新增通道的绑定表（幂等·每进程一次·经 ddl_guard 排队逐句）。失败照抛给调用方（按「未绑」处理）。"""
    global _TABLE_DONE
    if _TABLE_DONE:
        return
    from poc_pharma.shared import ddl_guard
    await ddl_guard.run(conn, TABLE_DDL, label="IM 通道绑定")
    _TABLE_DONE = True
_ROLE_CN = {"boss": "老板", "manager": "经理", "sales": "销售", "ops": "运营",
            "default": "普通成员", "vendor": "厂商"}


async def ensure_columns(conn: Any) -> None:
    """老库补列（幂等·DDL 在事务外·每进程只跑一次；失败不抛，查询侧会如实落到「未绑」）。"""
    global _DDL_DONE
    if _DDL_DONE:
        return
    try:
        for col in COLUMNS.values():
            await conn.execute(f"ALTER TABLE app_users ADD COLUMN IF NOT EXISTS {col} VARCHAR(120) DEFAULT ''")
        for col in BOUND_AT.values():
            await conn.execute(f"ALTER TABLE app_users ADD COLUMN IF NOT EXISTS {col} TIMESTAMPTZ")
        _DDL_DONE = True
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 绑定列补列失败(忽略): {type(exc).__name__}")


async def lookup(channel: str, ext_id: str) -> dict[str, Any] | None:
    """平台身份 → 已绑账号（user_id/account/role/name/status/enterprise_id/feishu_open_id）。查不到/异常 → None。"""
    ext = (ext_id or "").strip()
    if channel in TABLE_CHANNELS and ext:
        return await _lookup_table(channel, ext)
    col = COLUMNS.get(channel)
    at = BOUND_AT.get(channel)
    if not col or not at or not ext:
        return None
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure_columns(conn)
            row = await conn.fetchrow(
                f"SELECT user_id, account, role, name, status, enterprise_id, feishu_open_id, {at} AS bound_at "
                f"FROM app_users WHERE {col}=$1 LIMIT 1", ext)
            if row and row["bound_at"] is None:
                # 本功能上线前就绑好的老绑定：从现在起算（不让存量员工一升级就全被要求重绑）
                await conn.execute(f"UPDATE app_users SET {at}=now() WHERE {col}=$1 AND {at} IS NULL", ext)
        return dict(row) if row else None
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 绑定查询失败(按未绑处理): {type(exc).__name__}")
        return None


async def _lookup_table(channel: str, ext: str) -> dict[str, Any] | None:
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure_table(conn)
            row = await conn.fetchrow(
                "SELECT u.user_id, u.account, u.role, u.name, u.status, u.enterprise_id, u.feishu_open_id, "
                "b.bound_at FROM channel_bindings b JOIN app_users u ON u.user_id = b.user_id "
                "WHERE b.channel=$1 AND b.ext_id=$2 LIMIT 1", channel, ext[:160])
        return dict(row) if row else None
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 绑定查询失败(按未绑处理): {type(exc).__name__}")
        return None


def max_bind_days(channel: str) -> int:
    """该通道绑定多少天后要本人重新确认（`{CH}_BIND_MAX_DAYS`·0=不设期限）。默认只有 WhatsApp 是 180 天。"""
    return max(0, base.env_int(f"{channel.upper()}_BIND_MAX_DAYS", _MAX_DAYS_DEFAULT.get(channel, 0)))


def needs_reconfirm(channel: str, user: dict[str, Any], now: Any = None) -> bool:
    """绑定是否已满期限（满了 → 先让本人重新发认领码，不派活）。没有绑定时间（老绑定刚补上）→ 不算满。"""
    days = max_bind_days(channel)
    at = user.get("bound_at") if isinstance(user, dict) else None
    if not days or at is None:
        return False
    import datetime as _dt
    try:
        cur = now or _dt.datetime.now(_dt.UTC)
        if getattr(at, "tzinfo", None) is None:
            at = at.replace(tzinfo=_dt.UTC)
        return bool((cur - at).total_seconds() > days * 86400)
    except Exception:  # noqa: BLE001 - 判不了 → 不拦（期限只是加固，不是唯一防线）
        return False


async def unbind(channel: str, ext_id: str) -> int:
    """解除该平台身份上的绑定（换号等）。返回解除的账号数；出错 → 0。"""
    ext = (ext_id or "").strip()
    if channel in TABLE_CHANNELS:
        if not ext:
            return 0
        try:
            from poc_pharma.db import db_client
            async with db_client.get_connection() as conn:
                await ensure_table(conn)
                res = await conn.execute("DELETE FROM channel_bindings WHERE channel=$1 AND ext_id=$2",
                                         channel, ext[:160])
            return int(str(res).rsplit(" ", 1)[-1]) if str(res).rsplit(" ", 1)[-1].isdigit() else 0
        except Exception as exc:  # noqa: BLE001
            print(f"[channels] 解除绑定失败(忽略): {type(exc).__name__}")
            return 0
    col = COLUMNS.get(channel)
    at = BOUND_AT.get(channel)
    if not col or not at or not ext:
        return 0
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure_columns(conn)
            res = await conn.execute(f"UPDATE app_users SET {col}='', {at}=NULL WHERE {col}=$1", ext)
        try:
            return int(str(res).rsplit(" ", 1)[-1])
        except ValueError:
            return 0
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 解除绑定失败(忽略): {type(exc).__name__}")
        return 0


async def detect_bind_code(text: str) -> str | None:
    """「绑定 <码>」显式；或整条就是 6 位有效认领码（免输「绑定」二字）。普通聊天 → None。"""
    t = (text or "").strip()
    m = _BIND_RE.match(t)
    if m:
        return m.group(1)
    if _BARE_CODE_RE.match(t):
        try:
            from poc_pharma.shared import webauth
            if await webauth.claim_code_valid(t):
                return t
        except Exception:  # noqa: BLE001
            return None
    return None


async def bind(channel: str, account: str, ext_id: str) -> dict[str, Any]:
    ext = (ext_id or "").strip()
    acc = (account or "").strip()
    if channel in TABLE_CHANNELS:
        return await _bind_table(channel, acc, ext)
    col = COLUMNS.get(channel)
    if not col or not ext:
        return {"error": "缺少平台身份"}
    at = BOUND_AT[channel]
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_columns(conn)
        async with conn.transaction():
            await conn.execute(f"UPDATE app_users SET {col}='', {at}=NULL WHERE {col}=$1 AND account<>$2", ext, acc)
            row = await conn.fetchrow(
                f"UPDATE app_users SET {col}=$1, {at}=now() WHERE account=$2 "
                "RETURNING user_id, account, role, name, status, enterprise_id", ext, acc)
    if not row:
        return {"error": "账号不存在"}
    return {"ok": True, "user": dict(row)}


async def _bind_table(channel: str, acc: str, ext: str) -> dict[str, Any]:
    """新增通道：先清掉这个平台身份在别的账号上的绑定、再清掉本账号在本通道的旧身份，然后写入（一个事务）。"""
    if not ext or len(ext) > 160:
        return {"error": "缺少平台身份"}
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_table(conn)
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT user_id, account, role, name, status, enterprise_id FROM app_users WHERE account=$1", acc)
            if not row:
                return {"error": "账号不存在"}
            await conn.execute("DELETE FROM channel_bindings WHERE channel=$1 AND (ext_id=$2 OR user_id=$3)",
                               channel, ext, int(row["user_id"]))
            await conn.execute("INSERT INTO channel_bindings (channel, ext_id, user_id, bound_at) "
                               "VALUES ($1, $2, $3, now())", channel, ext, int(row["user_id"]))
    return {"ok": True, "user": dict(row)}


async def forget_user(user_id: int) -> int:
    """删账户连带：这个人在新增通道上的全部绑定（海外四通道的列由 account_lifecycle 清空）。绝不抛。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure_table(conn)
            res = await conn.execute("DELETE FROM channel_bindings WHERE user_id=$1", int(user_id))
        tail = str(res).rsplit(" ", 1)[-1]
        return int(tail) if tail.isdigit() else 0
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 删账户连带解绑失败(忽略): {type(exc).__name__}")
        return 0


async def bound_ids(user_id: int) -> dict[str, str]:
    """这个人在新增通道上的平台身份（通道 → 编号）。给「发到所有已接入渠道」用；读不到 → 空。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure_table(conn)
            rows = await conn.fetch("SELECT channel, ext_id FROM channel_bindings WHERE user_id=$1", int(user_id))
        return {str(r["channel"]): str(r["ext_id"]) for r in rows if str(r["channel"]) in TABLE_CHANNELS}
    except Exception:  # noqa: BLE001
        return {}


async def bind_by_code(channel: str, code: str, ext_id: str) -> dict[str, Any]:
    """认领码（一次性·取到即删）→ 账号 → 绑该平台身份。"""
    from poc_pharma.shared import webauth
    account = await webauth.consume_claim_code(code)
    if not account:
        return {"error": "认领码无效或已过期，请在中控台重新获取"}
    return await bind(channel, account, ext_id)


async def do_bind(channel: str, code: str, ext_id: str) -> str:
    """执行绑定 → 给用户的回执（绝不抛）。"""
    name = base.CHANNEL_NAMES.get(channel, channel)
    try:
        r = await bind_by_code(channel, code, ext_id)
        if "error" in r:
            return f"绑定失败：{r['error']}"
        u = r["user"]
        role_cn = _ROLE_CN.get(str(u.get("role")), str(u.get("role")))
        tail = "" if u.get("status") == "active" else "（账号待审批/开通，通过后权限即生效）"
        return f"✅ 已把你的 {name} 和账号 {u.get('account')} 绑定，身份：{role_cn}{tail}"
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 绑定异常(忽略): {type(exc).__name__}")
        return "绑定出了点小问题，请稍后在中控台重新取码再试。"
