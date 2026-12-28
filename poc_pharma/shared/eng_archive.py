"""工程文件读取框架·压缩包安全读取（只在识别隔离容器 kbvision 的一次性子进程里用·只用标准库）。

Gerber 资料包（zip）、ODB++（tgz / zip / tar）、3MF（zip）、压缩 STEP（gzip）都经这里读：
- **从不解到磁盘**：成员读进内存交给解析器（没有落盘 = 没有路径穿越落地面），但包里只要出现指向包外的路径
  （绝对路径 / `..` / 盘符 / 设备文件 / 链接）整包拒读——正常的设计资料包不会有这种东西；
- **zip 炸弹三闸**：成员个数、单个成员解开后大小、整包解开后总量；另查压缩比（大文件压缩比异常也拒）；
  读的时候按声明大小流式限量读（声明骗人也只读到上限）；
- tar 流式读：只取要的成员，其余跳过；扫过的解压总量也有上限（解压炸弹只会耗时间，最后被父进程超时整组杀掉）。
"""
from __future__ import annotations

import gzip
import io
import os
import re
import tarfile
import zipfile
from collections.abc import Callable, Iterator

MAX_FILES = int(os.getenv("ENG_ARCHIVE_MAX_FILES", "4000"))
MAX_MEMBER = int(os.getenv("ENG_ARCHIVE_MAX_MEMBER_MB", "128")) * 1024 * 1024
MAX_TOTAL = int(os.getenv("ENG_ARCHIVE_MAX_TOTAL_MB", "768")) * 1024 * 1024
MAX_RATIO = float(os.getenv("ENG_ARCHIVE_MAX_RATIO", "400"))      # 解开 / 压缩（只对解开后 > 4MB 的成员查）


class ArchiveError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def unsafe_name(name: str) -> bool:
    n = (name or "").replace("\\", "/")
    if not n or n.startswith("/") or re.match(r"^[A-Za-z]:", n) or "\x00" in n:
        return True
    return any(part == ".." for part in n.split("/"))


def _zip_name(info: zipfile.ZipInfo) -> str:
    """没标 UTF-8 的成员名按 cp437 存——Windows 打包的中文名其实是 GBK（与知识库解包同一处理）。"""
    nm = info.filename
    if not info.flag_bits & 0x800:
        try:
            nm = nm.encode("cp437").decode("gbk")
        except Exception:  # noqa: BLE001
            pass
    return nm.replace("\\", "/")


def open_zip(path: str) -> tuple[zipfile.ZipFile, list[tuple[str, zipfile.ZipInfo]]]:
    """→ (ZipFile, [(成员名, ZipInfo)…] 只含文件)。不安全 / 太多 / 太大 / 坏包 → ArchiveError。"""
    try:
        zf = zipfile.ZipFile(path)
        infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError) as exc:
        raise ArchiveError("archive_bad") from exc
    if len(infos) > MAX_FILES:
        zf.close()
        raise ArchiveError("archive_too_many")
    out: list[tuple[str, zipfile.ZipInfo]] = []
    total = 0
    for i in infos:
        nm = _zip_name(i)
        if unsafe_name(nm) or (i.external_attr >> 16) & 0o170000 == 0o120000:   # 指向包外 / 符号链接
            zf.close()
            raise ArchiveError("archive_unsafe")
        if i.is_dir():
            continue
        total += int(i.file_size)
        if int(i.file_size) > MAX_MEMBER or total > MAX_TOTAL:
            zf.close()
            raise ArchiveError("archive_too_big")
        if i.file_size > 4 * 1024 * 1024 and i.file_size > MAX_RATIO * max(1, i.compress_size):
            zf.close()
            raise ArchiveError("archive_too_big")
        out.append((nm, i))
    return zf, out


def read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, cap: int = MAX_MEMBER) -> bytes:
    """流式限量读一个成员（声明大小骗人也只读到上限）。加密 → ArchiveError("archive_encrypted")。"""
    if info.flag_bits & 0x1:
        raise ArchiveError("archive_encrypted")
    lim = min(cap, int(info.file_size))
    buf = io.BytesIO()
    try:
        with zf.open(info) as fh:
            while True:
                b = fh.read(1 << 20)
                if not b:
                    break
                if buf.tell() + len(b) > lim:
                    raise ArchiveError("archive_too_big")
                buf.write(b)
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, NotImplementedError, RuntimeError) as exc:
        if isinstance(exc, RuntimeError) and "encrypted" in str(exc).lower():
            raise ArchiveError("archive_encrypted") from exc
        raise ArchiveError("archive_bad") from exc
    return buf.getvalue()


def iter_tar(path: str, want: Callable[[str], bool], *, cap: int = MAX_MEMBER,
             scan_cap: int = MAX_TOTAL * 4) -> Iterator[tuple[str, bytes]]:
    """流式读 tar / tar.gz / tar.bz2 / tar.xz：只把 want(成员名) 为真的普通文件读进内存。
    不安全路径 / 链接 / 设备文件 → ArchiveError("archive_unsafe")；成员太多 / 扫过的量太大 → archive_too_many / too_big。"""
    try:
        tf = tarfile.open(path, mode="r|*")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise ArchiveError("archive_bad") from exc
    n = scanned = 0
    try:
        for m in tf:
            n += 1
            if n > MAX_FILES:
                raise ArchiveError("archive_too_many")
            nm = m.name.replace("\\", "/")
            if unsafe_name(nm) or m.issym() or m.islnk() or m.isdev() or m.isfifo():
                raise ArchiveError("archive_unsafe")
            if not m.isfile():
                continue
            scanned += int(m.size)
            if scanned > scan_cap:
                raise ArchiveError("archive_too_big")
            if not want(nm.lstrip("./")):
                continue
            if m.size > cap:
                raise ArchiveError("archive_too_big")
            fh = tf.extractfile(m)
            if fh is None:
                continue
            yield nm.lstrip("./"), fh.read(cap + 1)[:cap]
    except ArchiveError:
        raise
    except (tarfile.TarError, OSError, EOFError, ValueError, zipfile.BadZipFile) as exc:
        raise ArchiveError("archive_bad") from exc
    finally:
        tf.close()


def gunzip(raw: bytes, cap: int = MAX_MEMBER) -> bytes:
    """gzip 解压（限量·超过上限 → ArchiveError("archive_too_big")）。"""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as g:
            out = g.read(cap + 1)
    except (OSError, EOFError, ValueError) as exc:
        raise ArchiveError("archive_bad") from exc
    if len(out) > cap:
        raise ArchiveError("archive_too_big")
    return out


def unlzw(data: bytes, cap: int = MAX_MEMBER) -> bytes:
    """Unix compress（.Z·LZW）解压——ODB++ 老资料包里的 components.Z / features.Z 常用它（标准库没有）。限量。"""
    # 照 Mark Adler 的 unlzw（gzip / zlib 作者的参考实现）逐行移植：码宽变化与清表时按「bits 字节一组」对齐丢弃余位
    inlen = len(data)
    if inlen < 3 or data[:2] != b"\x1f\x9d":
        raise ArchiveError("archive_bad")
    flags = data[2]
    maxb = flags & 0x1F
    if flags & 0x60 or maxb < 9 or maxb > 16:
        raise ArchiveError("archive_bad")
    block = bool(flags & 0x80)
    if maxb == 9:
        maxb = 10                  # 与参考实现一致：9 位上限按 10 位处理
    if inlen == 3:
        return b""
    if inlen == 4:
        raise ArchiveError("archive_bad")
    prefix = [0] * 65536
    suffix = bytearray(65536)
    bits, mask = 9, 0x1FF
    end = 256 if block else 255
    buf = data[3] | (data[4] << 8)
    final = prev = buf & mask
    buf >>= bits
    left = 16 - bits
    if prev > 255:
        raise ArchiveError("archive_bad")
    out = bytearray([final])
    mark, nxt = 3, 5
    while nxt < inlen:
        if end >= mask and bits < maxb:
            rem = (nxt - mark) % bits
            if rem:
                rem = bits - rem
                if rem >= inlen - nxt:
                    break
                nxt += rem
            buf = left = 0
            mark = nxt
            bits += 1
            mask = (mask << 1) | 1
        buf |= data[nxt] << left
        nxt += 1
        left += 8
        if left < bits:
            if nxt == inlen:
                raise ArchiveError("archive_bad")
            buf |= data[nxt] << left
            nxt += 1
            left += 8
        code = buf & mask
        buf >>= bits
        left -= bits
        if code == 256 and block:
            rem = (nxt - mark) % bits
            if rem:
                rem = bits - rem
                if rem > inlen - nxt:
                    break
                nxt += rem
            buf = left = 0
            mark = nxt
            bits, mask, end = 9, 0x1FF, 255
            continue
        temp = code
        stack = bytearray()
        if code > end:
            if code != end + 1 or prev > end:
                raise ArchiveError("archive_bad")
            stack.append(final)
            code = prev
        guard = 0
        while code >= 256:
            stack.append(suffix[code])
            code = prefix[code]
            guard += 1
            if guard > 65536:
                raise ArchiveError("archive_bad")
        stack.append(code)
        final = code
        if end < mask:
            end += 1
            prefix[end] = prev
            suffix[end] = final
        prev = temp
        stack.reverse()
        out += stack
        if len(out) > cap:
            raise ArchiveError("archive_too_big")
    return bytes(out)


__all__ = ["MAX_FILES", "MAX_MEMBER", "MAX_RATIO", "MAX_TOTAL", "ArchiveError", "gunzip", "iter_tar", "open_zip",
           "read_member", "unlzw", "unsafe_name"]
