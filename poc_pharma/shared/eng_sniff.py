"""工程文件读取框架·文件头识别（硬件类：电路板 / 机械 / 固件）。

两边共用（主服务 main 判「这是不是工程文件、是哪一类」；识别隔离容器 kbvision 的解析器再按内容细分）：
**只许标准库、只看字节、绝不解压整包**——压缩包只读中央目录（zip）或解开开头一小段（tar.gz·上限 1MB），
扩展名被多家共用的（.xml / .zip / .sch / .brd / .hex / .obj / .asm …）一律要文件头认得才算（见 eng_files.EngType.sniff_exts）。
每个函数：字节 → 子类型字符串（'' = 不认）。
"""
from __future__ import annotations

import io
import re
import struct
import zipfile
import zlib

HEAD = 8192                       # 文本类只看开头这么多
ZIP_LIST_MAX = 2000               # 中央目录条数超过这个就不当工程资料包（不去解析）
TGZ_PEEK = 1 << 20                # tar.gz 只解开头 1MB 看前几个文件名

# ════════════════ 电路板 Gerber / 钻孔 ════════════════
# 扩展名约定（KiCad / Altium·Protel / Eagle CAM / Allegro 等）——给 eng_files 登记 + 压缩包里按名字挑文件
GERBER_EXTS: tuple[str, ...] = (
    ".gbr", ".ger", ".gtl", ".gbl", ".gto", ".gbo", ".gts", ".gbs", ".gtp", ".gbp", ".gko", ".gml", ".gm",
    ".gpt", ".gpb", ".gd1", ".gg1",
) + tuple(f".gm{i}" for i in range(1, 33)) + tuple(f".g{i}" for i in range(1, 31)) + tuple(f".gp{i}" for i in range(1, 17))
GERBER_SNIFF_EXTS: tuple[str, ...] = (".cmp", ".sol", ".stc", ".sts", ".plc", ".pls", ".crc", ".crs", ".art", ".pho",
                                      ".dim", ".ly2", ".ly3", ".ly4", ".ly5", ".ly15", ".gdo", ".fph")
DRILL_EXTS: tuple[str, ...] = (".drl", ".xln")
DRILL_SNIFF_EXTS: tuple[str, ...] = (".exc", ".drd", ".nc", ".tap", ".ncd", ".cnc", ".fdr", ".fdl", ".rou")
ZIP_PEEK_MEMBERS = 40             # 文件名认不出时，最多打开这么多个成员、每个只解开头 2KB 看内容
ZIP_PEEK_BYTES = 2048
JOB_EXTS: tuple[str, ...] = (".gbrjob",)

_GERBER_RE = re.compile(rb"%FS[LTD]?[AI]X\d\dY\d\d\*%|%MO(?:MM|IN)\*%|%TF\.|%AD\s*D\d{2,}|%AM[A-Za-z_]|^G04[ #]", re.M)
_EXC_HDR = re.compile(rb"^\s*M48\s*$", re.M)
_EXC_TOOL = re.compile(rb"^\s*T\d{1,3}(?:[FSBHZ][\d.]*)*C\d*\.?\d+", re.M)
_EXC_UNIT = re.compile(rb"^\s*(?:METRIC|INCH|M71|M72)\b", re.M)


def is_gerber(raw: bytes) -> bool:
    h = raw[:HEAD]
    if b"\x00" in h[:512]:
        return False
    return len(_GERBER_RE.findall(h)) >= 1 and (b"*" in h)


def is_excellon(raw: bytes) -> bool:
    h = raw[:HEAD]
    if b"\x00" in h[:512]:
        return False
    if _EXC_HDR.search(h) and (_EXC_TOOL.search(h) or _EXC_UNIT.search(h)):
        return True
    # Allegro：刀具尺寸只写在注释里（;T01 Holesize 1. = …），正文是 T01 + 坐标
    if re.search(rb"^;\s*T\d+\s+Holesize\b", h, re.M | re.I) and re.search(rb"^\s*T\d{1,3}\s*$", h, re.M) \
            and b"%FS" not in h:
        return True
    # 没有 M48 头的老钻孔文件（只有刀具定义 + 坐标）：要同时见到刀具定义和 X..Y.. 坐标
    return bool(_EXC_TOOL.search(h) and re.search(rb"^\s*X-?\d+(?:\.\d+)?Y-?\d+", h, re.M) and b"%FS" not in h)


def gerber_kind_by_name(name: str) -> str:
    """压缩包成员 / 单个文件按名字粗分：gerber / drill / job / ''。"""
    n = (name or "").lower().rsplit("/", 1)[-1]
    ext = "." + n.rsplit(".", 1)[-1] if "." in n else ""
    if ext in JOB_EXTS:
        return "job"
    if ext in DRILL_EXTS or ext in DRILL_SNIFF_EXTS:
        return "drill"
    if ext in GERBER_EXTS or ext in GERBER_SNIFF_EXTS:
        return "gerber"
    return ""


def sniff_gerber_file(raw: bytes) -> str:
    if is_gerber(raw):
        return "gerber"
    if is_excellon(raw):
        return "drill"
    return ""


# ════════════════ 压缩包（只读中央目录·不解压）════════════════
def _zip_count(raw: bytes) -> int:
    """读 zip 结尾记录里的条数（不建 ZipFile·防百万条目录把内存吃满）。认不出 → -1。"""
    tail = raw[-(65536 + 22):]
    i = tail.rfind(b"PK\x05\x06")
    if i < 0 or len(tail) - i < 22:
        return -1
    total = struct.unpack_from("<H", tail, i + 10)[0]
    return -1 if total == 0xFFFF else int(total)     # ZIP64 = 条目极多，不当工程资料包


def zip_names(raw: bytes) -> list[str]:
    """zip 成员名（小写·去掉目录项）。不是 zip / 条数太多 / 坏包 → []。"""
    if not raw.startswith(b"PK"):
        return []
    n = _zip_count(raw)
    if n < 0 or n > ZIP_LIST_MAX:
        return []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            return [i.filename.replace("\\", "/").lower() for i in zf.infolist() if not i.is_dir()]
    except Exception:  # noqa: BLE001
        return []


def _odb_marker(names: list[str]) -> bool:
    for n in names:
        p = "/" + n.strip("/")
        if p.endswith("/matrix/matrix") or "/steps/" in p and p.rsplit("/", 1)[-1] in ("profile", "stephdr"):
            return True
    return False


def tgz_names(raw: bytes) -> list[str]:
    """tar / tar.gz 开头几个成员名（gzip 只解开头 1MB·tar 头 512 字节一块）。不是 → []。"""
    data = raw
    if raw[:2] == b"\x1f\x8b":
        try:
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            data = d.decompress(raw[: 4 << 20], TGZ_PEEK)
        except Exception:  # noqa: BLE001
            return []
    names: list[str] = []
    off = 0
    while off + 512 <= len(data) and len(names) < 400:
        blk = data[off:off + 512]
        if blk == b"\x00" * 512:
            break
        if blk[257:262] != b"ustar" and not re.match(rb"^[0-7 \x00]{7,8}$", blk[100:108]):
            return names
        nm = blk[:100].split(b"\x00", 1)[0].decode("utf-8", "replace")
        prefix = blk[345:500].split(b"\x00", 1)[0].decode("utf-8", "replace") if blk[257:262] == b"ustar" else ""
        full = (prefix + "/" + nm) if prefix else nm
        try:
            size = int(blk[124:136].split(b"\x00", 1)[0].strip() or b"0", 8)
        except ValueError:
            return names
        names.append(full.lower())
        off += 512 + ((size + 511) // 512) * 512
    return names


def sniff_odb(raw: bytes) -> str:
    if raw.startswith(b"PK"):
        return "odb_zip" if _odb_marker(zip_names(raw)) else ""
    if raw[:2] == b"\x1f\x8b" or raw[257:262] == b"ustar":
        names = tgz_names(raw)
        if _odb_marker(names):
            return "odb_tar"
        # 只解了开头 1MB：matrix 文件可能排在后面——见到 ODB++ 固定的顶层目录（steps + matrix/misc）也算
        tops = {n.strip("/").split("/")[1] for n in names if n.strip("/").count("/") >= 1}
        if "steps" in tops and tops & {"matrix", "misc"}:
            return "odb_tar"
    return ""


def sniff_gerber_any(raw: bytes) -> str:
    """Gerber / 钻孔单个文件，或里面有 Gerber / 钻孔文件的 zip（ODB++ 包不算·它先被 sniff_odb 认走）。"""
    if raw.startswith(b"PK"):
        names = zip_names(raw)
        if not names or _odb_marker(names):
            return ""
        if any(gerber_kind_by_name(n) in ("gerber", "drill") for n in names):
            return "gerber_zip"
        return "gerber_zip" if _zip_peek_gerber(raw) else ""
    return sniff_gerber_file(raw)


def _zip_peek_gerber(raw: bytes) -> bool:
    """文件名不是常见写法（Target3001 没扩展名、各家自定义后缀）：打开前几十个成员、每个只解开头 2KB，
    内容像 Gerber / 钻孔就算（解压量有上限：40 × 2KB；加密 / 坏成员跳过）。"""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir() and not i.flag_bits & 0x1
                     and not i.filename.lower().endswith((".pdf", ".png", ".jpg", ".svg", ".zip", ".html", ".htm"))]
            for info in infos[:ZIP_PEEK_MEMBERS]:
                try:
                    with zf.open(info) as fh:
                        head = fh.read(ZIP_PEEK_BYTES)
                except Exception:  # noqa: BLE001
                    continue
                if sniff_gerber_file(head):
                    return True
    except Exception:  # noqa: BLE001
        return False
    return False


# ════════════════ 电路设计源文件 ════════════════
def _text_head(raw: bytes, n: int = HEAD) -> str:
    return raw[:n].decode("utf-8", "replace").lstrip("﻿")


def sniff_kicad(raw: bytes) -> str:
    t = _text_head(raw).lstrip()
    if t.startswith("(kicad_pcb"):
        return "kicad_pcb"
    if t.startswith("(kicad_sch"):
        return "kicad_sch"
    if t.startswith("EESchema Schematic File Version"):
        return "kicad_sch_legacy"
    return ""


def sniff_eagle(raw: bytes) -> str:
    t = _text_head(raw, 4096).lstrip()
    if not t.startswith(("<?xml", "<!DOCTYPE", "<eagle")):
        return ""
    return "eagle" if re.search(r"<eagle[\s>]", t) else ""


def sniff_ipc2581(raw: bytes) -> str:
    return "ipc2581" if re.search(r"<IPC-2581[\s>]", _text_head(raw, 4096)) else ""


OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def sniff_altium(raw: bytes) -> str:
    if raw.startswith(OLE_MAGIC):
        return "ole"
    if _text_head(raw, 512).lstrip().startswith("|HEADER=") or _text_head(raw, 512).lstrip().startswith("|RECORD="):
        return "ascii"
    return ""


def sniff_ole(raw: bytes) -> str:
    return "ole" if raw.startswith(OLE_MAGIC) else ""


def sniff_creo_or_ole(raw: bytes) -> str:
    """.asm / .drw / .par / .psm：Creo 的文本头「#UGC:」或 OLE 复合文档（Solid Edge）才算三维 CAD 私有格式。"""
    if raw[:5] == b"#UGC:":
        return "creo"
    return "ole" if raw.startswith(OLE_MAGIC) else ""


# ════════════════ 机械 ════════════════
def sniff_step(raw: bytes) -> str:
    if raw[:2] == b"\x1f\x8b":
        return "stepz"
    t = _text_head(raw, 1024).lstrip()
    return "step" if t.upper().startswith("ISO-10303-21") else ""


def sniff_iges(raw: bytes) -> str:
    """IGES 固定 80 列记录：第 73 列是段标记（S 开始段 / G 全局段）。有的文件没有换行（记录首尾相接）。"""
    if len(raw) >= 160 and raw[72:73] == b"S" and raw[152:153] in (b"S", b"G") and b"\n" not in raw[:80]:
        return "iges"
    for ln in raw[:1024].split(b"\n")[:3]:
        ln = ln.rstrip(b"\r")
        if len(ln) >= 73 and ln[72:73] in (b"S", b"G"):
            return "iges"
    return ""


_OBJ_LINE = re.compile(rb"^\s*(?:v|vt|vn|vp|f|o|g|s|l|p|usemtl|mtllib|#)\b", re.M)


def sniff_obj(raw: bytes) -> str:
    h = raw[:HEAD]
    if b"\x00" in h:
        return ""
    if re.search(rb"^\s*v\s+-?[\d.]", h, re.M) and len(_OBJ_LINE.findall(h)) >= 3:
        return "obj"
    return ""


# ════════════════ 固件 ════════════════
_IHEX = re.compile(rb"^:[0-9A-Fa-f]{10,}\r?$", re.M)
_SREC = re.compile(rb"^S[0-9][0-9A-Fa-f]{6,}\r?$", re.M)


def sniff_firmware(raw: bytes) -> str:
    h = raw[:HEAD]
    first = h.lstrip()[:1]
    if first == b":" and len(_IHEX.findall(h)) >= 1:
        return "ihex"
    if first == b"S" and len(_SREC.findall(h)) >= 1:
        return "srec"
    return ""


__all__ = ["DRILL_EXTS", "DRILL_SNIFF_EXTS", "GERBER_EXTS", "GERBER_SNIFF_EXTS", "JOB_EXTS", "OLE_MAGIC",
           "gerber_kind_by_name", "is_excellon", "is_gerber", "sniff_altium", "sniff_creo_or_ole", "sniff_eagle",
           "sniff_firmware", "sniff_gerber_any", "sniff_gerber_file", "sniff_iges", "sniff_ipc2581", "sniff_kicad",
           "sniff_obj", "sniff_odb", "sniff_ole", "sniff_step", "tgz_names", "zip_names"]
