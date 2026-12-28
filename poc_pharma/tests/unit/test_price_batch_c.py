# ruff: noqa: N802
"""价格补充 组（高级定价）行为锁。

桩法照 test_price_model：假连接记 SQL、不连库；对话层把 pa.* 与解析器打桩；受管制品类处处拒绝。
"""
from __future__ import annotations

import inspect
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from poc_pharma.agents.client.capabilities import price_admin as cap
from poc_pharma.agents.cockpit.capabilities import price_watch as pw
from poc_pharma.agents.sales.capabilities import (
    contract_gen,
    line_pricing,
    product_query,
    quotation_gen,
)
from poc_pharma.db import db_client
from poc_pharma.db import price_admin as pa
from poc_pharma.generators import contract_drafter, pdf_quotation
from poc_pharma.shared import money

_RX = frozenset({"受管制品类", "某受管制品"})


# ══ C5 / C7：money ═══════════════════════════════════════════════════════════
def test_tax_lines_税率0_一字不加(monkeypatch) -> None:
    monkeypatch.delenv("PRICE_TAX_RATE", raising=False)
    t = money.tax_lines(1234.5)
    assert t["tax_rate"] == 0 and t["label"] == "" and t["net"] == t["gross"] == 1234.5


def test_tax_lines_含税口径(monkeypatch) -> None:
    monkeypatch.setenv("PRICE_TAX_RATE", "6")
    monkeypatch.delenv("PRICE_TAX_INCLUDED", raising=False)
    t = money.tax_lines(1060)
    assert t["included"] is True and t["net"] == 1000.0 and t["tax_amount"] == 60.0 and t["gross"] == 1060
    assert t["label"] == "含税（税率 6%）/ 税额 ¥60.00 / 不含税 ¥1,000.00"


def test_tax_lines_不含税口径(monkeypatch) -> None:
    monkeypatch.setenv("PRICE_TAX_RATE", "6")
    monkeypatch.setenv("PRICE_TAX_INCLUDED", "0")
    t = money.tax_lines(1000)
    assert t["included"] is False and t["gross"] == 1060.0 and t["tax_amount"] == 60.0
    assert t["label"].startswith("不含税（税率 6%）") and "含税 ¥1,060.00" in t["label"]


@pytest.mark.parametrize("raw,expected", [("6%", 6.0), ("0.06", 6.0), ("13", 13.0), ("abc", 0.0),
                                          ("-1", 0.0), ("", 0.0), ("150", 100.0)])
def test_tax_rate_各种写法(monkeypatch, raw, expected) -> None:
    monkeypatch.setenv("PRICE_TAX_RATE", raw)
    assert money.tax_rate() == expected


def test_fmt_per_与多币种(monkeypatch) -> None:
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    assert money.fmt_per(12, "盒") == "¥12.00/盒" and money.fmt_per(12, "") == "¥12.00"
    assert money.fmt_per(None, "盒") == ""
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")
    assert money.fmt(1234.5) == "RM 1,234.50" and money.fmt_per(3, "瓶") == "RM 3.00/瓶"
    assert "RM" in money.tax_lines(100)["label"] or money.tax_lines(100)["label"] == ""


# ══ 数据层 db/price_admin（假连接）════════════════════════════════════════════
class _Conn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.fetchrow_ret: Any = None
        self.fetchval_ret: Any = None
        self.fetch_ret: list = []
        self.execute_ret: str = "UPDATE 0"

    async def fetchrow(self, sql, *a):
        self.calls.append((sql, a))
        if callable(self.fetchrow_ret):
            return self.fetchrow_ret(sql, a)
        return self.fetchrow_ret

    async def fetch(self, sql, *a):
        self.calls.append((sql, a))
        return self.fetch_ret

    async def fetchval(self, sql, *a):
        self.calls.append((sql, a))
        return self.fetchval_ret

    async def execute(self, sql, *a):
        self.calls.append((sql, a))
        return self.execute_ret


@pytest.fixture
def conn(monkeypatch):
    c = _Conn()

    @asynccontextmanager
    async def _fake(dsn=None):
        yield c
    monkeypatch.setattr(db_client, "get_connection", _fake)
    monkeypatch.setattr(pa, "get_connection", _fake)
    monkeypatch.setattr(db_client, "_PRICE_SCHEMA_DONE", True)

    async def _eid(e):
        return e
    monkeypatch.setattr(pa, "_resolve_eid", _eid)
    return c


def _sql(conn: _Conn, frag: str) -> tuple[str, tuple]:
    hits = [c for c in conn.calls if frag in c[0]]
    assert hits, f"没有执行含「{frag}」的 SQL：{[c[0][:60] for c in conn.calls]}"
    return hits[0]


async def test_新DDL只追加进ensure_price_schema与schema_sql() -> None:
    src = inspect.getsource(db_client.ensure_price_schema)
    for frag in ("CREATE TABLE IF NOT EXISTS price_tiers", "CREATE TABLE IF NOT EXISTS competitor_prices",
                 "customer_agreements ADD COLUMN IF NOT EXISTS min_qty INT",
                 "products ADD COLUMN IF NOT EXISTS unit VARCHAR(16)"):
        assert frag in src
    schema = (Path(db_client.__file__).parent / "schema.sql").read_text(encoding="utf-8")
    for frag in ("price_tiers", "competitor_prices", "min_qty", "unit            VARCHAR(16)"):
        assert frag in schema


async def test_set_price_tier_校验与插入(conn) -> None:
    assert "price_kind" in (await pa.set_price_tier("P1", 10, 5, price_kind="vip"))["error"]
    assert "大于 0" in (await pa.set_price_tier("P1", 0, 5))["error"]
    assert "负数" in (await pa.set_price_tier("P1", 10, -5))["error"]
    assert "整数" in (await pa.set_price_tier("P1", "x", 5))["error"]
    conn.fetchrow_ret = {"tier_id": 3, "min_qty": 100, "price": 28.0}
    r = await pa.set_price_tier("P1", 100, 28, price_kind="wholesale", changed_by="老板", eid=7)
    assert r["ok"] and r["row"]["tier_id"] == 3
    sql, args = _sql(conn, "INSERT INTO price_tiers")
    assert args[:4] == ("P1", 100, "wholesale", 28.0) and args[4] == "老板" and args[6] == 7


async def test_clear_price_tiers_只打作废不删(conn) -> None:
    conn.execute_ret = "UPDATE 3"
    assert await pa.clear_price_tiers("P1", "wholesale", changed_by="老板") == 3
    sql, args = _sql(conn, "UPDATE price_tiers SET voided_at = NOW()")
    assert "DELETE" not in sql and args[:2] == ("P1", "wholesale")


async def test_tier_price_for_取满足的最大档(conn) -> None:
    conn.fetchrow_ret = {"min_qty": 100, "price": 28.0}
    r = await pa.tier_price_for("P1", "wholesale", 150)
    assert r == {"min_qty": 100, "price": 28.0}
    sql, args = _sql(conn, "FROM price_tiers")
    assert "min_qty <= $3" in sql and "ORDER BY min_qty DESC LIMIT 1" in sql and "voided_at IS NULL" in sql
    assert args == ("P1", "wholesale", 150)
    assert await pa.tier_price_for("P1", "vip", 150) is None        # 只认 wholesale/retail
    assert await pa.tier_price_for("P1", "retail", "x") is None
    conn.fetchrow_ret = None
    assert await pa.tier_price_for("P1", "retail", 1) is None


async def test_agreement_min_qty_与fetch_vip_price同一条(conn) -> None:
    conn.fetchval_ret = 200
    assert await pa.agreement_min_qty("C1", "P1") == 200
    sql, _ = _sql(conn, "SELECT min_qty FROM customer_agreements")
    assert "voided_at IS NULL" in sql and "ORDER BY valid_from DESC, agreement_id DESC LIMIT 1" in sql
    conn.fetchval_ret = 0
    assert await pa.agreement_min_qty("C1", "P1") is None
    conn.fetchval_ret = None
    assert await pa.agreement_min_qty("C1", "P1") is None


async def test_set_agreement_min_qty(conn) -> None:
    conn.fetchval_ret = None
    assert "先录协议价" in (await pa.set_agreement_min_qty("C1", "P1", 200))["error"]
    conn.fetchval_ret = 9
    r = await pa.set_agreement_min_qty("C1", "P1", 200, changed_by="老板")
    assert r == {"ok": True, "agreement_id": 9, "min_qty": 200}
    _, args = _sql(conn, "UPDATE customer_agreements SET min_qty")
    assert args == (9, 200, "老板")
    assert (await pa.set_agreement_min_qty("C1", "P1", 0))["min_qty"] is None
    assert "负数" in (await pa.set_agreement_min_qty("C1", "P1", -1))["error"]
    assert "整数" in (await pa.set_agreement_min_qty("C1", "P1", "abc"))["error"]


async def test_set_product_unit(conn) -> None:
    conn.fetchrow_ret = None
    assert "没找到" in (await pa.set_product_unit("P9", "盒"))["error"]
    conn.fetchrow_ret = {"product_id": "P1", "product_name": "维C", "unit": "盒"}
    r = await pa.set_product_unit("P1", "  盒  ", changed_by="老板")
    assert r["ok"] and r["row"]["unit"] == "盒"
    sql, args = [c for c in conn.calls if "UPDATE products SET unit" in c[0]][-1]
    assert args[:2] == ("P1", "盒") and "updated_at = NOW()" in sql
    await pa.set_product_unit("P1", "x" * 40)
    assert len([c for c in conn.calls if "SET unit" in c[0]][-1][1][1]) == 16


async def test_competitor_prices_写与读(conn) -> None:
    assert "不能为空" in (await pa.record_competitor_price("P1", "  ", 10))["error"]
    assert "负数" in (await pa.record_competitor_price("P1", "甲", -1))["error"]
    conn.fetchrow_ret = {"id": 5}
    r = await pa.record_competitor_price("P1", "甲家", 25, source="官网", eid=3)
    assert r["ok"] and r["row"]["id"] == 5
    _, args = _sql(conn, "INSERT INTO competitor_prices")
    assert args == ("P1", "甲家", 25.0, "官网", 3)
    conn.fetch_ret = [{"id": 5}]
    assert await pa.list_competitor_prices("P1") == [{"id": 5}]
    sql, args = [c for c in conn.calls if "FROM competitor_prices" in c[0]][-1]
    assert "product_id = $1" in sql and "ORDER BY noted_at DESC" in sql and args == ("P1", 200)
    await pa.list_competitor_prices(None, limit=5000)
    sql, args = [c for c in conn.calls if "FROM competitor_prices" in c[0]][-1]
    assert "product_id = $1" not in sql and args == (1000,)


async def test_current_normal_price_只看正常价行_与品类清单(conn) -> None:
    from datetime import date
    conn.fetch_ret = [{"price_id": 1, "product_id": "P1", "factory_price": 1, "wholesale_price": 2,
                       "retail_price": 3, "vip_price": None, "effective_from": date(2020, 1, 1),
                       "effective_to": None, "voided_at": None}]
    r = await pa.current_normal_price("P1")
    assert r and r["wholesale_price"] == 2
    sql, _ = _sql(conn, "effective_to IS NULL")
    assert "FROM prices" in sql
    conn.fetch_ret = [{"category": "OTC"}, {"category": "中药"}, {"category": None}]
    assert await pa.list_categories() == ["OTC", "中药"]
    assert "SELECT DISTINCT category FROM products" in [c[0] for c in conn.calls][-1]


# ══ C1/C4/C6 行价解析 line_pricing ═════════════════════════════════════════════
@pytest.fixture
def lp(monkeypatch):
    tier = AsyncMock(return_value=None)
    mq = AsyncMock(return_value=None)
    monkeypatch.setattr(pa, "tier_price_for", tier)
    monkeypatch.setattr(pa, "agreement_min_qty", mq)
    return {"tier": tier, "mq": mq}


_P = {"product_id": "P1", "product_name": "维C", "unit": "盒"}


async def test_协议价优先不看阶梯(lp) -> None:
    lp["tier"].return_value = {"min_qty": 10, "price": 1.0}
    out = await line_pricing.resolve_line(_P, {"applicable_price": 30.0, "applicable_tier": "agreement",
                                              "vip_price": 28.0, "wholesale_price": 32.0}, 500, "C1")
    assert out["unit_price"] == 30.0 and out["tier"] == "agreement" and out["tier_note"] == ""
    lp["tier"].assert_not_awaited()
    assert out["unit"] == "盒" and out["notes"] == []


async def test_协议起订量不足_退回会员价并注明(lp) -> None:
    lp["mq"].return_value = 200
    out = await line_pricing.resolve_line(_P, {"applicable_price": 30.0, "applicable_tier": "agreement",
                                              "vip_price": 28.0, "wholesale_price": 32.0}, 100, "C1")
    assert out["unit_price"] == 28.0 and out["tier"] == "vip"
    assert out["notes"] == ["维C 协议价要求起订 200，本单 100 不足，按常规价"]
    # 没有会员价 → 退回正常批发价
    out = await line_pricing.resolve_line(_P, {"applicable_price": 30.0, "applicable_tier": "agreement",
                                              "vip_price": None, "wholesale_price": 32.0}, 100, "C1")
    assert out["unit_price"] == 32.0 and out["tier"] == "wholesale"
    # 够起订量 → 协议价照用
    out = await line_pricing.resolve_line(_P, {"applicable_price": 30.0, "applicable_tier": "agreement",
                                              "vip_price": 28.0, "wholesale_price": 32.0}, 200, "C1")
    assert out["unit_price"] == 30.0 and out["notes"] == []


async def test_阶梯价_批发零售各看各的档(lp) -> None:
    lp["tier"].return_value = {"min_qty": 100, "price": 28.0}
    out = await line_pricing.resolve_line(_P, {"applicable_price": 32.0, "applicable_tier": "wholesale"}, 150, None)
    assert out["unit_price"] == 28.0 and out["tier"] == "tier_wholesale" and out["tier_note"] == "满 100 享 ¥28.00"
    assert lp["tier"].await_args.args == ("P1", "wholesale", 150)
    out = await line_pricing.resolve_line(_P, {"applicable_price": 40.0, "applicable_tier": "retail"}, 150, "C1")
    assert lp["tier"].await_args.args == ("P1", "retail", 150) and out["tier"] == "tier_retail"
    lp["tier"].return_value = None
    out = await line_pricing.resolve_line(_P, {"applicable_price": 32.0, "applicable_tier": "wholesale"}, 5, None)
    assert out["unit_price"] == 32.0 and out["tier_note"] == ""


async def test_阶梯价_VIP取低(lp) -> None:
    lp["tier"].return_value = {"min_qty": 100, "price": 29.0}
    out = await line_pricing.resolve_line(_P, {"applicable_price": 28.0, "applicable_tier": "vip"}, 150, "C1")
    assert out["unit_price"] == 28.0 and out["tier"] == "vip"          # 阶梯比会员价贵 → 不动
    lp["tier"].return_value = {"min_qty": 100, "price": 26.0}
    out = await line_pricing.resolve_line(_P, {"applicable_price": 28.0, "applicable_tier": "vip"}, 150, "C1")
    assert out["unit_price"] == 26.0 and out["tier"] == "tier_wholesale"


async def test_rx与下架原样不报价_不查任何表(lp) -> None:
    for info in ({"applicable_price": None, "is_prescription": True, "applicable_tier": "rx_blocked"},
                 {"applicable_price": None, "off_shelf": True, "applicable_tier": "off_shelf"},
                 {"error": "产品价格不存在"}):
        out = await line_pricing.resolve_line(_P, info, 100, "C1")
        assert out["unit_price"] is None
    lp["tier"].assert_not_awaited()
    lp["mq"].assert_not_awaited()


async def test_阶梯或起订量查库失败_不拦报价(lp) -> None:
    lp["tier"].side_effect = RuntimeError("db down")
    lp["mq"].side_effect = RuntimeError("db down")
    out = await line_pricing.resolve_line(_P, {"applicable_price": 30.0, "applicable_tier": "agreement"}, 1, "C1")
    assert out["unit_price"] == 30.0
    out = await line_pricing.resolve_line(_P, {"applicable_price": 32.0, "applicable_tier": "wholesale"}, 1, None)
    assert out["unit_price"] == 32.0


# ══ 报价单 / 合同 集成 ═══════════════════════════════════════════════════════
@pytest.fixture
def docs(monkeypatch, tmp_path):
    monkeypatch.delenv("PRICE_TAX_RATE", raising=False)
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    cust = {"customer_id": "C1", "customer_name": "张三药店", "tier": "A", "is_vip": True}
    monkeypatch.setattr(quotation_gen, "fetch_customer_by_id", AsyncMock(return_value=cust))
    monkeypatch.setattr("poc_pharma.db.db_client.resolve_customer_ref", AsyncMock(return_value=(cust, "")))

    async def _prod(pid):
        return {"product_id": pid, "product_name": f"品{pid}", "spec": "标准", "unit": "盒" if pid == "P1" else ""}
    monkeypatch.setattr(quotation_gen, "fetch_product_by_id", _prod)
    monkeypatch.setattr(contract_gen, "fetch_product_by_id", _prod)

    async def _price(pid, cid=None):
        if pid == "P2":
            return {"product_id": pid, "applicable_price": 30.0, "applicable_tier": "agreement",
                    "vip_price": 28.0, "wholesale_price": 32.0, "factory_price": 20.0}
        return {"product_id": pid, "applicable_price": 32.0, "applicable_tier": "wholesale", "factory_price": 20.0}
    monkeypatch.setattr(quotation_gen, "lookup_price", _price)
    monkeypatch.setattr(contract_gen, "lookup_price", _price)
    captured: dict[str, Any] = {}
    monkeypatch.setattr(quotation_gen, "generate_quotation_pdf", lambda data, path: captured.update(q=data))
    monkeypatch.setattr(contract_gen, "generate_contract_docx", lambda data, path: captured.update(c=data))
    monkeypatch.setattr(quotation_gen, "company_display_name", AsyncMock(return_value="X公司"))
    monkeypatch.setattr(contract_gen, "company_display_name", AsyncMock(return_value="X公司"))
    monkeypatch.setattr("poc_pharma.shared.margin_gate.margin_gate", AsyncMock(return_value=(None, [])))

    async def _tier(pid, kind, qty):
        return {"min_qty": 100, "price": 28.0} if (pid == "P1" and qty >= 100) else None
    monkeypatch.setattr(pa, "tier_price_for", _tier)
    monkeypatch.setattr(pa, "agreement_min_qty", AsyncMock(return_value=200))
    return {"captured": captured, "tmp": tmp_path, "mp": monkeypatch}


async def test_报价单_阶梯价套档_起订量不足注明_单位带出(docs) -> None:
    r = await quotation_gen.generate_quotation("C1", ["P1", "P2"], [150, 100], output_dir=docs["tmp"])
    q = docs["captured"]["q"]
    assert q["items"][0]["unit_price"] == 28.0 and q["items"][0]["tier_note"] == "满 100 享 ¥28.00"
    assert q["items"][0]["unit"] == "盒" and q["items"][1]["unit"] == ""
    assert q["items"][1]["unit_price"] == 28.0          # 协议价起订 200·本单 100 → 退回会员价
    assert r["notes"] == ["品P2 协议价要求起订 200，本单 100 不足，按常规价"]
    assert r["total_amount"] == 150 * 28.0 + 100 * 28.0
    assert "tax" not in q and "tax" not in r             # 税率 0：一字不加


async def test_报价单与合同_含税行只在税率大于0时出现(docs) -> None:
    docs["mp"].setenv("PRICE_TAX_RATE", "6")
    r = await quotation_gen.generate_quotation("C1", ["P1"], [10], output_dir=docs["tmp"])
    q = docs["captured"]["q"]
    assert q["tax"]["tax_rate"] == 6.0 and q["tax"]["label"].startswith("含税（税率 6%）")
    assert r["tax"]["gross"] == 320.0 and r["tax"]["net"] == 301.89
    r = await contract_gen.generate_contract("C1", ["P1", "P2"], [150, 100], output_dir=docs["tmp"])
    c = docs["captured"]["c"]
    assert c["tax"]["tax_rate"] == 6.0 and r["tax"]["tax_rate"] == 6.0
    assert c["products"][0]["unit"] == "盒" and c["products"][0]["tier_note"] == "满 100 享 ¥28.00"
    assert r["notes"] == ["品P2 协议价要求起订 200，本单 100 不足，按常规价"]
    docs["mp"].delenv("PRICE_TAX_RATE")
    await contract_gen.generate_contract("C1", ["P1"], [1], output_dir=docs["tmp"])
    assert "tax" not in docs["captured"]["c"]


def test_pdf_报价单_带单位阶梯税行能生成(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    data = {"company_name": "X", "customer_name": "Y", "customer_tier": "A", "valid_until": "2026-12-31",
            "sales_person": "Z", "total_amount": 2800.0,
            "items": [{"product_name": "维C", "spec": "盒", "qty": 100, "unit_price": 28.0, "total": 2800.0,
                       "unit": "盒", "tier_note": "满 100 享 ¥28.00"}],
            "tax": money.tax_lines(2800.0)}
    out = tmp_path / "q.pdf"
    pdf_quotation.generate_quotation_pdf(data, out)
    assert out.exists() and out.stat().st_size > 1000
    data.pop("tax")
    pdf_quotation.generate_quotation_pdf(data, tmp_path / "q2.pdf")
    assert (tmp_path / "q2.pdf").exists()


def test_docx_合同_金额列真数_单位_税行_默认文案一字不变(tmp_path, monkeypatch) -> None:
    from docx import Document
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    data = {"contract_no": "T-1", "party_a": "A", "party_b": "B", "total_amount": 2800.0, "validity_months": 12,
            "products": [{"name": "维C", "spec": "盒", "qty": 100, "unit_price": 28.0, "total": 2800.0,
                          "unit": "盒", "tier_note": "满 100 享 ¥28.00"}]}
    out = tmp_path / "c.docx"
    contract_drafter.generate_contract_docx(data, out)
    d = Document(str(out))
    paras = [p.text for p in d.paragraphs]
    assert "本合同总金额为人民币 ¥2,800.00 元（含税）。" in paras          # 默认与原来逐字一样
    cells = [c.text for row in d.tables[0].rows for c in row.cells]
    assert "¥2,800.00" in cells and "100 盒" in cells and "维C（满 100 享 ¥28.00）" in cells
    monkeypatch.setenv("PRICE_TAX_RATE", "6")
    data["tax"] = money.tax_lines(2800.0)
    contract_drafter.generate_contract_docx(data, out)
    paras = [p.text for p in Document(str(out)).paragraphs]
    assert "本合同总金额为人民币 ¥2,800.00 元（含税，税率 6%）。" in paras
    assert any(p.startswith("税额 ¥158.49，不含税金额 ¥2,641.51") for p in paras)
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")
    data.pop("tax")
    contract_drafter.generate_contract_docx(data, out)
    paras = [p.text for p in Document(str(out)).paragraphs]
    assert "本合同总金额为马币 RM 2,800.00（含税）。" in paras


def test_C7_价格数字前不再写死人民币符号() -> None:
    from poc_pharma.agents.cockpit.capabilities import (
        inventory_advice_to_bitable,
        management_advice,
        morning_briefing,
        sales_analysis,
    )
    pat = re.compile(r"[¥￥]\s*\{|\"[¥￥]\"\s*\+|[¥￥] \{")
    for m in (sales_analysis, management_advice, morning_briefing, inventory_advice_to_bitable,
              pdf_quotation, contract_drafter, line_pricing, pw):
        src = inspect.getsource(m)
        assert not pat.search(src), f"{m.__name__} 还有写死的 ¥ 在价格数字前"
    # 我们自己追加的对话层函数全走 money（_money 已由主线改为 fmt）
    for fn in (cap.set_price_tiers, cap.set_promo_by_discount, cap.set_category_promo):
        assert not pat.search(inspect.getsource(fn))


async def test_query_product_带计价单位文案(monkeypatch) -> None:
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr(product_query, "fetch_price_by_product", AsyncMock(return_value={"wholesale_price": 1}))
    monkeypatch.setattr(product_query, "sensitive_categories", lambda: _RX)
    items = await product_query._attach_prices([
        {"product_id": "P1", "category": "OTC", "unit": "盒"},
        {"product_id": "P2", "category": "OTC"},
        {"product_id": "P3", "category": "受管制品类", "unit": "盒"},
    ])
    assert items[0]["price_unit"] == "每盒" and items[1]["price_unit"] == ""
    assert "price_unit" not in items[2] and items[2]["price"] is None      # 价格红线分支在前


# ══ Iris 对话层 ═════════════════════════════════════════════════════════════
_OTC = {"product_id": "P1", "product_name": "维C", "category": "OTC"}
_RXP = {"product_id": "P2", "product_name": "某受管制品", "category": "受管制品类"}


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    monkeypatch.setattr(cap, "_resolve_product", AsyncMock(return_value=(dict(_OTC), "")))
    monkeypatch.setattr(cap, "_resolve_customer",
                        AsyncMock(return_value=({"customer_id": "C1", "customer_name": "张三药店"}, "")))
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr("poc_pharma.shared.rx_categories.sensitive_categories", lambda: _RX)
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_kind", AsyncMock(return_value="p2p"))
    monkeypatch.setattr(cap, "_emit", AsyncMock())
    monkeypatch.setattr(cap, "_grace_open", AsyncMock(return_value=False))
    submitted = AsyncMock(return_value=42)
    monkeypatch.setattr("poc_pharma.shared.approval_gate.submit", submitted)
    stubs = {
        "clear_price_tiers": AsyncMock(return_value=2),
        "set_price_tier": AsyncMock(return_value={"ok": True, "row": {"tier_id": 1}}),
        "add_price": AsyncMock(return_value={"ok": True, "row": {"price_id": 11}}),
        "current_normal_price": AsyncMock(return_value={"factory_price": 40.0, "wholesale_price": 61.38,
                                                        "retail_price": 80.0, "vip_price": 55.0}),
        "products_in_category": AsyncMock(return_value=[]),
        "end_promos": AsyncMock(return_value=1),
        "set_product_unit": AsyncMock(return_value={"ok": True, "row": {}}),
        "set_agreement_min_qty": AsyncMock(return_value={"ok": True, "agreement_id": 9, "min_qty": 200}),
        "list_categories": AsyncMock(return_value=["OTC", "中药", "保健品", "西药"]),
    }
    for k, v in stubs.items():
        monkeypatch.setattr(pa, k, v)
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set("dash:1:sess")
    stubs["submitted"] = submitted
    stubs["mp"] = monkeypatch
    return stubs


def _as(monkeypatch, subj: str, role: str, name: str = "") -> None:
    from poc_pharma.shared import rbac
    monkeypatch.setattr(rbac, "subject_key", lambda: subj)
    monkeypatch.setattr(rbac, "role_of", lambda s: role)
    monkeypatch.setattr(rbac, "name_of", lambda s: name)


async def test_阶梯价_老板直办_旧档作废_按档排序(world) -> None:
    _as(world["mp"], "ou_boss", "boss", "Alex")
    r = await cap.set_price_tiers("维C", tiers=[{"min_qty": 500, "price": 26}, {"min_qty": 100, "price": 28}])
    assert r["status"] == "ok" and r["voided"] == 2 and "满 100 享 ¥28.00、满 500 享 ¥26.00" in r["reply"]
    assert "Alex" in r["reply"]
    world["clear_price_tiers"].assert_awaited_once()
    calls = [c.args for c in world["set_price_tier"].await_args_list]
    assert calls == [("P1", 100, 28.0), ("P1", 500, 26.0)]
    assert world["set_price_tier"].await_args.kwargs["price_kind"] == "wholesale"
    world["submitted"].assert_not_awaited()


async def test_阶梯价_经理落审批_受管制拒绝_校验(world) -> None:
    _as(world["mp"], "ou_mgr", "manager", "王经理")
    r = await cap.set_price_tiers("P1", "retail", [{"min_qty": 10, "price": 9}])
    assert r["status"] == "pending_approval" and r["ticket"] == 42
    assert world["submitted"].await_args.args[2].startswith("【阶梯价】") and "零售价阶梯价" in world["submitted"].await_args.args[2]
    world["set_price_tier"].assert_not_awaited()
    _as(world["mp"], "ou_boss", "boss")
    cap._resolve_product.return_value = (dict(_RXP), "")
    r = await cap.set_price_tiers("P2", tiers=[{"min_qty": 10, "price": 99.5}])
    assert r["status"] == "refused" and "99.5" not in r["reply"]
    world["clear_price_tiers"].assert_not_awaited()
    cap._resolve_product.return_value = (dict(_OTC), "")
    assert "至少一档" in (await cap.set_price_tiers("P1", tiers=[]))["reply"]
    assert "重复" in (await cap.set_price_tiers("P1", tiers=[{"min_qty": 1, "price": 1}, {"min_qty": 1, "price": 2}]))["reply"]
    assert "price_kind" in (await cap.set_price_tiers("P1", "vip", [{"min_qty": 1, "price": 1}]))["reply"]
    cap._resolve_product.return_value = (None, "「维」匹配到多个产品：A、B——是哪一个？")
    assert "是哪一个" in (await cap.set_price_tiers("维", tiers=[{"min_qty": 1, "price": 1}]))["reply"]


@pytest.mark.parametrize("pct,name", [(10, "九折"), (25, "七五折"), (15, "八五折"), (50, "五折"), (12.5, "8.75折")])
def test_折名(pct, name) -> None:
    assert cap._zhe(pct) == name


async def test_按折扣录活动_以正常价换算_回执带原价(world) -> None:
    _as(world["mp"], "ou_boss", "boss", "Alex")
    r = await cap.set_promo_by_discount("维C", 10, effective_to="2026-10-31")
    assert r["status"] == "ok" and r["prices"] == {"wholesale": 55.24, "retail": 72.0}
    assert "九折=批发价 ¥55.24（原 ¥61.38）、零售价 ¥72.00（原 ¥80.00）" in r["reply"]
    kw = world["add_price"].await_args.kwargs
    assert kw["wholesale"] == 55.24 and kw["retail"] == 72.0 and kw["vip"] is None
    assert str(kw["effective_to"]) == "2026-10-31" and kw["note"] == "九折活动"
    r = await cap.set_promo_by_discount("P1", 25, effective_to="2026-10-31", tiers=["vip"], note="清仓")
    assert world["add_price"].await_args.kwargs["vip"] == 41.25 and "七五折" in r["reply"]


async def test_按折扣录活动_边界与拒绝(world) -> None:
    _as(world["mp"], "ou_boss", "boss")
    assert "结束日" in (await cap.set_promo_by_discount("P1", 10))["reply"]
    assert "0~100" in (await cap.set_promo_by_discount("P1", 120, effective_to="2026-10-31"))["reply"]
    assert "tiers" in (await cap.set_promo_by_discount("P1", 10, effective_to="2026-10-31", tiers=["factory"]))["reply"]
    assert "格式" in (await cap.set_promo_by_discount("P1", 10, effective_to="月底"))["reply"]
    world["current_normal_price"].return_value = None
    assert "没有正常价" in (await cap.set_promo_by_discount("P1", 10, effective_to="2026-10-31"))["reply"]
    world["add_price"].assert_not_awaited()
    cap._resolve_product.return_value = (dict(_RXP), "")
    r = await cap.set_promo_by_discount("P2", 10, effective_to="2026-10-31")
    assert r["status"] == "refused"
    _as(world["mp"], "ou_mgr", "manager")
    cap._resolve_product.return_value = (dict(_OTC), "")
    world["current_normal_price"].return_value = {"wholesale_price": 10.0, "retail_price": 12.0}
    r = await cap.set_promo_by_discount("P1", 10, effective_to="2026-10-31")
    assert r["status"] == "pending_approval" and world["submitted"].await_args.args[2].startswith("【活动价】")


@pytest.mark.parametrize("ref,expect", [("OTC", "OTC"), ("otc", "OTC"), ("保健", "保健品"), ("保健品类", "保健品"),
                                        ("中药类", "中药")])
async def test_品类认口语(world, ref, expect) -> None:
    assert await cap._resolve_category(ref) == (expect, "")


async def test_品类认不出或歧义_反问(world) -> None:
    cat, why = await cap._resolve_category("药")
    assert cat is None and "是哪一个" in why and "中药" in why and "西药" in why
    cat, why = await cap._resolve_category("饮料")
    assert cat is None and "现有品类" in why and "保健品" in why
    assert (await cap._resolve_category(""))[0] is None


async def test_品类活动_逐品换算_跳过受管制与下架_批次号(world) -> None:
    _as(world["mp"], "ou_boss", "boss", "Alex")
    world["products_in_category"].return_value = [
        {"product_id": "P1", "product_name": "维C", "category": "OTC"},
        {"product_id": "P2", "product_name": "某受管制品", "category": "OTC"},
        {"product_id": "P3", "product_name": "下架品", "category": "OTC", "status": "off_shelf", "off_shelf_until": None},
        {"product_id": "P4", "product_name": "没价品", "category": "OTC"},
    ]

    async def _cnp(pid):
        return None if pid == "P4" else {"wholesale_price": 10.0, "retail_price": 20.0, "vip_price": None}
    world["current_normal_price"].side_effect = _cnp
    r = await cap.set_category_promo("otc", discount_pct=10, effective_to="2026-10-31", note="国庆")
    assert r["status"] == "ok" and r["done"] == ["维C"] and r["skipped_rx"] == ["某受管制品"]
    assert r["skipped_off_shelf"] == ["下架品"] and r["failed"] == ["没价品（没有正常价）"]
    assert r["batch"].startswith("品类活动#") and "受管制品种已跳过" in r["reply"] and "下架品已跳过" in r["reply"]
    kw = world["add_price"].await_args.kwargs
    assert kw["wholesale"] == 9.0 and kw["retail"] == 18.0 and kw["vip"] is None
    assert kw["note"].startswith("国庆｜品类活动#") and str(kw["effective_to"]) == "2026-10-31"
    assert "99" not in r["reply"]      # 受管制品只列名不出价
    # 统一零售价模式：只填零售格
    world["add_price"].reset_mock()
    r = await cap.set_category_promo("OTC", retail_price=5, effective_to="2026-10-31")
    kw = world["add_price"].await_args.kwargs
    assert kw["retail"] == 5.0 and kw.get("wholesale") is None and "零售价统一设为 ¥5.00" in r["reply"]


async def test_品类活动_敏感品类整类拒绝_二选一_审批(world) -> None:
    _as(world["mp"], "ou_boss", "boss")
    world["list_categories"].return_value = ["OTC", "受管制品类"]
    r = await cap.set_category_promo("受管制品类", discount_pct=10, effective_to="2026-10-31")
    assert r["status"] == "refused"
    r = await cap.cancel_category_promo("受管制品类")
    assert r["status"] == "refused"
    assert "二选一" in (await cap.set_category_promo("OTC", effective_to="2026-10-31"))["reply"]
    assert "二选一" in (await cap.set_category_promo("OTC", discount_pct=10, retail_price=5, effective_to="2026-10-31"))["reply"]
    assert "结束日" in (await cap.set_category_promo("OTC", discount_pct=10))["reply"]
    world["products_in_category"].return_value = [{"product_id": "P1", "product_name": "维C", "category": "OTC"}]
    _as(world["mp"], "ou_mgr", "manager")
    r = await cap.set_category_promo("OTC", discount_pct=10, effective_to="2026-10-31")
    assert r["status"] == "pending_approval"
    task = world["submitted"].await_args.args[2]
    assert task.startswith("【品类活动】") and "1 个按九折" in task
    world["add_price"].assert_not_awaited()


async def test_取消品类活动(world) -> None:
    _as(world["mp"], "ou_boss", "boss", "Alex")
    world["products_in_category"].return_value = [
        {"product_id": "P1", "product_name": "维C", "category": "OTC"},
        {"product_id": "P2", "product_name": "某受管制品", "category": "OTC"},
        {"product_id": "P5", "product_name": "没活动", "category": "OTC"},
    ]
    world["end_promos"].side_effect = lambda pid, **kw: 2 if pid == "P1" else 0
    r = await cap.cancel_category_promo("OTC")
    assert r["status"] == "ok" and r["touched"] == ["维C"] and r["count"] == 2
    assert "受管制品种未动：某受管制品" in r["reply"]
    assert [c.args[0] for c in world["end_promos"].await_args_list] == ["P1", "P5"]
    world["end_promos"].side_effect = None
    world["end_promos"].return_value = 0
    assert "不用取消" in (await cap.cancel_category_promo("OTC"))["reply"]


async def test_计价单位(world) -> None:
    _as(world["mp"], "ou_boss", "boss", "Alex")
    r = await cap.set_product_unit("维C", "盒")
    assert r["status"] == "ok" and r["unit"] == "盒" and "单价/盒" in r["reply"]
    assert world["set_product_unit"].await_args.args == ("P1", "盒")
    assert "16" in (await cap.set_product_unit("P1", "x" * 17))["reply"]
    r = await cap.set_product_unit("P1", "")
    assert r["status"] == "ok" and "不再带单位" in r["reply"]
    _as(world["mp"], "ou_mgr", "manager")
    r = await cap.set_product_unit("P1", "瓶")
    assert r["status"] == "pending_approval" and world["submitted"].await_args.args[2].startswith("【计价单位】")


async def test_协议起订量(world) -> None:
    _as(world["mp"], "ou_boss", "boss", "Alex")
    r = await cap.set_agreement_min_qty("张三药店", "维C", 200)
    assert r["status"] == "ok" and r["min_qty"] == 200 and "起订量设为 200" in r["reply"]
    assert world["set_agreement_min_qty"].await_args.args == ("C1", "P1", 200)
    r = await cap.set_agreement_min_qty("C1", "P1", 0)
    assert world["set_agreement_min_qty"].await_args.args == ("C1", "P1", None) and "不再限" in r["reply"]
    assert "负数" in (await cap.set_agreement_min_qty("C1", "P1", -5))["reply"]
    world["set_agreement_min_qty"].return_value = {"ok": False, "error": "先录协议价"}
    assert "先录协议价" in (await cap.set_agreement_min_qty("C1", "P1", 3))["reply"]
    cap._resolve_product.return_value = (dict(_RXP), "")
    assert (await cap.set_agreement_min_qty("C1", "P2", 3))["status"] == "refused"
    cap._resolve_product.return_value = (dict(_OTC), "")
    cap._resolve_customer.return_value = (None, "没找到客户「李四」")
    assert "李四" in (await cap.set_agreement_min_qty("李四", "P1", 3))["reply"]
    cap._resolve_customer.return_value = ({"customer_id": "C1", "customer_name": "张三药店"}, "")
    _as(world["mp"], "ou_mgr", "manager")
    r = await cap.set_agreement_min_qty("C1", "P1", 200)
    assert r["status"] == "pending_approval" and world["submitted"].await_args.args[2].startswith("【协议起订量】")


async def test_系统调用不能用C组写工具(world) -> None:
    _as(world["mp"], "", "")
    for coro in (cap.set_price_tiers("P1", tiers=[{"min_qty": 1, "price": 1}]),
                 cap.set_promo_by_discount("P1", 10, effective_to="2026-10-31"),
                 cap.set_product_unit("P1", "盒"), cap.set_agreement_min_qty("C1", "P1", 1)):
        r = await coro
        assert r["status"] == "refused" and "定时任务" in r["reply"]
    world["submitted"].assert_not_awaited()


# ══ Atlas ══════════════════════════════════════════════
@pytest.fixture
def atlas(monkeypatch):
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    monkeypatch.setattr(pw, "_resolve_product", AsyncMock(return_value=(dict(_OTC, stock=100), "")))
    monkeypatch.setattr(pw, "fetch_product_by_id", AsyncMock(return_value=dict(_OTC, stock=100)))
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr("poc_pharma.shared.rx_categories.sensitive_categories", lambda: _RX)
    stubs = {
        "record_competitor_price": AsyncMock(return_value={"ok": True, "row": {"id": 5}}),
        "list_competitor_prices": AsyncMock(return_value=[]),
        "current_price": AsyncMock(return_value={"wholesale_price": 30.0}),
        "current_normal_price": AsyncMock(return_value={"wholesale_price": 30.0, "factory_price": 20.0}),
    }
    for k, v in stubs.items():
        monkeypatch.setattr(pa, k, v)
    return stubs


async def test_记竞品价(atlas) -> None:
    r = await pw.record_competitor_price("维C", "甲家", 25, source="官网")
    assert r["status"] == "ok" and r["id"] == 5 and "竞品「甲家」价 ¥25.00（来源：官网）" in r["reply"]
    assert atlas["record_competitor_price"].await_args.args == ("P1", "甲家", 25.0)
    assert "负数" in (await pw.record_competitor_price("P1", "甲家", -1))["reply"]
    assert "数字" in (await pw.record_competitor_price("P1", "甲家", "x"))["reply"]
    pw._resolve_product.return_value = (dict(_RXP), "")
    r = await pw.record_competitor_price("P2", "甲家", 99.5)
    assert r["status"] == "refused" and "99.5" not in r["reply"]
    atlas["record_competitor_price"].assert_awaited_once()


async def test_竞品价对比_每家取最新_高低百分比(atlas) -> None:
    r = await pw.price_competitiveness("P1")
    assert r["status"] == "ok" and r["items"] == [] and "还没记过" in r["reply"]
    atlas["list_competitor_prices"].return_value = [
        {"product_id": "P1", "competitor": "甲家", "price": 26.0, "source": "官网", "noted_at": "2026-10-08"},
        {"product_id": "P1", "competitor": "乙家", "price": 30.0, "source": "", "noted_at": "2026-10-07"},
        {"product_id": "P1", "competitor": "甲家", "price": 40.0, "source": "", "noted_at": "2026-09-01"},   # 旧的不算
    ]
    r = await pw.price_competitiveness()
    it = r["items"][0]
    assert it["competitor_count"] == 2 and it["competitor_avg"] == 28.0 and it["our_wholesale"] == 30.0
    assert it["diff_pct"] == 7.1 and it["verdict"] == "高 7.1%"
    assert "我方批发价 ¥30.00 vs 竞品均价 ¥28.00" in r["reply"] and "高 7.1%" in r["reply"]
    atlas["current_price"].return_value = {"wholesale_price": 26.6}
    assert (await pw.price_competitiveness("P1"))["items"][0]["verdict"] == "低 5.0%"
    atlas["current_price"].return_value = None
    assert (await pw.price_competitiveness("P1"))["items"][0]["verdict"] == "我方暂无批发价"
    # 受管制品：按 ID 问 → 拒绝；全量里 → 跳过并点名
    pw.fetch_product_by_id.return_value = dict(_RXP)
    r = await pw.price_competitiveness()
    assert r["items"] == [] and r["skipped_rx"] == ["某受管制品"] and "26" not in r["reply"]
    pw._resolve_product.return_value = (dict(_RXP), "")
    assert (await pw.price_competitiveness("P2"))["status"] == "refused"


async def test_改价预演_只读_诚实说没有成交明细(atlas) -> None:
    r = await pw.simulate_price_change("维C", 27)
    assert r["status"] == "ok" and r["read_only"] is True
    assert r["unit_margin_old"] == 10.0 and r["unit_margin_new"] == 7.0 and r["price_change_pct"] == -10.0
    assert r["stock_value_old"] == 3000.0 and r["stock_value_new"] == 2700.0
    assert r["qty_basis"] == 100 and r["qty_basis_is_estimate"] is True
    assert r["monthly_revenue_delta"] == -300.0 and r["monthly_margin_delta"] == -300.0
    assert "没有按产品的成交明细" in r["reply"] and "列不出" in r["reply"] and "没有改任何价" in r["reply"]
    assert r["quotes_last_30d"] is None
    r = await pw.simulate_price_change("P1", 33, monthly_qty=500)
    assert r["qty_basis"] == 500 and r["qty_basis_is_estimate"] is False
    assert r["monthly_revenue_old"] == 15000.0 and r["monthly_revenue_new"] == 16500.0
    assert "按老板给的月销 500 件" in r["reply"] and "没有按产品的成交明细" not in r["reply"]
    r = await pw.simulate_price_change("P1", 15)
    assert "低于出厂价" in r["reply"]
    atlas["current_normal_price"].return_value = None
    assert "没法预演" in (await pw.simulate_price_change("P1", 27))["reply"]
    assert "负数" in (await pw.simulate_price_change("P1", -1))["reply"]
    pw._resolve_product.return_value = (dict(_RXP), "")
    r = await pw.simulate_price_change("P2", 99.5)
    assert r["status"] == "refused" and "99.5" not in r["reply"]


# ══ 登记四处 + 描述口径 ══════════════════════════════════════════════════════
def test_九个新工具登记齐_白名单_风险档_权限_人话名() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS
    from poc_pharma.agents.client.tool_runner import TOOL_DISPATCH as CD
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS
    from poc_pharma.agents.cockpit.tool_runner import TOOL_DISPATCH as KD
    from poc_pharma.dashboard_api import _TOOL_LABELS
    from poc_pharma.shared import rbac, tool_risk
    iris = {"set_price_tiers", "set_promo_by_discount", "set_category_promo", "cancel_category_promo",
            "set_product_unit", "set_agreement_min_qty"}
    atlas = {"record_competitor_price", "price_competitiveness", "simulate_price_change"}
    assert iris <= {t["name"] for t in CLIENT_TOOLS} and iris <= set(CD)
    assert atlas <= {t["name"] for t in COCKPIT_TOOLS} and atlas <= set(KD)
    for n in iris | atlas:
        assert n in tool_risk.TIERS and n in _TOOL_LABELS
    assert {n for n in iris if n != "set_product_unit"} <= {n for n, t in tool_risk.TIERS.items() if t == "money"}
    assert tool_risk.TIERS["price_competitiveness"] == "read" and tool_risk.TIERS["simulate_price_change"] == "read"
    assert iris <= rbac.ROLE_TOOLS["manager"] and atlas <= rbac.ROLE_TOOLS["manager"]
    assert not ((iris | atlas) & rbac.ROLE_TOOLS["sales"])
    for t in CLIENT_TOOLS + COCKPIT_TOOLS:
        if t["name"] in (iris | atlas) - {"price_competitiveness", "simulate_price_change"}:
            assert "不构成执行许可" in t["description"], t["name"]
        props = t["input_schema"]["properties"]
        if t["name"] in iris | atlas and "product_id" in props:
            assert "产品名" in props["product_id"]["description"], t["name"]
        if t["name"] in iris and "customer_id" in props:
            assert "客户名" in props["customer_id"]["description"], t["name"]
        if t["name"] in {"set_promo_by_discount", "set_category_promo"}:
            assert "当前时间" in t["description"] and "九折" in t["description"]


def test_清理会话上下文() -> None:
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set("")
