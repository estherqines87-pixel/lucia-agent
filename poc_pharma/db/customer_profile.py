"""客户画像 — 本地权威存储（与知识库一样放本地，Agent 直接查、快且私密）。

设计（ay59）：画像键=客户名，upsert（同名即合并更新，只覆盖本次给的非空字段）。飞书「客户画像台账」是 best-effort 镜像
（给人看/编 + Dashboard 预留），权威源永远是这张本地表。

价格红线正交：本表**绝不存任何药品价格**（价格不经过画像链路）；下游做方案的回复仍过 filter_rx_price。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import get_connection

# 结构化画像字段（方案四"画像卡"，含方案二的痛点/决策心理维度）。
PROFILE_FIELDS: tuple[str, ...] = (
    "institution_type",     # 机构类型：医院/连锁药店/单体药店/诊所/经销商
    "scale_tier",           # 规模档：大/中/小
    "category_pref",        # 品类偏好：抗生素/心血管/OTC/中成药…
    "price_sensitivity",    # 价格敏感度：高/中/低
    "decision_maker",       # 决策人/对接人
    "cooperation_stage",    # 合作阶段：陌生/接触/试单/稳定/流失风险
    "pain_points",          # 核心痛点（方案二 Pain）
    "decision_psychology",  # 决策心理（方案二 Think：重质量/重价格/重账期…）
    "active_channel",       # 活跃渠道：飞书/电话/拜访
    "profile_notes",        # 自由画像备注（供 Agent 理解定制方案）
)

# 中文标签（回复/台账用）
LABELS: dict[str, str] = {
    "institution_type": "机构类型", "scale_tier": "规模档", "category_pref": "品类偏好",
    "price_sensitivity": "价格敏感度", "decision_maker": "决策人", "cooperation_stage": "合作阶段",
    "pain_points": "核心痛点", "decision_psychology": "决策心理", "active_channel": "活跃渠道",
    "profile_notes": "画像备注",
}

_DDL = (
    "CREATE TABLE IF NOT EXISTS customer_profiles (\n"
    "  customer_name       VARCHAR(120) NOT NULL,\n"
    "  institution_type    TEXT NOT NULL DEFAULT '',\n"
    "  scale_tier          TEXT NOT NULL DEFAULT '',\n"
    "  category_pref       TEXT NOT NULL DEFAULT '',\n"
    "  price_sensitivity   TEXT NOT NULL DEFAULT '',\n"
    "  decision_maker      TEXT NOT NULL DEFAULT '',\n"
    "  cooperation_stage   TEXT NOT NULL DEFAULT '',\n"
    "  pain_points         TEXT NOT NULL DEFAULT '',\n"
    "  decision_psychology TEXT NOT NULL DEFAULT '',\n"
    "  active_channel      TEXT NOT NULL DEFAULT '',\n"
    "  profile_notes       TEXT NOT NULL DEFAULT '',\n"
    "  loyalty             TEXT NOT NULL DEFAULT '',\n"  # 身份分级人工覆盖(空=按成交自动判) 新客/老客/VIP/流失
    "  updated_by          VARCHAR(80) NOT NULL DEFAULT '',\n"
    "  updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()\n"
    ");"
)


async def ensure_table(conn: Any) -> None:
    await conn.execute(_DDL)
    # 企业归因（隔离）：多租户下 A 老板绝不看到 B 的客户画像（决策人/痛点/合作阶段）。
    await conn.execute(
        "ALTER TABLE customer_profiles ADD COLUMN IF NOT EXISTS enterprise_id BIGINT")
    # 复合唯一键（F3 残差收口）：跨企业同名客户各归各行（两家都有「协和医院」互不相干）。
    # 顺序=先建复合索引再摘旧单列主键——任一时刻都有唯一约束在位；COALESCE(NULL→0) 让
    # 单租户（enterprise_id 恒 NULL）的唯一性与原「客户名即主键」逐字等价=零改动。
    await conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_customer_profiles_ent_name "
        "ON customer_profiles (COALESCE(enterprise_id, 0), customer_name)")
    await conn.execute(
        "ALTER TABLE customer_profiles DROP CONSTRAINT IF EXISTS customer_profiles_pkey")


async def get_profile(conn: Any, customer_name: str, eid: int | None = None) -> dict[str, Any] | None:
    """读一个客户的画像；无 → None。多租户下按 eid 过滤（绝不读别家同名客户画像）。"""
    name = (customer_name or "").strip()
    if not name:
        return None
    from poc_pharma.shared import tenant
    multi = await tenant.is_multi_tenant()
    if multi and eid is None:
        return None   # 多租户无法归属 → 不给（绝不读别家同名客户画像）
    if multi:
        row = await conn.fetchrow(
            "SELECT * FROM customer_profiles WHERE customer_name=$1 AND enterprise_id=$2",
            name, eid)
    else:
        row = await conn.fetchrow(
            "SELECT * FROM customer_profiles WHERE customer_name = $1", name)
    return dict(row) if row else None


async def upsert_profile(
    conn: Any, customer_name: str, fields: dict[str, Any], updated_by: str = "",
    eid: int | None = None,
) -> dict[str, Any]:
    """合并 upsert：只用本次给的非空字段覆盖,其余保留既有值。返回合并后的画像。落库即盖企业章 enterprise_id（隔离）。"""
    name = (customer_name or "").strip()
    if not name:
        return {"error": "客户名不能为空"}
    # 复合唯一键根治（F3 残差收口，取代 「同名拒写」守卫）：冲突目标=(COALESCE(enterprise_id,0), customer_name)，两家企业的
    # 同名客户各归各行、互不抢写。多租户下归属不明（eid=None）→ 拒写 fail-closed（与 get_profile 读侧对称）。
    from poc_pharma.shared import tenant as _tenant
    if await _tenant.is_multi_tenant() and eid is None:
        return {"error": "无法确认您所属的企业，本次画像未保存——请先在后台完成飞书绑定后再试"}
    existing = await get_profile(conn, name, eid=eid) or {}
    merged: dict[str, str] = {}
    for f in PROFILE_FIELDS:
        v = fields.get(f)
        v = str(v).strip() if v is not None else ""
        merged[f] = v or str(existing.get(f, "") or "")
    cols = ["customer_name", *PROFILE_FIELDS, "updated_by", "enterprise_id"]
    placeholders = ", ".join(f"${i + 1}" for i in range(len(cols)))
    updates = ", ".join(f"{f} = EXCLUDED.{f}" for f in (*PROFILE_FIELDS, "updated_by", "enterprise_id"))
    sql = (
        f"INSERT INTO customer_profiles ({', '.join(cols)}, updated_at) "
        f"VALUES ({placeholders}, now()) "
        f"ON CONFLICT (COALESCE(enterprise_id, 0), customer_name) "
        f"DO UPDATE SET {updates}, updated_at = now()"
    )
    values = [name, *(merged[f] for f in PROFILE_FIELDS), updated_by, eid]
    await conn.execute(sql, *values)
    out = {"customer_name": name, **merged, "updated_by": updated_by}
    return out


# ── 便捷包装（自开连接 + 建表）：供能力层调用；eid 从 operator 上下文派生 ──
async def _ctx_eid() -> int | None:
    """从当前 operator 上下文派生企业 eid（Agent 工具路径无显式 eid 时用）。"""
    try:
        from poc_pharma.shared import operator_context, tenant
        op = operator_context.get_operator() or ""
        return await tenant.current_eid(operator=op or None)
    except Exception:  # noqa: BLE001
        return None


async def save_profile(customer_name: str, fields: dict[str, Any], updated_by: str = "",
                       eid: int | None = None) -> dict[str, Any]:
    if eid is None:
        eid = await _ctx_eid()
    async with get_connection() as conn:
        await ensure_table(conn)
        out = await upsert_profile(conn, customer_name, fields, updated_by, eid=eid)
        # 时间戳：改档案只刷 customers.updated_at，**不刷 last_contact_at**（改档案≠联系过）。同一连接、事务外、fail-soft——画像
        # 已存成功，时间戳写不上不反噬。
        if "error" not in out:
            try:
                from poc_pharma.shared import customer_touch
                await customer_touch.touch(conn, customer_name=customer_name, eid=eid, contact=False)
            except Exception as exc:  # noqa: BLE001
                print(f"[customer_profile] 刷 updated_at 失败(忽略): {type(exc).__name__}")
        return out


async def load_profile(customer_name: str, eid: int | None = None) -> dict[str, Any] | None:
    if eid is None:
        eid = await _ctx_eid()
    async with get_connection() as conn:
        await ensure_table(conn)
        return await get_profile(conn, customer_name, eid=eid)


async def list_profiles(limit: int = 50, eid: int | None = None) -> list[dict[str, Any]]:
    """列客户画像（按最近更新倒序）——供 Dashboard 管理监控读。
    多租户下按 eid 过滤（A 绝不看 B 的客户画像）；单租户=本库全量。价格红线正交：本表无价格字段。"""
    from poc_pharma.shared import tenant
    multi = await tenant.is_multi_tenant()
    if multi and eid is None:
        return []   # 多租户无法归属 → fail-closed 空（绝不返回全部企业画像）
    async with get_connection() as conn:
        await ensure_table(conn)
        cols = ("customer_name, institution_type, scale_tier, category_pref, "
                "price_sensitivity, decision_maker, cooperation_stage, pain_points, "
                "loyalty, updated_at")
        if multi:
            rows = await conn.fetch(
                f"SELECT {cols} FROM customer_profiles WHERE enterprise_id=$2 "
                "ORDER BY updated_at DESC LIMIT $1", int(limit), int(eid))
        else:
            rows = await conn.fetch(
                f"SELECT {cols} FROM customer_profiles ORDER BY updated_at DESC LIMIT $1",
                int(limit))
    return [dict(r) for r in rows]
