"""电商订单同步：统一订单模型 + 平台适配器框架 + 一家示例（Shopify）+ 手动导入回退。

为什么是这个范围：淘宝 / 天猫、抖店、拼多多、京东、Shopee、Lazada 的订单接口都要**服务商 / 开发者资质**（多数还要求部署在指定云上），
客户自己或我方没办下来之前调不了——**绝不做后台模拟点击**（平台条款禁止，封的是客户的店）。所以：
  - 统一订单模型：表 `ecom_orders`（迁移 0041 三保险）——平台 / 店铺 / 订单号 / 状态（归一成 8 种）/ 实付金额（Decimal）/ 商品（名称·SKU·数量，**不存单价**）/
    物流单号 / 下单·付款·发货时间；买家昵称与手机号是个人信息 → field_crypto 加密存（没加密密钥就不存）+ 指纹；
  - 适配器框架：`ADAPTERS`·每家实现 `fetch(since) → [统一订单]`；第一家 **Shopify**（自建应用的 Admin API 令牌就能用、不需要服务商资质）；
  - **手动导入回退**：各平台后台都能导出订单 CSV / Excel——按平台列名别名表自动认列（认不出的平台走通用别名）、同一订单多行（多商品）自动合并、
    重复导入按「企业 × 平台 × 订单号」覆盖更新（不会重复）；
  - 平台规则逐家写清（`PLATFORMS`·界面直接显示）：要什么资质、能不能自动同步、怎么导出。价格红线：订单金额是经营数据（
老板 + 经理看）；单价一律不存；**订单里有受管制品类商品时，列表里的金额不显示**（单件订单的金额就是单价）。个人信息保
存期：买家昵称 / 手机号（加密存的那两列 + 指纹）从导入起满 `ECOM_PII_KEEP_DAYS`（默认 90）天自动清空、订单本身留着（经
营数据）；老板可以按条删整条订单（个人信息删除请求）。后台每 6 小时清一轮（webhooks_extra 里起）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from decimal import Decimal
from typing import Any

from poc_pharma.shared import tabular

# ── 平台规则（界面直接显示·逐家写清）──────────────────────────────────────────
PLATFORMS: dict[str, dict[str, Any]] = {
    "taobao": {"name": "淘宝 / 天猫", "auto": False,
               "rule": "订单接口要入驻淘宝开放平台成为服务商，订单数据只能在聚石塔（阿里云指定环境）里处理；办下来之前用导出文件导入。",
               "export": "千牛卖家中心 → 交易 → 已卖出的宝贝 → 批量导出（订单报表）"},
    "douyin": {"name": "抖店", "auto": False,
               "rule": "订单接口要成为抖店开放平台服务商并通过应用审核，订单数据要在抖音云或指定环境处理；办下来之前用导出文件导入。",
               "export": "抖店后台 → 订单 → 订单管理 → 导出"},
    "pdd": {"name": "拼多多", "auto": False,
            "rule": "订单接口要在拼多多开放平台申请成为服务商（ISV）并通过应用审核，订单数据要在指定云环境处理；办下来之前用导出文件导入。",
            "export": "拼多多商家后台 → 订单查询 → 批量导出"},
    "jd": {"name": "京东", "auto": False,
           "rule": "订单接口要入驻京东宙斯开放平台成为服务商，订单数据要在京东云鼎环境处理；办下来之前用导出文件导入。",
           "export": "京麦 / 商家后台 → 订单管理 → 订单导出"},
    "shopee": {"name": "Shopee", "auto": False,
               "rule": "订单接口要成为 Shopee Open Platform 合作伙伴（Partner）并通过审核，店铺再授权给应用；办下来之前用导出文件导入。",
               "export": "Shopee 卖家中心 → 我的订单 → 导出"},
    "lazada": {"name": "Lazada", "auto": False,
               "rule": "订单接口要在 Lazada Open Platform 注册开发者并通过应用审核，店铺再授权给应用；办下来之前用导出文件导入。",
               "export": "Lazada 卖家中心 → 订单 → 导出"},
    "shopify": {"name": "Shopify", "auto": True,
                "rule": "店主在 Shopify 后台建一个「自建应用」、给订单只读权限，把 Admin API 令牌交给安装同事即可自动同步（不需要服务商资质）。",
                "export": "Shopify 后台 → 订单 → 导出 → CSV"},
    "other": {"name": "其它平台", "auto": False, "rule": "用导出文件导入（按常见列名自动认列）。",
              "export": "在平台后台找「订单导出」，导出 CSV 或 Excel"},
}

STATUSES = ("pending_payment", "paid", "shipped", "completed", "closed", "refunding", "refunded", "unknown")
_STATUS_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("refunded", ("退款成功", "已退款", "refunded")),
    ("refunding", ("退款中", "售后中", "退款申请", "refund_pending", "partially_refunded")),
    ("closed", ("交易关闭", "已关闭", "已取消", "取消", "closed", "cancelled", "canceled", "voided")),
    ("completed", ("交易成功", "已完成", "已收货", "确认收货", "completed", "delivered")),
    ("shipped", ("已发货", "卖家已发货", "待收货", "运输中", "shipped", "fulfilled", "in_transit")),
    ("paid", ("已付款", "待发货", "买家已付款", "已支付", "paid", "to_ship", "ready_to_ship")),
    ("pending_payment", ("等待买家付款", "待付款", "未付款", "pending", "unpaid", "authorized")),
)


def norm_status(s: str) -> str:
    t = str(s or "").strip().lower()
    for st, words in _STATUS_WORDS:
        if any(w in t for w in words):
            return st
    return "unknown"


# 列名别名（中英 + 各平台导出写法）。认不出的平台也用这一张。
ALIASES: dict[str, tuple[str, ...]] = {
    "order_no": ("订单编号", "订单号", "主订单编号", "子订单编号", "订单id", "order no", "order id", "order number", "name",
                 "order_sn", "订单sn"),
    "status": ("订单状态", "交易状态", "状态", "order status", "financial status", "fulfillment status", "status"),
    "amount": ("实付金额", "买家实际支付金额", "买家实付", "订单实付", "商家实收金额", "订单应付金额", "实收款", "订单金额",
               "total", "total price", "order total", "grand total", "total amount"),
    "currency": ("币种", "货币", "currency"),
    "buyer": ("买家会员名", "买家昵称", "买家", "收货人姓名", "收货人", "customer", "buyer", "billing name", "buyer username"),
    "phone": ("联系手机", "收货人手机号", "收货人电话", "手机号", "phone", "billing phone", "shipping phone"),
    "item": ("商品标题", "商品名称", "宝贝标题", "商品", "lineitem name", "product name", "item name", "product"),
    "sku": ("商家编码", "sku", "商品编码", "lineitem sku", "seller sku", "sku编码"),
    "qty": ("购买数量", "商品数量", "数量", "宝贝总数量", "lineitem quantity", "quantity", "qty"),
    "created": ("订单创建时间", "下单时间", "创建时间", "created at", "order creation date", "order date"),
    "paid": ("付款时间", "支付时间", "paid at", "payment time"),
    "shipped": ("发货时间", "shipped at", "fulfilled at", "ship time"),
    "tracking": ("物流单号", "运单号", "快递单号", "tracking number", "tracking no"),
    "carrier": ("物流公司", "快递公司", "shipping company", "carrier", "shipping provider"),
    "shop": ("店铺名称", "店铺", "shop", "store"),
}


DDL = """
CREATE TABLE IF NOT EXISTS ecom_orders (
    id             BIGSERIAL     PRIMARY KEY,
    enterprise_id  INTEGER       NOT NULL DEFAULT 0,
    platform       VARCHAR(20)   NOT NULL,
    shop           VARCHAR(80)   NOT NULL DEFAULT '',
    order_no       VARCHAR(80)   NOT NULL,
    status         VARCHAR(20)   NOT NULL DEFAULT 'unknown',
    buyer_enc      TEXT          NOT NULL DEFAULT '',
    buyer_hash     TEXT          NOT NULL DEFAULT '',
    phone_enc      TEXT          NOT NULL DEFAULT '',
    amount         NUMERIC(14,2),
    currency       VARCHAR(8)    NOT NULL DEFAULT 'CNY',
    items          JSONB         NOT NULL DEFAULT '[]'::jsonb,
    tracking_no    VARCHAR(60)   NOT NULL DEFAULT '',
    carrier        VARCHAR(40)   NOT NULL DEFAULT '',
    created_pf     TIMESTAMPTZ,
    paid_at        TIMESTAMPTZ,
    shipped_at     TIMESTAMPTZ,
    source         VARCHAR(20)   NOT NULL DEFAULT 'import',
    imported_at    TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ecom_orders_no ON ecom_orders (enterprise_id, platform, order_no);
CREATE INDEX IF NOT EXISTS idx_ecom_orders_paid ON ecom_orders (enterprise_id, paid_at DESC);
"""
_DDL_DONE = False


def enabled() -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on("FF_ECOM_SYNC")
    except Exception:  # noqa: BLE001
        return True


# ── 解析时间 ──────────────────────────────────────────────────────────────────
def parse_time(v: str) -> float | None:
    import datetime as dt
    s = str(v or "").strip()
    if not s:
        return None
    s = s.replace("/", "-").replace("T", " ").replace("Z", "+00:00")
    for fmt in ("%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M%z", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s[:25].strip(), fmt)
            return d.timestamp()
        except ValueError:
            continue
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def _seal(text: str) -> str:
    if not text:
        return ""
    from poc_pharma.shared import field_crypto
    return field_crypto.encrypt(text) if field_crypto.encryption_on() else ""


def _fp(text: str) -> str:
    return hashlib.sha256(("buyer:" + text.strip().lower()).encode()).hexdigest()[:16] if text.strip() else ""


# ── 手动导入 ──────────────────────────────────────────────────────────────────
def parse_import(platform: str, name: str, raw: bytes) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """导出文件 → 统一订单（同一订单多行合并）。说明里给认到的列、跳过的行、坏金额的行数。"""
    recs, info = tabular.records(name, raw, ALIASES, required=("order_no",))
    orders: dict[str, dict[str, Any]] = {}
    bad_amount = 0
    for r in recs:
        no = re.sub(r"\s+", "", r.get("order_no", ""))[:80].lstrip("#")
        if not no:
            continue
        o = orders.get(no)
        if o is None:
            amt = tabular.money(r.get("amount"))
            if r.get("amount") and amt is None:
                bad_amount += 1
            o = orders[no] = {
                "order_no": no, "status": norm_status(r.get("status", "")), "amount": amt,
                "currency": (r.get("currency") or "CNY").upper()[:8], "buyer": r.get("buyer", "")[:80],
                "phone": re.sub(r"[^\d+]", "", r.get("phone", ""))[:20], "items": [],
                "tracking_no": r.get("tracking", "")[:60], "carrier": r.get("carrier", "")[:40],
                "created_pf": parse_time(r.get("created", "")), "paid_at": parse_time(r.get("paid", "")),
                "shipped_at": parse_time(r.get("shipped", "")), "shop": r.get("shop", "")[:80]}
        elif o["amount"] is None and r.get("amount"):
            o["amount"] = tabular.money(r.get("amount"))
        if r.get("item"):
            q = r.get("qty", "1")
            o["items"].append({"name": r["item"][:200], "sku": r.get("sku", "")[:60],
                               "qty": int(q) if str(q).isdigit() else 1})
    info.update(platform=platform, orders=len(orders), bad_amount=bad_amount)
    return list(orders.values()), info


# ── Shopify（示例适配器·不需要服务商资质）──────────────────────────────────────
class Shopify:
    key = "shopify"

    def configured(self) -> bool:
        shop = os.getenv("SHOPIFY_SHOP", "").strip()
        return bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{1,60}", shop) and os.getenv("SHOPIFY_ADMIN_TOKEN", "").strip())

    def _base(self) -> str:
        ver = os.getenv("SHOPIFY_API_VERSION", "2025-07").strip()
        return f"https://{os.getenv('SHOPIFY_SHOP', '').strip()}.myshopify.com/admin/api/{ver}"

    @staticmethod
    def to_order(o: dict[str, Any]) -> dict[str, Any]:
        cust = o.get("customer") or {}
        addr = o.get("shipping_address") or {}
        fin, ful = str(o.get("financial_status") or ""), str(o.get("fulfillment_status") or "")
        st = ("closed" if o.get("cancelled_at") else norm_status(ful) if ful else norm_status(fin))
        fulfill = (o.get("fulfillments") or [{}])[0] if o.get("fulfillments") else {}
        return {"order_no": str(o.get("name") or o.get("order_number") or o.get("id") or "").lstrip("#")[:80],
                "status": st, "amount": tabular.money(o.get("total_price")), "currency": str(o.get("currency") or "")[:8],
                "buyer": " ".join(x for x in (cust.get("first_name"), cust.get("last_name")) if x)[:80],
                "phone": re.sub(r"[^\d+]", "", str(addr.get("phone") or cust.get("phone") or ""))[:20],
                "items": [{"name": str(li.get("title") or "")[:200], "sku": str(li.get("sku") or "")[:60],
                           "qty": int(li.get("quantity") or 1)} for li in (o.get("line_items") or [])[:50]],
                "tracking_no": str(fulfill.get("tracking_number") or "")[:60], "carrier": str(fulfill.get("tracking_company") or "")[:40],
                "created_pf": parse_time(str(o.get("created_at") or "")), "paid_at": parse_time(str(o.get("processed_at") or "")),
                "shipped_at": parse_time(str(fulfill.get("created_at") or "")), "shop": os.getenv("SHOPIFY_SHOP", "").strip()}

    async def fetch(self, since: float | None) -> list[dict[str, Any]]:
        """拉 since 之后改过的订单（按 updated_at·Link 头翻页·最多 20 页）。"""
        import datetime as dt

        from poc_pharma.channels import base
        params: dict[str, Any] = {"status": "any", "limit": 250}
        if since:
            params["updated_at_min"] = dt.datetime.fromtimestamp(since, dt.UTC).isoformat()
        url = f"{self._base()}/orders.json"
        out: list[dict[str, Any]] = []
        headers = {"X-Shopify-Access-Token": os.getenv("SHOPIFY_ADMIN_TOKEN", "").strip()}
        async with base.http_client(timeout=30.0) as c:
            for _ in range(20):
                r = await c.get(url, params=params or None, headers=headers)   # 下一页地址自带 page_info，不能再传参数盖掉
                if r.status_code != 200:
                    raise RuntimeError(f"shopify_{r.status_code}")
                out += [self.to_order(o) for o in (r.json() or {}).get("orders") or [] if isinstance(o, dict)]
                m = re.search(r'<([^>]+)>;\s*rel="next"', r.headers.get("link", ""))
                if not m or not base.host_allowed(m.group(1), ("myshopify.com",)):
                    break
                url, params = m.group(1), {}
        return out


ADAPTERS: dict[str, Any] = {"shopify": Shopify()}


# ── 存储 ──────────────────────────────────────────────────────────────────────
async def _ensure(conn: Any) -> None:
    global _DDL_DONE
    if not _DDL_DONE:
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, DDL, label="电商订单")
        _DDL_DONE = True


async def upsert(eid: int, platform: str, orders: list[dict[str, Any]], source: str) -> dict[str, int]:
    from poc_pharma.db import db_client
    n_new = n_upd = 0
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        for o in orders:
            if not o.get("order_no"):
                continue
            inserted = await conn.fetchval(
                "INSERT INTO ecom_orders (enterprise_id, platform, shop, order_no, status, buyer_enc, buyer_hash, phone_enc, "
                "amount, currency, items, tracking_no, carrier, created_pf, paid_at, shipped_at, source) "
                "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::jsonb,$12,$13,to_timestamp($14),to_timestamp($15),"
                "to_timestamp($16),$17) "
                "ON CONFLICT (enterprise_id, platform, order_no) DO UPDATE SET status=EXCLUDED.status, "
                "amount=COALESCE(EXCLUDED.amount, ecom_orders.amount), items=EXCLUDED.items, "
                "tracking_no=COALESCE(NULLIF(EXCLUDED.tracking_no, ''), ecom_orders.tracking_no), "
                "carrier=COALESCE(NULLIF(EXCLUDED.carrier, ''), ecom_orders.carrier), "
                "paid_at=COALESCE(EXCLUDED.paid_at, ecom_orders.paid_at), shipped_at=COALESCE(EXCLUDED.shipped_at, ecom_orders.shipped_at), "
                "updated_at=now() RETURNING (xmax = 0)",
                int(eid), platform, o.get("shop", ""), o["order_no"], o.get("status") or "unknown",
                _seal(o.get("buyer", "")), _fp(o.get("buyer", "")), _seal(o.get("phone", "")),
                o.get("amount"), o.get("currency") or "CNY", json.dumps(o.get("items") or [], ensure_ascii=False),
                o.get("tracking_no", ""), o.get("carrier", ""), o.get("created_pf"), o.get("paid_at"), o.get("shipped_at"), source)
            if inserted:
                n_new += 1
            else:
                n_upd += 1
    _omni_orders(eid, platform, orders)
    return {"new": n_new, "updated": n_upd}


def _omni_orders(eid: int, platform: str, orders: list[dict[str, Any]]) -> None:
    """电商订单 → 业务视图：买家（昵称 / 手机号只交指纹）认成哪位客户。丢后台、绝不影响导入 / 同步；地基不在 / 关着 → 什么也
    不做。一次最多处理 2000 单（一份导出文件的常见量）。"""
    try:
        from poc_pharma.shared import omni_link
        if not omni_link.on() or not orders:
            return
        picked = [o for o in orders if o.get("order_no")][:2000]

        async def _run() -> None:
            buyers: dict[str, dict[str, Any]] = {}
            for o in picked:
                buyer, phone = str(o.get("buyer") or "").strip(), str(o.get("phone") or "").strip()
                if buyer or phone:
                    lk = await omni_link.observe(int(eid), channel="ecom", uid=f"{platform}:{buyer or phone}",
                                                 phone=phone, name=buyer)
                    h = dict((lk or {}).get("hints") or {})
                    b = {k: h[k] for k in ("channel_uid", "phone_fp") if h.get(k)}
                    if lk and lk.get("entity_id") is not None:
                        b["entity_id"] = int(lk["entity_id"])
                    if b:
                        buyers[str(o["order_no"])] = b
            # C11-4：订单状态变了才记一笔（同一单同一状态 60 天内只记一次·含受管制品的不带金额）
            from poc_pharma.shared import omni_events
            await omni_events.ecom_status(int(eid), platform, picked, buyers)
        omni_link.spawn(_run())
    except Exception:  # noqa: BLE001
        pass


async def list_orders(eid: int, platform: str = "", status: str = "", limit: int = 200) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        rows = await conn.fetch(
            "SELECT id, platform, shop, order_no, status, amount, currency, items, tracking_no, carrier, created_pf, "
            "paid_at, shipped_at, source FROM ecom_orders WHERE enterprise_id=$1 AND ($2='' OR platform=$2) "
            "AND ($3='' OR status=$3) ORDER BY COALESCE(paid_at, created_pf, imported_at) DESC LIMIT $4",
            int(eid), platform, status, int(limit))
    return [dict(r) for r in rows]


async def rx_names() -> set[str] | None:
    """受管制名单（宽名单：品名 / 通用名 / 品牌名 / 编号 / 批准文号 + 品类名）。读不到 → None（调用方从严：金额一律不显示）。
    原来用 kb_tool._rx_product_names——失败返回空集，view 的「None 从严」分支永远走不到。"""
    from poc_pharma.shared import compute_guard
    return await compute_guard.restricted_names()


def view(r: dict[str, Any], names: set[str] | None) -> dict[str, Any]:
    """给界面：金额只在订单里**没有**受管制品类商品时显示（单件订单的金额就是单价）；名单读不到 → 从严，一律不显示。"""
    items = r.get("items")
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except ValueError:
            items = []
    items = items if isinstance(items, list) else []
    text = " ".join(str(i.get("name") or "") for i in items if isinstance(i, dict))
    rx = names is None or any(n and n in text for n in names)
    amt = r.get("amount")

    def ts(v: Any) -> float | None:
        return float(v.timestamp()) if hasattr(v, "timestamp") else (float(v) if isinstance(v, (int, float)) else None)
    return {"id": r.get("id"), "platform": r.get("platform"), "platform_name": PLATFORMS.get(str(r.get("platform")), {}).get("name", ""),
            "shop": r.get("shop"), "order_no": r.get("order_no"), "status": r.get("status"),
            "amount": None if (rx or amt is None) else f"{Decimal(str(amt)):.2f}", "amount_hidden": bool(rx and amt is not None),
            "currency": r.get("currency"), "items": [{"name": i.get("name"), "qty": i.get("qty")} for i in items if isinstance(i, dict)][:10],
            "tracking_no": r.get("tracking_no"), "carrier": r.get("carrier"), "paid_at": ts(r.get("paid_at")),
            "created_at": ts(r.get("created_pf")), "source": r.get("source")}


# ── 个人信息保存期 / 按条删────────────────────────────
def pii_keep_days() -> int:
    """买家 / 对方户名等个人信息保存天数（电商订单 ECOM_PII_KEEP_DAYS·对账流水 RECON_PII_KEEP_DAYS 同口径）。0 = 不自动清。"""
    try:
        return max(0, min(3650, int(os.getenv("ECOM_PII_KEEP_DAYS", "90") or 90)))
    except ValueError:
        return 90


SQL_PRUNE_PII = ("UPDATE ecom_orders SET buyer_enc='', buyer_hash='', phone_enc='' "
                 "WHERE imported_at < now() - make_interval(days => $1) "
                 "AND (buyer_enc<>'' OR buyer_hash<>'' OR phone_enc<>'')")


async def prune_pii() -> int:
    """满保存期的买家昵称 / 手机号清空（订单留着）。返回清了几条。"""
    days = pii_keep_days()
    if days <= 0:
        return 0
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        res = await conn.execute(SQL_PRUNE_PII, days)
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0


async def delete_order(eid: int, oid: int) -> int:
    """老板按条删整条订单（个人信息删除请求）。返回删了几条（0 = 本来就没有·幂等）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        res = await conn.execute("DELETE FROM ecom_orders WHERE enterprise_id=$1 AND id=$2", int(eid), int(oid))
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0


async def pii_prune_loop() -> None:
    """main 生命周期：每 6 小时清一轮满保存期的个人信息（电商订单买家 + 对账流水对方户名 / 备注）。表还没有 / 库不通 → 下一轮再说。"""
    while True:
        try:
            n1 = await prune_pii()
            from poc_pharma.shared import omni_link, recon
            n2 = await recon.prune_pii()
            await omni_link.purge_channel_before("ecom", pii_keep_days())   # C11：电商买家的渠道身份同一保存期
            if n1 or n2:
                print(f"[ecom] 个人信息到保存期清空：订单 {n1} 条·对账流水 {n2} 条")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            print(f"[ecom] 个人信息到期清理跳过: {type(exc).__name__}")
        await asyncio.sleep(6 * 3600)


# ── 自动同步循环（只有配了的适配器才会碰网络）────────────────────────────────────
_STATE: dict[str, Any] = {"last_sync": 0.0, "last_error": "", "last_count": 0}


def _cursor_key(eid: int, key: str) -> str:
    return f"ecom:cursor:{int(eid)}:{key}"


async def sync_once(eid: int) -> int:
    from poc_pharma.channels import base
    n = 0
    r = await base.redis()
    for key, ad in ADAPTERS.items():
        if not ad.configured():
            continue
        cur = await r.get(_cursor_key(eid, key))
        started = time.time()
        orders = await ad.fetch(float(cur) if cur else time.time() - 30 * 86400)
        if orders:
            await upsert(eid, key, orders, "api")
        await r.set(_cursor_key(eid, key), f"{started - 300:.0f}")     # 往回留 5 分钟重叠：边界上改的单不漏
        n += len(orders)
    return n


async def background_loop() -> None:
    while True:
        wait = 300.0
        try:
            from poc_pharma.shared import tenant
            if enabled() and any(a.configured() for a in ADAPTERS.values()) and not tenant.is_multi_tenant_sync():
                eid = int(await tenant.own_eid() or 0)
                _STATE["last_count"] = await sync_once(eid)
                _STATE.update(last_sync=time.time(), last_error="")
                wait = max(300.0, float(os.getenv("ECOM_SYNC_SEC", "900") or 900))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _STATE["last_error"] = type(exc).__name__
            print(f"[ecom] 订单同步失败(稍后再试): {type(exc).__name__}")
        await asyncio.sleep(wait)
