"""三维网格模型（STL 二进制 / ASCII、OBJ、3MF）解析器——工程文件读取框架·硬件类（numpy 自算·不引第三方网格库）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**（内存 / 时长上限由框架管）。主服务从不 import 本模块。
全部是程序按三角面直接算出来的（numpy·分块算·大文件不一次性展开）：
- 三角面数、顶点数、外接尺寸（长 × 宽 × 高·就是网格本身的范围，不是近似）、表面积；
- 是否封闭：每条边恰好被两个三角面共用才算封闭（STL 的顶点先按坐标完全相同合并）；封闭且朝向一致才算体积
  （有向体积求和），不封闭的如实说「不封闭，体积算不了」；
- 单位：STL / OBJ 文件不记单位（按文件里的原始数值给，多数软件按毫米导出——摘要里写明）；3MF 按 model 的 unit 换算成毫米；
- 3MF：按 build 里的每一项（含组件嵌套 + 变换矩阵 + 生产扩展里拆到别的 .model 文件的对象）展开后统计。
"""
from __future__ import annotations

import io
import re
import struct
import sys
import xml.etree.ElementTree as ET
from array import array
from typing import Any

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared.eng_files import fail

VERSION = 1
TOP_N = ef.TOP_N
MAX_FACES = 30_000_000
CHUNK = 1_000_000
_NS_CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
_NS_PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
_UNIT_3MF = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "meter": 1000.0}


class MeshError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# ════════════════ 读取 ════════════════
def load_stl(raw: bytes) -> tuple[Any, Any, str]:
    import numpy as np
    n = struct.unpack_from("<I", raw, 80)[0] if len(raw) >= 84 else -1
    binary = n >= 0 and 84 + 50 * n <= len(raw) <= 84 + 50 * n + 1024 and not (
        raw[:5].lower() == b"solid" and b"facet" in raw[:1024] and 84 + 50 * n != len(raw))
    if binary:
        if n > MAX_FACES:
            raise MeshError("too_complex")
        dt = np.dtype([("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("a", "<u2")])
        tri = np.frombuffer(raw, dtype=dt, count=n, offset=84)["v"].reshape(-1, 3)
        kind = "stl_binary"
    else:
        if raw[:5].lower() != b"solid":
            raise MeshError("not_recognized")
        nums = re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", raw)
        if len(nums) > 3 * MAX_FACES:
            raise MeshError("too_complex")
        tri = np.array(nums, dtype=np.float64).astype(np.float32) if nums else np.zeros((0, 3), np.float32)
        tri = tri[: (len(tri) // 3) * 3]
        kind = "stl_ascii"
    tri = np.ascontiguousarray(tri, dtype=np.float32) + np.float32(0.0)      # -0.0 → 0.0（合并顶点按字节比）
    if len(tri) == 0:
        return np.zeros((0, 3)), np.zeros((0, 3), np.int64), kind
    rows = tri.view(np.dtype((np.void, 12))).ravel()
    uniq, inv = np.unique(rows, return_inverse=True)
    v = uniq.view(np.float32).reshape(-1, 3).astype(np.float64)
    return v, inv.reshape(-1, 3).astype(np.int64), kind


def load_obj(raw: bytes) -> tuple[Any, Any, dict[str, Any]]:
    import numpy as np
    vx = array("d")
    faces = array("q")
    objects = 0
    freeform = False
    nverts = 0
    bad = 0
    for ln in raw.decode("utf-8", "replace").splitlines():
        s = ln.strip()
        if not s or s[0] == "#":
            continue
        tag, _sep, rest = s.partition(" ")
        if tag == "v":
            p = rest.split()
            try:
                x, y, z = float(p[0]), float(p[1]), float(p[2])
                w = float(p[3]) if len(p) > 3 else 1.0
            except (ValueError, IndexError):
                bad += 1
                vx.extend((0.0, 0.0, 0.0))
                nverts += 1
                continue
            if w not in (0.0, 1.0):
                x, y, z = x / w, y / w, z / w
            vx.extend((x, y, z))
            nverts += 1
        elif tag == "f":
            idx: list[int] = []
            for tok in rest.split():
                try:
                    i = int(tok.split("/", 1)[0])
                except ValueError:
                    idx = []
                    break
                idx.append(i - 1 if i > 0 else nverts + i)
            if len(idx) < 3 or any(i < 0 or i >= nverts for i in idx):
                bad += 1
                continue
            for k in range(1, len(idx) - 1):           # 多边形按扇形拆成三角形
                faces.extend((idx[0], idx[k], idx[k + 1]))
            if len(faces) > 3 * MAX_FACES:
                raise MeshError("too_complex")
        elif tag in ("o", "g"):
            objects += 1
        elif tag in ("curv", "surf", "cstype", "curv2"):
            freeform = True
    v = np.frombuffer(vx, dtype=np.float64).reshape(-1, 3) if nverts else np.zeros((0, 3))
    f = np.frombuffer(faces, dtype=np.int64).reshape(-1, 3) if len(faces) else np.zeros((0, 3), np.int64)
    return v, f, {"objects": objects, "freeform": freeform, "bad_lines": bad}


def _mat(t: str | None) -> Any:
    import numpy as np
    if not t:
        return np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, 0]], float)
    vals = [float(x) for x in t.split()]
    if len(vals) != 12:
        raise MeshError("parse_failed")
    return np.array(vals, float).reshape(4, 3)


def _apply(m: Any, v: Any) -> Any:
    return v @ m[:3] + m[3]


def _compose(a: Any, b: Any) -> Any:
    """先 a 后 b（3MF 行向量约定：p' = p·M）。"""
    import numpy as np
    out = np.zeros((4, 3))
    out[:3] = a[:3] @ b[:3]
    out[3] = a[3] @ b[:3] + b[3]
    return out


def _parse_model(data: bytes, path: str, objs: dict[tuple[str, str], dict[str, Any]]) -> tuple[str, list[Any]]:
    import numpy as np
    if re.search(rb"<!ENTITY", data, re.I):
        raise MeshError("parse_failed")
    unit = "millimeter"
    build: list[Any] = []
    cur: dict[str, Any] | None = None
    vx = array("d")
    tri = array("q")
    for ev, el in ET.iterparse(io.BytesIO(data), events=("start", "end")):
        tag = el.tag.rsplit("}", 1)[-1]
        if ev == "start":
            if tag == "model":
                unit = el.get("unit") or "millimeter"
            elif tag == "object":
                cur = {"id": el.get("id", ""), "name": el.get("name", ""), "type": el.get("type", "model"),
                       "mesh": None, "components": []}
                vx, tri = array("d"), array("q")
            continue
        if tag == "vertex" and cur is not None:
            vx.extend((float(el.get("x", 0)), float(el.get("y", 0)), float(el.get("z", 0))))
        elif tag == "triangle" and cur is not None:
            tri.extend((int(el.get("v1", 0)), int(el.get("v2", 0)), int(el.get("v3", 0))))
            if len(tri) > 3 * MAX_FACES:
                raise MeshError("too_complex")
        elif tag == "component" and cur is not None:
            cur["components"].append((el.get(f"{{{_NS_PROD}}}path") or path, el.get("objectid", ""), el.get("transform")))
        elif tag == "mesh" and cur is not None:
            v = np.frombuffer(vx, dtype=np.float64).reshape(-1, 3) if len(vx) else np.zeros((0, 3))
            f = np.frombuffer(tri, dtype=np.int64).reshape(-1, 3) if len(tri) else np.zeros((0, 3), np.int64)
            if len(f) and (f.max() >= len(v) or f.min() < 0):
                raise MeshError("parse_failed")
            cur["mesh"] = (v, f)
        elif tag == "object" and cur is not None:
            objs[(path, cur["id"])] = cur
            cur = None
        elif tag == "item":
            build.append((el.get(f"{{{_NS_PROD}}}path") or path, el.get("objectid", ""), el.get("transform")))
        if tag in ("vertex", "triangle"):
            el.clear()
    return unit, build


def load_3mf(path: str) -> tuple[list[tuple[Any, Any, str]], float, dict[str, Any]]:
    from poc_pharma.shared import eng_archive as ea
    try:
        zf, infos = ea.open_zip(path)
    except ea.ArchiveError as exc:
        raise MeshError(exc.reason) from exc
    objs: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        names = {nm.lstrip("/"): info for nm, info in infos}
        root = "3D/3dmodel.model"
        if "_rels/.rels" in names:
            rels = ea.read_member(zf, names["_rels/.rels"]).decode("utf-8", "replace")
            m = re.search(r'Target="/?([^"]+\.model)"[^>]*3dmodel|Type="[^"]*3dmodel"[^>]*Target="/?([^"]+)"', rels)
            if m:
                root = (m.group(1) or m.group(2) or root).lstrip("/")
        if root not in names:
            cand = [n for n in names if n.lower().endswith(".model")]
            if not cand:
                raise MeshError("not_recognized")
            root = cand[0]
        unit, build = _parse_model(ea.read_member(zf, names[root]), "/" + root, objs)
        for nm in names:
            if nm.lower().endswith(".model") and nm != root:
                _parse_model(ea.read_member(zf, names[nm]), "/" + nm, objs)
    except ea.ArchiveError as exc:
        raise MeshError(exc.reason) from exc
    except ET.ParseError as exc:
        raise MeshError("parse_failed") from exc
    finally:
        zf.close()
    out: list[tuple[Any, Any, str]] = []
    missing = [0]

    def expand(p: str, oid: str, m: Any, depth: int, label: str) -> None:
        o = objs.get((p, oid)) or objs.get(("/3D/3dmodel.model", oid))
        if o is None or depth > 20:
            missing[0] += 1
            return
        if o["mesh"] is not None and len(o["mesh"][1]):
            v, f = o["mesh"]
            out.append((_apply(m, v), f, o["name"] or label))      # 网格自己有名字就用它，没有才用上层组件的名字
        for cp, cid, ct in o["components"]:
            expand(cp, cid, _compose(_mat(ct), m), depth + 1, label or o["name"])
    for p, oid, t in build:
        expand(p, oid, _mat(t), 0, "")
    return out, _UNIT_3MF.get(unit, 1.0), {"items": len(build), "objects": len(objs), "missing_refs": missing[0],
                                           "unit_name": unit}


# ════════════════ 计算 ════════════════
def metrics(v: Any, f: Any) -> dict[str, Any]:
    import numpy as np
    good = (f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])
    degenerate = int((~good).sum())
    f = f[good]
    if len(f) == 0:
        return {"faces": 0, "degenerate": degenerate}
    used = np.zeros(len(v), bool)
    used[f.ravel()] = True
    vu = v[used]
    lo, hi = vu.min(0), vu.max(0)
    area = vol = 0.0
    for i in range(0, len(f), CHUNK):
        ff = f[i:i + CHUNK]
        a, b, c = v[ff[:, 0]], v[ff[:, 1]], v[ff[:, 2]]
        cr = np.cross(b - a, c - a)
        area += float(np.sqrt((cr * cr).sum(1)).sum()) / 2
        vol += float((a * np.cross(b, c)).sum()) / 6
    n = np.int64(len(v))
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    und = np.minimum(e[:, 0], e[:, 1]) * n + np.maximum(e[:, 0], e[:, 1])
    _u, cnt = np.unique(und, return_counts=True)
    closed = bool((cnt == 2).all())
    open_edges = int((cnt == 1).sum())
    nonmanifold = int((cnt > 2).sum())
    consistent = False
    if closed:
        d = e[:, 0] * n + e[:, 1]
        ds = np.sort(d)
        uniq_dir = bool((ds[1:] != ds[:-1]).all())
        rev = e[:, 1] * n + e[:, 0]
        consistent = uniq_dir and bool(np.isin(rev, ds, assume_unique=False).all())
    return {"faces": int(len(f)), "vertices": int(used.sum()), "degenerate": degenerate, "lo": lo.tolist(),
            "hi": hi.tolist(), "area": area, "volume": vol, "closed": closed, "consistent": consistent,
            "open_edges": open_edges, "nonmanifold_edges": nonmanifold}


def process_file(path: str, name: str = "") -> dict[str, Any]:
    import numpy as np
    with open(path, "rb") as fh:
        head = fh.read(4096)
    low = (name or "").lower()
    try:
        if head.startswith(b"PK"):
            meshes, f_mm, info = load_3mf(path)
            fmt = "3mf"
        else:
            with open(path, "rb") as fh:
                raw = fh.read()
            if low.endswith(".obj"):
                v, f, info = load_obj(raw)
                fmt = "obj"
            else:
                v, f, fmt = load_stl(raw)
                info = {}
            del raw
            meshes, f_mm = [(v, f, "")], 1.0
    except MeshError as exc:
        return fail(exc.reason)
    except MemoryError:
        return fail("too_complex")
    per: list[dict[str, Any]] = []
    lo = np.full(3, np.inf)
    hi = np.full(3, -np.inf)
    tot_faces = tot_area = tot_vol = 0.0
    all_closed = bool(meshes)
    degenerate = 0
    for v, f, label in meshes:
        if len(f) == 0:
            continue
        m = metrics(v, f)
        degenerate += m.get("degenerate", 0)
        if not m.get("faces"):
            continue
        lo = np.minimum(lo, m["lo"])
        hi = np.maximum(hi, m["hi"])
        tot_faces += m["faces"]
        tot_area += m["area"]
        ok_vol = m["closed"] and m["consistent"]
        all_closed = all_closed and ok_vol
        tot_vol += abs(m["volume"]) if ok_vol else 0.0
        if len(per) < TOP_N:
            per.append({"name": str(label)[:60], "faces": m["faces"], "closed": m["closed"], "consistent": m["consistent"],
                        "open_edges": m["open_edges"], "nonmanifold_edges": m["nonmanifold_edges"],
                        "size": [round(float(x) * f_mm, 4) for x in np.array(m["hi"]) - np.array(m["lo"])],
                        "area": round(m["area"] * f_mm * f_mm, 4),
                        "volume": round(abs(m["volume"]) * f_mm ** 3, 4) if ok_vol else None})
    if not tot_faces:
        return fail("mesh_empty")
    size = [round(float(x) * f_mm, 4) for x in (hi - lo)]
    s = {"format": fmt, "unit_known": fmt == "3mf", "unit": "毫米" if fmt == "3mf" else "",
         "faces": int(tot_faces), "size": size, "area": round(tot_area * f_mm * f_mm, 4),
         "volume": round(tot_vol * f_mm ** 3, 4) if all_closed else None, "closed": all_closed,
         "bodies": per, "bodies_total": len(meshes), "degenerate": degenerate,
         "info": {k: v for k, v in (info or {}).items() if isinstance(v, (int, float, str, bool))}}
    counts = {"faces": s["faces"], "bodies": s["bodies_total"]}
    return {"ok": True, "version": VERSION, "summary": s, "counts": counts,
            "warnings": [] if all_closed else ["open_mesh"], "truncated": False}


def available() -> bool:
    import importlib.util
    return importlib.util.find_spec("numpy") is not None


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
