"""计算沙箱·系统数据集。

计算的输入除了上传的原件和本轮工具结果，再多一种**能随时重新取到的系统数据**：live:<数据集> —— 此刻的数据（定时重算每
  次跑都现取；对话里也能用）snapshot:<日期|latest>:<数据集> —— 某天存下的不可改副本（shared/data_snapshots）数据集（固
  定四个·只读查询·不碰任何写路径）：
  inventory 库存：产品编号 / 名称 / 品类 / 规格 / 单位 / 库存 / 状态（不带任何价格）customers 客户：编号 / 名称 / 类型
  / 等级 / 省份 / 是否 VIP / 建档时间 / 最近联系（**不带联系人、电话、地址**）orders 订单：订单号 / 客户编号 / 客户名
  称 / 金额 / 状态 / 销售员 / 下单时间（近 730 天·最多 20 万行）prices 价格：产品的当前正常价（批发 / 零售 / VIP / 出
  厂）——**受管制品类一律空价 + is_prescription + compliance_note**（与 lookup_price 同一口径：数据层置空；出口
  filter_rx_price 认这两个键接管·价格红线文件一字未改，只读判定函数）权限：经营数据，只给老板 / 经理（ay58「经营数据可
  见 = boss + manager」）。多租户按企业过滤（tenant_and·单租户逐字节不变）。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

DATASETS: dict[str, dict[str, str]] = {
    "inventory": {"zh": "库存", "en": "Inventory", "ms": "Inventori"},
    "customers": {"zh": "客户", "en": "Customers", "ms": "Pelanggan"},
    "orders": {"zh": "订单", "en": "Orders", "ms": "Pesanan"},
    "prices": {"zh": "价格", "en": "Prices", "ms": "Harga"},
}
# 业务全景数据集（shared/bizdata·建在业务视图上）：只有 live:（不进定期快照·DATASETS 不变）；名字只用小写字母（计算容器
# 里 lucia.dataset() 与 uploads() 认 dataset_[a-z]{1,20}.json·不用改计算镜像）
BIZ_DATASETS: dict[str, str] = {"bizcustomers": "customer", "bizproducts": "product", "bizorders": "order",
                                "bizprojects": "project", "bizinvoices": "invoice", "bizpayments": "payment",
                                "bizcontracts": "contract"}
VIEW_ROLES = ("boss", "manager")
MAX_ROWS = 200_000
ORDER_DAYS = 730
REF_RE = re.compile(r"^(live:(inventory|customers|orders|prices|" + "|".join(BIZ_DATASETS) + r")"
                    r"|snapshot:(latest|\d{4}-\d{2}-\d{2}):(inventory|customers|orders|prices))$")
RX_NOTE = "受管制 / 敏感品类，依规不显示价格。"


def can_view(role: str) -> bool:
    return role in VIEW_ROLES


def parse_ref(ref: str) -> tuple[str, str, str] | None:
    """live:orders → ("live", "", "orders")；snapshot:2026-10-31:inventory → ("snapshot", "2026-10-31", "inventory")。"""
    m = REF_RE.match(ref or "")
    if not m:
        return None
    if ref.startswith("live:"):
        return "live", "", str(m.group(2))
    return "snapshot", str(m.group(3)), str(m.group(4))


def file_name(dataset: str) -> str:
    """交进计算容器时的文件名（live 与 snapshot 同名·程序用 lucia.dataset("orders") 读）。"""
    return f"dataset_{dataset}.json"


def _plain(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


_Q = {
    "inventory": ("SELECT product_id, product_name, category, spec, unit, stock, status FROM products WHERE TRUE{t} "
                  "ORDER BY product_id LIMIT {n}"),
    "customers": ("SELECT customer_id, customer_name, customer_type, tier, province, is_vip, created_at, last_contact_at "
                  "FROM customers WHERE TRUE{t} ORDER BY customer_id LIMIT {n}"),
    "orders": ("SELECT o.order_id, o.customer_id, c.customer_name, o.total_amount, o.status, o.sales_person, o.order_date "
               "FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id "
               "WHERE o.order_date >= now() - interval '{d} days'{t} ORDER BY o.order_date LIMIT {n}"),
    "prices": ("SELECT p.product_id, p.product_name, p.category, pr.wholesale_price, pr.retail_price, pr.vip_price, "
               "pr.factory_price, pr.effective_from FROM products p LEFT JOIN LATERAL ("
               "SELECT wholesale_price, retail_price, vip_price, factory_price, effective_from FROM prices x "
               "WHERE x.product_id = p.product_id AND x.effective_to IS NULL AND x.voided_at IS NULL "
               "AND x.effective_from <= CURRENT_DATE ORDER BY x.effective_from DESC, x.price_id DESC LIMIT 1) pr ON TRUE "
               "WHERE TRUE{t} ORDER BY p.product_id LIMIT {n}"),
}
_PRICE_COLS = ("wholesale_price", "retail_price", "vip_price", "factory_price")


def _rx_categories() -> frozenset[str] | None:
    try:
        from poc_pharma.shared.rx_categories import sensitive_categories
        return frozenset(c for c in sensitive_categories() if c)
    except Exception:  # noqa: BLE001
        return None


def guard_prices(rows: list[dict[str, Any]], cats: frozenset[str] | None) -> tuple[list[dict[str, Any]], int]:
    """受管制品类的价格一律置空并打标（数据层·与 lookup_price 同口径）。名单读不到 → 全部置空（从严）。→ (行, 置空的产品数)。"""
    n = 0
    for r in rows:
        if cats is None or str(r.get("category") or "") in cats:
            for c in _PRICE_COLS:
                r[c] = None
            r["is_prescription"] = True
            r["compliance_note"] = RX_NOTE
            n += 1
    return rows, n


async def guard_prices_now(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """按**此刻**的受管制名单重跑价格闸（老快照里后来才列入受管制的品类 / 产品，导出与交进计算前要再置空）。此刻品类在名单里、
    或产品编号 / 名称是此刻的受管制产品（compute_guard 宽名单·产品改了品类也认得出）→ 置空并打标；品类或宽名单任一读不
    到 → 全部置空（从严）。只改传进来的行（调用方给的是解开后的副本，快照本身不动）。"""
    from poc_pharma.shared import compute_guard
    try:
        from poc_pharma.shared.rx_categories import refresh_extra
        await refresh_extra()
    except Exception:  # noqa: BLE001
        pass
    cats = _rx_categories()
    names = await compute_guard.restricted_names()
    if cats is None or names is None:
        return guard_prices(rows, None)
    n = 0
    for r in rows:
        hit = str(r.get("category") or "") in cats or any(
            str(r.get(k) or "").strip() in names for k in ("product_id", "product_name"))
        if hit:
            for c in _PRICE_COLS:
                r[c] = None
            r["is_prescription"] = True
            r["compliance_note"] = RX_NOTE
            n += 1
    return rows, n


async def build(dataset: str, eid: Any) -> dict[str, Any]:
    """现取一个数据集 → {"dataset", "as_of", "rows": [...], "rx_hidden": n}。只读查询；读不到抛给调用方。"""
    if dataset not in _Q:
        raise ValueError("unknown dataset")
    from poc_pharma.db import db_client
    from poc_pharma.shared.tenant import tenant_and
    params: list[Any] = []
    alias = "o." if dataset == "orders" else ("p." if dataset == "prices" else "")
    tclause = tenant_and(eid, params, alias)
    sql = _Q[dataset].format(t=tclause, n=MAX_ROWS, d=ORDER_DAYS)
    if dataset == "prices":
        from poc_pharma.shared.rx_categories import refresh_extra
        try:
            await refresh_extra()
        except Exception:  # noqa: BLE001
            pass
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(sql, *params)   # nosec B608 - 模板常量 + 只有企业号走参数
    out = [{k: _plain(v) for k, v in dict(r).items()} for r in rows]
    hidden = 0
    if dataset == "prices":
        out, hidden = guard_prices(out, _rx_categories())
    from poc_pharma.shared import clock
    return {"dataset": dataset, "as_of": clock.now_local().isoformat(timespec="seconds"), "rows": out, "rx_hidden": hidden}


def to_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
