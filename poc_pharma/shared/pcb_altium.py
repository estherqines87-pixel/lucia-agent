"""Altium Designer（.PcbDoc / .SchDoc·OLE 复合文档）解析器——工程文件读取框架·硬件类（olefile 读容器·只读文本记录）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**。主服务从不 import 本模块。
olefile（BSD）只用来打开 OLE 复合文档、取出数据流；里面的记录是「4 字节长度 + |键=值|…」的纯文本，自己按 | 拆开读，
**不执行、不解码任何二进制对象**（焊盘 / 过孔 / 文字这类二进制记录一律不碰）。读得准的才给：
- `.PcbDoc`：元件（Components6：位号 SOURCEDESIGNATOR、封装 PATTERN、顶 / 底面、库元件名）、铜层数（层叠里带铜厚的层 /
  老版本的层链表）、板子外形（Board6 里的板框多边形·含圆弧）、网络数（Nets6 记录数）；阻容值存在二进制文字对象里——不读，
  BOM 按「库元件名 + 封装」汇总并在摘要里写明；
- `.SchDoc`：元件（RECORD=1）+ 位号（RECORD=34·按 OWNERINDEX 归属）+ 值（参数 Comment）+ 封装（当前 PCB 模型）、
  电源端口与网络标签个数、子图。Altium 的 ASCII 版原理图（|HEADER=… 一行一条）同样读。
"""
from __future__ import annotations

import math
import re
import struct
import sys
from typing import Any

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared import eng_sniff as sn
from poc_pharma.shared.eng_files import fail
from poc_pharma.shared.pcb_common import Box, board_summary, size_dict, to_mm

VERSION = 1
TOP_N = ef.TOP_N
MAX_RECORDS = 2_000_000


def records(data: bytes) -> list[dict[str, str] | None]:
    """Altium 二进制流 → 记录列表（文本记录 → {键: 值}；二进制记录 → None·占位保留下标）。"""
    out: list[dict[str, str] | None] = []
    i, n = 0, len(data)
    while i + 4 <= n and len(out) < MAX_RECORDS:
        ln = struct.unpack_from("<I", data, i)[0]
        flag, ln = ln >> 24, ln & 0xFFFFFF
        rec = data[i + 4:i + 4 + ln]
        i += 4 + ln
        if flag != 0 or not rec.lstrip(b"\x00").startswith(b"|") and b"=" not in rec[:64]:
            out.append(None)
            continue
        out.append(props(rec))
    return out


def props(rec: bytes) -> dict[str, str]:
    d: dict[str, str] = {}
    txt = rec.rstrip(b"\x00").decode("latin-1")
    if "%UTF8%" in txt:                       # 新版本把中文等非 ASCII 值另存一份「%UTF8%键=值」
        utf = rec.rstrip(b"\x00").decode("utf-8", "replace")
    else:
        utf = ""
    for kv in txt.split("|"):
        k, sep, v = kv.partition("=")
        if sep:
            d[k.strip().upper()] = v.strip("\r\n")
    if utf:
        for kv in utf.split("|"):
            k, sep, v = kv.partition("=")
            if sep and k.upper().startswith("%UTF8%"):
                d[k[6:].strip().upper()] = v.strip("\r\n")
    return d


def _stream(ole: Any, *names: str) -> bytes | None:
    for nm in names:
        if ole.exists(nm):
            return bytes(ole.openstream(nm).read())
    return None


def _mm(v: str | None) -> float | None:
    if not v:
        return None
    try:
        return to_mm(v.strip().replace("mils", "mil"), "mil")
    except (ValueError, KeyError):
        return None


def _outline(b: dict[str, str]) -> Box:
    box = Box()
    k = 0
    while f"VX{k}" in b and k < 100000:
        x, y = _mm(b.get(f"VX{k}")), _mm(b.get(f"VY{k}"))
        if x is None or y is None:
            break
        if b.get(f"KIND{k}", "0").strip() == "1":                 # 圆弧段：圆心 CX/CY、半径 R、起止角 SA/EA（度）
            cx, cy, r = _mm(b.get(f"CX{k}")), _mm(b.get(f"CY{k}")), _mm(b.get(f"R{k}"))
            try:
                sa, ea = float(b.get(f"SA{k}", "0")), float(b.get(f"EA{k}", "0"))
            except ValueError:
                sa = ea = 0.0
            if cx is not None and cy is not None and r:
                sweep = (ea - sa) % 360 or 360
                box.add_arc(cx, cy, r, math.radians(sa), math.radians(sweep))
        box.add(x, y)
        k += 1
    return box


def _copper(b: dict[str, str]) -> tuple[int | None, list[str]]:
    v9 = sorted({int(m.group(1)) for k in b if (m := re.fullmatch(r"V9_STACK_LAYER(\d+)_COPTHICK", k))})
    if v9:
        return len(v9), [b.get(f"V9_STACK_LAYER{i}_NAME", "")[:40] for i in v9]
    names: list[str] = []
    cur, seen = 1, set[int]()
    while cur and cur not in seen and len(seen) < 100:          # 老版本：从顶层（1）顺着 NEXT 走到底层（32）
        seen.add(cur)
        nm = b.get(f"LAYER{cur}NAME")
        if nm is None:
            break
        names.append(nm[:40])
        try:
            cur = int(b.get(f"LAYER{cur}NEXT", "0") or 0)
        except ValueError:
            break
    return (len(names) or None), names


def analyze_pcb(ole: Any) -> dict[str, Any]:
    data = _stream(ole, "Components6/Data")
    if data is None:
        raise LookupError("altium_no_data")
    parts: list[dict[str, Any]] = []
    for r in records(data):
        if not r:
            continue
        kind = (r.get("COMPONENTKIND") or "0").strip()
        parts.append({"ref": r.get("SOURCEDESIGNATOR", ""),
                      "value": r.get("SOURCELIBREFERENCE", "") or r.get("SOURCEDESCRIPTION", ""),
                      "footprint": r.get("PATTERN", ""),
                      "side": "bottom" if (r.get("LAYER") or "").upper() == "BOTTOM" else "top",
                      "bom": kind not in ("1", "2", "4", "5")})
    board_rec: dict[str, str] = {}
    bd = _stream(ole, "Board6/Data")
    if bd:
        for r in records(bd):
            if r:
                board_rec.update(r)
    cu, cu_names = _copper(board_rec)
    nets = None
    nd = _stream(ole, "Nets6/Data")
    if nd is not None:
        nets = sum(1 for r in records(nd) if r is not None)
    return board_summary("altium_pcb", "board", parts, tool="Altium Designer", board=size_dict(_outline(board_rec),
                         source="board_shape"), copper=cu, copper_names=cu_names[:TOP_N], nets=nets,
                         bom_basis="libref_pattern")


def analyze_sch(recs: list[dict[str, str] | None]) -> dict[str, Any]:
    body = recs[1:] if recs and recs[0] and "HEADER" in recs[0] else recs
    comps: dict[int, dict[str, Any]] = {}
    for idx, r in enumerate(body):
        if r and r.get("RECORD") == "1":
            kind = (r.get("COMPONENTKIND") or "0").strip()
            comps[idx] = {"ref": "", "value": "", "footprint": "", "side": "", "bom": kind not in ("1", "2", "4", "5"),
                          "libref": r.get("LIBREFERENCE") or r.get("DESIGNITEMID") or ""}
    impl_owner: dict[int, int] = {}
    power = labels = 0
    label_names: set[str] = set()
    sheets: list[dict[str, str]] = []
    for idx, r in enumerate(body):
        if not r:
            continue
        rt = r.get("RECORD")
        try:
            owner = int(r.get("OWNERINDEX", "-1"))
        except ValueError:
            owner = -1
        if rt == "34" and owner in comps:
            comps[owner]["ref"] = r.get("TEXT", "")
        elif rt == "41" and owner in comps:
            comps[owner].setdefault("params", {})[(r.get("NAME") or "").lower()] = r.get("TEXT", "")
            if (r.get("NAME") or "").lower() == "comment":
                comps[owner]["value"] = r.get("TEXT", "")
        elif rt == "44" and owner in comps:
            impl_owner[idx] = owner
        elif rt == "17":
            power += 1
            label_names.add(r.get("TEXT", ""))
        elif rt == "25":
            labels += 1
            label_names.add(r.get("TEXT", ""))
        elif rt == "33":
            sheets.append({"name": "", "file": r.get("TEXT", "")[:80]})
    for r in body:
        if r and r.get("RECORD") == "45" and (r.get("MODELTYPE") or "").upper() == "PCBLIB":
            try:
                owner = int(r.get("OWNERINDEX", "-1"))
            except ValueError:
                continue
            comp_i = impl_owner.get(owner)
            if comp_i is not None and ((r.get("ISCURRENT") or "").upper() == "T" or not comps[comp_i]["footprint"]):
                comps[comp_i]["footprint"] = r.get("MODELNAME", "")
    parts = []
    for c in comps.values():
        v = c["value"]
        if v.startswith("="):                    # 「=Value」= 引用这个元件的另一个参数
            v = (c.get("params") or {}).get(v[1:].strip().lower(), "")
        c["value"] = v if v and v != "*" else c["libref"]
        c.pop("params", None)
        parts.append(c)
    return board_summary("altium_sch", "schematic", parts, tool="Altium Designer", sheets=sheets[:TOP_N],
                         net_labels=len(label_names - {""}), power_ports=power)


def process_file(path: str, name: str = "") -> dict[str, Any]:
    with open(path, "rb") as fh:
        head = fh.read(4096)
    kind = sn.sniff_altium(head)
    if not kind:
        return fail("not_recognized")
    low = (name or "").lower()
    try:
        if kind == "ascii":
            if not low.endswith(".schdoc"):
                return fail("altium_ascii")
            with open(path, "rb") as fh:
                lines = fh.read().split(b"\n")
            recs: list[dict[str, str] | None] = [props(ln) for ln in lines if ln.strip().startswith(b"|")]
            s = analyze_sch(recs)
        else:
            import olefile  # type: ignore[import-untyped]  # 纯 Python·没带类型标注
            if not olefile.isOleFile(path):
                return fail("not_recognized")
            with olefile.OleFileIO(path) as ole:
                if low.endswith(".schdoc") or ole.exists("FileHeader") and not ole.exists("Components6/Data"):
                    data = _stream(ole, "FileHeader")
                    if data is None:
                        return fail("altium_no_data")
                    s = analyze_sch(records(data))
                else:
                    s = analyze_pcb(ole)
    except LookupError:
        return fail("altium_no_data")
    except MemoryError:
        return fail("too_complex")
    if not s["parts"]["total"] and not s["parts"]["no_ref"]:
        return fail("altium_no_data")
    counts = {"parts": s["parts"]["total"], "bom_kinds": s.get("bom_kinds", 0), "copper_layers": s.get("copper") or 0,
              "nets": s.get("nets") or 0}
    return {"ok": True, "version": VERSION, "summary": s, "counts": counts, "warnings": [], "truncated": False}


def available() -> bool:
    import importlib.util
    return importlib.util.find_spec("olefile") is not None


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
