"""团队资产沉淀 — 本地权威存储。

设计（ay62）：团队用 AI 产出的好东西（报价/方案模板、推广话术、SOP、经营口径…）存成「团队资产」，**全团队共享、越攒越
多**；Agent 可直接检索复用——「Agent 可以直接找之前的模板来和员工老板说」。资产按类型(kind)分类，给老板在 Dashboard 成
体系地看。

权威源永远是这张本地表（与知识库/画像一样放本地，快且私密）。单企业私有实例 → 表全局即一家公司，
不需要 enterprise_id（与 customer_profiles 同）。

价格红线正交：本表只存团队**自己写的模板/话术/SOP 文本**，不经过价格链路；检索复用走 team_asset_tool，
那里复用 kb_tool 的「Rx 名+价同片」补口标记，出口 filter_rx_price 照样兜底——处方药仍 0 价。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import get_connection

# 资产类型（Dashboard 分类陈列用；kind 为自由文本，下面是建议值/展示顺序）
ASSET_KINDS: tuple[str, ...] = ("模板", "话术", "SOP", "方案", "经营口径", "其他")

_DDL = (
    "CREATE TABLE IF NOT EXISTS team_assets (\n"
    "  id          SERIAL PRIMARY KEY,\n"
    "  kind        VARCHAR(40)  NOT NULL DEFAULT '模板',\n"
    "  title       VARCHAR(200) NOT NULL,\n"
    "  content     TEXT         NOT NULL DEFAULT '',\n"
    "  tags        TEXT         NOT NULL DEFAULT '',\n"
    "  created_by  VARCHAR(80)  NOT NULL DEFAULT '',\n"
    "  use_count   INTEGER      NOT NULL DEFAULT 0,\n"
    "  cited_count INTEGER      NOT NULL DEFAULT 0,\n"
    "  last_used_at TIMESTAMPTZ,\n"
    "  created_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),\n"
    "  updated_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),\n"
    "  enterprise_id INTEGER\n"
    ");"
)

# 复合唯一（企业,类型,标题）：与迁移 0012 同款——全新建表路径也保证 ON CONFLICT 目标存在
_DDL_UQ = ("CREATE UNIQUE INDEX IF NOT EXISTS uq_team_assets_ent_kind_title "
           "ON team_assets (COALESCE(enterprise_id, 0), kind, title);")


_ENSURED = False          # c：DDL 每进程跑一次即可（原来每次检索都 ALTER=锁放大）
_HAS_CITED = True         # a：新列就位与否的诚实旗——加列失败回退旧查询，绝不静默全灭


async def ensure_table(conn: Any) -> None:
    global _ENSURED, _HAS_CITED
    if _ENSURED:
        return
    await conn.execute(_DDL)
    # 新列单独 try（a）：原来混在大 try 里被 except:pass 吞——ALTER 失败时SELECT 硬引用新列=每次检索 UndefinedColumn=团队资
    # 产整体静默下线且面板照常显示总数。
    try:
        await conn.execute("ALTER TABLE team_assets ADD COLUMN IF NOT EXISTS cited_count INTEGER NOT NULL DEFAULT 0")
        await conn.execute("ALTER TABLE team_assets ADD COLUMN IF NOT EXISTS last_used_at TIMESTAMPTZ")
        _HAS_CITED = True
    except Exception:  # noqa: BLE001
        _HAS_CITED = False
        print("[team_assets] 引用计数列加不上（只读库/权限？）——检索回退旧排序，功能不下线")
    try:
        await conn.execute("ALTER TABLE team_assets ADD COLUMN IF NOT EXISTS enterprise_id INTEGER")
        # 旧全局唯一 UNIQUE(kind,title) 必须在这里拆——迁移 0012 是手动跑的，OTA 升级的老库若还留着它，新判重键(企业,类型,标题)
        # 找不到冲突行会走真 INSERT → 撞旧约束UniqueViolationError=资产从此存不进。单租户历史 NULL 行顺手回填本企业（幂等）。
        await conn.execute("ALTER TABLE team_assets DROP CONSTRAINT IF EXISTS team_assets_kind_title_key")
        await conn.execute(_DDL_UQ)
        from poc_pharma.shared import tenant as _tenant
        if not await _tenant.is_multi_tenant():
            own = await _tenant.own_eid()
            if own is not None:
                await conn.execute(
                    "UPDATE team_assets SET enterprise_id=$1 WHERE enterprise_id IS NULL", own)
    except Exception:  # noqa: BLE001 迁移 0012 已处理的库这里幂等空转
        pass
    _ENSURED = True


async def save_asset(
    conn: Any, kind: str, title: str, content: str, tags: str = "", created_by: str = "",
    eid: int | None = None,
) -> dict[str, Any]:
    """存一条团队资产（同 类型+标题 即覆盖更新，避免重复堆积）。返回存好的资产。

    eid：多租户按企业归属；单租户传 None 与历史行为一致（迁移 0012 会把单租户历史行回填为本企业）。"""
    k = (kind or "模板").strip() or "模板"
    t = (title or "").strip()
    if not t:
        return {"error": "资产标题不能为空"}
    c = (content or "").strip()
    g = (tags or "").strip()
    row = await conn.fetchrow(
        "INSERT INTO team_assets (kind, title, content, tags, created_by, enterprise_id) "
        "VALUES ($1, $2, $3, $4, $5, $6) "
        "ON CONFLICT (COALESCE(enterprise_id, 0), kind, title) DO UPDATE SET "
        "  content = EXCLUDED.content, tags = EXCLUDED.tags, "
        "  created_by = EXCLUDED.created_by, updated_at = now(), "
        "  enterprise_id = COALESCE(EXCLUDED.enterprise_id, team_assets.enterprise_id) "
        "RETURNING id, kind, title, content, tags, created_by, use_count",
        k, t, c, g, (created_by or "").strip(), eid,
    )
    return dict(row) if row else {"error": "保存失败"}


async def find_assets(
    conn: Any, query: str = "", kind: str = "", limit: int = 6, eid: int | None = None
) -> list[dict[str, Any]]:
    """按关键词在 标题/内容/标签 里检索（可按类型过滤）。常用的(use_count)、新的优先。"""
    q = (query or "").strip()
    k = (kind or "").strip()
    clauses: list[str] = []
    params: list[Any] = []
    # 多租户按企业收窄（单租户 tenant_and 恒空=零改动；解析不出→AND FALSE 宁空不串）
    from poc_pharma.shared import tenant as _tenant
    _frag = _tenant.tenant_and(eid, params)
    if _frag:
        clauses.append(_frag.removeprefix(" AND "))
    if q:
        params.append(f"%{q}%")
        clauses.append(f"(title ILIKE ${len(params)} OR content ILIKE ${len(params)} OR tags ILIKE ${len(params)})")
    if k:
        params.append(k)
        clauses.append(f"kind = ${len(params)}")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(int(limit or 6), 20)))
    if _HAS_CITED:
        _cols = ("SELECT id, kind, title, content, tags, created_by, use_count, cited_count, "
                 "last_used_at, updated_at ")
        # 真被引用过的最优先（引用即使用信号），再看检索热度，最后看新旧
        _order = "ORDER BY cited_count DESC, use_count DESC, updated_at DESC"
    else:   # a：新列缺位回退旧口径——排序降级但功能在
        _cols = "SELECT id, kind, title, content, tags, created_by, use_count, updated_at "
        _order = "ORDER BY use_count DESC, updated_at DESC"
    rows = await conn.fetch(
        _cols + f"FROM team_assets{where} " + f"{_order} LIMIT ${len(params)}",
        *params,
    )
    return [dict(r) for r in rows]


async def touch_use(conn: Any, asset_id: int) -> None:
    """复用一次 → use_count +1（让常用资产自然浮到前面）。"""
    try:
        await conn.execute(
            "UPDATE team_assets SET use_count = use_count + 1, last_used_at = now() WHERE id = $1",
            int(asset_id))
    except Exception:
        pass  # 计数失败不影响复用本身


async def stats(conn: Any, recent_limit: int = 8, eid: int | None = None) -> dict[str, Any]:
    """Dashboard 用：各类型计数 + 总数 + 最近资产。多租户按企业过滤（单租户恒全量=零改动）。"""
    from poc_pharma.shared import tenant as _tenant
    p0: list[Any] = []
    f0 = _tenant.tenant_and(eid, p0)
    by = await conn.fetch(
        f"SELECT kind, COUNT(*) AS n FROM team_assets WHERE TRUE{f0} GROUP BY kind", *p0)
    total_row = await conn.fetchrow(
        f"SELECT COUNT(*) AS n, COALESCE(SUM(use_count),0) AS used FROM team_assets WHERE TRUE{f0}",
        *p0)
    p1: list[Any] = list(p0)
    p1.append(max(1, min(int(recent_limit or 8), 30)))
    recent = await conn.fetch(
        "SELECT id, kind, title, created_by, use_count, updated_at "
        f"FROM team_assets WHERE TRUE{f0} ORDER BY updated_at DESC LIMIT ${len(p1)}",
        *p1,
    )
    counts = {str(r["kind"]): int(r["n"]) for r in by}
    return {
        "total": int(total_row["n"]) if total_row else 0,
        "reused": int(total_row["used"]) if total_row else 0,
        "by_kind": [{"kind": k, "n": counts.get(k, 0)} for k in ASSET_KINDS if counts.get(k)]
                   + [{"kind": k, "n": n} for k, n in counts.items() if k not in ASSET_KINDS],
        "recent": [dict(r) for r in recent],
    }


# ── 便捷包装（自开连接 + 建表）：供工具层/端点调用 ──
async def _ctx_eid() -> int | None:
    """工具层调用归属企业：operator 上下文解析（单租户=own_eid；多租户解析不出=None→宁空不串）。"""
    from poc_pharma.shared import operator_context, tenant
    return await tenant.current_eid(operator=operator_context.get_operator() or None)


async def save_team_asset_db(kind: str, title: str, content: str, tags: str = "", created_by: str = "") -> dict[str, Any]:
    eid = await _ctx_eid()
    # F4b：多租户解析不出归属 → 拒写。原来会写进 enterprise_id=NULL 桶——read 侧fail-closed 读不到（写黑洞），且各家无归属写
    # 共享 COALESCE-0 判重桶=跨租户互相覆盖。
    from poc_pharma.shared import tenant as _tenant
    if eid is None and _tenant.is_multi_tenant_sync():
        return {"error": "无法确认本次操作归属哪家企业，资产未保存（请从应用端/飞书正常会话里发起）"}
    async with get_connection() as conn:
        await ensure_table(conn)
        return await save_asset(conn, kind, title, content, tags, created_by, eid=eid)


async def find_team_assets_db(query: str = "", kind: str = "", limit: int = 6) -> list[dict[str, Any]]:
    eid = await _ctx_eid()
    async with get_connection() as conn:
        await ensure_table(conn)
        hits = await find_assets(conn, query, kind, limit, eid=eid)
        for h in hits:
            await touch_use(conn, h["id"])  # 检索即视为复用一次
        return hits


async def asset_stats(recent_limit: int = 8, eid: int | None = None) -> dict[str, Any]:
    if eid is None:
        eid = await _ctx_eid()
    async with get_connection() as conn:
        await ensure_table(conn)
        return await stats(conn, recent_limit, eid=eid)


async def touch_cited(conn: Any, asset_id: int) -> None:
    """回答里真被引用一次 → cited_count +1（引用即使用信号，比检索计数含金量高）。"""
    try:
        await conn.execute(
            "UPDATE team_assets SET cited_count = cited_count + 1, last_used_at = now() WHERE id = $1",
            int(asset_id))
    except Exception:
        pass  # 计数失败不影响业务


async def mark_cited_db(asset_ids: list[int]) -> int:
    """批量记引用（memory_usage.flush_citations 调）。返回**真实更新行数**；失败静默 0。

    原来逐条串行 UPDATE 且尝试即计数——改一条 SQL 批量+按影响行数计。"""
    try:
        ids = [int(a) for a in asset_ids if a]
        if not ids:
            return 0
        async with get_connection() as conn:
            tag = await conn.execute(
                "UPDATE team_assets SET cited_count = cited_count + 1, last_used_at = now() "
                "WHERE id = ANY($1::int[])", ids)
        return int(str(tag).rsplit(" ", 1)[-1])   # asyncpg 返回 "UPDATE n"
    except Exception:
        return 0
