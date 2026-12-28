"""用户自己上传的 .cube LUT（专业视频全做）。

为什么只收用户自己的：厂商 Log→Rec.709 LUT 多数协议禁止分发（Nikon、Canon 原文），我们不内置、不转发；OpenColorIO 内置
数学变换（S-Log3 / C-Log / D-Log / V-Log / Apple Log）要 FFmpeg 8.1 的 ocio 滤镜 = 。

安全：只收 3D LUT（Adobe / IRIDAS .cube 文本），逐行解析、数值必须是有限数、尺寸 2~65、行数与尺寸对得上；
解析通过后**按我们自己的格式重写一份**（ffmpeg 只读我们写的文件，用户原文件里的任何别的东西都进不去）。
存成草稿目录里的 lut_<内容指纹 12 位>.cube（文件名服务端生成·路径只含安全字符，可以直接写进 ffmpeg 滤镜参数）。
"""
from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any

MAX_BYTES = 16 * 1024 * 1024
MAX_SIZE = 65
NAME_RE = re.compile(r"^lut_[0-9a-f]{12}\.cube$")
MAX_PER_DRAFT = 5


class LutError(ValueError):
    """不是能用的 .cube（message 是人话）。"""


def parse_cube(data: bytes) -> tuple[int, tuple[float, float, float], tuple[float, float, float], list[str]]:
    """.cube 文本 → (尺寸, DOMAIN_MIN, DOMAIN_MAX, 数据行[已规整成 "%.6f %.6f %.6f"])。"""
    if len(data) > MAX_BYTES:
        raise LutError("LUT 文件太大了（最大 16MB）")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("latin-1")
        except UnicodeDecodeError:
            raise LutError("这不是 .cube 格式的 LUT 文件") from None
    size = 0
    dmin = (0.0, 0.0, 0.0)
    dmax = (1.0, 1.0, 1.0)
    rows: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        head = line.split()[0].upper()
        try:
            float(head)               # 数值行（含 nan / inf 这类：交给 _floats 判超范围）
            is_row = True
        except ValueError:
            is_row = False
        if is_row:
            vals = _floats(line.split())
            rows.append(f"{vals[0]:.6f} {vals[1]:.6f} {vals[2]:.6f}")
            continue
        if head == "TITLE":
            continue
        if head == "LUT_1D_SIZE":
            raise LutError("只支持 3D LUT（LUT_3D_SIZE），1D LUT 请换成 3D 的")
        if head == "LUT_3D_SIZE":
            try:
                size = int(line.split()[1])
            except (IndexError, ValueError):
                raise LutError("这不是 .cube 格式的 LUT 文件") from None
            if not (2 <= size <= MAX_SIZE):
                raise LutError(f"LUT 尺寸只支持 2～{MAX_SIZE}")
            continue
        if head in ("DOMAIN_MIN", "DOMAIN_MAX"):
            vals = _floats(line.split()[1:])
            if head == "DOMAIN_MIN":
                dmin = vals
            else:
                dmax = vals
            continue
        if head in ("LUT_3D_INPUT_RANGE", "LUT_1D_INPUT_RANGE"):
            continue
        if re.match(r"^[A-Z_]+$", head):
            continue                      # 其它关键字（厂商私有）忽略，不进重写后的文件
        vals = _floats(line.split())
        rows.append(f"{vals[0]:.6f} {vals[1]:.6f} {vals[2]:.6f}")
    if not size:
        raise LutError("这不是 .cube 格式的 LUT 文件")
    if len(rows) != size ** 3:
        raise LutError("LUT 数据行数和尺寸对不上，文件可能不完整")
    if any(a >= b for a, b in zip(dmin, dmax, strict=True)):
        raise LutError("LUT 的取值范围不对")
    return size, dmin, dmax, rows


def _floats(parts: list[str]) -> tuple[float, float, float]:
    if len(parts) != 3:
        raise LutError("这不是 .cube 格式的 LUT 文件")
    try:
        vals = tuple(float(x) for x in parts)
    except ValueError:
        raise LutError("这不是 .cube 格式的 LUT 文件") from None
    if not all(math.isfinite(v) and -16.0 <= v <= 16.0 for v in vals):
        raise LutError("LUT 里有超出范围的数值")
    return vals[0], vals[1], vals[2]


def normalized(data: bytes) -> bytes:
    size, dmin, dmax, rows = parse_cube(data)
    head = [f"LUT_3D_SIZE {size}", "DOMAIN_MIN " + " ".join(f"{x:.6f}" for x in dmin),
            "DOMAIN_MAX " + " ".join(f"{x:.6f}" for x in dmax)]
    return ("\n".join(head + rows) + "\n").encode("ascii")


def save(draft_dir: Path, data: bytes, label: str = "") -> dict[str, Any]:
    """校验 + 重写 + 存进草稿目录。返回 {name, sha256, label, size}（LUT 尺寸）。"""
    body = normalized(data)
    sha = hashlib.sha256(body).hexdigest()
    name = f"lut_{sha[:12]}.cube"
    draft_dir.mkdir(parents=True, exist_ok=True)
    olds = sorted((p for p in draft_dir.glob("lut_*.cube") if NAME_RE.match(p.name) and p.name != name),
                  key=lambda p: p.stat().st_mtime)
    for p in olds[: max(0, len(olds) - (MAX_PER_DRAFT - 1))]:     # 每条草稿最多留 5 个（旧的先删·正在用的会被 normalize 再核对）
        p.unlink(missing_ok=True)
    tmp = draft_dir / f".{name}.tmp"
    tmp.write_bytes(body)
    tmp.replace(draft_dir / name)
    size = int(body.split(b"\n", 1)[0].split()[1])
    return {"name": name, "sha256": sha, "label": str(label or "")[:60], "size": size}


def ref_ok(draft_dir: Path, ref: Any) -> dict[str, Any] | None:
    """存库规格里的 lut 引用 → 核对文件还在、内容指纹对得上；对不上 → None。"""
    if not isinstance(ref, dict):
        return None
    name = str(ref.get("name") or "")
    if not NAME_RE.match(name):
        return None
    p = draft_dir / name
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_BYTES * 2:
            return None
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None
    if not sha.startswith(name[4:16]):
        return None
    return {"name": name, "sha256": sha, "label": str(ref.get("label") or "")[:60]}
