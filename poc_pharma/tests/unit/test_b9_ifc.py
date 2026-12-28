# ruff: noqa: N802
"""建筑模型 IFC——复用 STEP 解析器，不引入 ifcopenshell（LGPL）。

楼层按标高、构件按类型与按楼层计数、房间带所在楼层与模型登记的面积（数量集）、单位、IFC 版本与导出软件；
不是 IFC 的 STEP 文件不认；登记进工程文件读取框架（.ifc）；只用标准库。
"""
from __future__ import annotations

from pathlib import Path

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared import ifc_reader as ir

ROOT = Path(__file__).resolve().parents[3]

IFC = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('ViewDefinition [CoordinationView]'),'2;1');
FILE_NAME('a.ifc','2026-11-15T10:00:00',('x'),('y'),'IfcOpenShell','Revit 2026','');
FILE_SCHEMA(('IFC4'));
ENDSEC;
DATA;
#1=IFCPROJECT('0p',$,'办公楼项目',$,$,$,$,$,#9);
#2=IFCSIUNIT(*,.LENGTHUNIT.,.MILLI.,.METRE.);
#3=IFCSIUNIT(*,.AREAUNIT.,$,.SQUARE_METRE.);
#9=IFCUNITASSIGNMENT((#2,#3));
#10=IFCSITE('0s',$,'场地',$,$,$,$,$,.ELEMENT.,$,$,$,$,$);
#11=IFCBUILDING('0b',$,'A 栋',$,$,$,$,$,.ELEMENT.,$,$,$);
#20=IFCBUILDINGSTOREY('0f2',$,'二层',$,$,$,$,$,.ELEMENT.,3600.);
#21=IFCBUILDINGSTOREY('0f1',$,'一层',$,$,$,$,$,.ELEMENT.,0.);
#30=IFCWALLSTANDARDCASE('w1',$,'墙1',$,$,$,$,$,$);
#31=IFCWALL('w2',$,'墙2',$,$,$,$,$,$);
#32=IFCDOOR('d1',$,'门1',$,$,$,$,$,2100.,900.,$,$,$);
#33=IFCWINDOW('n1',$,'窗1',$,$,$,$,$,1500.,1200.,$,$,$);
#34=IFCWALL('w3',$,'墙3',$,$,$,$,$,$);
#40=IFCSPACE('s1',$,'101',$,$,$,$,'会议室',.ELEMENT.,$,$);
#41=IFCSPACE('s2',$,'201',$,$,$,$,'办公室',.ELEMENT.,$,$);
#50=IFCRELCONTAINEDINSPATIALSTRUCTURE('r1',$,$,$,(#30,#31,#32,#33),#21);
#51=IFCRELCONTAINEDINSPATIALSTRUCTURE('r2',$,$,$,(#34),#20);
#52=IFCRELAGGREGATES('a1',$,$,$,#21,(#40));
#53=IFCRELAGGREGATES('a2',$,$,$,#20,(#41));
#60=IFCQUANTITYAREA('NetFloorArea',$,$,23.5,$);
#61=IFCQUANTITYAREA('GrossFloorArea',$,$,25.,$);
#62=IFCELEMENTQUANTITY('q1',$,'Qto_SpaceBaseQuantities',$,$,(#60,#61));
#63=IFCRELDEFINESBYPROPERTIES('p1',$,$,$,(#40),#62);
ENDSEC;
END-ISO-10303-21;
"""


def test_楼层构件房间面积单位(tmp_path: Path) -> None:
    p = tmp_path / "a.ifc"
    p.write_text(IFC, encoding="utf-8")
    res = ir.process_file(str(p), "a.ifc")
    assert res["ok"] is True
    s = res["summary"]
    assert s["schema"] == "IFC4" and s["application"] == "Revit 2026" and s["project"] == ["办公楼项目"]
    assert s["buildings"] == ["A 栋"] and s["units"] == {"LENGTHUNIT": "毫米", "AREAUNIT": "平方米"}
    assert [x["name"] for x in s["storeys"]] == ["一层", "二层"], "按标高排"
    f1 = s["storeys"][0]
    assert f1["elements"] == {"墙": 2, "门": 1, "窗": 1} and f1["spaces"] == 1 and f1["area"] == 23.5
    assert s["storeys"][1]["area"] is None and s["storeys"][1]["elements"] == {"墙": 1}
    assert s["elements"] == {"墙": 3, "门": 1, "窗": 1}
    sp = {r["long_name"]: r for r in s["spaces"]}
    assert sp["会议室"]["area"] == 23.5 and sp["会议室"]["storey"] == "一层" and sp["办公室"]["area"] is None
    assert res["counts"] == {"storeys": 2, "elements": 5, "spaces": 2}
    txt = ir.render(s, "a.ifc")
    assert "一层（标高 0毫米）：房间 1 间；房间面积合计 23.5 平方米" in txt and "墙 3" in txt and "模型里登记的数量" in txt


def test_不是IFC的STEP不认_空文件(tmp_path: Path) -> None:
    p = tmp_path / "b.ifc"
    p.write_text("ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n#1=PRODUCT('a','b','',());\nENDSEC;\n",
                 encoding="utf-8")
    assert ir.process_file(str(p))["ok"] is False
    p.write_text("hello", encoding="utf-8")
    assert ir.process_file(str(p)) == {"ok": False, "reason": "not_recognized", "detail": ""}


def test_登记进框架_只用标准库_不引ifcopenshell() -> None:
    t = ef.match("楼.ifc", b"ISO-10303-21;") if hasattr(ef, "match") else None
    assert ef.IFC.key == "bim_ifc" and ".ifc" in ef.all_exts() and ef.IFC.worker == "poc_pharma.shared.ifc_reader"
    if t is not None:
        assert t.key == "bim_ifc"
    src = (ROOT / "poc_pharma/shared/ifc_reader.py").read_text(encoding="utf-8")
    assert "ifcopenshell" not in src.split('"""', 2)[2]
    assert "ifc_no_data" in ef.REASONS
