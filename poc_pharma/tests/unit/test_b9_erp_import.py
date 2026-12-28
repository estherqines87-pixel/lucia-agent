# ruff: noqa: N802
"""接进销存 / 财务软件（只读）——导出文件认表认家、列对到统一字段、受管制品钱类字段隐藏、真接口一律即将开放。"""
from __future__ import annotations

import asyncio
import io
from typing import Any

import pytest

from poc_pharma.shared import erp_import as ei
from poc_pharma.tests.unit._stable import stable


def _xlsx(rows: list[list[Any]]) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def rx(monkeypatch: pytest.MonkeyPatch) -> None:
    # 起名单改用宽名单 compute_guard.restricted_names（审计口径·价格红线新出口一律宽名单）
    from poc_pharma.shared import compute_guard

    async def _names() -> set[str]:
        return {"管制品A"}
    monkeypatch.setattr(compute_guard, "restricted_names", _names)


def test_用友销售单_xlsx_标题行跳过_受管制品钱类隐藏(rx: None) -> None:
    raw = _xlsx([["销售订单列表"], ["打印日期 2026-11-15"],
                 ["单据号", "单据日期", "客户名称", "存货编码", "存货名称", "数量", "单价", "价税合计"],
                 ["XS001", "2026-11-01", "华东客户", "P001", "维C咀嚼片", 10, 12.5, 125],
                 ["XS002", "2026-11-02", "华东客户", "P002", "管制品A", 5, 88, 440]])
    out = asyncio.run(ei.preview("销售单.xlsx", raw))
    assert out["ok"] and out["kind"] == "sales" and out["vendor"] == "用友" and out["rows"] == 2
    s0, s1 = out["sample"]
    assert s0["product"] == "维C咀嚼片" and s0["amount"] == "125"
    assert s1["price"] == "【依规不显示】" and s1["amount"] == "【依规不显示】" and out["hidden_cells"] == 2
    assert "88" not in stable(s1) and "440" not in stable(s1)


def test_金蝶存货_管家婆客户_csv_gbk(rx: None) -> None:
    k = "物料编码,物料名称,规格型号,基本单位,物料分组\nM1,螺丝,M6,个,五金\n".encode("gb18030")
    out = asyncio.run(ei.preview("物料.csv", k))
    assert out["kind"] == "products" and out["vendor"] == "金蝶" and out["sample"][0]["name"] == "螺丝"
    g = "往来单位编号,往来单位名称,联系人,电话\nC1,某超市,王,138\n".encode()
    out = asyncio.run(ei.preview("客户.csv", g))
    assert out["kind"] == "customers" and out["vendor"] == "管家婆"


def test_名单读不到_所有钱类字段从严隐藏(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import compute_guard

    async def _boom() -> set[str]:
        raise RuntimeError("x")
    monkeypatch.setattr(compute_guard, "restricted_names", _boom)
    raw = "单据编号,日期,客户,物料名称,数量,价税合计\nD1,2026-11-01,甲,维C,1,10\n".encode()
    out = asyncio.run(ei.preview("s.csv", raw))
    assert out["sample"][0]["amount"] == "【依规不显示】"


def test_认不出的表_老xls_空表() -> None:
    out = asyncio.run(ei.preview("x.csv", "甲,乙\n1,2\n".encode()))
    assert out["ok"] is False and out["reason"] == "unknown_kind"
    with pytest.raises(ValueError):
        ei.read_table("老版.xls", b"\xd0\xcf\x11\xe0")
    assert asyncio.run(ei.preview("e.csv", "存货名称\n".encode()))["ok"] is False


def test_真接口_一律即将开放_不调外部() -> None:
    assert {c["state"] for c in ei.connectors_view()} == {"coming_soon"}
    import inspect
    src = inspect.getsource(ei)
    for bad in ("httpx", "requests.", "urllib.request"):
        assert bad not in src
