"""账号最后登录 + 闲置账号提醒（全系统时间戳）。

两件事：
1. `touch_login(account)`：登录成功后刷 app_users.last_login_at（fail-soft·绝不让登录失败）。
2. `scan_idle_accounts()`：每天一次（orchestrator cron `ts_a_account_idle_scan`），找
   「ACCOUNT_IDLE_DAYS（默认 90）天没登录、非老板/非厂商、状态 active」的账号，按企业给老板通知中心
   发一条大白话提醒；每账号 ACCOUNT_IDLE_RENOTIFY_DAYS（默认 30）天内不重复（落列 idle_notified_at）。

「从未登录」怎么算（诚实口径）：本功能上线前的存量账号 last_login_at 为空只是「没记过」不是「没登过」，
不能上线第一天就把全公司都报成闲置。故以**首次扫描时刻**为基准（Redis `account_watch:since`·SET NX
一次写死）：last_login_at 为空的账号，按 GREATEST(开户时间, 基准) 起算，满 N 天没登才算闲置。
Redis 不可达 → 基准取「现在」= 本轮不报任何「从未登录」账号（宁少报不吓人）。

多租户：按 enterprise_id 分桶各通知各家老板；归属不明的行在多租户栈上跳过（fail-closed）。
ACCOUNT_IDLE_DAYS=0 → 整个扫描关闭。老板可见文案=大白话，不出现任何技术词。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Any

from poc_pharma.shared import clock

_DDL = (
    "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ",
    "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS idle_notified_at TIMESTAMPTZ",
)
_COLS_OK = False
_SINCE_KEY = "account_watch:since"
_MAX_LINES = 8          # 一条通知最多点名几个账号（其余折成「还有 N 个」）


def idle_days() -> int:
    """闲置阈值（天）。≤0=关闭扫描。"""
    try:
        return int(os.getenv("ACCOUNT_IDLE_DAYS", "90"))
    except ValueError:
        return 90


def renotify_days() -> int:
    """同一账号两次提醒的最小间隔（天）。"""
    try:
        return max(1, int(os.getenv("ACCOUNT_IDLE_RENOTIFY_DAYS", "30")))
    except ValueError:
        return 30


async def ensure_cols(conn: Any) -> bool:
    """老库幂等补列（事务外调）。成功记住；失败→False 下次再试。"""
    global _COLS_OK
    if _COLS_OK:
        return True
    try:
        for ddl in _DDL:
            await conn.execute(ddl)
        _COLS_OK = True
    except Exception as exc:  # noqa: BLE001
        print(f"[account_watch] 补列失败(本次不写登录时间): {type(exc).__name__}")
        return False
    return True


def _rows_affected(status: Any) -> int:
    try:
        return int(str(status).rsplit(" ", 1)[-1])
    except (ValueError, TypeError):
        return 0


async def touch_login(account: str) -> bool:
    """登录成功 → 刷 last_login_at。fail-soft：任何失败只打印，返回 False，绝不抛。"""
    acc = (account or "").strip()
    if not acc:
        return False
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            if not await ensure_cols(conn):
                return False
            st = await conn.execute(
                "UPDATE app_users SET last_login_at = $2 WHERE account = $1", acc, clock.now_local())
            return _rows_affected(st) > 0
    except Exception as exc:  # noqa: BLE001 - 登录主路径绝不因它失败
        print(f"[account_watch] 刷登录时间失败(忽略): {type(exc).__name__}")
        return False


async def _since() -> datetime:
    """首次扫描基准时刻（Redis SET NX 一次写死）。取不到 → 现在（本轮不报「从未登录」）。"""
    now = clock.now_local()
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.set(_SINCE_KEY, now.isoformat(), nx=True)
        raw = await r.get(_SINCE_KEY)
        if raw:
            dt = datetime.fromisoformat(str(raw))
            return dt if dt.tzinfo else dt.replace(tzinfo=clock.tz())
    except Exception:  # noqa: BLE001
        pass
    return now


def mask_account(acc: str) -> str:
    """账号脱敏给老板看：手机 139****9000；邮箱 wa***@x.com；其它只留首尾。"""
    a = (acc or "").strip()
    if not a:
        return ""
    if "@" in a:
        head, _, dom = a.partition("@")
        return f"{head[:2]}***@{dom}"
    if len(a) >= 7:
        return f"{a[:3]}****{a[-4:]}"
    return a[:1] + "***"


def _local_day(ts: Any) -> str:
    """数据库时间 → 本地日期（库里 TIMESTAMPTZ 读出来是 UTC，直接格式化会差一天）。

    带时区 → 先转应用时区（clock.tz()）再取日期；不带时区 → 按应用时区的本地时间原样取（不平移）。"""
    try:
        if getattr(ts, "tzinfo", None) is not None:
            ts = ts.astimezone(clock.tz())
        return ts.strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return str(ts)[:10]


def _line(row: dict[str, Any]) -> str:
    name = str(row.get("name") or "").strip() or "（未填姓名）"
    acc = mask_account(str(row.get("account") or ""))
    last = row.get("last_login_at")
    if last:
        return f"· {name}（{acc}）最后登录 {_local_day(last)}，{clock.ago_cn(last)}"
    created = row.get("created_at")
    opened = f"（{_local_day(created)} 开的账号）" if created else ""
    return f"· {name}（{acc}）从未登录{opened}"


def compose_notice(rows: list[dict[str, Any]], days: int) -> str:
    """一家企业的提醒正文（大白话·最多点名 _MAX_LINES 个）。"""
    head = f"有 {len(rows)} 个员工账号超过 {days} 天没登录了："
    lines = [_line(r) for r in rows[:_MAX_LINES]]
    if len(rows) > _MAX_LINES:
        lines.append(f"· …还有 {len(rows) - _MAX_LINES} 个")
    # 原来让老板「去员工管理停用」，可系统里根本没有停用按钮——现在指到真按钮
    tail = "如果已经离职，可以到「员工与权限」的团队成员里点他那一行的「停用」：账号立刻下线、不能再登录，免得闲着的账号留风险。"
    return "\n".join([head, *lines, tail])


async def find_idle(conn: Any, *, days: int, renotify: int, since: datetime) -> list[dict[str, Any]]:
    """查闲置账号行（不含 boss/vendor·只看 active·N 天内已提醒过的不重复）。"""
    now = clock.now_local()
    rows = await conn.fetch(
        """
        SELECT user_id, account, name, enterprise_id, last_login_at, created_at
        FROM app_users
        WHERE status = 'active'
          AND COALESCE(role, 'default') NOT IN ('boss', 'vendor')
          AND COALESCE(last_login_at, GREATEST(created_at, $1)) < $2
          AND (idle_notified_at IS NULL OR idle_notified_at < $3)
        ORDER BY enterprise_id NULLS LAST, COALESCE(last_login_at, created_at) ASC
        LIMIT 500
        """,
        since, now - timedelta(days=days), now - timedelta(days=renotify))
    return [dict(r) for r in rows]


async def _to_argus(eid: Any, text: str) -> bool:
    """闲置账号提醒改由 Argus（安全值守·只给老板）发——原来是 Esther 的通知。"""
    from poc_pharma.shared import argus
    if await argus.signal(eid, argus.Finding(
            "acct.idle", f"acct.idle:{clock.now_local().strftime('%Y%m%d')}", "medium", "有员工账号长期没登录",
            text.replace("\n", " ")[:580], ttl=30 * 86400)):
        return True
    from poc_pharma.shared.secretary_outbox import (
        notify_secretary,  # 收件箱写不进（缓存库不通）→ 原路
    )
    return bool(await notify_secretary(text, from_agent="Esther", eid=eid))


async def scan_idle_accounts() -> dict[str, Any]:
    """每天一次：闲置账号 → 按企业通知老板一次。全程 fail-soft，任何失败返回 {"error": 类型}。"""
    days = idle_days()
    if days <= 0:
        return {"skipped": "off"}
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant
        multi = await tenant.is_multi_tenant()
        since = await _since()
        async with db_client.get_connection() as conn:
            if not await ensure_cols(conn):
                return {"skipped": "cols"}
            rows = await find_idle(conn, days=days, renotify=renotify_days(), since=since)
            by_ent: dict[int | None, list[dict[str, Any]]] = {}
            for r in rows:
                by_ent.setdefault(r.get("enterprise_id"), []).append(r)
            notified: list[int] = []
            for eid, group in by_ent.items():
                if multi and eid is None:
                    continue   # 多租户归属不明 → 不进任何老板的通知桶（fail-closed）
                ok = await _to_argus(eid, compose_notice(group, days))
                if ok:
                    notified.extend(int(r["user_id"]) for r in group)
            if notified:
                await conn.execute(
                    "UPDATE app_users SET idle_notified_at = $1 WHERE user_id = ANY($2::int[])",
                    clock.now_local(), notified)
        return {"scanned": len(rows), "notified": len(notified), "enterprises": len(by_ent)}
    except Exception as exc:  # noqa: BLE001 - 定时任务绝不抛
        print(f"[account_watch] 闲置扫描失败(忽略): {type(exc).__name__}")
        return {"error": type(exc).__name__}
