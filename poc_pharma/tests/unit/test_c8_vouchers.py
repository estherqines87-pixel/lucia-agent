# ruff: noqa: N802
"""C8-5 凭证起草（只起草不记账）：借贷与金额全按规则算·AI 只在固定费用科目里选且不给金额·受管制品那张不出金额不进导出 ·
导出七种格式（各家标「待真实样本验证」）只生成文件·永远不写任何会计软件 · 能力「凭证起草」出厂老板 + 经理。"""
from __future__ import annotations

import base64
import csv
import inspect
import io
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import voucher_draft as vd
from poc_pharma.shared import voucher_export as vx
from poc_pharma.tests.unit._stable import stable

ME = "某某贸易有限公司"
CFG = {"standard": "cn_cas", "codes": dict(vd.STANDARDS["cn_cas"]["codes"]), "names": {}, "voucher_word": "记",
       "xero_tax_rate": "Tax Exempt", "datev": {"consultant": "1234567", "client": "12345", "fy_start": "0101", "account_len": 4}}


def _sides(v: dict[str, Any]) -> list[tuple[str, str, str | None]]:
    return [(ln["side"], ln["key"], ln["amount"]) for ln in v["lines"]]


# ══════════ 规则 ══════════
def test_销项发票_借应收_贷收入与销项税() -> None:
    f = {"buyer_name": "华东客户", "seller_name": "某某贸易", "invoice_no": "No.1", "issue_date": "2026-11-01",
         "amount": "1000.00", "tax": "130.00", "total": "1130.00"}
    v = vd.from_invoice(f, [], ME, set(), False)
    assert v["direction"] == "sales" and v["date"] == "2026-11-01"
    assert _sides(v) == [("debit", "ar", "1130.00"), ("credit", "revenue", "1000.00"), ("credit", "vat_out", "130.00")]
    assert vd.balanced(v["lines"]) and v["lines"][0]["aux"] == "华东客户" and v["notes"] == []


def test_进项发票_品名对得上产品记库存_对不上待定() -> None:
    f = {"buyer_name": ME, "seller_name": "甲供应", "issue_date": "2026-11-02", "amount": "100", "tax": "13", "total": "113"}
    v = vd.from_invoice(f, [{"name": "维C片"}], ME, {"维c片"}, False)
    assert _sides(v) == [("debit", "inventory", "100.00"), ("debit", "vat_in", "13.00"), ("credit", "ap", "113.00")]
    v = vd.from_invoice(f, [{"name": "打印纸"}], ME, {"维c片"}, False)
    assert v["lines"][0]["key"] == "suspense" and vd.NOTE_SUSPENSE in v["notes"]


def test_税额没认出_对不上_按价税合计一行_写明请核对() -> None:
    f = {"buyer_name": "客户", "seller_name": ME, "total": "500"}
    v = vd.from_invoice(f, [], ME, set(), False)
    assert _sides(v) == [("debit", "ar", "500.00"), ("credit", "revenue", "500.00")] and vd.NOTE_TAX in v["notes"]
    f = {"buyer_name": "客户", "seller_name": ME, "amount": "400", "tax": "50", "total": "500"}
    v = vd.from_invoice(f, [], ME, set(), False)
    assert _sides(v) == [("debit", "ar", "500.00"), ("credit", "revenue", "500.00")] and vd.NOTE_MISMATCH in v["notes"]


def test_认不出买卖方向_不起草借贷() -> None:
    v = vd.from_invoice({"buyer_name": "甲", "seller_name": "乙", "total": "10"}, [], ME, set(), False)
    assert v["direction"] == "unknown" and v["lines"] == [] and vd.NOTE_DIRECTION in v["notes"]


def test_受管制品_凭证不出金额() -> None:
    f = {"buyer_name": ME, "seller_name": "甲供应", "total": "880"}
    v = vd.from_invoice(f, [{"name": "管制品X"}], ME, set(), True)
    assert v["hidden"] and all(ln["amount"] is None for ln in v["lines"]) and "880" not in stable(v, ensure_ascii=False)
    r = vd.from_receipt("某客户", Decimal("88"), date(2026, 11, 1), "T1", True)
    assert all(ln["amount"] is None for ln in r["lines"]) and vd.NOTE_RX in r["notes"]
    r = vd.from_receipt("某客户", Decimal("88"), date(2026, 11, 1), "SO1", False)
    assert _sides(r) == [("debit", "bank", "88.00"), ("credit", "ar", "88.00")] and "订单 SO1" in r["summary"]


# ══════════ 起草 / 改 / AI 建议 ══════════
def _doc(i: int, fields: dict[str, str], items: list[dict[str, str]], masked: bool = False) -> dict[str, Any]:
    return {"id": i, "doc_type": "invoice", "source": "inv.jpg", "decided_at": None,
            "result": {"fields": [{"key": k, "value": v} for k, v in fields.items()]
                       + ([{"key": "total", "value": "【依规不显示】"}] if masked else []),
                       "items": [{"cells": [{"key": k, "value": v} for k, v in it.items()]} for it in items]}}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    from poc_pharma.shared import insights_data as idata
    st: dict[str, Any] = {"docs": [], "payments": [], "orders": [], "ai": None, "materials": []}

    async def _docs(eid: Any, types: Any, limit: int = 500) -> list[Any]:
        return st["docs"]

    async def _name(eid: Any) -> str:
        return ME

    async def _names() -> set[str]:
        return {"管制品X"}

    async def _load(eid: Any, today: Any = None) -> dict[str, Any]:
        return {"orders": st["orders"], "payments": st["payments"]}

    async def _prods(eid: Any) -> set[str]:
        return {"维c片"}
    monkeypatch.setattr(idata, "confirmed_docs", _docs)
    monkeypatch.setattr(idata, "enterprise_name", _name)
    monkeypatch.setattr(idata, "restricted_names", _names)
    monkeypatch.setattr(idata, "load", _load)
    monkeypatch.setattr(vd, "_product_names", _prods)
    from poc_pharma.shared import biz_llm

    async def _structure(eid: Any, system: str, material: str, *, purpose: str, **kw: Any) -> Any:
        st["materials"].append((material, purpose))
        return st["ai"]
    monkeypatch.setattr(biz_llm, "structure", _structure)
    yield st
    biz_store.use_postgres()


async def test_起草_同一来源只一次_受管制那张计数_收款按日期(env: Any) -> None:
    env["docs"] += [_doc(1, {"buyer_name": "客户", "seller_name": ME, "issue_date": "2026-11-05", "total": "100"}, []),
                    _doc(2, {"buyer_name": ME, "seller_name": "甲", "issue_date": "2026-11-06"}, [{"name": "管制品X"}], masked=True),
                    _doc(3, {"buyer_name": "客户", "seller_name": ME, "issue_date": "2025-01-01", "total": "9"}, [])]
    env["orders"] = [{"ref": "orders:SO1", "no": "SO1", "customer": "华东", "item_text": ""}]
    env["payments"] = [{"order_ref": "orders:SO1", "paid_date": date(2026, 11, 10), "amount": Decimal("100")},
                       {"order_ref": "orders:SO1", "paid_date": date(2026, 1, 1), "amount": Decimal("5")}]
    r = await vd.draft_from_sources(7, {"name": "王总", "user_id": 1}, since=date(2026, 11, 1), until=date(2026, 11, 16))
    assert r["created"] == 3 and r["hidden"] == 1 and r["skipped_existing"] == 0
    r2 = await vd.draft_from_sources(7, {"name": "王总"}, since=date(2026, 11, 1), until=date(2026, 11, 16))
    assert r2["created"] == 0 and r2["skipped_existing"] == 3
    vs = {v["ref"]: v for v in await vd.list_vouchers(7)}
    assert set(vs) == {"doc:1", "doc:2", "recon:orders:SO1"}
    assert vs["doc:1"]["lines"][0]["code"] == "1122" and vs["doc:1"]["balanced"]
    assert vs["doc:2"]["hidden"] and not vs["doc:2"]["balanced"]


async def test_改_必须借贷平衡_受管制那张不许填金额(env: Any) -> None:
    env["docs"] += [_doc(1, {"buyer_name": ME, "seller_name": "甲", "issue_date": "2026-11-05", "total": "113"}, [{"name": "打印纸"}]),
                    _doc(2, {"buyer_name": ME, "seller_name": "甲", "issue_date": "2026-11-06"}, [{"name": "管制品X"}], masked=True)]
    await vd.draft_from_sources(7, {}, since=date(2026, 11, 1), until=date(2026, 11, 16))
    vs = {v["ref"]: v for v in await vd.list_vouchers(7)}
    v1 = vs["doc:1"]
    with pytest.raises(ValueError):
        await vd.edit(7, {}, v1["id"], [{"side": "debit", "key": "exp_admin", "amount": "113"},
                                        {"side": "credit", "key": "ap", "amount": "100"}])
    with pytest.raises(ValueError):
        await vd.edit(7, {}, v1["id"], [{"side": "debit", "key": "rm -rf", "amount": "1"}])
    v = await vd.edit(7, {"name": "会计"}, v1["id"], [{"side": "debit", "key": "exp_admin", "amount": "113"},
                                                    {"side": "credit", "key": "ap", "amount": "113", "aux": "甲"}], "办公用品")
    assert v["balanced"] and v["summary"] == "办公用品" and vd.NOTE_SUSPENSE not in v["notes"] and v["lines"][0]["code"] == "6602"
    with pytest.raises(ValueError):
        await vd.edit(7, {}, vs["doc:2"]["id"], [{"side": "debit", "key": "bank", "amount": "1"},
                                                {"side": "credit", "key": "ar", "amount": "1"}])


async def test_AI建议科目_只在固定科目里选_不给金额_选不出不动(env: Any) -> None:
    env["docs"] += [_doc(1, {"buyer_name": ME, "seller_name": "文具店", "issue_date": "2026-11-05", "amount": "100", "tax": "13",
                             "total": "113"}, [{"name": "打印纸"}])]
    await vd.draft_from_sources(7, {}, since=date(2026, 11, 1), until=date(2026, 11, 16))
    vid = (await vd.list_vouchers(7))[0]["id"]
    env["ai"] = {"key": "run_shell", "why": "x"}
    assert (await vd.suggest(7, [vid]))["suggested"] == 0
    env["ai"] = {"key": "exp_admin", "why": "办公耗材"}
    assert (await vd.suggest(7, [vid]))["suggested"] == 1
    v = vd.view(await vd.get(7, vid))
    assert v["ai"] and v["lines"][0]["key"] == "exp_admin" and any("AI 建议" in n for n in v["notes"])
    mat, purpose = env["materials"][-1]
    assert purpose == "voucher" and "打印纸" in mat and "113" not in mat and "100" not in mat


# ══════════ 导出 ══════════
def _v(i: int, lines: list[tuple[str, str, str, str]], summary: str = "销售发票", **kw: Any) -> dict[str, Any]:
    ls = [{"side": s, "key": k, "amount": a, "aux": aux, "code": CFG["codes"].get(k, ""), "name": vd.ACCOUNTS[k][0]}
          for s, k, a, aux in lines]
    return {"id": i, "status": "draft", "date": "2026-11-05", "summary": summary, "lines": ls, "hidden": False,
            "balanced": vd.balanced(ls), **kw}


SALE = [("debit", "ar", "1130.00", "华东客户"), ("credit", "revenue", "1000.00", ""), ("credit", "vat_out", "130.00", "")]


def _csv_rows(res: dict[str, Any], enc: str = "utf-8-sig", delim: str = ",") -> list[list[str]]:
    return list(csv.reader(io.StringIO(base64.b64decode(res["content_b64"]).decode(enc)), delimiter=delim))


def test_七种格式都能出_都标待真实样本验证() -> None:
    assert {f["key"] for f in vx.formats_view()} == {"yonyou", "kingdee", "sql_account", "autocount", "xero", "quickbooks", "datev"}
    assert all(f["verified"] is False and "待真实样本验证" in f["note"] for f in vx.formats_view())
    for fmt in vx.FORMATS:
        res = vx.build([_v(1, SALE)], fmt, CFG)
        assert res["ids"] == [1] and res["content_b64"] and "没有写进任何会计软件" in res["note"], fmt


def test_xlsx_用友_一行一分录_借贷分列() -> None:
    from openpyxl import load_workbook
    res = vx.build([_v(1, SALE), _v(2, [("debit", "bank", "50.00", ""), ("credit", "ar", "50.00", "乙")], "=HYPERLINK(1)")],
                   "yonyou", CFG)
    ws = load_workbook(io.BytesIO(base64.b64decode(res["content_b64"]))).active
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0][:9] == ("凭证类别", "凭证号", "制单日期", "附单据数", "摘要", "科目编码", "科目名称", "借方金额", "贷方金额")
    assert rows[1][1] == 1 and rows[1][5] == "1122" and rows[1][7] == 1130 and rows[1][8] is None
    assert rows[4][1] == 2 and rows[4][4] == "'=HYPERLINK(1)"            # 文字格防公式


def test_xero_借正贷负_同一张合计为零() -> None:
    rows = _csv_rows(vx.build([_v(7, SALE)], "xero", CFG))
    assert rows[0][:6] == ["*Narration", "*Date", "Description", "*AccountCode", "*TaxRate", "*Amount"]
    amts = [Decimal(r[5]) for r in rows[1:]]
    assert amts == [Decimal("1130.00"), Decimal("-1000.00"), Decimal("-130.00")] and sum(amts) == 0
    assert rows[1][1] == "05/11/2026" and rows[1][0].endswith("#7")


def test_quickbooks_借贷两列_月日年() -> None:
    rows = _csv_rows(vx.build([_v(3, SALE)], "quickbooks", CFG))
    assert rows[0] == ["Journal No", "Journal Date", "Account", "Debits", "Credits", "Description", "Name"]
    assert rows[1][1] == "11/05/2026" and rows[1][3] == "1130.00" and rows[2][4] == "1000.00"


def test_datev_一借多贷拆成对_分号_逗号小数_日月四位() -> None:
    res = vx.build([_v(9, SALE)], "datev", {**CFG, "codes": vd.STANDARDS["de_skr03"]["codes"],
                                           "datev": {"consultant": "1001", "client": "7", "fy_start": "0101", "account_len": 4}})
    raw = base64.b64decode(res["content_b64"])
    rows = list(csv.reader(io.StringIO(raw.decode("cp1252")), delimiter=";"))
    assert rows[0][:5] == ["EXTF", "700", "21", "Buchungsstapel", "13"] and rows[0][10:14] == ["1001", "7", "20260101", "4"]
    assert rows[1][:2] == ["Umsatz (ohne Soll/Haben-Kz)", "Soll/Haben-Kennzeichen"]
    # 一借（应收）多贷：按贷方逐行、对方科目 = 应收
    assert [(r[0], r[1], r[6], r[7], r[9]) for r in rows[2:]] == [("1000,00", "H", "8400", "1400", "0511"),
                                                               ("130,00", "H", "1776", "1400", "0511")]
    both = [("debit", "bank", "60.00", ""), ("debit", "exp_admin", "40.00", ""), ("credit", "ar", "70.00", ""),
            ("credit", "revenue", "30.00", "")]
    res = vx.build([_v(10, both)], "datev", CFG)
    assert res["ids"] == [] and "DATEV 一行只能记一借一贷" in res["skipped"][0]["reason"]


def test_不能导出的逐张说原因() -> None:
    hidden = _v(1, SALE, hidden=True)
    sus = _v(2, [("debit", "suspense", "10.00", ""), ("credit", "ap", "10.00", "")])
    nocode = _v(3, SALE)
    no_ar = {**CFG, "codes": {k: c for k, c in CFG["codes"].items() if k != "ar"}}
    unb = _v(4, [("debit", "bank", "10.00", ""), ("credit", "ar", "9.00", "")])
    gone = _v(5, SALE, status="discarded")
    res = vx.build([hidden, sus, unb, gone], "kingdee", CFG)
    res2 = vx.build([nocode, _v(6, [("debit", "bank", "1.00", ""), ("credit", "revenue", "1.00", "")])], "kingdee", no_ar)
    why = {s["id"]: s["reason"] for s in res["skipped"] + res2["skipped"]}
    assert res["ids"] == [] and res2["ids"] == [6]
    assert "受管制" in why[1] and "待定科目" in why[2] and "编码" in why[3] and "借贷不平" in why[4] and why[5] == "已放弃"
    assert vx.build([nocode], "quickbooks", no_ar)["ids"] == [3]        # QuickBooks 按科目名称，不强求编码


async def test_导出后标已导出_只生成文件(env: Any) -> None:
    env["docs"] += [_doc(1, {"buyer_name": "客户", "seller_name": ME, "issue_date": "2026-11-05", "amount": "100", "tax": "13",
                             "total": "113"}, [])]
    await vd.draft_from_sources(7, {}, since=date(2026, 11, 1), until=date(2026, 11, 16))
    vid = (await vd.list_vouchers(7))[0]["id"]
    res = await vx.export(7, [vid], "xero")
    assert res["ids"] == [vid]
    v = vd.view(await vd.get(7, vid))
    assert v["status"] == "exported" and v["exported_fmt"] == "xero"
    for mod in (vd, vx):
        src = inspect.getsource(mod)
        for bad in ("httpx", "requests.", "urllib.request", "smtplib", "aiohttp"):
            assert bad not in src, (mod.__name__, bad)


async def test_科目对照_换体系_自己的编码优先_待定科目永远没编码(env: Any) -> None:
    c = await vd.set_cfg(7, {"name": "王总"}, {"standard": "cn_small", "codes": {"bank": "100201", "suspense": "9999"}})
    assert c["standard"] == "cn_small" and c["codes"]["bank"] == "100201" and c["codes"]["revenue"] == "5001"
    assert "suspense" not in c["codes"]
    with pytest.raises(ValueError):
        await vd.set_cfg(7, {}, {"standard": "hack"})


# ══════════ 权限 ══════════
def test_能力_老板永远能_权限管控关着只老板经理_开着按能力判(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import capability_policy as cp
    from poc_pharma.shared import rbac
    assert cp.GROUPS["voucher"][2] == frozenset({"voucher_draft"}) and cp.GROUPS["voucher"][0] == "凭证起草"
    assert "voucher_draft" in rbac.ROLE_TOOLS["manager"] and "voucher_draft" not in rbac.ROLE_TOOLS["sales"]
    assert "business_alerts" in cp.GROUPS["biz_data"][2]
    monkeypatch.setattr(rbac, "_enabled", lambda: False)
    assert vd.can_use({"role": "boss"}) and vd.can_use({"role": "manager"}) and not vd.can_use({"role": "sales"})
    monkeypatch.setattr(rbac, "_enabled", lambda: True)
    seen: list[str] = []

    def _cu(tool: str) -> bool:
        from poc_pharma.shared import operator_context
        seen.append(f"{tool}:{operator_context.current_web_uid.get()}")
        return True
    monkeypatch.setattr(rbac, "can_use", _cu)
    assert vd.can_use({"role": "sales", "user_id": 9}) and seen == ["voucher_draft:9"]


async def test_Atlas两个工具_非老板经理拒_已登记进工具表(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.cockpit import tool_runner as tr
    from poc_pharma.shared import insights, rbac
    assert {"business_alerts", "voucher_draft"} <= {t["name"] for t in tr.COCKPIT_TOOLS}
    assert tr.TOOL_DISPATCH["voucher_draft"] is vd.voucher_draft_tool
    monkeypatch.setattr(rbac, "sees_factory_price", lambda: False)
    assert "只给老板和经理" in (await vd.voucher_draft_tool())["error"]
    assert "只给老板和经理" in (await insights.business_alerts_tool())["error"]
    for t in (vd.VOUCHER_TOOL_SCHEMA, insights.ALERTS_TOOL_SCHEMA):
        assert '\\"' not in t["description"] and "不构成执行许可" in t["description"]


def test_非中国准则_摘要与科目名用英文_DATEV文件写不了汉字() -> None:
    en_cfg = {**CFG, "standard": "de_skr03"}
    assert vd.lang_of(en_cfg) == "en" and vd.lang_of(CFG) == "zh"
    assert vd.account_name("ar", en_cfg) == "Accounts receivable" and vd.account_name("ar", CFG) == "应收账款"
    v = vd.from_invoice({"buyer_name": "ABC GmbH", "seller_name": ME, "invoice_no": "R-1", "total": "10"}, [], ME, set(),
                        False, "en")
    assert v["summary"] == "Sales invoice R-1 ABC GmbH"
    assert vd.from_receipt("ABC", Decimal("1"), None, "", False, "en")["summary"] == "Payment from ABC"
    assert vd.summary_for("receipt", "zh", party="") == "收到客户货款"
