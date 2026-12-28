"""外来文件的「结构风险」检查（外来文件查病毒）——纯函数、只看字节、不执行任何东西、不依赖任何外部库。

这不是查毒（查毒要病毒库，见 shared/virus_scan）：只认几种**一眼就能看出来**的危险形状，给查毒引擎补位，
引擎没装时也照样做：
- 可执行程序：Windows（MZ）/ Linux（ELF）/ macOS（Mach-O）/ Java 包（.jar·.class）/ 安卓包（.apk）/ 脚本与快捷方式扩展名
  （.exe .bat .cmd .ps1 .vbs .js .lnk .scr .msi …）——单独发来、改了扩展名伪装成文档（简历.pdf 实为 MZ 头）、
  或藏在压缩包里，一律拦下（这几个入口要的是资料 / 简历 / 聊天附件，没有正当理由收程序）；
- Office 宏：新格式（docm / xlsm / pptm 或 docx 里藏 vbaProject.bin）与老格式（OLE 里的 VBA 工程）——只标记「含宏（不会
  运行）」，不拦（我们只抽文字，宏永远不会被执行·是否改成拦下＝待定）；
- PDF 里的脚本 / 自动动作 / 内嵌文件、RTF 里的嵌入对象——同样只标记（读取器不执行它们）。
- tar / tgz / tar.bz2 / tar.xz 包：成员名是程序扩展名、或成员文件头是程序 → 拦；gz / bz2 / xz 压着的单个文件，解开开头
  是程序 → 拦。tar 没有目录，要顺着解压往下走：最多看解压后 _MAX_TAR_SCAN 字节。

落了盘的大文件（inspect_path）**只读文件头与压缩包目录**（zip 读中央目录、tar 顺着成员头走、PDF 只读前 8MB、
OLE / RTF 分块找特征），绝不把整份读进内存；调用方（file_guard.check）在线程里跑它，不卡主服务。

结果是一组 finding：{"code", "level": "block" | "warn", "label"（界面文字·中文·三语进词典）}。永不抛：坏文件 → 空列表。
"""
from __future__ import annotations

import bz2
import gzip
import io
import lzma
import tarfile
import zipfile
from pathlib import Path
from typing import Any

# 可执行 / 脚本 / 快捷方式扩展名（单独发来或在压缩包里都拦）。.js / .sh / .bin 不在内：网页项目整包里本来就有 .js，
# 发一段代码问 AI 也常见；固件 .bin 由工程文件框架给导出指引——真正的二进制程序靠文件头（MZ / ELF / Mach-O）认。
EXEC_EXTS = frozenset((
    ".exe", ".dll", ".scr", ".com", ".pif", ".cpl", ".msi", ".msp", ".sys", ".drv", ".ocx",
    ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".jse", ".wsf", ".wsh", ".hta",
    ".lnk", ".url", ".reg", ".inf", ".jar", ".class", ".apk", ".app", ".dmg", ".pkg", ".deb", ".rpm",
    ".run", ".chm", ".iso", ".img", ".vhd", ".vhdx",
))
MACRO_EXTS = frozenset((".docm", ".dotm", ".xlsm", ".xltm", ".xlam", ".pptm", ".potm", ".ppsm", ".sldm"))

LABEL: dict[str, str] = {
    "exec": "这是可执行程序（不是文档），已拦下",
    "exec_disguised": "文件伪装成文档，实际是可执行程序，已拦下",
    "exec_in_archive": "压缩包里有可执行程序，已拦下",
    "nested_archive_deep": "压缩包层层嵌套过深，已拦下",
    "macro": "含宏（只读文字，宏不会运行）",
    "pdf_script": "PDF 里有脚本或自动动作（只读文字，不会执行）",
    "pdf_embedded": "PDF 里夹带了其它文件（只读文字，不会打开）",
    "rtf_object": "文档里嵌了对象（只读文字，不会打开）",
    "encrypted_archive": "压缩包设了密码，里面的内容查不了",
}

_MAX_ZIP_MEMBERS = 2000          # 逐个看成员文件头的上限（成员名的扩展名检查不限条数·目录本来就在内存里）
_MAX_DEPTH = 3
_MAX_TAR_SCAN = 512 * 1024 * 1024  # tar 顺着解压往下走最多看这么多（解压后字节·防压缩炸弹拖住线程）
_HEAD = 512                      # 文件头读多少（tar 的 ustar 标记在第 257 字节）
_PDF_SCAN = 8 * 1024 * 1024


def _finding(code: str, level: str) -> dict[str, str]:
    return {"code": code, "level": level, "label": LABEL[code]}


def exec_magic(head: bytes) -> str:
    """文件头像可执行程序 → 类型名；不像 → ""。只看前几个字节。"""
    h = bytes(head[:8])
    if h[:2] == b"MZ":
        return "pe"
    if h[:4] == b"\x7fELF":
        return "elf"
    if h[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe"):
        return "macho"
    if h[:4] == b"\xca\xfe\xba\xbe":      # Mach-O 通用二进制 / Java class（同一个魔数·都不是文档）
        return "macho_or_class"
    if h[:2] == b"#!":
        return "script"
    return ""


def _is_zip(head: bytes) -> bool:
    return bytes(head[:4]) in (b"PK\x03\x04", b"PK\x05\x06")


def _is_ole(head: bytes) -> bool:
    return bytes(head[:8]) == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _ole_has_vba(raw: bytes) -> bool:
    # OLE 目录项名字是 UTF-16LE：VBA 工程固定有「_VBA_PROJECT」流 / 「Macros」或「VBA」存储
    for name in ("_VBA_PROJECT", "Macros", "VBA"):
        if name.encode("utf-16-le") + b"\x00\x00" in raw:
            return True
    return False


def _is_compressed_or_tar(head: bytes) -> bool:
    h = bytes(head[:_HEAD])
    return (h[257:262] == b"ustar" or h[:2] == b"\x1f\x8b" or h[:3] == b"BZh"
            or h[:6] == b"\xfd7zXZ\x00")


def _zip_findings(src: bytes | str, depth: int) -> list[dict[str, str]]:
    """src = 整份字节，或落了盘的路径（只读中央目录与各成员开头几个字节）。"""
    out: list[dict[str, str]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src) as z:
            every = z.infolist()
            infos = every[:_MAX_ZIP_MEMBERS]
            if any(i.flag_bits & 0x1 for i in infos):
                out.append(_finding("encrypted_archive", "warn"))
            low = [i.filename.lower() for i in every]
            if any(n.endswith("vbaproject.bin") for n in low):
                out.append(_finding("macro", "warn"))
            if any(Path(n).suffix in EXEC_EXTS for n in low if not n.endswith("/")):
                out.append(_finding("exec_in_archive", "block"))
                return out
            for info in infos:
                if info.is_dir() or info.flag_bits & 0x1:
                    continue
                try:
                    with z.open(info) as fh:
                        head = fh.read(8)
                except Exception:  # noqa: BLE001
                    continue
                if exec_magic(head) and exec_magic(head) != "script":
                    out.append(_finding("exec_in_archive", "block"))
                    return out
                if _is_zip(head) and Path(info.filename.lower()).suffix in (".zip", ".jar", ".apk"):
                    if depth + 1 >= _MAX_DEPTH:
                        out.append(_finding("nested_archive_deep", "block"))
                        return out
                    if info.file_size <= 32 * 1024 * 1024:
                        try:
                            inner = z.read(info)
                        except Exception:  # noqa: BLE001
                            continue
                        for f in _zip_findings(inner, depth + 1):
                            if f not in out:
                                out.append(f)
                        if any(f["level"] == "block" for f in out):
                            return out
    except Exception:  # noqa: BLE001 坏压缩包 → 交给读取层如实报「读不出」
        return out
    return out


def _single_compressed_exec(src: bytes | str, head: bytes) -> bool:
    """gz / bz2 / xz 压着的单个文件：解开开头像程序 → True。只解开头 _HEAD 字节。"""
    h = bytes(head[:6])
    opener = gzip.open if h[:2] == b"\x1f\x8b" else bz2.open if h[:3] == b"BZh" else lzma.open if h[:6] == b"\xfd7zXZ\x00" else None
    if opener is None:
        return False
    try:
        with opener(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src, "rb") as fh:
            inner = fh.read(_HEAD)
    except Exception:  # noqa: BLE001
        return False
    return exec_magic(inner) in ("pe", "elf", "macho", "macho_or_class")


def _tar_findings(src: bytes | str, head: bytes, depth: int) -> list[dict[str, str]]:
    """tar（含 gz / bz2 / xz 压缩）：成员名是程序扩展名 / 成员文件头是程序 → 拦；里面的 zip 按 zip 再查一层。
    不是 tar 的单个压缩文件 → 看解开的开头。只读成员头与每个成员开头几个字节，最多走 _MAX_TAR_SCAN 解压后字节。"""
    out: list[dict[str, str]] = []
    try:
        tf = (tarfile.open(fileobj=io.BytesIO(src), mode="r:*") if isinstance(src, (bytes, bytearray))
              else tarfile.open(src, mode="r:*"))
    except Exception:  # noqa: BLE001 不是 tar（或坏包）
        return [_finding("exec_in_archive", "block")] if _single_compressed_exec(src, head) else []
    try:
        with tf:
            n = 0
            while tf.offset <= _MAX_TAR_SCAN:
                try:
                    m = tf.next()
                except Exception:  # noqa: BLE001 包坏在中间：看到哪算哪
                    break
                if m is None:
                    break
                if m.isdir():
                    continue
                if Path(m.name.lower()).suffix in EXEC_EXTS:
                    out.append(_finding("exec_in_archive", "block"))
                    return out
                n += 1
                if not m.isfile() or m.size <= 0 or n > _MAX_ZIP_MEMBERS:
                    continue
                fh = tf.extractfile(m)
                if fh is None:
                    continue
                mh = fh.read(8)
                if exec_magic(mh) and exec_magic(mh) != "script":
                    out.append(_finding("exec_in_archive", "block"))
                    return out
                if _is_zip(mh) and Path(m.name.lower()).suffix in (".zip", ".jar", ".apk"):
                    if depth + 1 >= _MAX_DEPTH:
                        out.append(_finding("nested_archive_deep", "block"))
                        return out
                    if m.size <= 32 * 1024 * 1024:
                        for f in _zip_findings(mh + fh.read(), depth + 1):
                            if f not in out:
                                out.append(f)
                        if blocking(out):
                            return out
    except Exception:  # noqa: BLE001
        return out
    return out


def _stream_has(p: Path, needles: tuple[bytes, ...], limit: int) -> bool:
    """分块找特征串（块与块之间留重叠·不漏跨块的）。最多读 limit 字节。"""
    keep = max(len(x) for x in needles) - 1
    tail, seen = b"", 0
    with p.open("rb") as fh:
        while seen < limit:
            blk = fh.read(min(4 * 1024 * 1024, limit - seen))
            if not blk:
                return False
            seen += len(blk)
            buf = tail + blk
            if any(x in buf for x in needles):
                return True
            tail = buf[-keep:] if keep > 0 else b""
    return False


_OLE_VBA = tuple(n.encode("utf-16-le") + b"\x00\x00" for n in ("_VBA_PROJECT", "Macros", "VBA"))


def _pdf_findings(raw: bytes) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    body = bytes(raw[:_PDF_SCAN])
    if any(k in body for k in (b"/JavaScript", b"/JS ", b"/JS(", b"/JS<", b"/Launch")):
        out.append(_finding("pdf_script", "warn"))
    if b"/EmbeddedFile" in body:
        out.append(_finding("pdf_embedded", "warn"))
    return out


def inspect(name: str, raw: bytes) -> list[dict[str, str]]:
    """一份文件 → 结构风险 finding 列表（见模块说明）。永不抛。"""
    try:
        if not raw:
            return []
        ext = Path(name or "").suffix.lower()
        head = bytes(raw[:8])
        magic = exec_magic(head)
        if ext in EXEC_EXTS:
            return [_finding("exec", "block")]
        if magic in ("pe", "elf", "macho"):
            return [_finding("exec_disguised", "block")]
        if magic == "macho_or_class" and ext not in (".class",):
            return [_finding("exec_disguised", "block")]
        out: list[dict[str, str]] = []
        if ext in MACRO_EXTS:
            out.append(_finding("macro", "warn"))
        if _is_zip(head):
            for f in _zip_findings(raw, 0):
                if f not in out:
                    out.append(f)
        elif _is_ole(head) and _ole_has_vba(raw):
            if _finding("macro", "warn") not in out:
                out.append(_finding("macro", "warn"))
        elif head[:5] == b"%PDF-":
            out.extend(_pdf_findings(raw))
        elif head[:5] == b"{\\rtf" and (b"\\objdata" in raw or b"\\object" in raw):
            out.append(_finding("rtf_object", "warn"))
        elif _is_compressed_or_tar(raw[:_HEAD]):
            out.extend(_tar_findings(raw, raw[:_HEAD], 0))
        return out
    except Exception:  # noqa: BLE001
        return []


def inspect_path(name: str, path: str, *, max_bytes: int = 256 * 1024 * 1024) -> list[dict[str, str]]:
    """落了盘的文件（分片上传的大视频 / 录音、简历落盘件）：结果与 inspect 同口径，但**只读文件头与压缩包目录**——
    zip 读中央目录、tar 顺着成员头走、PDF 读前 8MB、OLE / RTF 分块找特征（最多 max_bytes）。几 GB 的视频只读开头 512 字节。"""
    try:
        p = Path(path)
        if p.stat().st_size <= 0:
            return []
        with p.open("rb") as fh:
            head = fh.read(_HEAD)
        ext = Path(name or "").suffix.lower()
        magic = exec_magic(head)
        if ext in EXEC_EXTS:
            return [_finding("exec", "block")]
        if magic in ("pe", "elf", "macho"):
            return [_finding("exec_disguised", "block")]
        if magic == "macho_or_class" and ext not in (".class",):
            return [_finding("exec_disguised", "block")]
        out: list[dict[str, str]] = []
        if ext in MACRO_EXTS:
            out.append(_finding("macro", "warn"))
        if _is_zip(head):
            for f in _zip_findings(str(p), 0):
                if f not in out:
                    out.append(f)
        elif _is_ole(head):
            if _stream_has(p, _OLE_VBA, max_bytes) and _finding("macro", "warn") not in out:
                out.append(_finding("macro", "warn"))
        elif head[:5] == b"%PDF-":
            with p.open("rb") as fh:
                out.extend(_pdf_findings(fh.read(_PDF_SCAN)))
        elif head[:5] == b"{\\rtf":
            if _stream_has(p, (b"\\objdata", b"\\object"), max_bytes):
                out.append(_finding("rtf_object", "warn"))
        elif _is_compressed_or_tar(head):
            out.extend(_tar_findings(str(p), head, 0))
        return out
    except Exception:  # noqa: BLE001
        return []


def blocking(findings: list[dict[str, Any]]) -> bool:
    return any(f.get("level") == "block" for f in findings or [])


__all__ = ["EXEC_EXTS", "LABEL", "MACRO_EXTS", "blocking", "exec_magic", "inspect", "inspect_path"]
