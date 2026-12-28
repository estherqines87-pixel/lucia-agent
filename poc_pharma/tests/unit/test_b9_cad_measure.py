# ruff: noqa: N802
"""图纸读尺寸和面积（读取侧）。

尺寸标注按类型计数、测量值按出现次数排、改写过的标注文字单列；闭合多段线（含圆弧段·凸度弓形）/ 圆 / 填充边界算面积，
毫米图纸另给平方米，区域里的文字当区域名；图框那种大矩形不算；本模块不 import ezdxf；接进 cad_reader / cad_text。
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from poc_pharma.shared import cad_measure as cm

ROOT = Path(__file__).resolve().parents[3]


def test_弓形面积_顺逆时针都对() -> None:
    assert cm.polygon_area([(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0)]) == 4.0
    assert cm.polygon_area([(0, 0, 1), (2, 0, 0), (2, 2, 0), (0, 2, 0)]) == pytest.approx(4 + math.pi / 2)
    assert cm.polygon_area([(0, 0, 0), (0, 2, 0), (2, 2, 0), (2, 0, -1)]) == pytest.approx(4 + math.pi / 2)
    assert cm.polygon_area([(0, 0, -1), (2, 0, 0), (2, 2, 0), (0, 2, 0)]) == pytest.approx(4 - math.pi / 2)
    assert cm.point_in(1, 1, [(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0)]) and not cm.point_in(3, 1, [(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0)])


def test_真图纸_尺寸与房间面积(tmp_path: Path) -> None:
    ezdxf = pytest.importorskip("ezdxf")
    from poc_pharma.shared import cad_reader as cr
    from poc_pharma.shared import cad_text as ct
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4                     # 毫米
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100000, 0), (100000, 70000), (0, 70000)], close=True)       # 图框（不算）
    msp.add_lwpolyline([(1000, 1000), (6000, 1000), (6000, 5000), (1000, 5000)], close=True)  # 20 m²
    msp.add_text("会议室", height=300, dxfattribs={"insert": (3000, 3000)})
    msp.add_lwpolyline([(7000, 1000), (10000, 1000), (10000, 4000), (7000, 4000)], close=True)  # 9 m²
    msp.add_text("R1", height=200, dxfattribs={"insert": (8000, 2000)})                         # 编号不当名字
    msp.add_circle((20000, 20000), 1000)                                                          # π m²
    for x in (0, 10000):
        d = msp.add_linear_dim(base=(x + 1000, 6000), p1=(x + 1000, 5000), p2=(x + 4600, 5000))
        d.render()
    d = msp.add_linear_dim(base=(1000, 8000), p1=(1000, 7000), p2=(6000, 7000), text="5米")
    d.render()
    p = tmp_path / "plan.dxf"
    doc.saveas(p)
    s = cr.analyze(str(p))
    m = s["measure"]
    assert m["dims"]["total"] == 3 and m["dims"]["types"] == {"线性": 3}
    assert m["dims"]["top"][0] == {"kind": "线性", "value": 3600.0, "count": 2}
    assert m["dims"]["overrides"][0]["text"] == "5米"
    areas = {(r["label"], r.get("m2")) for r in m["areas"]}
    assert ("会议室", 20.0) in areas and ("", 9.0) in areas and ("", round(math.pi, 2)) in areas
    assert all(r["area"] < 1e9 for r in m["areas"]), "图框大矩形不算"
    txt = ct.render(s, "plan.dxf")
    assert "尺寸与面积" in txt and "会议室 20 平方米" in txt and "线性 3600×2" in txt and "5米（实测 5000）" in txt


def test_本模块不import_ezdxf_接线到位() -> None:
    src = (ROOT / "poc_pharma/shared/cad_measure.py").read_text(encoding="utf-8")
    assert "import ezdxf" not in src and "from ezdxf" not in src
    rd = (ROOT / "poc_pharma/shared/cad_reader.py").read_text(encoding="utf-8")
    assert 'out["measure"] = cad_measure.measure(msp, ms["texts"]' in rd
