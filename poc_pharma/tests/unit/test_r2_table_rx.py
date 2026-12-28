"""（价格红线）：表格还原——合并单元格（rowspan）后几行、转置表（表头 = 品名 × 行名 = 钱）也要隐藏；有隐藏时回给同事的结果
带结构化标记（is_prescription / compliance_note），出口 filter_rx_price 才认得。
"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import table_restore as tr

RX = {"管制甲片"}
PH = tr.PLACEHOLDER


def test_rowspan_followup_rows_hidden() -> None:
    t = tr.parse_html_table("<table><tr><td>品名</td><td>规格</td><td>单价</td><td>数量</td></tr>"
                            "<tr><td rowspan=2>管制甲片</td><td>盒</td><td>¥88</td><td>3</td></tr>"
                            "<tr><td>箱</td><td>880</td><td>1</td></tr>"
                            "<tr><td>普通乙</td><td>盒</td><td>¥5</td><td>2</td></tr></table>")
    hidden, rx_rows = tr.guard_table(t, RX)
    g = t.grid()
    assert g[1][2] == PH and g[2][2] == PH, "合并单元格盖住的第二行价格也要藏"
    assert g[2][3] == "1" and g[3][2] == "¥5" and rx_rows == {1, 2} and hidden == 2


def test_transposed_table_hidden() -> None:
    t = tr.parse_html_table("<table><tr><td>项目</td><td>管制甲片</td><td>普通乙</td><td>合计</td></tr>"
                            "<tr><td>单价</td><td>88</td><td>5</td><td>93</td></tr>"
                            "<tr><td>数量</td><td>3</td><td>2</td><td>5</td></tr>"
                            "<tr><td>备注</td><td>¥88 起</td><td>-</td><td>-</td></tr></table>")
    hidden, _rows = tr.guard_table(t, RX)
    g = t.grid()
    assert g[1][1] == PH and g[3][1].startswith(PH), "表头是品名、行名是钱的格子 / 带价格写法的格子要藏"
    assert g[1][2] == "5" and g[2][1] == "3", "数量行与普通品照常"
    assert g[1][3] == PH, "合计列里的钱也藏（不然减一减倒推）"
    assert g[2][3] == "5" and t.rx_cols == {1}


def test_total_row_hidden_when_rx_row() -> None:
    t = tr.parse_html_table("<table><tr><td>品名</td><td>金额</td></tr>"
                            "<tr><td>管制甲片</td><td>300</td></tr><tr><td>普通乙</td><td>200</td></tr>"
                            "<tr><td>合计</td><td>500</td></tr></table>")
    tr.guard_table(t, RX)
    g = t.grid()
    assert g[1][1] == PH and g[3][1] == PH and g[2][1] == "200"


def test_colspan_money_header() -> None:
    t = tr.parse_html_table("<table><tr><td>品名</td><td colspan=2>单价</td></tr>"
                            "<tr><td>管制甲片</td><td>零售</td><td>88</td></tr></table>")
    tr.guard_table(t, RX)
    assert t.grid()[1][2] == PH


def test_plain_table_unchanged() -> None:
    t = tr.parse_html_table("<table><tr><td>品名</td><td>单价</td></tr><tr><td>普通乙</td><td>¥5</td></tr>"
                            "<tr><td>合计</td><td>¥5</td></tr></table>")
    assert tr.guard_table(t, RX) == (0, set()) and t.grid()[1][1] == "¥5" and t.grid()[2][1] == "¥5"


async def test_doc_api_marks_rx(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.doc_api as api

    async def _resolve(_u: Any, _r: str) -> tuple[str, bytes]:
        return "a.png", b"x"

    res: dict[str, Any] = {"ok": True, "summary": "s", "notes": [], "engine": "local", "tables": 1, "pictures": 0,
                           "unsure": 0, "hidden": 1, "rx": True, "name": "a.xlsx", "xlsx": b"PK"}

    async def _restore(*_a: Any, **_k: Any) -> dict[str, Any]:
        return dict(res)

    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    monkeypatch.setattr(api, "resolve_upload", _resolve)
    monkeypatch.setattr(tr, "restore", _restore)
    user = {"user_id": 1, "enterprise_id": 2, "role": "boss", "conv": "c"}
    out = await api.run_action(user, "table_excel", "upload:latest")
    assert out["is_prescription"] is True and "受管制" in out["compliance_note"]
    res.update(hidden=0, rx=False)
    out = await api.run_action(user, "table_excel", "upload:latest")
    assert "is_prescription" not in out and "compliance_note" not in out


async def test_doc_api_fields_marks_rx(monkeypatch: pytest.MonkeyPatch) -> None:
    """拆票据字段：单据里有受管制品（金额已隐藏）→ 回同事的结果同样带结构化标记。"""
    import poc_pharma.doc_api as api

    async def _resolve(_u: Any, _r: str) -> tuple[str, bytes]:
        return "a.png", b"x"

    st = {"rx": True}

    async def _eas(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"ok": True, "id": 1, "brief": [], "notes": [], "injection": False, "check": 0, "rx": st["rx"]}

    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    monkeypatch.setattr(api, "resolve_upload", _resolve)
    monkeypatch.setattr(api, "extract_and_save", _eas)
    user = {"user_id": 1, "enterprise_id": 2, "role": "boss", "conv": "c"}
    assert (await api.run_action(user, "fields", "upload:latest", doc_type="invoice"))["is_prescription"] is True
    st["rx"] = False
    assert "is_prescription" not in await api.run_action(user, "fields", "upload:latest", doc_type="invoice")
