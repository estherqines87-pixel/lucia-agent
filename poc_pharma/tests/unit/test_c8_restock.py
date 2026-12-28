# ruff: noqa: N802
"""C8-2 库存预警与补货建议：按近 N 天销量速度 + 安全库存 + 在途 → 建议补货量与最晚下单日期；只给建议（不下单）·
没有销量数据不靠猜·交期优先用采购记录·受管制品只涉数量照给。"""
from __future__ import annotations

import inspect
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from poc_pharma.shared import insights_core as core

TODAY = date(2026, 11, 16)
CFG = core.defaults()          # 速度窗 30 天 / 默认交期 7 天 / 安全 7 天销量 / 一次补够 30 天


def _sale(days_ago: int, item: str, qty: int) -> dict[str, Any]:
    return {"date": TODAY - timedelta(days=days_ago), "item": item, "code": "", "qty": Decimal(qty)}


def _stock(item: str, stock: int, in_transit: int | None = None, safety: int | None = None, code: str = "") -> dict[str, Any]:
    return {"item": item, "code": code, "stock": Decimal(stock), "in_transit": None if in_transit is None else Decimal(in_transit),
            "safety": None if safety is None else Decimal(safety), "unit": "盒", "source": "erp"}


def test_现在就该下单_建议量与日期按公式() -> None:
    sales = [_sale(d, "维C片", 10) for d in range(30)]          # 30 天卖 300 → 每天 10
    res = core.restock([_stock("维C片", 100)], sales, [], CFG, TODAY)
    r = res["items"][0]
    # 再订货点 = 10×7 + 10×7 = 140 ≥ 可用 100 → 现在下单；建议 = 10×(7+30) + 70 − 100 = 340
    assert r["urgency"] == "now" and r["order_by"] == TODAY.isoformat() and r["suggest_qty"] == 340
    assert r["daily_sales"] == "10.00" and r["days_cover"] == "10" and r["lead_from"] == "默认交期"
    assert r["safety_from"] == "7 天销量"


def test_在途算进可用_表里的安全库存优先_交期用采购记录() -> None:
    sales = [_sale(d, "维C片", 10) for d in range(30)]
    buys = [{"item": "维C片", "code": "", "lead_days": 14}, {"item": "维C片", "code": "", "lead_days": 10}]
    res = core.restock([_stock("维C片", 100, in_transit=150, safety=20)], sales, buys, CFG, TODAY)
    # 交期 = 中位数 12；再订货点 = 120 + 20 = 140；可用 250 → 还有 (250−140)/10 = 11 天 > 7 → 不在清单
    assert res["items"] == []
    res = core.restock([_stock("维C片", 50, in_transit=40, safety=20)], sales, buys, CFG, TODAY)
    r = res["items"][0]
    assert r["lead_days"] == 12 and r["lead_from"] == "采购记录里的交期" and r["safety_from"] == "表里填的安全库存"
    assert r["urgency"] == "now" and r["suggest_qty"] == 10 * (12 + 30) + 20 - 90
    assert core.qstr(Decimal(150)) == "150" and core.qstr(Decimal("2.500")) == "2.5"   # 不写成 1.5E+2
    assert r["in_transit"] == "40" and r["stock"] == "50"


def test_快到了_最晚下单日在七天内() -> None:
    sales = [_sale(d, "A", 10) for d in range(30)]
    res = core.restock([_stock("A", 180)], sales, [], CFG, TODAY)     # 可用 180 − 再订货点 140 = 4 天
    r = res["items"][0]
    assert r["urgency"] == "soon" and r["order_by"] == (TODAY + timedelta(days=4)).isoformat()


def test_没有销量数据_不建议_如实说缺什么() -> None:
    res = core.restock([_stock("A", 1)], [], [], CFG, TODAY)
    assert res["items"] == [] and res["has_sales"] is False and "导入销售明细或电商订单" in res["note"]
    old = [_sale(60, "A", 100)]                                       # 窗口外的不算
    assert core.restock([_stock("A", 1)], old, [], CFG, TODAY)["items"] == []


def test_库存充足_不卖的品_不出现_按编号也能对上() -> None:
    sales = [_sale(d, "维C片", 1) for d in range(30)]
    sales.append({"date": TODAY - timedelta(days=2), "item": "别名", "code": "P9", "qty": Decimal(60)})
    res = core.restock([_stock("维C片", 1000), _stock("冷门", 0), _stock("维C片-编号", 10, code="P9")], sales, [], CFG, TODAY)
    assert [r["item"] for r in res["items"]] == ["维C片-编号"]


def test_库存预警_现在就该下单的才提醒_到货前卖完算高() -> None:
    sales = [_sale(d, "维C片", 10) for d in range(30)]
    res = core.restock([_stock("维C片", 50), _stock("B", 100)], sales + [_sale(d, "B", 10) for d in range(30)], [], CFG, TODAY)
    hits = core.restock_hits(res)
    by = {h["subject"]: h["severity"] for h in hits}
    assert by == {"维C片": "high", "B": "mid"}                       # 5 天 < 交期 7 天 → 高；10 天 ≥ 7 → 中
    assert all(h["kind"] == "restock" and "价" not in h["title"] for h in hits)


def test_只给建议_模块里没有任何下单或写外部系统的动作() -> None:
    src = inspect.getsource(core)
    for bad in ("create_purchase", "place_order", "httpx", "requests.", "urllib", "INSERT", "UPDATE "):
        assert bad not in src, bad
