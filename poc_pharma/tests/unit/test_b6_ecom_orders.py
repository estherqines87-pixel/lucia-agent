"""电商订单（统一模型 + 适配器框架 + Shopify 示例 + 手动导入回退）+ 共用表格读取。

覆盖：表格读取（UTF-8 BOM / GBK / 淘宝 ="订单号" / 表头不在第一行 / 尾部统计行丢掉 / 老 .xls 拒 / xlsx）/ 金额一律 Decimal（千分位·¥·括号负数·四舍五入到分）/
状态归一 / 同一订单多行合并 / 坏金额计数 / Shopify 映射与翻页（只跟 myshopify.com 的下一页）/ 平台规则每家都有资质说明与导出路径 /
**价格红线回归：订单里有受管制品类商品 → 列表金额不显示；名单读不到 → 一律不显示** / 不存单价 / 预览暂存只认发起人 / 三保险 DDL / 文案三语。零真网络零真库。
"""
from __future__ import annotations

import io
import json
from decimal import Decimal
from typing import Any

import pytest

from poc_pharma.shared import ecom_orders, tabular
from poc_pharma.tests.unit._stable import stable

TAOBAO_CSV = ("订单编号,买家会员名,买家实际支付金额,订单状态,宝贝标题,购买数量,订单创建时间,付款时间,物流单号,物流公司\n"
              '="001234567890",小王,"1,288.50",卖家已发货,维C泡腾片,2,2026-11-10 10:00:00,2026-11-10 10:05:00,YT123,圆通\n'
              '="001234567890",小王,,卖家已发货,钙片,1,,,,\n'
              '="009999",小李,15.00,交易关闭,钙片,1,2026-11-11 09:00:00,,,\n')


def test_tabular_encodings_and_header_detection() -> None:
    recs, info = tabular.records("a.csv", TAOBAO_CSV.encode("gb18030"), ecom_orders.ALIASES, required=("order_no",))
    assert recs[0]["order_no"] == "001234567890" and recs[0]["amount"] == "1,288.50" and info["header_row"] == 0
    wechat = ("微信支付账单明细\n起始时间：[2026-11-01]\n共 2 笔\n\n交易时间,交易类型,交易对方,收/支,金额(元),交易单号,备注\n"
              "2026-11-10 10:00:00,商户消费,张三,收入,¥100.00,T1,\n2026-11-11 10:00:00,商户消费,李四,收入,¥50.00,T2,\n"
              ",,,,,,\n收入：2笔 150.00元,,,,,,\n")
    aliases = {"time": ("交易时间",), "amount": ("金额(元)",), "txn": ("交易单号",), "dir": ("收/支",)}
    recs, info = tabular.records("w.csv", ("﻿" + wechat).encode(), aliases, required=("txn", "amount"))
    assert [r["txn"] for r in recs] == ["T1", "T2"] and info["header_row"] == 4 and info["skipped"] == 1
    with pytest.raises(tabular.TableError) as e:
        tabular.records("x.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100, aliases)
    assert e.value.args[0] == "bad_format"
    with pytest.raises(tabular.TableError):
        tabular.records("x.csv", b"foo,bar\n1,2\n", aliases, required=("txn",))


def test_tabular_xlsx() -> None:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Order ID", "Total", "Status", "Lineitem name", "Lineitem quantity"])
    ws.append(["#1001", 12.5, "paid", "Vitamin C", 3])
    buf = io.BytesIO()
    wb.save(buf)
    orders, info = ecom_orders.parse_import("shopify", "o.xlsx", buf.getvalue())
    assert orders[0]["order_no"] == "1001" and orders[0]["amount"] == Decimal("12.50") and orders[0]["status"] == "paid"
    assert orders[0]["items"] == [{"name": "Vitamin C", "sku": "", "qty": 3}]


def test_money_is_decimal_exact() -> None:
    assert tabular.money("¥1,288.50") == Decimal("1288.50")
    assert tabular.money("(12.00)") == Decimal("-12.00")
    assert tabular.money("+0.1") + tabular.money("0.2") == Decimal("0.30")          # type: ignore[operator]
    assert tabular.money("2.675") == Decimal("2.68") and tabular.money("2.665") == Decimal("2.67")   # 四舍五入到分
    assert tabular.money("RM 9.90") == Decimal("9.90")
    assert tabular.money("abc") is None and tabular.money("") is None and tabular.money("NaN") is None


def test_parse_import_merges_rows_and_normalizes() -> None:
    orders, info = ecom_orders.parse_import("taobao", "t.csv", TAOBAO_CSV.encode("utf-8"))
    a, b = orders
    assert a["order_no"] == "001234567890" and a["amount"] == Decimal("1288.50") and a["status"] == "shipped"
    assert [i["name"] for i in a["items"]] == ["维C泡腾片", "钙片"] and a["items"][0]["qty"] == 2
    assert all("price" not in i for i in a["items"])                                 # 单价一律不存
    assert a["tracking_no"] == "YT123" and a["paid_at"] and b["status"] == "closed"
    assert info["orders"] == 2 and info["bad_amount"] == 0


def test_status_norm() -> None:
    assert ecom_orders.norm_status("等待买家付款") == "pending_payment"
    assert ecom_orders.norm_status("买家已付款，等待卖家发货") == "paid"
    assert ecom_orders.norm_status("退款成功") == "refunded" and ecom_orders.norm_status("fulfilled") == "shipped"
    assert ecom_orders.norm_status("???") == "unknown"


def test_platform_rules_complete() -> None:
    for key in ("taobao", "douyin", "pdd", "jd", "shopee", "lazada", "shopify", "other"):
        p = ecom_orders.PLATFORMS[key]
        assert p["name"] and p["rule"] and p["export"]
    assert [k for k, p in ecom_orders.PLATFORMS.items() if p["auto"]] == ["shopify"]   # 只有不要资质的那家能自动


def test_view_hides_amount_with_rx_items() -> None:
    """价格红线回归：订单里有受管制品类商品 → 列表金额不显示（单件订单的金额就是单价）；名单读不到 → 一律不显示。"""
    row = {"id": 1, "platform": "taobao", "order_no": "A1", "status": "paid", "amount": Decimal("99.00"),
           "items": json.dumps([{"name": "安眠宁片", "qty": 1}]), "currency": "CNY"}
    v = ecom_orders.view(row, {"安眠宁片"})
    assert v["amount"] is None and v["amount_hidden"] and "99" not in stable(v)
    ok = ecom_orders.view({**row, "items": [{"name": "维C泡腾片", "qty": 1}]}, {"安眠宁片"})
    assert ok["amount"] == "99.00" and not ok["amount_hidden"]
    strict = ecom_orders.view({**row, "items": [{"name": "维C泡腾片", "qty": 1}]}, None)
    assert strict["amount"] is None and strict["amount_hidden"]


async def test_shopify_mapping_and_paging(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from poc_pharma.channels import base
    monkeypatch.setenv("SHOPIFY_SHOP", "acme-store")
    monkeypatch.setenv("SHOPIFY_ADMIN_TOKEN", "shpat_x")
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        assert req.headers["x-shopify-access-token"] == "shpat_x"
        o = {"name": "#1001", "financial_status": "paid", "fulfillment_status": "fulfilled", "total_price": "25.90",
             "currency": "MYR", "customer": {"first_name": "Ali", "last_name": "B"}, "line_items": [{"title": "Tea", "sku": "T1", "quantity": 2}],
             "fulfillments": [{"tracking_number": "MY123", "tracking_company": "J&T", "created_at": "2026-11-12T10:00:00Z"}],
             "created_at": "2026-11-11T10:00:00Z", "processed_at": "2026-11-11T10:01:00Z"}
        if "page_info" in str(req.url):
            return httpx.Response(200, json={"orders": [{**o, "name": "#1002", "cancelled_at": "2026-11-12T00:00:00Z"}]},
                                  headers={"link": '<https://evil.example.com/next>; rel="next"'})
        return httpx.Response(200, json={"orders": [o]},
                              headers={"link": '<https://acme-store.myshopify.com/admin/api/2025-07/orders.json?page_info=abc>; rel="next"'})
    monkeypatch.setattr(base, "_TRANSPORT", httpx.MockTransport(handler))
    out = await ecom_orders.Shopify().fetch(1_700_000_000)
    assert [o["order_no"] for o in out] == ["1001", "1002"] and len(calls) == 2       # 下一页指向别的域名 → 不跟
    assert out[0]["status"] == "shipped" and out[0]["amount"] == Decimal("25.90") and out[0]["tracking_no"] == "MY123"
    assert out[1]["status"] == "closed" and "updated_at_min=" in calls[0]


async def test_preview_commit_only_by_same_user(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException
    from starlette.datastructures import UploadFile

    from poc_pharma.channels import base, ecom_api
    from poc_pharma.shared import tenant
    from poc_pharma.tests.unit._b6_fakes import FakeRedisH
    monkeypatch.setitem(base._redis_box, "r", FakeRedisH())
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def own() -> int:
        return 5
    monkeypatch.setattr(tenant, "own_eid", own)

    async def names() -> set[str]:
        return set()
    monkeypatch.setattr(ecom_orders, "rx_names", names)
    seen: list[tuple[int, str, int, str]] = []

    async def upsert(eid: int, platform: str, orders: list[dict[str, Any]], source: str) -> dict[str, int]:
        seen.append((eid, platform, len(orders), source))
        assert isinstance(orders[0]["amount"], Decimal)
        return {"new": len(orders), "updated": 0}
    monkeypatch.setattr(ecom_orders, "upsert", upsert)
    up = UploadFile(file=io.BytesIO(TAOBAO_CSV.encode()), filename="t.csv")
    p = await ecom_api.ecom_import_preview("taobao", up, {"user_id": 2, "role": "manager"})
    assert p["orders"] == 2 and p["sample"][0]["amount"] == "1288.50"
    with pytest.raises(HTTPException):
        await ecom_api.ecom_import_commit(ecom_api.CommitBody(token=p["token"]), {"user_id": 3, "role": "manager"})
    r = await ecom_api.ecom_import_commit(ecom_api.CommitBody(token=p["token"]), {"user_id": 2, "role": "manager"})
    assert r["new"] == 2 and seen == [(5, "taobao", 2, "import")]
    with pytest.raises(HTTPException):                                               # 用过一次就没了
        await ecom_api.ecom_import_commit(ecom_api.CommitBody(token=p["token"]), {"user_id": 2, "role": "manager"})


def test_ddl_three_way_and_texts() -> None:
    from pathlib import Path

    from poc_pharma.channels import ecom_api
    from poc_pharma.shared import ddl_guard
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _cjk, _keys
    root = Path(__file__).resolve().parents[2]

    def norm(sql: str) -> set[str]:
        return {" ".join(x.split()) for x in ddl_guard.split_statements(sql) if "ecom_orders" in x}
    want = norm(ecom_orders.DDL)
    assert want and want <= norm((root / "db/migrations/0041_ecom_orders.sql").read_text(encoding="utf-8"))
    assert want <= norm((root / "db/schema.sql").read_text(encoding="utf-8"))
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    texts = list(ecom_api.MSG.values()) + [v for p in ecom_orders.PLATFORMS.values() for v in (p["name"], p["rule"], p["export"])]
    miss = [m for m in dict.fromkeys(texts) if _cjk(m) and (m not in en or m not in ms)]
    assert not miss, miss
