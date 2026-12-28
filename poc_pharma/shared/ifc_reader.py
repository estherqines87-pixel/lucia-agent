"""建筑模型 IFC 读取（建筑类客户）。

IFC 文件本质上就是 STEP 物理文件（ISO-10303-21）换了一套实体名——这里**复用现有 STEP 解析器的分词与参数解析**
（`mech_step.parse_args` 等·只用标准库），不引入 ifcopenshell（LGPL·而且带一整套几何内核，体积大）。只读结构与数量，不算几何：
- 文件信息：IFC 版本（IFC2X3 / IFC4 / IFC4X3）、导出软件、项目 / 场地 / 建筑名；
- 楼层（IfcBuildingStorey）：名字 + 标高，按标高排；
- 构件计数：墙 / 板 / 门 / 窗 / 柱 / 梁 / 楼梯 / 栏杆 / 屋顶 / 幕墙 / 家具 / 设备……按类型，以及**每层各多少**（IfcRelContainedInSpatialStructure）；
- 房间（IfcSpace）：名字 / 长名 / 所在楼层 / 面积（来自数量集 IfcElementQuantity 里的 NetFloorArea / GrossFloorArea / 面积类·
  模型里登记了才有）——**面积是模型里写的数，不是本机按几何算的**（如实标注）；
- 单位：长度 / 面积单位（IfcSIUnit）。
**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**（与 STEP 同一个框架）；渲染（render）在主服务里。
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from typing import Any

from poc_pharma.shared.eng_files import fail

VERSION = 1
MAX_ENTITIES = 6_000_000
TOP_N = 40
# 认的构件类型 → 中文名（IFC2X3 的 *StandardCase 并进同一类）
ELEMENTS: dict[str, str] = {
    "IFCWALL": "墙", "IFCWALLSTANDARDCASE": "墙", "IFCWALLELEMENTEDCASE": "墙", "IFCCURTAINWALL": "幕墙",
    "IFCSLAB": "楼板", "IFCSLABSTANDARDCASE": "楼板", "IFCROOF": "屋顶", "IFCDOOR": "门", "IFCDOORSTANDARDCASE": "门",
    "IFCWINDOW": "窗", "IFCWINDOWSTANDARDCASE": "窗", "IFCCOLUMN": "柱", "IFCCOLUMNSTANDARDCASE": "柱",
    "IFCBEAM": "梁", "IFCBEAMSTANDARDCASE": "梁", "IFCSTAIR": "楼梯", "IFCSTAIRFLIGHT": "梯段", "IFCRAMP": "坡道",
    "IFCRAILING": "栏杆", "IFCCOVERING": "饰面", "IFCPLATE": "板件", "IFCMEMBER": "杆件", "IFCFOOTING": "基础",
    "IFCPILE": "桩", "IFCFURNISHINGELEMENT": "家具", "IFCFURNITURE": "家具", "IFCBUILDINGELEMENTPROXY": "其它构件",
    "IFCFLOWTERMINAL": "末端设备", "IFCFLOWSEGMENT": "管段 / 风管", "IFCFLOWFITTING": "管件", "IFCFLOWCONTROLLER": "阀门 / 控制",
    "IFCSANITARYTERMINAL": "卫浴洁具", "IFCLIGHTFIXTURE": "灯具", "IFCAIRTERMINAL": "风口", "IFCPIPESEGMENT": "管段",
    "IFCDUCTSEGMENT": "风管", "IFCOPENINGELEMENT": "洞口",
}
_KEEP = {"IFCPROJECT", "IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY", "IFCSPACE", "IFCRELCONTAINEDINSPATIALSTRUCTURE",
         "IFCRELAGGREGATES", "IFCRELDEFINESBYPROPERTIES", "IFCELEMENTQUANTITY", "IFCQUANTITYAREA", "IFCQUANTITYLENGTH",
         "IFCQUANTITYVOLUME", "IFCSIUNIT", "IFCUNITASSIGNMENT"}
_AREA_NAMES = ("NETFLOORAREA", "GROSSFLOORAREA", "NETAREA", "GROSSAREA", "AREA", "面积", "净面积", "建筑面积")


def _ms() -> Any:
    from poc_pharma.shared import mech_step
    return mech_step


class IfcFile:
    def __init__(self, text: str) -> None:
        ms = _ms()
        self.kind: dict[int, str] = {}
        self.args: dict[int, list[Any]] = {}
        self.types: Counter[str] = Counter()
        self.header: dict[str, list[Any]] = {}
        self.truncated = False
        if "/*" in text:
            text = ms._COMMENT.sub(lambda m: m.group(0) if m.group(0)[0] == "'" else " ", text)
        hi = text.upper().find("DATA;")
        head = text[:hi] if hi >= 0 else text[:20000]
        for nm in ("FILE_NAME", "FILE_SCHEMA", "FILE_DESCRIPTION"):
            m = re.search(nm + r"\s*\((.*?)\)\s*;", head, re.S | re.I)
            if m:
                try:
                    self.header[nm] = ms.parse_args("(" + m.group(1) + ")")
                except Exception:  # noqa: BLE001
                    self.header[nm] = []
        body = text[hi + 5:] if hi >= 0 else text
        start, n = 0, 0
        for m in ms._STMT.finditer(body):
            if m.group(0) != ";":
                continue
            stmt = body[start:m.start()]
            start = m.end()
            hm = ms._HEAD.match(stmt)
            if not hm or hm.group(2) == "(":
                continue
            n += 1
            if n > MAX_ENTITIES:
                self.truncated = True
                break
            eid, typ = int(hm.group(1)), hm.group(2).upper()
            self.types[typ] += 1
            self.kind[eid] = typ
            if typ in _KEEP or typ in ELEMENTS:
                try:
                    self.args[eid] = ms.parse_args(stmt[hm.end():])
                except Exception:  # noqa: BLE001
                    pass

    def a(self, eid: Any, i: int, default: Any = None) -> Any:
        args = self.args.get(int(eid)) if isinstance(eid, int) else None
        if not args or len(args) <= i:
            return default
        return args[i]


def _s(v: Any, n: int = 60) -> str:
    if not isinstance(v, str):
        return ""
    ms = _ms()
    try:
        v = ms.decode_str(v)
    except Exception:  # noqa: BLE001
        pass
    v = re.sub(r"[\x00-\x1f\x7f]", " ", v).strip()
    return v[:n]


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        if isinstance(v, tuple) and len(v) == 2:          # IFCLENGTHMEASURE(3.2) 这类带类型的值
            return _num(v[1][0] if isinstance(v[1], list) and v[1] else v[1])
        return None


def _refs(v: Any) -> list[int]:
    if isinstance(v, int):
        return [int(v)]
    if isinstance(v, (list, tuple)):
        out: list[int] = []
        for x in v:
            out += _refs(x)
        return out
    return []


def _units(f: IfcFile) -> dict[str, str]:
    out: dict[str, str] = {}
    for eid, k in f.kind.items():
        if k != "IFCSIUNIT":
            continue
        ut = str(f.a(eid, 1) or "").strip(".").upper()
        pre = str(f.a(eid, 2) or "").strip(".").upper()
        nm = str(f.a(eid, 3) or "").strip(".").upper()
        label = {"METRE": "米", "SQUARE_METRE": "平方米", "CUBIC_METRE": "立方米"}.get(nm, "")
        if pre == "MILLI" and nm == "METRE":
            label = "毫米"
        if ut in ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT") and label:
            out[ut] = label
    return out


def analyze(f: IfcFile) -> dict[str, Any]:
    schema = ""
    fs = f.header.get("FILE_SCHEMA") or []
    flat = [x for x in (fs[0] if fs and isinstance(fs[0], list) else fs) if isinstance(x, str)]
    if flat:
        schema = _s(flat[0], 20).upper()
    fn = f.header.get("FILE_NAME") or []
    app = _s(fn[5], 60) if len(fn) > 5 else ""
    names = {k: [_s(f.a(e, 2)) for e, kk in f.kind.items() if kk == k] for k in ("IFCPROJECT", "IFCSITE", "IFCBUILDING")}
    units = _units(f)
    storeys: dict[int, dict[str, Any]] = {}
    for eid, k in f.kind.items():
        if k == "IFCBUILDINGSTOREY":
            elev = _num(f.a(eid, 9))
            storeys[eid] = {"name": _s(f.a(eid, 2)) or _s(f.a(eid, 7)) or f"#{eid}", "elevation": elev,
                            "elements": Counter(), "spaces": 0, "area": 0.0, "area_known": 0}
    # 构件 / 房间 → 所在楼层（包含关系 + 房间的聚合关系）
    where: dict[int, int] = {}
    for eid, k in f.kind.items():
        if k == "IFCRELCONTAINEDINSPATIALSTRUCTURE":
            parent = f.a(eid, 5)
            for child in _refs(f.a(eid, 4)):
                if isinstance(parent, int):
                    where[child] = parent
        elif k == "IFCRELAGGREGATES":
            parent = f.a(eid, 4)
            for child in _refs(f.a(eid, 5)):
                if isinstance(parent, int):
                    where.setdefault(child, parent)
    # 房间面积：IfcRelDefinesByProperties(…, RelatedObjects, RelatingPropertyDefinition=IfcElementQuantity)
    space_area: dict[int, float] = {}
    for eid, k in f.kind.items():
        if k != "IFCRELDEFINESBYPROPERTIES":
            continue
        q = f.a(eid, 5)
        if not isinstance(q, int) or f.kind.get(q) != "IFCELEMENTQUANTITY":
            continue
        best: float | None = None
        for qe in _refs(f.a(q, 5)):
            if f.kind.get(qe) != "IFCQUANTITYAREA":
                continue
            qn = _s(f.a(qe, 0), 40).upper().replace(" ", "")
            v = _num(f.a(qe, 3))
            if v is not None and any(qn == a or qn.endswith(a) for a in _AREA_NAMES):
                if best is None or qn.startswith("NET"):
                    best = v
        if best is not None:
            for obj in _refs(f.a(eid, 4)):
                space_area[obj] = best
    elements: Counter[str] = Counter()
    for eid, k in f.kind.items():
        cn = ELEMENTS.get(k)
        if not cn:
            continue
        elements[cn] += 1
        st = where.get(eid)
        if st in storeys:
            storeys[st]["elements"][cn] += 1
    spaces: list[dict[str, Any]] = []
    for eid, k in f.kind.items():
        if k != "IFCSPACE":
            continue
        st = where.get(eid)
        row = {"name": _s(f.a(eid, 2), 40), "long_name": _s(f.a(eid, 7), 60),
               "storey": storeys[st]["name"] if st in storeys else "", "area": space_area.get(eid)}
        spaces.append(row)
        if st in storeys:
            storeys[st]["spaces"] += 1
            if row["area"] is not None:
                storeys[st]["area"] += float(row["area"])
                storeys[st]["area_known"] += 1
    sl = sorted(storeys.values(), key=lambda s: (s["elevation"] is None, s["elevation"] or 0.0))
    return {
        "schema": schema, "application": app, "project": names["IFCPROJECT"][:1], "site": names["IFCSITE"][:1],
        "buildings": [n for n in names["IFCBUILDING"] if n][:5], "units": units,
        "storeys": [{"name": s["name"], "elevation": s["elevation"], "spaces": s["spaces"],
                     "area": round(s["area"], 2) if s["area_known"] else None, "area_known": s["area_known"],
                     "elements": dict(s["elements"].most_common(TOP_N))} for s in sl][:200],
        "elements": dict(elements.most_common(TOP_N)),
        "spaces": sorted(spaces, key=lambda r: (r["storey"], r["name"]))[:400],
        "spaces_total": len(spaces), "entities": sum(f.types.values()), "truncated": f.truncated,
    }


def process_file(path: str, name: str = "") -> dict[str, Any]:
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    if not text.lstrip("﻿ \r\n\t").upper().startswith("ISO-10303-21") or "IFC" not in text[:4000].upper():
        return fail("not_recognized")
    try:
        f = IfcFile(text)
        if not f.kind:
            return fail("ifc_no_data")
        s = analyze(f)
    except MemoryError:
        return fail("too_complex")
    if not s["elements"] and not s["storeys"] and not s["spaces_total"]:
        return fail("ifc_no_data")
    counts = {"storeys": len(s["storeys"]), "elements": sum(s["elements"].values()), "spaces": s["spaces_total"]}
    return {"ok": True, "version": VERSION, "summary": s, "counts": counts,
            "warnings": ["truncated"] if s["truncated"] else [], "truncated": bool(s["truncated"])}


def _fmt(v: Any) -> str:
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return ""


def render(s: dict[str, Any], name: str, env: dict[str, Any] | None = None) -> str:
    """主服务侧：摘要 → 给同事看的文字（只用确数·面积注明来自模型登记）。"""
    units = s.get("units") or {}
    lu, au = units.get("LENGTHUNIT", ""), units.get("AREAUNIT", "平方米")
    lines = ["【建筑模型（IFC）读取结果】下面是程序从模型里逐个数出的确数，不是看图估计。",
             f"文件：{str(name)[:80]}；{s.get('schema') or 'IFC'}" + (f"；导出软件：{s['application']}" if s.get("application") else "")
             + (f"；项目：{s['project'][0]}" if s.get("project") and s["project"][0] else "")
             + (f"；建筑：{'、'.join(s['buildings'])}" if s.get("buildings") else "") + "。"]
    st = s.get("storeys") or []
    if st:
        lines.append("")
        lines.append(f"一、楼层（{len(st)} 层·按标高排）")
        for x in st:
            el = "、".join(f"{k} {v}" for k, v in (x.get("elements") or {}).items())
            area = f"；房间面积合计 {_fmt(x['area'])} {au}（{x['area_known']} 间有面积数据）" if x.get("area") is not None else ""
            elev = f"（标高 {_fmt(x['elevation'])}{lu}）" if x.get("elevation") is not None else ""
            lines.append(f"· {x.get('name')}{elev}：房间 {int(x.get('spaces') or 0)} 间{area}" + (f"；{el}" if el else ""))
    el = s.get("elements") or {}
    if el:
        lines.append("")
        lines.append("二、构件合计：" + "；".join(f"{k} {v}" for k, v in el.items()))
    sp = s.get("spaces") or []
    if sp:
        lines.append("")
        lines.append(f"三、房间（共 {int(s.get('spaces_total') or len(sp))} 间；面积是模型里登记的数量，不是本机按几何量的）")
        rows = []
        for r in sp[:120]:
            nm = r.get("long_name") or r.get("name") or "（无名）"
            a = f" {_fmt(r['area'])}{au}" if r.get("area") is not None else ""
            rows.append(f"{r.get('storey') + '·' if r.get('storey') else ''}{nm}{a}")
        lines.append("；".join(rows))
    notes = ["边界：只读模型里的结构和登记的数量；没有登记面积的房间这里没有面积，要按几何量面积请在建模软件里导出房间明细表"]
    if s.get("truncated"):
        notes.append("模型太大，只读了前一部分，数字可能偏少")
    lines.append("")
    lines.extend("· " + n for n in notes)
    from poc_pharma.shared.eng_reader import cap
    return cap("\n".join(lines).strip())


def available() -> bool:
    return True


__all__ = ["ELEMENTS", "IfcFile", "analyze", "process_file", "render"]

if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
