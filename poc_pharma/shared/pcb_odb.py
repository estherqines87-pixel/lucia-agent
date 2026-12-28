"""ODB++ 电路板资料包（.tgz / .tar / .zip）解析器——工程文件读取框架·硬件类（只用标准库）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**。主服务从不 import 本模块。
资料包经 eng_archive 安全读取（不落盘·拒包外路径与链接·解压量 / 文件数有上限），只取需要的几个文本文件：
- matrix/matrix：层表（导电层 SIGNAL / POWER_GROUND / MIXED 个数、阻焊 / 丝印 / 钢网 / 钻孔层）、steps 列表；
- steps/<板>/profile：板子外形（OB / OS / OC 记录·圆弧按真实外扩）；
- steps/<板>/layers/comp_+_top|comp_+_bot/components：元件（CMP 记录：位号 / 料号 / 封装序号；PRP 属性里的值），
  封装名取 steps/<板>/eda/data 里的 PKG 序列；网络数取 eda/data 的 NET 记录；
- 钻孔层的 features：P 记录按符号（r<直径>）分组数孔，L 记录（线）算铣槽。
文件可能用老式 compress（.Z）或 gzip 压缩，都在本进程里限量解开。单位：文件头 UNITS=MM / INCH（没写 = 英寸·按规范），
符号直径英制是 mil、公制是微米。做不到的（盲埋孔分层、金属化属性、拼板里的子板展开）摘要里如实说明。
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from typing import Any

from poc_pharma.shared import eng_archive as ea
from poc_pharma.shared import eng_files as ef
from poc_pharma.shared.eng_files import fail
from poc_pharma.shared.pcb_common import Box, board_summary, size_dict

VERSION = 1
TOP_N = ef.TOP_N
_COPPER = {"SIGNAL", "POWER_GROUND", "MIXED"}
_WANT_LEAF = re.compile(r"(?:^|/)(?:matrix/matrix|misc/info|steps/[^/]+/(?:profile|stephdr|eda/data(?:\.z|\.gz)?|"
                        r"layers/[^/]+/(?:components|features)(?:\.z|\.gz)?))$", re.I)


def _decompress(name: str, data: bytes) -> bytes:
    low = name.lower()
    if low.endswith(".z") or data[:2] == b"\x1f\x9d":
        return ea.unlzw(data)
    if low.endswith(".gz") or data[:2] == b"\x1f\x8b":
        return ea.gunzip(data)
    return data


def _read(path: str, want_layers: set[str] | None = None) -> dict[str, bytes]:
    """资料包 → {包内相对路径（小写·去掉作业目录前缀）: 内容}。want_layers 给了就只取这些层的 features。"""
    out: dict[str, bytes] = {}

    def want(nm: str) -> bool:
        low = nm.lower()
        if not _WANT_LEAF.search(low):
            return False
        m = re.search(r"/layers/([^/]+)/features", low)
        if m:
            return want_layers is not None and m.group(1) in want_layers
        return True
    with open(path, "rb") as fh:
        magic = fh.read(4)
    if magic.startswith(b"PK"):
        zf, infos = ea.open_zip(path)
        try:
            for nm, info in infos:
                if want(nm):
                    out[nm.lower()] = _decompress(nm, ea.read_member(zf, info))
        finally:
            zf.close()
    else:
        for nm, data in ea.iter_tar(path, want):
            out[nm.lower()] = _decompress(nm, data)
    root = ""
    for k in out:
        if k.endswith("matrix/matrix"):
            root = k[: -len("matrix/matrix")]
            break
    return {k[len(root):] if k.startswith(root) else k: v for k, v in out.items()}


def _blocks(text: str, kind: str) -> list[dict[str, str]]:
    out = []
    for m in re.finditer(kind + r"\s*\{(.*?)\}", text, re.S | re.I):
        d = {}
        for ln in m.group(1).splitlines():
            k, sep, v = ln.strip().partition("=")
            if sep:
                d[k.strip().upper()] = v.strip()
        out.append(d)
    return out


def _units(text: str) -> float:
    m = re.search(r"^\s*(?:UNITS\s*=|U\s+)\s*(MM|INCH)\b", text, re.M | re.I)
    return 1.0 if m and m.group(1).upper() == "MM" else 25.4


def _profile(text: str) -> Box:
    f = _units(text)
    box = Box()
    px = py = None
    island = True
    for ln in text.splitlines():
        p = ln.split()
        if not p:
            continue
        try:
            if p[0] == "OB":
                island = len(p) < 4 or p[3].upper() == "I"
                px, py = float(p[1]) * f, float(p[2]) * f
                if island:
                    box.add(px, py)
            elif p[0] == "OS" and island:
                px, py = float(p[1]) * f, float(p[2]) * f
                box.add(px, py)
            elif p[0] == "OC" and island and px is not None and py is not None:
                ex, ey, cx, cy = (float(v) * f for v in p[1:5])
                cw = len(p) > 5 and p[5].upper() == "Y"
                box.add_arc_center(cx, cy, px, py, ex, ey, ccw=not cw)
                px, py = ex, ey
        except (ValueError, IndexError):
            continue
    return box


def _components(text: str, side: str, pkgs: list[str]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("CMP "):
            body = s.split(";", 1)[0].split()
            if len(body) < 8:
                cur = None
                continue
            try:
                pk = pkgs[int(body[1])] if 0 <= int(body[1]) < len(pkgs) else ""
            except ValueError:
                pk = ""
            cur = {"ref": body[6], "value": body[7] if body[7] != "''" else "", "footprint": pk, "side": side}
            parts.append(cur)
        elif s.startswith("PRP ") and cur is not None:
            m = re.match(r"PRP\s+(\S+)\s+'(.*)'", s)
            if m and m.group(1).upper() in ("VALUE", "COMP_VALUE", "PART_VALUE", "VAL"):
                cur["value"] = m.group(2)
    return parts


def _drill(text: str) -> tuple[Counter[float], int]:
    f_mil = 0.001 if _units(text) == 1.0 else 0.0254          # 公制：符号尺寸是微米；英制：mil
    syms: dict[int, float] = {}
    holes: Counter[float] = Counter()
    slots = 0
    for ln in text.splitlines():
        s = ln.strip()
        m = re.match(r"\$(\d+)\s+r([\d.]+)", s)
        if m:
            syms[int(m.group(1))] = float(m.group(2)) * f_mil
            continue
        if s.startswith("P "):
            p = s.split()
            try:
                holes[round(syms.get(int(p[3]), 0.0), 3)] += 1
            except (ValueError, IndexError):
                continue
        elif s.startswith("L "):
            slots += 1
    return holes, slots


def process_file(path: str, name: str = "") -> dict[str, Any]:
    try:
        files = _read(path)
    except ea.ArchiveError as exc:
        return fail(exc.reason)
    matrix = files.get("matrix/matrix")
    if matrix is None:
        return fail("not_recognized")
    mtext = matrix.decode("latin-1")
    layers = _blocks(mtext, "LAYER")
    steps_m = [b.get("NAME", "") for b in _blocks(mtext, "STEP")]
    board_layers = [ly for ly in layers if ly.get("CONTEXT", "").upper() == "BOARD"]
    copper = [ly.get("NAME", "") for ly in board_layers if ly.get("TYPE", "").upper() in _COPPER]
    others = [f"{ly.get('NAME', '')}" for ly in board_layers if ly.get("TYPE", "").upper() not in _COPPER]
    drill_layers = {ly.get("NAME", "").lower() for ly in board_layers if ly.get("TYPE", "").upper() == "DRILL"}
    step_names = sorted({k.split("/")[1] for k in files if k.startswith("steps/") and k.count("/") >= 2})
    if not step_names:
        return fail("odb_no_step")

    def score(st: str) -> tuple[int, int]:
        has_comp = any(k.startswith(f"steps/{st}/layers/") and "/components" in k for k in files)
        pref = {"pcb": 0, "board": 1, "pcb1": 2, "edit": 3, "orig": 4}.get(st, 5)
        if re.search(r"panel|array|pnl", st):
            pref = 9
        return (0 if has_comp else 1, pref)
    step = min(step_names, key=score)
    if drill_layers:
        try:
            files.update(_read(path, want_layers={d for d in drill_layers}))
        except ea.ArchiveError as exc:
            return fail(exc.reason)
    base = f"steps/{step}/"
    eda = files.get(base + "eda/data") or files.get(base + "eda/data.z") or files.get(base + "eda/data.gz") or b""
    etext = eda.decode("latin-1")
    pkgs = [m.group(1) for m in re.finditer(r"^PKG\s+(\S+)", etext, re.M)]
    nets = len({m.group(1) for m in re.finditer(r"^NET\s+(\S+)", etext, re.M)}) or None
    parts: list[dict[str, Any]] = []
    comp_files = 0
    for k, v in files.items():
        m = re.match(re.escape(base) + r"layers/([^/]+)/components", k)
        if m:
            comp_files += 1
            side = "bottom" if "bot" in m.group(1) else "top"
            parts += _components(v.decode("latin-1"), side, pkgs)
    board = size_dict(_profile(files.get(base + "profile", b"").decode("latin-1")), source="profile")
    holes: Counter[float] = Counter()
    slots = 0
    for d in drill_layers:
        ft = files.get(f"{base}layers/{d}/features") or files.get(f"{base}layers/{d}/features.z") \
            or files.get(f"{base}layers/{d}/features.gz")
        if ft:
            h, sl = _drill(ft.decode("latin-1"))
            holes += h
            slots += sl
    info = files.get("misc/info", b"").decode("latin-1")
    app = re.search(r"^SAVE_APP\s*=\s*(.+)$", info, re.M)
    over = re.search(r"^ODB_VERSION_MAJOR\s*=\s*(\d+)", info, re.M)
    s = board_summary(
        "odb", "board_data", parts, tool=("ODB++" + (f" {over.group(1)}" if over else "")),
        saved_by=(app.group(1).strip()[:60] if app else ""), board=board, copper=len(copper) or None,
        copper_names=copper[:TOP_N], layers_other=others[:TOP_N], nets=nets,
        holes=[[d, n, ""] for d, n in holes.most_common(TOP_N)], hole_total=sum(holes.values()), slots=slots,
        step=step[:60], steps=(steps_m or step_names)[:10], no_components=comp_files == 0)
    counts = {"parts": s["parts"]["total"], "copper_layers": s.get("copper") or 0, "holes": s.get("hole_total") or 0}
    return {"ok": True, "version": VERSION, "summary": s, "counts": counts,
            "warnings": ["no_components"] if comp_files == 0 else [], "truncated": False}


def available() -> bool:
    return True


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
