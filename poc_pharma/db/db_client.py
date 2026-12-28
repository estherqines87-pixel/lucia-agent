"""PoC PostgreSQL 异步客户端 - 共用工具

Phase 1 Step 3
所有 4 Agent capability 共用此 db client

连接管理:
    默认使用进程级共享连接池(asyncpg.Pool)，不再每次新建连接。
    - 生产/长驻进程：启动时调 init_pool()，关闭时调 close_pool()。
    - 若未显式初始化，get_connection() 会在首次使用时惰性建池
      （并发安全），旧调用方无需改动。
    - get_connection(dsn=...) 显式传 DSN 时仍走一次性直连，
      保持旧行为（测试 / 连别的库用）。
"""

from __future__ import annotations

import asyncio
import os
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, cast

import asyncpg


DEFAULT_DSN = "postgresql://poc_user:changeme@localhost:5433/poc_pharma"

# 连接池配置（可用环境变量覆盖）。按 100 人公司调高：min 2→4、max 10→20。注意总连接数 = 各进程池 × 进程数（7 个服务 ×
# 20 = 140），须 < Postgres max_connections（compose 已配 max_connections=300，留足余量）。
_POOL_MIN_SIZE = int(os.environ.get("POC_POOL_MIN_SIZE", "4"))
_POOL_MAX_SIZE = int(os.environ.get("POC_POOL_MAX_SIZE", "20"))
# 单条语句超时（秒）；设 0 表示不限制。默认 15s（鲁棒性硬化：DB 卡住更快失败兜底，PoC 数据小够用）。
_POOL_COMMAND_TIMEOUT = float(os.environ.get("POC_POOL_COMMAND_TIMEOUT", "15"))

# 进程级共享连接池
_pool: asyncpg.Pool | None = None
_pool_lock = asyncio.Lock()


def _resolve_dsn(dsn: str | None = None) -> str:
    return dsn or os.environ.get("POC_POSTGRES_DSN", DEFAULT_DSN)


async def init_pool(dsn: str | None = None) -> asyncpg.Pool:
    """显式初始化全局连接池（建议在应用启动时调用一次）。

    重复调用安全：已存在则直接返回现有池。
    """
    global _pool
    async with _pool_lock:
        if _pool is None:
            _pool = await asyncpg.create_pool(
                _resolve_dsn(dsn),
                min_size=_POOL_MIN_SIZE,
                max_size=_POOL_MAX_SIZE,
                command_timeout=_POOL_COMMAND_TIMEOUT or None,
            )
        return _pool


async def close_pool() -> None:
    """关闭全局连接池（建议在应用关闭时调用）。"""
    global _pool
    async with _pool_lock:
        if _pool is not None:
            await _pool.close()
            _pool = None


async def get_pool() -> asyncpg.Pool:
    """获取全局连接池；若未初始化则惰性建池（并发安全）。"""
    if _pool is None:
        await init_pool()
    assert _pool is not None  # 给 mypy 收窄类型
    return _pool


@asynccontextmanager
async def get_connection(dsn: str | None = None) -> AsyncIterator[asyncpg.Connection]:
    """获取异步 PostgreSQL 连接（context manager）

    - 不传 dsn（默认）：从全局连接池借连接（推荐，热路径）。
    - 传了 dsn：临时新建一条直连，不走池（测试 / 连别的库用）。

    使用:
        async with get_connection() as conn:
            row = await conn.fetchrow("SELECT * FROM products WHERE product_id = $1", "P00001")
    """
    if dsn is not None:
        conn = await asyncpg.connect(dsn)
        try:
            yield conn
        finally:
            await conn.close()
    else:
        pool = await get_pool()
        async with pool.acquire() as proxy:
            # PoolConnectionProxy 对外行为等同 Connection，统一对外类型
            yield cast("asyncpg.Connection", proxy)


async def _resolve_eid(eid: int | None) -> int | None:
    """F3 修正（真根因第二层）：eid 显式给了用它；None → 按请求上下文解析（operator contextvar → own_eid）。原来 None 直接进
    tenant_and—— 把 None 语义从「无过滤」改成「AND FALSE fail-closed」后，.so 工具层这批不传 eid 的调用在多租户栈上**
    产品/价格/客户全部查空**。单租户 current_eid=own_eid → 过滤条件恒真=行为零变化；多租户解析不出 → 仍 fail-closed。
    价格红线正交：只解析「看哪家的行」，不碰任何价格 null 逻辑（那在 price_lookup.so）。"""
    if eid is not None:
        return eid
    from poc_pharma.shared import operator_context, tenant
    # chat_id `dash:{eid}` 是后端派生的**权威归属线**且每个 Dashboard 请求都带——只靠 operator 反查时，未绑飞书的网页用户（
    # operator=open_id 恒空）仍解析不出归属。current_chat_id 由 service_base 在 /ask、/ask_stream 入口统一设置（kb_tool 既
    # 有咽喉）。
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        cid = current_chat_id.get() or None
    except Exception:  # noqa: BLE001 - 咽喉读不到不拦解析（回落 operator 线）
        cid = None
    return await tenant.current_eid(chat_id=cid, operator=operator_context.get_operator() or None)


async def fetch_product_by_id(product_id: str, eid: int | None = None) -> dict[str, Any] | None:
    """查询单个产品（按 ID）。eid：多租户按企业隔离（F3）；单租户/None→无过滤=零改动。"""
    eid = await _resolve_eid(eid)
    from poc_pharma.shared.tenant import tenant_and
    params: list[Any] = [product_id]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        row = await conn.fetchrow(
            f"SELECT * FROM products WHERE product_id = $1{tclause}", *params
        )
        return dict(row) if row else None


_NAME_SYNONYMS = {
    "维C": ["维C", "维生素C"],
    "VC": ["维C", "维生素C"],
    "维c": ["维C", "维生素C"],
    "vc": ["维C", "维生素C"],
    # 口径反转：「维生素C」也像「维C」两类都命中→触发歧义反问，不再默默直答维生素C片（覆盖 夜「维生素C 单类不反问」旧口径）。
    "维生素C": ["维C", "维生素C"],
    "维生素c": ["维C", "维生素C"],
}


def _expand_keyword(name_keyword):
    kw = (name_keyword or "").strip()
    variants = list(_NAME_SYNONYMS.get(kw, []))
    if kw not in variants:
        variants.insert(0, kw)
    seen = []
    for v in variants:
        if v and v not in seen:
            seen.append(v)
    return seen


async def fetch_products_by_name(
    name_keyword: str, limit: int = 10, eid: int | None = None,
) -> list[dict[str, Any]]:
    """搜索产品（按名称）：精确/开头优先，无命中再模糊兜底。

    避免"维生素C"误伤"维C银翘片"——先按"相等或以关键词开头"精确查，
    命中即返回；只有精确层查不到时，才退回 %关键词% 宽模糊，保证查得到。
    eid：多租户按企业隔离（F3）；单租户/None→无过滤=零改动。
    """
    eid = await _resolve_eid(eid)
    from poc_pharma.shared.tenant import tenant_and
    variants = _expand_keyword(name_keyword)
    async with get_connection() as conn:
        # 第1层：精确/开头匹配，对每个同义写法都试(相等 或 以其开头)
        conds = []
        params: list[Any] = []
        for v in variants:
            params.append(v)
            conds.append("product_name ILIKE $%d" % len(params))
            conds.append("generic_name ILIKE $%d" % len(params))
            params.append(v + "%")
            conds.append("product_name ILIKE $%d" % len(params))
            conds.append("generic_name ILIKE $%d" % len(params))
        # OR 组必须括号包住——否则租户 AND 与 OR 混算(AND 优先级高)会串到别家(F3 关键)
        or_group = "(" + " OR ".join(conds) + ")"
        tclause = tenant_and(eid, params)
        params.append(limit)
        sql = f"SELECT * FROM products WHERE {or_group}{tclause} LIMIT $%d" % len(params)
        rows = await conn.fetch(sql, *params)
        if rows:
            return [dict(r) for r in rows]
        # 第2层：兜底宽模糊（精确无命中才用，保证"怎么发都查得到"）
        p2: list[Any] = [f"%{name_keyword}%"]
        t2 = tenant_and(eid, p2)
        p2.append(limit)
        rows = await conn.fetch(
            f"SELECT * FROM products WHERE (product_name ILIKE $1 OR generic_name ILIKE $1)"
            f"{t2} LIMIT $%d" % len(p2),
            *p2,
        )
        return [dict(r) for r in rows]


# ── 价格数据模型（案·全系统时间戳批）──────────────────────────
# 原来查价 `SELECT * FROM prices WHERE product_id=$1`：不看生效日、不排序——同品录了新旧两条取到哪条看运气，提前录的下月
# 新价当天就报出去。现在三级取价（协议价 > 活动价 > 正常价）的「活动 vs 正常」在这里决，协议价仍在 price_lookup(.so) 里
# 压最前（价格红线逻辑一个字不动）。六条规则（逐条认可）：①有结束日的(活动)压没结束日的(正常价) ②几个活动叠着→起始日最
# 晚的赢 ③同日同区间两条→后录覆盖先录 ④活动提前结束=结束日改成今天 ⑤撤回=打作废标记取价跳过、自动回上一条；一条不剩→
# None（诚实说没价·绝不报过期价） ⑥活动行四格可留空=沿用正常价那一格。会员取低：活动期内 VIP 不会比活动批发价贵（老顾客
# 不能比散客贵）。
_PRICE_TIERS = ("factory_price", "wholesale_price", "retail_price", "vip_price")
_PRICE_SCHEMA_DONE = False
_PRICE_SCHEMA_RETRY_AT = 0.0   # 补列失败 60 秒内不再试（原来每次查价都重跑 25 条 DDL）

# 经营侧 JOIN prices 用的「当前正常价一行」片段（晨报/库存/经营建议）：原来直接 JOIN prices，
# 一品多行（活动+历史）会把库存价值算重；改成 LATERAL 只取一行。{p} 为 products 别名。
def sql_today() -> str:
    """SQL 里的「今天」=应用时区（#12 跨零点一天误差）：原来各处 CURRENT_DATE 是数据库时区(UTC)，
    与 Python 侧 clock 不是同一个钟，凌晨 0~8 点差一天。时区名只许字母/数字/下划线/斜杠/加减号。"""
    from poc_pharma.shared.clock import tz
    name = getattr(tz(), "key", "") or ""
    if not name or not re.fullmatch(r"[A-Za-z0-9_+\-/]{1,64}", name):
        name = "Asia/Kuala_Lumpur"
    return f"(NOW() AT TIME ZONE '{name}')::date"


CURRENT_PRICE_LATERAL = (
    "JOIN LATERAL (SELECT * FROM prices x WHERE x.product_id = {p}.product_id "
    "AND x.voided_at IS NULL AND x.effective_from <= {today} AND x.effective_to IS NULL "
    "ORDER BY x.effective_from DESC, x.price_id DESC LIMIT 1) pr ON TRUE"
)


def current_price_join(p_alias: str = "p") -> str:
    """经营侧 JOIN 片段（带应用时区的今天）。"""
    return CURRENT_PRICE_LATERAL.format(p=p_alias, today=sql_today())


async def ensure_price_schema() -> None:
    """老库自愈：价格模型新列幂等补齐（每进程一次·失败不抛=回落旧行为）。新库 schema.sql 已含。"""
    global _PRICE_SCHEMA_DONE, _PRICE_SCHEMA_RETRY_AT
    if _PRICE_SCHEMA_DONE:
        return
    import time as _t0
    if _t0.time() < _PRICE_SCHEMA_RETRY_AT:
        return
    stmts = (
        "ALTER TABLE prices ADD COLUMN IF NOT EXISTS effective_to DATE",
        "ALTER TABLE prices ADD COLUMN IF NOT EXISTS voided_at TIMESTAMPTZ",
        "ALTER TABLE prices ADD COLUMN IF NOT EXISTS changed_by VARCHAR(120) DEFAULT ''",
        "ALTER TABLE prices ADD COLUMN IF NOT EXISTS note VARCHAR(200) DEFAULT ''",
        "ALTER TABLE prices ADD COLUMN IF NOT EXISTS effective_to_time TIME",   # 活动按小时结束（#20）
        "ALTER TABLE prices ALTER COLUMN factory_price DROP NOT NULL",
        "ALTER TABLE prices ALTER COLUMN wholesale_price DROP NOT NULL",
        "ALTER TABLE prices ALTER COLUMN retail_price DROP NOT NULL",
        "CREATE INDEX IF NOT EXISTS idx_prices_effective ON prices(product_id, effective_from DESC)",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS status VARCHAR(16) DEFAULT 'on_sale'",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS off_shelf_until DATE",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW()",
        "ALTER TABLE customer_agreements ADD COLUMN IF NOT EXISTS voided_at TIMESTAMPTZ",
        "ALTER TABLE customer_agreements ADD COLUMN IF NOT EXISTS changed_by VARCHAR(120) DEFAULT ''",
        "ALTER TABLE customer_agreements ADD COLUMN IF NOT EXISTS note VARCHAR(200) DEFAULT ''",
        # 价格补充：批量导入可撤销——导入进来的价/新建的产品带批次号，撤销按批次打标记
        "ALTER TABLE prices ADD COLUMN IF NOT EXISTS import_batch_id INT",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS import_batch_id INT",
        # 价格补充 组：只追加
        "ALTER TABLE customer_agreements ADD COLUMN IF NOT EXISTS min_qty INT",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS unit VARCHAR(16) DEFAULT ''",
        "CREATE TABLE IF NOT EXISTS price_tiers ("
        "tier_id SERIAL PRIMARY KEY, product_id VARCHAR(20) NOT NULL, min_qty INT NOT NULL, "
        "price_kind VARCHAR(12) NOT NULL DEFAULT 'wholesale', price DECIMAL(10,2) NOT NULL, "
        "voided_at TIMESTAMPTZ, changed_by VARCHAR(120) DEFAULT '', note VARCHAR(200) DEFAULT '', "
        "enterprise_id INTEGER, created_at TIMESTAMPTZ DEFAULT NOW())",
        "CREATE INDEX IF NOT EXISTS idx_price_tiers_product ON price_tiers(product_id, price_kind)",
        "CREATE TABLE IF NOT EXISTS competitor_prices ("
        "id SERIAL PRIMARY KEY, product_id VARCHAR(20) NOT NULL, competitor VARCHAR(120) NOT NULL, "
        "price DECIMAL(10,2) NOT NULL, source VARCHAR(200) DEFAULT '', "
        "noted_at TIMESTAMPTZ DEFAULT NOW(), enterprise_id INTEGER)",
        "CREATE INDEX IF NOT EXISTS idx_competitor_prices_product "
        "ON competitor_prices(product_id, noted_at DESC)",
        # 价格补充（price_watch 价格日历）：明天结束/生效的价提醒过一次就写水位
        "ALTER TABLE prices ADD COLUMN IF NOT EXISTS reminded_at TIMESTAMPTZ",
    )
    try:
        async with get_connection() as conn:
            for s in stmts:
                await conn.execute(s)
        _PRICE_SCHEMA_DONE = True
    except Exception as exc:  # noqa: BLE001 - 补列失败只打日志；60 秒后再试
        import time as _t
        _PRICE_SCHEMA_RETRY_AT = _t.time() + 60.0
        print(f"[price-schema] 补列失败(60 秒后再试): {type(exc).__name__}: {exc}")


def is_off_shelf(product: dict[str, Any] | None, today: Any = None) -> bool:
    """产品是否处于「不卖」状态（临时下架未到恢复日 / 停售）。老库没 status 列=在售。

    临时下架到了恢复日=自动回到在售（读时判定·不用人盯）；stock=0 是断货不是下架。
    """
    if not product:
        return False
    status = str(product.get("status") or "on_sale")
    if status == "discontinued":
        return True
    if status == "off_shelf":
        until = product.get("off_shelf_until")
        if until is None:
            return True
        if today is None:
            from poc_pharma.shared.clock import now_local
            today = now_local().date()
        return until > today   # 恢复日当天起在售（文案「{日期} 起自动恢复」原来晚一天）
    return False


def _promo_live(r: dict[str, Any], today: Any, now_time: Any) -> bool:
    """活动行今天还在不在：结束日=今天且填了结束时间 → 过了那个点就不在（#20 小时级）。"""
    to = r.get("effective_to")
    if to is None:
        return True
    if to > today:
        return True
    if to < today:
        return False
    t = r.get("effective_to_time")
    return not (t is not None and now_time is not None and now_time > t)


def pick_effective_price(rows: list[dict[str, Any]], today: Any,
                         now_time: Any = None) -> dict[str, Any] | None:
    """纯函数：从一个产品的全部价格行里按六条规则挑出「今天该用的一行」（合并后）。

    rows 任意顺序；today 为 date；now_time（可选·time）给「活动到晚 8 点」这种按小时结束用。
    返回 dict 带 price_source('normal'|'promo')、promo_until、original_*（活动期内的正常价=
    「原价」只能用它·#42 促销宣传原价必须真实）。单测用逐天表锁死；查价/报价/合同全走它。
    """
    live = [r for r in rows
            if r.get("voided_at") is None
            and r.get("effective_from") is not None and r["effective_from"] <= today
            and _promo_live(r, today, now_time)]
    def _key(r: dict[str, Any]) -> tuple[Any, int]:
        return (r["effective_from"], int(r.get("price_id") or 0))   # 起始日最晚→后录→赢
    normals = sorted((r for r in live if r.get("effective_to") is None), key=_key, reverse=True)
    promos = sorted((r for r in live if r.get("effective_to") is not None), key=_key, reverse=True)
    base = dict(normals[0]) if normals else None
    promo = promos[0] if promos else None
    if base is None and promo is None:
        return None
    if base is None:                       # 只有活动行（没录过正常价）：四格齐才能当底
        if any(promo.get(t) is None for t in _PRICE_TIERS[:3]):   # type: ignore[union-attr]
            return None
        base = dict(promo)                 # type: ignore[arg-type]
        promo = None
    base["price_source"] = "normal"
    base["promo_until"] = None
    base["original_wholesale"] = None
    base["original_retail"] = None
    if promo is not None:
        base["original_wholesale"] = base.get("wholesale_price")   # 活动前的真实正常价（#42）
        base["original_retail"] = base.get("retail_price")
        for t in _PRICE_TIERS:             # 活动行留空的格沿用正常价（规则⑥）
            if promo.get(t) is not None:
                base[t] = promo[t]
        base["price_source"] = "promo"
        base["promo_until"] = promo.get("effective_to")
        base["promo_until_time"] = promo.get("effective_to_time")
        base["price_id"] = promo.get("price_id")
        # 会员取低：活动期内 VIP 不比活动批发价贵（VIP 的基础档在 price_lookup 里即批发）
        vip, who = base.get("vip_price"), base.get("wholesale_price")
        if vip is not None and who is not None and who < vip:
            base["vip_price"] = who
    if any(base.get(t) is None for t in _PRICE_TIERS[:3]):   # 正常价行三格缺=数据坏·宁可无价
        return None
    return base


async def fetch_price_by_product(product_id: str, eid: int | None = None) -> dict[str, Any] | None:
    """查询产品 4 级价格（今天该用的那一行·见 pick_effective_price）。eid：多租户按企业隔离（F3）。

    返回形状与原来一致（factory/wholesale/retail/vip 四格 + 原列），多出 price_source/promo_until；
    没有任何今天有效的价 → None（上层回「产品价格不存在」=诚实说没价，绝不报过期价）。
    """
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    from poc_pharma.shared.clock import now_local
    from poc_pharma.shared.tenant import tenant_and
    params: list[Any] = [product_id]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT * FROM prices WHERE product_id = $1{tclause}", *params
        )
    _n = now_local()
    return pick_effective_price([dict(r) for r in rows], _n.date(), _n.time().replace(tzinfo=None))


async def fetch_customer_by_id(customer_id: str, eid: int | None = None) -> dict[str, Any] | None:
    """查询客户。eid：多租户按企业隔离（F3）；单租户/None→零改动。"""
    eid = await _resolve_eid(eid)
    from poc_pharma.shared.tenant import tenant_and
    params: list[Any] = [customer_id]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        row = await conn.fetchrow(
            f"SELECT * FROM customers WHERE customer_id = $1{tclause}", *params
        )
        return dict(row) if row else None


async def fetch_vip_price(
    customer_id: str, product_id: str, eid: int | None = None,
) -> float | None:
    """查询 VIP 客户的协议价。eid：多租户按企业隔离（F3）；单租户/None→零改动。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    from poc_pharma.shared.tenant import tenant_and
    params: list[Any] = [customer_id, product_id]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        # 临时改协议价=插一条更窄区间（旧协议不动）→ 起始日最晚/后录的赢；作废的跳过。
        _today = sql_today()   # #12：与取价同一个钟（应用时区），不再用数据库 UTC 的 CURRENT_DATE
        result = await conn.fetchval(
            "SELECT agreed_price FROM customer_agreements "
            "WHERE customer_id = $1 AND product_id = $2 "
            f"  AND valid_from <= {_today} "
            f"  AND (valid_until IS NULL OR valid_until >= {_today})"
            f"  AND voided_at IS NULL{tclause} "
            "ORDER BY valid_from DESC, agreement_id DESC LIMIT 1",
            *params,
        )
        return float(result) if result is not None else None


async def resolve_customer_ref(ref: str, eid: int | None = None
                               ) -> tuple[dict[str, Any] | None, str]:
    """客户引用统一解析：ID 精确 → 名字唯一命中 → (None, 人话原因)。

    给 合同/组合方案/营销PPT/话术 等「老客户才有意义」的能力用——工具描述承诺了
    「客户 ID 或客户名」，实现必须跟上，否则 AI 只能自相矛盾地再要 ID。
    返回 (客户行, "") 或 (None, 追问用的原因文案)。"""
    r = (ref or "").strip()
    if not r:
        return None, "客户名或客户 ID 不能为空"
    row = await fetch_customer_by_id(r, eid=eid)
    if row:
        return row, ""
    import re as _re
    if _re.fullmatch(r"[Cc]\d{3,}", r):
        return None, f"客户编号 {r} 不存在——请核对编号或直接给客户名"
    cands = await fetch_customers_by_name(r, limit=5, eid=eid)
    exact = [c for c in cands if c.get("customer_name") == r]
    if len(exact) == 1 or (not exact and len(cands) == 1):
        return (exact[0] if exact else cands[0]), ""
    if len(cands) > 1:
        names = "、".join(str(c.get("customer_name")) for c in cands)
        return None, f"「{r}」匹配到多家客户：{names}——请确认是哪一家"
    return None, (f"没找到客户「{r}」——若是全新客户，请先让客户管家 Iris 建档，"
                  "或先用报价单（支持新客户按标准价直接出）")


async def fetch_customers_by_name(name: str, limit: int = 5,
                                  eid: int | None = None) -> list[dict[str, Any]]:
    """按客户名取候选列表（歧义要摆出来让 AI 追问，绝不静默挑一家）。

    精确命中排最前；其余模糊命中按名字排序。eid：多租户按企业隔离；单租户/None→零改动。"""
    from poc_pharma.shared.tenant import tenant_and
    eid = await _resolve_eid(eid)
    nm = (name or "").strip()
    if not nm:
        return []
    async with get_connection() as conn:
        p1: list[Any] = [f"%{nm}%", nm]
        f1 = tenant_and(eid, p1)
        rows = await conn.fetch(
            "SELECT * FROM customers WHERE customer_name ILIKE $1"
            f"{f1} ORDER BY (customer_name = $2) DESC, customer_name "
            f"LIMIT {max(1, min(int(limit or 5), 10))}", *p1)
    return [dict(r) for r in rows]


async def fetch_customer_by_name(name: str, eid: int | None = None) -> dict[str, Any] | None:
    """按客户名查客户（报价单支持"说名字就行"）。精确优先，其次唯一模糊命中。

    模糊命中多于 1 家 → 返回 None（宁可让 AI 追问，绝不猜错客户挂错协议价）。
    eid：多租户按企业隔离；单租户/None→零改动。
    """
    eid = await _resolve_eid(eid)
    from poc_pharma.shared.tenant import tenant_and
    nm = (name or "").strip()
    if not nm:
        return None
    async with get_connection() as conn:
        p1: list[Any] = [nm]
        f1 = tenant_and(eid, p1)
        row = await conn.fetchrow(
            f"SELECT * FROM customers WHERE customer_name = $1{f1} LIMIT 1", *p1)
        if row:
            return dict(row)
        p2: list[Any] = [f"%{nm}%"]
        f2 = tenant_and(eid, p2)
        rows = await conn.fetch(
            f"SELECT * FROM customers WHERE customer_name ILIKE $1{f2} LIMIT 2", *p2)
        return dict(rows[0]) if len(rows) == 1 else None


async def fetch_customers_by_filter(
    customer_type: str | None = None,
    tier: str | None = None,
    is_vip: bool | None = None,
    limit: int = 100,
    eid: int | None = None,
) -> list[dict[str, Any]]:
    """按条件查询客户。eid：多租户按企业隔离（F3）；单租户/None→零改动。"""
    eid = await _resolve_eid(eid)
    from poc_pharma.shared.tenant import tenant_and
    conditions = []
    params: list[Any] = []

    if customer_type:
        params.append(customer_type)
        conditions.append(f"customer_type = ${len(params)}")
    if tier:
        params.append(tier)
        conditions.append(f"tier = ${len(params)}")
    if is_vip is not None:
        params.append(is_vip)
        conditions.append(f"is_vip = ${len(params)}")

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    # 无 WHERE 时租户过滤要自成 WHERE(不能用 AND 前缀)
    tfrag = tenant_and(eid, params)
    if tfrag and not where:
        tfrag = " WHERE" + tfrag[len(" AND"):]
    params.append(limit)
    sql = f"SELECT * FROM customers {where}{tfrag} LIMIT ${len(params)}"

    async with get_connection() as conn:
        rows = await conn.fetch(sql, *params)
        return [dict(r) for r in rows]
