# ruff: noqa: N802
"""扫描版图纸——只从认出来的字里整理（效果有限·如实标注）。"""
from __future__ import annotations

from poc_pharma.shared import scan_drawing as sd

OCR = """图名：一层平面图  比例 1:100  图号：A-101
会议室 23.5㎡   办公室  卫生间  走廊
R1 R1 R2 KD-3 R1
3600 3600 2400 6000 12000
"""


def test_编号_尺寸_面积_房间_图签() -> None:
    s = sd.summarize(OCR)
    assert dict(s["codes"]) == {"R1": 3, "R2": 1, "KD-3": 1, "A-101": 1}
    assert dict(s["dims"])[3600] == 2 and 12000 in dict(s["dims"])
    assert s["areas"] == [23.5] and 23 not in dict(s["dims"]), "面积数字不当尺寸"
    assert {"会议室", "办公室", "卫生间"} <= set(dict(s["rooms"]))
    assert s["title"]["图名"] == "一层平面图" and s["title"]["图号"] == "A-101"


def test_像不像图纸_与渲染如实标注() -> None:
    assert sd.looks_like_drawing("scan.jpg", OCR) and sd.looks_like_drawing("三层施工图.png", "")
    assert not sd.looks_like_drawing("发票.jpg", "金额 100 元")
    txt = sd.render(sd.summarize(OCR), "scan.jpg")
    assert "效果有限" in txt and "数不了图块" in txt and "R1 ×3" in txt
