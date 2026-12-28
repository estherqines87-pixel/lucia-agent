"""客户「最近联系 / 档案最近改动」时间戳（全系统时间戳）。

为什么：customers 表原来只有 created_at——老板问「这家多久没联系了」没人答得出，查漏名单也只能
按最后成交倒推。这里把两件事分开记（改档案≠联系过·两者正交）：
- last_contact_at：**只有真联系过**才刷——跟进台账写成功（record_follow_up_action）、
  拜访登记成功（schedule_customer_visit）；
- updated_at：档案改动才刷——画像更新（update_customer_profile）只刷它、不碰 last_contact_at。

铁律：
- 全程 fail-soft：时间戳写不上绝不让跟进/拜访/画像主路径失败（吞错只打印）；
- 多租户按 tenant_and 过滤（单租户返回空串=客户机 SQL 逐字节不变）；解析不出归属→AND FALSE 不写；
- 老库自愈：首次触达幂等 ADD COLUMN IF NOT EXISTS（每进程成功一次后不再跑；失败下次再试）；
- 价格红线正交：只碰两列时间，不读不写任何价格列。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.shared import clock

_DDL = (
    "ALTER TABLE customers ADD COLUMN IF NOT EXISTS last_contact_at TIMESTAMPTZ",
    "ALTER TABLE customers ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ",
)
_COLS_OK = False   # 本进程已确认两列在位（成功后不再跑 DDL）


async def ensure_cols(conn: Any) -> bool:
    """老库幂等补列。**须在事务外调**（DDL 失败会让事务进 aborted 态）。
    成功→True 并记住；失败→False（调用方退回无时间戳口径），下次再试、不永久放弃。"""
    global _COLS_OK
    if _COLS_OK:
        return True
    try:
        for ddl in _DDL:
            await conn.execute(ddl)
        _COLS_OK = True
    except Exception as exc:  # noqa: BLE001 - 无 DDL 权限/库抖 → 退回无时间戳口径
        print(f"[customer_touch] 补列失败(本次不写时间戳): {type(exc).__name__}")
        return False
    return True


async def _resolve_eid(eid: int | None) -> int | None:
    """显式 eid 优先；否则按 operator 上下文解析（与 follow_up_gaps 同口径）。"""
    if eid is not None:
        return eid
    try:
        from poc_pharma.shared import operator_context, tenant
        return await tenant.current_eid(operator=operator_context.get_operator() or None)
    except Exception:  # noqa: BLE001
        return None


def _rows_affected(status: Any) -> int:
    """asyncpg execute 返回 'UPDATE 1' → 1；解析不出 → 0。"""
    try:
        return int(str(status).rsplit(" ", 1)[-1])
    except (ValueError, TypeError):
        return 0


async def touch(conn: Any, *, customer_id: str = "", customer_name: str = "",
                eid: int | None = None, contact: bool = True) -> bool:
    """在给定连接上刷时间戳（事务外调）。contact=True 刷 last_contact_at+updated_at；False 只刷 updated_at。
    customer_id 优先（精确）；没有 ID 时按客户名精确匹配。返回是否真的更新到一行。"""
    if not await ensure_cols(conn):
        return False
    cid = (customer_id or "").strip()
    name = (customer_name or "").strip()
    params: list[Any] = []
    if cid:
        params.append(cid)
        cond = f"customer_id = ${len(params)}"
    elif name:
        params.append(name)
        cond = f"customer_name = ${len(params)}"
    else:
        return False
    from poc_pharma.shared.tenant import tenant_and
    tfrag = tenant_and(await _resolve_eid(eid), params)
    params.append(clock.now_local())
    n = len(params)
    sets = f"last_contact_at = ${n}, updated_at = ${n}" if contact else f"updated_at = ${n}"
    status = await conn.execute(f"UPDATE customers SET {sets} WHERE {cond}{tfrag}", *params)
    return _rows_affected(status) > 0


async def touch_contact(customer_name: str = "", customer_id: str = "",
                        eid: int | None = None) -> bool:
    """跟进/拜访**成功后**调：自开连接刷「最近联系」。fail-soft 永不抛。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            return await touch(conn, customer_id=customer_id, customer_name=customer_name,
                               eid=eid, contact=True)
    except Exception as exc:  # noqa: BLE001 - 时间戳是附属信息，绝不反噬主路径
        print(f"[customer_touch] 刷最近联系失败(忽略): {type(exc).__name__}")
        return False


async def touch_updated(customer_name: str = "", customer_id: str = "",
                        eid: int | None = None) -> bool:
    """档案改动后调：只刷 updated_at（改档案≠联系过）。fail-soft 永不抛。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            return await touch(conn, customer_id=customer_id, customer_name=customer_name,
                               eid=eid, contact=False)
    except Exception as exc:  # noqa: BLE001
        print(f"[customer_touch] 刷档案更新时间失败(忽略): {type(exc).__name__}")
        return False


def _as_dt(ts: Any) -> datetime | None:
    if ts is None or ts == "":
        return None
    if isinstance(ts, datetime):
        return ts
    try:
        return datetime.fromisoformat(str(ts))
    except (ValueError, TypeError):
        return None


def contact_line(ts: Any) -> str:
    """给老板看的一行人话：「最近联系：（8 天前）」/「从未记录联系」。"""
    dt = _as_dt(ts)
    if dt is None:
        return "从未记录联系"
    return f"最近联系：{dt.strftime('%Y-%m-%d')}（{clock.ago_cn(dt)}）"


def ago_or_never(ts: Any) -> str:
    """名单用短口径：「8 天前」/「今天」/「从未」。"""
    dt = _as_dt(ts)
    return clock.ago_cn(dt) if dt is not None else "从未"
