"""客户身份分级（VIP 建档）：新客 / 老客 / VIP / 流失。

按成交数据**自动判** + 人工**覆盖**(customer_profiles.loyalty 非空即锁定)。
- 自动规则：0 单=新客；最近一单超 LOST_DAYS=流失；is_vip 或 累计额≥阈值 或 单数≥阈值=VIP；否则老客。
- 人工覆盖优先（老板/Iris 可手动标某客户为 VIP/流失）。

价格红线正交：分级只用「成交次数/累计单据额/最近下单日」——`orders.total_amount` 是单据级总额、
无行项目（反推不出任何单价，见 dashboard_api 价格红线说明），不碰药品单价；对外简报更绝不带任何金额。
"""
from __future__ import annotations

import os
from typing import Any

_VIP_AMOUNT = float(os.getenv("VIP_MIN_AMOUNT_CNY", "50000"))   # 累计成交额阈值
_VIP_ORDERS = int(os.getenv("VIP_MIN_ORDERS", "5"))            # 累计成交单数阈值
_LOST_DAYS = int(os.getenv("CUSTOMER_LOST_DAYS", "180"))       # 多久没下单算流失
_LEVELS = ("新客", "老客", "VIP", "流失")


async def _agg(conn: Any, customer_id: str, eid: int | None = None) -> dict[str, Any]:
    # F3 次要缺口修补：orders 按企业圈定(单租户 tenant_and 恒空=零改动)
    from poc_pharma.shared import tenant
    params: list[Any] = [customer_id]
    tc = tenant.tenant_and(eid, params)
    row = await conn.fetchrow(
        "SELECT COUNT(*) AS cnt, COALESCE(SUM(total_amount),0) AS amount, MAX(order_date) AS last "
        f"FROM orders WHERE customer_id=$1 AND status <> 'cancelled'{tc}", *params)
    return {"orders": int(row["cnt"] or 0), "amount": float(row["amount"] or 0), "last": row["last"]}


async def derive(conn: Any, customer_id: str, *, is_vip: bool = False,
                 eid: int | None = None) -> str:
    """按成交数据自动判身份（不含人工覆盖）。"""
    a = await _agg(conn, customer_id, eid)
    if a["orders"] == 0:
        return "新客"
    days = await conn.fetchval("SELECT EXTRACT(EPOCH FROM (now() - $1::timestamptz))/86400", a["last"])
    if float(days or 0) > _LOST_DAYS:
        return "流失"
    if is_vip or a["amount"] >= _VIP_AMOUNT or a["orders"] >= _VIP_ORDERS:
        return "VIP"
    return "老客"


async def loyalty_for(customer_name: str) -> dict[str, Any]:
    """某客户的身份分级：人工覆盖优先，否则自动判。返回含成交统计(供内部 Iris·非对外)。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import operator_context, tenant
    name = (customer_name or "").strip()
    if not name:
        return {"loyalty": "", "derived": "", "override": "", "orders": 0, "amount": 0.0}
    eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    async with db_client.get_connection() as conn:
        p1: list[Any] = [name]
        tc1 = tenant.tenant_and(eid, p1)
        cust = await conn.fetchrow(
            f"SELECT customer_id, is_vip FROM customers WHERE customer_name=$1{tc1}", *p1)
        p2: list[Any] = [name]
        tc2 = tenant.tenant_and(eid, p2)
        override = await conn.fetchval(
            f"SELECT loyalty FROM customer_profiles WHERE customer_name=$1{tc2}", *p2) or ""
        if cust is None:
            return {"loyalty": override or "新客", "derived": "", "override": override,
                    "orders": 0, "amount": 0.0, "last": None}
        a = await _agg(conn, cust["customer_id"], eid)
        derived = await derive(conn, cust["customer_id"], is_vip=bool(cust["is_vip"]), eid=eid)
    return {"loyalty": override or derived, "derived": derived, "override": override,
            "orders": a["orders"], "amount": a["amount"],
            "last": a["last"].isoformat() if a["last"] else None}


async def set_loyalty(customer_name: str, loyalty: str) -> dict[str, Any]:
    """人工锁定/调整身份分级（空字符串=取消覆盖、恢复自动判）。"""
    name = (customer_name or "").strip()
    lv = (loyalty or "").strip()
    if not name:
        return {"error": "缺客户名"}
    if lv and lv not in _LEVELS:
        return {"error": f"分级须是 {'/'.join(_LEVELS)} 之一（或留空=自动判）"}
    from poc_pharma.db import customer_profile, db_client
    from poc_pharma.shared import operator_context, tenant
    eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    async with db_client.get_connection() as conn:
        await customer_profile.ensure_table(conn)
        if tenant.is_multi_tenant_sync() and eid is not None:
            # 多租户:写入打企业戳。跨租户守卫(与 customer_profile.upsert_profile 同款):唯一键仍是全局 customer_name,同名客户已归属
            # 别家 → 拒写,绝不覆盖别家的分级。
            owner = await conn.fetchval(
                "SELECT enterprise_id FROM customer_profiles WHERE customer_name=$1", name)
            if owner is not None and int(owner) != int(eid):
                try:   # 安全巡检 S3：跨企业写被拒计数
                    from poc_pharma.shared import abuse_guard
                    abuse_guard.note_nowait("tenant_deny")
                except Exception:  # noqa: BLE001
                    pass
                return {"error": "该客户名已被其他企业建档,暂不能修改其分级"}
            await conn.execute(
                "INSERT INTO customer_profiles(customer_name, loyalty, enterprise_id) VALUES($1,$2,$3) "
                "ON CONFLICT (customer_name) DO UPDATE SET loyalty=$2, updated_at=now()", name, lv, int(eid))
        else:
            await conn.execute(
                "INSERT INTO customer_profiles(customer_name, loyalty) VALUES($1,$2) "
                "ON CONFLICT (customer_name) DO UPDATE SET loyalty=$2, updated_at=now()", name, lv)
    return {"ok": True, "customer_name": name, "loyalty": lv or "(自动判)"}


def safe_brief(name: str, lo: dict[str, Any], profile: dict[str, Any] | None) -> dict[str, Any]:
    """对外(Ann)安全简报：只回身份+偏好等**非敏感**字段，**绝无金额/单数/价格/内部阶段词**。"""
    p = profile or {}
    return {
        "customer_name": name,
        "loyalty": lo.get("loyalty", ""),          # 新客/老客/VIP/流失
        "is_vip": lo.get("loyalty") == "VIP",
        "category_pref": p.get("category_pref", ""),   # 品类偏好(非敏感)
        "active_channel": p.get("active_channel", ""),
        # 故意不含：amount/orders/price/cooperation_stage/decision_*/pain_points/profile_notes
    }


# ── 对外认老客（口径已定）──────────────────────────────────────────
# 原来访客报任何公司名，Ann 都回「新客/老客/VIP/流失 + 品类偏好 + 活跃渠道」——外人挨个报名字就能把客户名单和
# VIP 分级枚举出来。现在：
#   ①只报公司名 → 一律当新客接待，不回分级 / 偏好 / 渠道；
#   ②访客**自己在对话里留下**的电话（或邮箱）与该客户档案对得上，才按老客 / VIP 接待；
#   ③同一会话核对次数有上限（默认 3 次），超了一律按新客、不再查库；
#   ④没对上、查不到公司、超次数、出错——四种情况回的东西逐字相同（不给「这家在不在册」任何信号）。
_RECOGNIZE_KEY = "kefu:recog:{sid}"
_recog_mem: dict[str, int] = {}


def _recognize_max() -> int:
    try:
        return max(0, int(os.getenv("KEFU_RECOGNIZE_MAX_PER_SESSION", "3")))
    except ValueError:
        return 3


def unverified_brief() -> dict[str, Any]:
    """没核对上时的统一回答（不带客户名回显、不带任何分级 / 偏好 / 渠道）。"""
    return {"loyalty": "新客", "is_vip": False, "verified": False,
            "note": "按新客户接待即可。需要老客户专属对接的，请客户留下在我们这里登记过的电话或邮箱以便核对。"}


def _digits(s: str) -> str:
    import re as _re
    return _re.sub(r"\D", "", s or "")


def phone_matches(given: str, on_file: str) -> bool:
    """电话是否同一个号：只比数字；去掉开头的 0 / 国家码差异（+60 12… 与 012… 视为同号）。两边都至少 7 位才比，
    只差国家码时较短的一边至少 8 位。"""
    a, b = _digits(given).lstrip("0"), _digits(on_file).lstrip("0")
    if len(a) < 7 or len(b) < 7:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 8 and long_.endswith(short) and len(long_) - len(short) <= 3


def email_matches(given: str, on_file: str) -> bool:
    g, f = (given or "").strip().lower(), (on_file or "").strip().lower()
    return bool(g) and "@" in g and g == f


def visitor_said(contact: str, texts: list[str]) -> bool:
    """这个联系方式是不是访客自己在对话里打出来的（模型不能替访客编一个号来核对）。"""
    c = (contact or "").strip()
    if not c:
        return False
    if "@" in c:
        low = c.lower()
        return any(low in (t or "").lower() for t in texts)
    d = _digits(c)
    if len(d) < 7:
        return False
    return any(d in _digits(t) or d.lstrip("0") in _digits(t) for t in texts)


async def _recognize_attempt(sid: str) -> int:
    """本会话第几次核对（计数 +1）。Redis 不通 → 进程内计数（绝不因为计不了数就放开）。"""
    key = _RECOGNIZE_KEY.format(sid=sid)
    try:
        from poc_pharma.shared import kefu_budget
        r = await kefu_budget._get_redis()
        n = int(await r.incr(key))
        if n == 1:
            await r.expire(key, 86400)
        return n
    except Exception:  # noqa: BLE001
        if len(_recog_mem) > 20_000:
            _recog_mem.clear()
        _recog_mem[key] = _recog_mem.get(key, 0) + 1
        return _recog_mem[key]


async def _contact_on_file(name: str, contact: str) -> bool:
    """该客户档案里登记的电话（或邮箱）与访客给的对得上吗（按本企业圈定·查不到/出错 → False）。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import operator_context, tenant
    eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    async with db_client.get_connection() as conn:
        p: list[Any] = [name]
        tc = tenant.tenant_and(eid, p)
        rows = await conn.fetch(f"SELECT contact_phone FROM customers WHERE customer_name=$1{tc}", *p)
        if "@" in contact:
            try:   # 标准表没有邮箱列；客户自己加了 contact_email 列才比（没有这列 → 对不上）
                p2: list[Any] = [name]
                tc2 = tenant.tenant_and(eid, p2)
                erows = await conn.fetch(f"SELECT contact_email FROM customers WHERE customer_name=$1{tc2}", *p2)
                return any(email_matches(contact, str(r["contact_email"] or "")) for r in erows)
            except Exception:  # noqa: BLE001
                return False
        return any(phone_matches(contact, str(r["contact_phone"] or "")) for r in rows)


async def recognize_external(name: str, contact: str, *, session_id: str | None,
                             visitor_texts: list[str]) -> dict[str, Any]:
    """对外（Ann）认老客的唯一入口。见上方口径；任何没核对上的情况都回 unverified_brief()。"""
    name = (name or "").strip()
    contact = (contact or "").strip()
    if not name or not contact or not session_id or not visitor_said(contact, visitor_texts):
        return unverified_brief()
    if await _recognize_attempt(str(session_id)) > _recognize_max():
        return unverified_brief()
    try:
        if not await _contact_on_file(name, contact):
            return unverified_brief()
        lo = await loyalty_for(name)
        prof = None
        try:
            from poc_pharma.db import customer_profile, db_client
            async with db_client.get_connection() as conn:
                prof = await customer_profile.get_profile(conn, name)
        except Exception:  # noqa: BLE001
            prof = None
    except Exception:  # noqa: BLE001
        return unverified_brief()
    out = safe_brief(name, lo, prof)
    out["verified"] = True
    return out


async def list_by_loyalty(limit: int = 200, *, eid: int | None = None) -> list[dict[str, Any]]:
    """按身份分级列客户（供内部名册/Dashboard）。自动判 + 覆盖合并。

    eid 显式传优先(Dashboard 端点没有 operator 上下文,必须自己带企业号);不传则回落 operator 上下文解析(Agent /ask 路径)。
    单租户下 tenant_and 恒空=零改动。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import operator_context, tenant
    if eid is None:
        eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    async with db_client.get_connection() as conn:
        p1: list[Any] = [int(limit)]
        tc1 = tenant.tenant_and(eid, p1)
        custs = await conn.fetch(
            "SELECT customer_id, customer_name, is_vip FROM customers "
            f"WHERE 1=1{tc1} ORDER BY customer_name LIMIT $1", *p1)
        p2: list[Any] = []
        tc2 = tenant.tenant_and(eid, p2)
        ovr = {r["customer_name"]: r["loyalty"]
               for r in await conn.fetch(
                   f"SELECT customer_name, loyalty FROM customer_profiles WHERE loyalty <> ''{tc2}", *p2)}
        out = []
        for c in custs:
            d = await derive(conn, c["customer_id"], is_vip=bool(c["is_vip"]), eid=eid)
            out.append({"customer_name": c["customer_name"],
                        "loyalty": ovr.get(c["customer_name"]) or d})
    return out
