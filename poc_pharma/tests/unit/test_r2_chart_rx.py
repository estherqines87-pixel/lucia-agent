"""（调用方这半·价格红线）：图表截图还原判「是不是钱」时把标题和单位算进去；标题 / 单位 / 整页认字里有受管制名 + 钱类系列
→ 整条置空（这里是调用方兜底）。
"""
from __future__ import annotations

import io
from typing import Any

import pytest

from poc_pharma.shared import chart_restore as cr
from poc_pharma.shared import doc_vision as dv

RX = {"管制甲片"}


def _spec(**over: Any) -> dict[str, Any]:
    raw = {"chart_type": "bar", "title": "", "unit": "", "x_labels": ["管制甲片", "普通乙"],
           "series": [{"name": "2025", "values": [88, 5]}], "labeled": True}
    raw.update(over)
    return cr.cross_check(cr.normalize(raw), "")


def test_title_says_price_counts_as_money() -> None:
    s, hidden = cr.guard(_spec(title="各产品单价对比"), RX)
    assert s is not None and hidden == 1 and (0, 0) in s["hidden"] and (0, 1) not in s["hidden"]
    assert "88" not in cr.summary([s]) and "5" in cr.summary([s])


def test_unit_only_money_still_works() -> None:
    s, hidden = cr.guard(_spec(unit="元"), RX)
    assert hidden == 1


def test_title_has_rx_name_money_series_all_hidden() -> None:
    s, hidden = cr.guard(_spec(title="管制甲片月度销售额", x_labels=["1月", "2月"],
                               series=[{"name": "销售额", "values": [100, 200]}]), RX)
    assert hidden == 2 and s["series"][0]["values"] == [None, None]
    assert "100" not in cr.summary([s]) and "200" not in cr.summary([s])


def test_ocr_has_rx_name_money_series_hidden() -> None:
    spec = _spec(title="月度金额", x_labels=["1月", "2月"], series=[{"name": "金额", "values": [100, 200]}])
    spec["_ocr"] = "月度金额 管制甲片 1月 2月 100 200"
    s, hidden = cr.guard(spec, RX)
    assert hidden == 2 and "_ocr" not in s


def test_quantity_series_with_rx_title_kept() -> None:
    s, hidden = cr.guard(_spec(title="管制甲片月度销量", unit="件", x_labels=["1月", "2月"],
                               series=[{"name": "销量", "values": [10, 20]}]), RX)
    assert hidden == 0 and s["series"][0]["values"] == [10.0, 20.0]


def test_names_unavailable_title_money_withheld() -> None:
    assert cr.guard(_spec(title="单价对比"), None)[0] is None


async def test_restore_end_to_end_and_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import Image

    import poc_pharma.doc_api as api
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(buf, format="PNG")

    async def _true(_e: Any) -> bool:
        return True

    async def _false(*_a: Any, **_k: Any) -> bool:
        return False

    async def _task(_img: Any, task: str) -> str:
        return "各产品单价对比 管制甲片 普通乙 88 5"

    async def _post(path: str, body: dict[str, Any], **kw: Any) -> dict[str, Any]:
        return {"ok": True, "chart_type": "bar", "title": "各产品单价对比", "unit": "", "labeled": True,
                "x_labels": ["管制甲片", "普通乙"], "series": [{"name": "2025", "values": [88, 5]}]}

    async def _names() -> Any:
        return RX

    async def _resolve(_u: Any, _r: str) -> tuple[str, bytes]:
        return "图.png", buf.getvalue()

    monkeypatch.setattr(dv, "local_ready", _true)
    monkeypatch.setattr(dv, "cloud_allowed", _false)
    monkeypatch.setattr(dv, "local_task", _task)
    monkeypatch.setattr(dv, "kbv_post", _post)
    monkeypatch.setattr(dv, "billing_ok", _true)
    monkeypatch.setattr(cr, "restricted_names", _names)
    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    monkeypatch.setattr(api, "resolve_upload", _resolve)
    out = await api.run_action({"user_id": 1, "enterprise_id": 2, "role": "boss", "conv": "c"}, "chart", "upload:latest")
    assert out["ok"] and out["stats"]["hidden"] == 1 and "88" not in out["summary"]
    assert out["is_prescription"] is True
    import base64

    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(base64.b64decode(out["files"][0]["b64"])))
    vals = [str(c.value) for row in wb["数据"].iter_rows() for c in row if c.value is not None]
    assert "88" not in vals and "88.0" not in vals and cr.PLACEHOLDER in vals


def test_ocr_name_on_axis_only_hides_that_cell() -> None:
    """图上本来就印着类别名：整页认字里有受管制名但对得上横轴 → 只藏那一格，普通品照出。"""
    spec = _spec(title="单价对比")
    spec["_ocr"] = "单价对比 管制甲片 普通乙 88 5"
    s, hidden = cr.guard(spec, RX)
    assert hidden == 1 and (0, 1) not in s["hidden"]
