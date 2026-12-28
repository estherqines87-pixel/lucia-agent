"""图表截图还原数字：只柱状 / 折线、标了数字逐个核对、没标标估读、价格红线、不做 3D。"""
from __future__ import annotations

import io
from typing import Any

import pytest

from poc_pharma.shared import chart_restore as cr
from poc_pharma.shared import doc_vision

RAW = {"chart_type": "bar", "title": "季度销量", "unit": "件", "x_labels": ["Q1", "Q2", "Q3"],
       "series": [{"name": "甲", "values": [120, 95.5, None]}, {"name": "乙", "values": [80, 1200]}],
       "labeled": True, "unsure": False}


def test_只认柱状和折线_补齐长度() -> None:
    s = cr.normalize(RAW)
    assert s and s["x"] == ["Q1", "Q2", "Q3"] and s["series"][1]["values"] == [80.0, 1200.0, None]
    assert cr.normalize({**RAW, "chart_type": "other"}) is None
    assert cr.normalize({**RAW, "x_labels": [], "series": []}) is None


def test_核对_标了数字的逐个对_没标的全是估读() -> None:
    s = cr.cross_check(cr.normalize(RAW), "季度销量 Q1 Q2 Q3 120 95.5 80 1,200")
    assert set(s["status"].values()) == {"ok"} and not s["estimated"]
    s = cr.cross_check(cr.normalize(RAW), "季度销量 120 95.5 80")
    assert s["status"][(1, 1)] == "check" and s["status"][(0, 0)] == "ok"
    s = cr.cross_check(cr.normalize({**RAW, "labeled": False}), "季度销量 Q1 Q2 Q3")
    assert s["estimated"] and set(s["status"].values()) == {"est"}


def test_价格红线_受管制品的钱类系列不出数_名单读不到整张不出() -> None:
    raw = {**RAW, "title": "单价", "unit": "元", "x_labels": ["管制甲片", "普通乙"],
           "series": [{"name": "单价", "values": [88, 5]}]}
    s, hidden = cr.guard(cr.cross_check(cr.normalize(raw), ""), {"管制甲片"})
    assert s is not None and hidden == 1 and (0, 0) in s["hidden"] and (0, 1) not in s["hidden"]
    assert "88" not in cr.summary([s]) and "5" in cr.summary([s])
    assert cr.guard(cr.cross_check(cr.normalize(raw), ""), None)[0] is None
    qty = cr.cross_check(cr.normalize({**RAW, "x_labels": ["管制甲片", "普通乙"]}), "")
    assert cr.guard(qty, {"管制甲片"})[1] == 0           # 数量类系列放行


def test_写excel_黄底待核对_灰底估读_说明写不做3d() -> None:
    from openpyxl import load_workbook
    s = cr.cross_check(cr.normalize(RAW), "120 80")
    data = cr.build_xlsx([s], source="图.png", engine="local", notes=[])
    wb = load_workbook(io.BytesIO(data))
    ws = wb["数据"]
    assert ws["A1"].value == "季度销量" and ws["B3"].value == 120 and ws["B4"].fill.fgColor.rgb.endswith("FFF59D")
    assert "3D" in "".join(str(c.value) for c in wb["说明"]["A"])


def _png() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (400, 300), "white").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def eng(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"local": True, "raw": {"ok": True, **RAW}, "ocr": "120 95.5 80 1200", "names": set()}

    async def _ready(_e: Any) -> bool:
        return st["local"]

    async def _cloud(_e: Any, _t: str = "", _s: str = "") -> bool:
        return False

    async def _post(path: str, body: dict[str, Any], **kw: Any) -> Any:
        assert path == "/v1/chart-data"
        return st["raw"]

    async def _task(_img: Any, task: str) -> str:
        return st["ocr"]

    async def _ok(_e: Any) -> bool:
        return True

    async def _names() -> Any:
        return st["names"]

    monkeypatch.setattr(doc_vision, "local_ready", _ready)
    monkeypatch.setattr(doc_vision, "cloud_allowed", _cloud)
    monkeypatch.setattr(doc_vision, "kbv_post", _post)
    monkeypatch.setattr(doc_vision, "local_task", _task)
    monkeypatch.setattr(doc_vision, "billing_ok", _ok)
    monkeypatch.setattr(cr, "restricted_names", _names)
    return st


async def test_编排_出xlsx_饼图如实说不支持_都不可用如实说(eng: dict[str, Any]) -> None:
    r = await cr.restore("销量.png", _png(), eid=1)
    assert r["ok"] and r["name"] == "销量_数据.xlsx" and r["charts"] == 1 and r["checks"] == 0 and not r["estimated"]
    eng["raw"] = {"ok": True, **RAW, "chart_type": "other"}
    r = await cr.restore("饼.png", _png(), eid=1)
    assert not r["ok"] and r["message"] == cr.MSG_TYPE
    eng["local"] = False
    assert (await cr.restore("销量.png", _png(), eid=1))["message"] == cr.MSG_NO_ENGINE
