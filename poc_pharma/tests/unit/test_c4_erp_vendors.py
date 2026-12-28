# ruff: noqa: N802
"""进销存 / 财务软件导出文件认家认表扩到海内外各家——列名资料完整性、各种编码 / 分隔符、DATEV 格式头、手动改列对应、待验证
列名一律提示核对、受管制品钱类字段照旧隐藏、暂存打包（没钥匙不带个人信息）。"""
from __future__ import annotations

import asyncio
import io
from typing import Any

import pytest

from poc_pharma.shared import erp_import as ei
from poc_pharma.shared import erp_vendors as ev
from poc_pharma.tests.unit._stable import stable


@pytest.fixture
def rx(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    from poc_pharma.shared import compute_guard
    names = {"管制品A", "RX-PROD"}

    async def _names() -> set[str]:
        return set(names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    return names


def _csv(rows: list[list[str]], *, sep: str = ",", enc: str = "utf-8") -> bytes:
    return "\n".join(sep.join(r) for r in rows).encode(enc)


def _xlsx(rows: list[list[Any]]) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── 资料完整性 ──────────────────────────────────────────────────────────────
def test_各家资料_字段都在统一字段表里_链接都是https_没有重复键() -> None:
    keys = [v.key for v in ev.VENDORS]
    assert len(keys) == len(set(keys))
    must = {"sql_account", "autocount", "xero", "qbo", "qbd", "netsuite", "sage50", "sage_bca", "exact", "datev", "odoo",
            "bc", "zoho_books", "visma", "fortnox", "tripletex", "freeagent", "pennylane", "cegid", "ebp", "moneybird",
            "twinfield", "holded", "a3", "teamsystem", "fatture_in_cloud", "lexware_office", "sevdesk", "sap_b1",
            "freshbooks", "sage_intacct", "myob", "yonyou", "kingdee", "grasp"}
    assert must <= set(keys), must - set(keys)
    for v in ev.VENDORS:
        assert v.docs and all(u.startswith("https://") for u in v.docs), v.key
        assert v.deploy in ("cloud", "local", "both")
        assert v.official or v.unverified or v.region == "cn", v.key
        if v.official:
            assert v.basis, f"{v.key}：有官方依据的列名必须写依据说明"
        for src in (v.official, v.unverified):
            for kind, flds in src.items():
                assert kind in ei.KINDS, (v.key, kind)
                for f, als in flds.items():
                    assert f in ei.FIELD_CN[kind], (v.key, kind, f)
                    assert als and all(isinstance(a, str) and a.strip() for a in als)


def test_国内三家按版本区分() -> None:
    eds = {v.key: {k for k, _n in v.editions} for v in ev.VENDORS if v.region == "cn"}
    assert eds["yonyou"] == {"u8", "tplus", "yonsuite"}
    assert eds["kingdee"] == {"k3wise", "k3cloud", "jdy", "xingchen"}
    assert eds["grasp"] == {"huihuang", "fenxiao", "cloud"}
    # 国内三家特征列与 那份一致（一处定义两处同用）
    for k in ("yonyou", "kingdee", "grasp"):
        assert ev.BY_KEY[k].hints == ei.VENDOR_HINTS[k]


def test_官方依据只放核过的那几项() -> None:
    off = {v.key: v.official for v in ev.VENDORS if v.official}
    assert set(off) == {"autocount", "qbo", "datev", "fec"}
    assert off["datev"]["journal"] == {"amount": ("Umsatz (ohne Soll/Haben-Kz)",),
                                       "contra": ("Gegenkonto (ohne BU-Schlüssel)",), "doc_no": ("Belegfeld 1",)}


# ── 认家认表 ──────────────────────────────────────────────────────────────────
def test_Xero_销售单样板_认出家与表_按经验对的列要核对(rx: set[str]) -> None:
    raw = _csv([["*ContactName", "EmailAddress", "*InvoiceNumber", "*InvoiceDate", "*DueDate", "InventoryItemCode",
                 "*Description", "*Quantity", "*UnitAmount", "*AccountCode", "*TaxType", "Currency"],
                ["ABC Trading", "a@b.co", "INV-001", "2026-11-01", "2026-12-01", "P1", "Widget", "2", "10.00", "200",
                 "OUTPUT", "MYR"]])
    out = asyncio.run(ei.preview("xero.csv", raw))
    assert out["ok"] and out["kind"] == "sales" and out["vendor_key"] == "xero" and out["vendor"] == "Xero"
    assert out["sample"][0]["order_no"] == "INV-001" and out["sample"][0]["qty"] == "2"
    assert set(out["check_fields"]) >= {"order_no", "price"}            # 全是待验证 → 一律提示核对
    assert out["_rows_total"] == 1


def test_DATEV_Buchungsstapel_分号_Windows1252_格式头跳过_官方列名不用核对(rx: set[str]) -> None:
    head = '"EXTF";700;21;"Buchungsstapel";13;20261116;;"";"";"";1001;12345;20260101;4;20261101;20261130;"";"";1;0;0;"EUR"'
    cols = ['"Umsatz (ohne Soll/Haben-Kz)"', '"Soll/Haben-Kennzeichen"', '"WKZ Umsatz"', '"Konto"',
            '"Gegenkonto (ohne BU-Schlüssel)"', '"BU-Schlüssel"', '"Belegdatum"', '"Belegfeld 1"', '"Buchungstext"']
    row = ['119,00', '"S"', '"EUR"', '10000', '8400', '""', '0111', '"RE-2026-17"', '"Müller GmbH Ware"']
    raw = "\n".join([head, ";".join(cols), ";".join(row)]).encode("cp1252")
    out = asyncio.run(ei.preview("EXTF_Buchungsstapel.csv", raw))
    assert out["ok"] and out["kind"] == "journal" and out["vendor_key"] == "datev"
    assert out["basis"]["amount"] == "official" and out["basis"]["doc_no"] == "official"
    assert "amount" not in out["check_fields"] and "account" in out["check_fields"]
    s = out["sample"][0]
    assert s["doc_no"] == "RE-2026-17" and s["amount"] == "119,00" and "Müller" in s["text"]


def test_FEC_法定格式_Tab分隔_官方列名(rx: set[str]) -> None:
    cols = ["JournalCode", "JournalLib", "EcritureNum", "EcritureDate", "CompteNum", "CompteLib", "CompAuxNum",
            "CompAuxLib", "PieceRef", "PieceDate", "EcritureLib", "Debit", "Credit", "EcritureLet", "DateLet",
            "ValidDate", "Montantdevise", "Idevise"]
    row = ["VT", "Ventes", "1", "20261101", "411000", "Clients", "C001", "Dupont", "F-17", "20261101", "Facture F-17",
           "120,00", "0,00", "", "", "20261102", "", "EUR"]
    out = asyncio.run(ei.preview("fec.txt", _csv([cols, row], sep="\t")))
    assert out["ok"] and out["kind"] == "journal" and out["vendor_key"] == "fec"
    assert {out["basis"][f] for f in ("date", "account", "doc_no", "debit", "credit")} == {"official"}


def test_QuickBooks_Online_商品_官方列名_有依据不用核对(rx: set[str]) -> None:
    raw = _xlsx([["Product/Service Name", "SKU", "Sales Price / Rate", "Income Account", "Quantity On Hand"],
                 ["Widget", "W-1", 12.5, "Sales", 3]])
    out = asyncio.run(ei.preview("qbo.xlsx", raw))
    assert out["kind"] == "products" and out["vendor_key"] == "qbo"
    assert out["basis"]["name"] == "official" and out["basis"]["price"] == "official"
    assert "name" not in out["check_fields"] and "code" in out["check_fields"]


def test_AutoCount_债务人_马来西亚(rx: set[str]) -> None:
    out = asyncio.run(ei.preview("debtor.csv", _csv([["AccNo", "CompanyName", "Phone1", "DebtorControlAcc"],
                                                     ["300-A001", "Kedai Ali Sdn Bhd", "0123456789", "300-0000"]])))
    assert out["kind"] == "customers" and out["vendor_key"] == "autocount" and out["basis"]["code"] == "official"


def test_各家特征列_英德荷意西法北欧都能认出家(rx: set[str]) -> None:
    cases = {
        "bc": ["No.", "Description", "Base Unit of Measure", "Unit Price", "Item Category Code"],
        "odoo": ["Order Reference", "Order Date", "Customer", "Order Lines/Product", "Order Lines/Quantity",
                 "Order Lines/Unit Price", "Total"],
        "exact": ["Artikelcode", "Omschrijving", "Verkoopprijs", "Artikelgroep"],
        "fortnox": ["Artikelnummer", "Benämning", "Försäljningspris", "Inköpspris"],
        "teamsystem": ["Codice articolo", "Descrizione", "Giacenza", "Magazzino"],
        "holded": ["Nombre", "NIF/CIF", "Razón social", "Email"],
        "lexware_office": ["Rechnungsnummer", "Rechnungsdatum", "Kunde", "Bruttobetrag", "Offener Betrag"],
        "myob": ["Co./Last Name", "Card ID", "Addr 1 - Line 1", "Addr 1 - Phone No. 1"],
        "sap_b1": ["CardCode", "CardName", "Phone1", "E_Mail"],
        "zoho_books": ["Item Name", "SKU", "Rate", "Usage unit", "Purchase Rate"],
    }
    for want, header in cases.items():
        a = ei.analyze(header)
        assert a["vendor"] == want and a["kind"], (want, a)


def test_认不出是哪家_也能按通用列名认表_都提示核对(rx: set[str]) -> None:
    out = asyncio.run(ei.preview("c.csv", _csv([["Customer Name", "Email", "Phone"], ["ABC", "x@y.z", "123"]])))
    assert out["kind"] == "customers" and out["vendor_key"] == "" and out["vendor"] == "没认出是哪家"
    assert set(out["check_fields"]) == {"name", "email", "phone"}


def test_编码_utf8带BOM_utf16_都认(rx: set[str]) -> None:
    rows = [["客户编码", "客户名称"], ["C1", "华东客户"]]
    for raw in (b"\xef\xbb\xbf" + _csv(rows), _csv(rows, enc="utf-16")):
        out = asyncio.run(ei.preview("c.csv", raw))
        assert out["kind"] == "customers" and out["sample"][0]["name"] == "华东客户"


# ── 手动改 ──────────────────────────────────────────────────────────────────
def test_手动选表的种类_改列对应_一列只给一个字段(rx: set[str]) -> None:
    raw = _csv([["编号", "品名", "数目"], ["A1", "螺丝", "5"]])
    out = asyncio.run(ei.preview("x.csv", raw))
    assert out["ok"] is False and out["reason"] == "unknown_kind" and out["_rows_total"] == 1
    out = asyncio.run(ei.preview("x.csv", raw, kind="inventory", mapping={"code": 0, "product": "品名", "qty": 2}))
    assert out["ok"] and out["kind"] == "inventory" and out["mapped"] == {"code": 0, "product": 1, "qty": 2}
    assert set(out["basis"].values()) == {"manual"} and out["check_fields"] == []
    out = asyncio.run(ei.preview("x.csv", raw, kind="inventory", mapping={"code": 1, "product": 1, "qty": 2}))
    assert out["mapped"] == {"product": 1, "qty": 2}                       # 后选的抢走了同一列
    out = asyncio.run(ei.preview("x.csv", raw, kind="inventory", mapping={"product": 1}))
    assert out["ok"] is False and out["reason"] == "missing_fields" and ["qty"] in out["missing"]


def test_人选了是哪家_照人选的(rx: set[str]) -> None:
    a = ei.analyze(["Name", "Email"], vendor="freshbooks")
    assert a["vendor"] == "freshbooks"


# ── 价格红线 ──────────────────────────────────────────────────────────────────
def test_受管制品那一行_钱类字段隐藏_按编号也算(rx: set[str]) -> None:
    raw = _csv([["*InvoiceNumber", "*ContactName", "InventoryItemCode", "*Description", "*Quantity", "*UnitAmount", "Total"],
                ["I1", "A", "RX-PROD", "Pills", "2", "88.00", "176.00"],
                ["I2", "A", "P2", "Widget", "1", "5.00", "5.00"]])
    out = asyncio.run(ei.preview("x.csv", raw))
    s0, s1 = out["sample"]
    assert s0["price"] == ei.HIDDEN and s0["amount"] == ei.HIDDEN and "88" not in stable(s0) and "176" not in stable(s0)
    assert s1["price"] == "5.00" and out["hidden_cells"] == 2


def test_名单读不到_钱类字段全部隐藏(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import compute_guard

    async def _none() -> None:
        return None
    monkeypatch.setattr(compute_guard, "restricted_names", _none)
    out = asyncio.run(ei.preview("x.csv", _csv([["Product/Service Name", "Sales Price / Rate"], ["W", "9.9"]])))
    assert out["sample"][0]["price"] == ei.HIDDEN and out["names_unavailable"] is True


# ── 大文件流式读 ────────────────────────────────────────────────────────────
def test_大文件按路径流式读_只读开头_按块出_续跑从断点(tmp_path: Any) -> None:
    p = tmp_path / "big.csv"
    with open(p, "w", encoding="utf-8") as fh:
        fh.write("库存表\n打印日期 2026-11-16\n")
        fh.write("Item Code,Item Name,On Hand\n")
        for i in range(1, 30001):
            fh.write(f"I{i},Widget {i},{i % 7}\n")
    header, sample, skip = ei.read_head("big.csv", str(p), 3)
    assert header == ["Item Code", "Item Name", "On Hand"] and skip == 2 and sample[0] == ["I1", "Widget 1", "1"]
    assert ei.count_rows("big.csv", str(p), skip) == 30000
    chunks = list(ei.iter_rows("big.csv", str(p), skip=skip, chunk=1000))
    assert len(chunks) == 30 and chunks[-1][-1][0] == "I30000"
    rest = list(ei.iter_rows("big.csv", str(p), skip=skip, start=29500, chunk=1000))
    assert len(rest) == 1 and rest[0][0][0] == "I29501" and len(rest[0]) == 500
    out = asyncio.run(ei.preview("big.csv", b"", path=str(p)))
    assert out["rows"] == 30000 and out["kind"] == "inventory" and len(out["sample"]) == ei.SAMPLE


def test_xlsx按路径流式读(tmp_path: Any) -> None:
    p = tmp_path / "x.xlsx"
    p.write_bytes(_xlsx([["物料编码", "物料名称", "基本单位"]] + [[f"M{i}", f"螺丝{i}", "个"] for i in range(1, 501)]))
    header, _sample, skip = ei.read_head("x.xlsx", str(p), 2)
    assert header[0] == "物料编码" and ei.count_rows("x.xlsx", str(p), skip) == 500
    assert sum(len(c) for c in ei.iter_rows("x.xlsx", str(p), skip=skip, chunk=100)) == 500


def test_个人信息列_登记过的列名加字眼都算() -> None:
    cols = ei.pii_columns(["Customer Name", "Phone", "业务员手机", "Contact Email 2", "Remark", "Steuernummer"])
    assert cols == {1, 2, 3, 5}


def test_新上限写明_单文件95MB_单次100万行(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ei.MAX_UPLOAD == 95 * 1024 * 1024
    monkeypatch.delenv("ERP_IMPORT_MAX_ROWS", raising=False)
    assert ei.import_max_rows() == 1_000_000
    monkeypatch.setenv("ERP_IMPORT_MAX_ROWS", "99999999")
    assert ei.import_max_rows() == ei.MAX_ROWS_HARD


def test_本文件不联网() -> None:
    import inspect
    src = inspect.getsource(ei) + inspect.getsource(ev)
    for bad in ("httpx", "requests.", "urllib.request", "aiohttp"):
        assert bad not in src
