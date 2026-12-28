"""固件文件（Intel HEX / Motorola S 记录）解析器——工程文件读取框架·硬件类（只用标准库）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**。主服务从不 import 本模块。
固件是机器码、没有可读内容：只逐条校验记录、数有效数据字节数、合并出地址范围、取程序入口地址——给一句
「这是固件、读不出内容」+ 大小与地址范围。`.bin` 不接（扩展名太泛）。
"""
from __future__ import annotations

import sys
from typing import Any

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared import eng_sniff as sn
from poc_pharma.shared.eng_files import fail

VERSION = 1
TOP_N = ef.TOP_N


def _merge(spans: list[tuple[int, int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def parse_ihex(text: str) -> dict[str, Any]:
    base = 0
    spans: list[tuple[int, int]] = []
    total = bad_ck = bad = 0
    start = None
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        if not s.startswith(":"):
            bad += 1
            continue
        try:
            b = bytes.fromhex(s[1:])
        except ValueError:
            bad += 1
            continue
        if len(b) < 5 or len(b) != b[0] + 5:
            bad += 1
            continue
        if sum(b) & 0xFF:
            bad_ck += 1
        n, addr, typ, data = b[0], (b[1] << 8) | b[2], b[3], b[4:-1]
        if typ == 0 and n:
            a = base + addr
            spans.append((a, a + n - 1))
            total += n
        elif typ == 1:
            break
        elif typ == 2 and len(data) == 2:
            base = ((data[0] << 8) | data[1]) << 4
        elif typ == 4 and len(data) == 2:
            base = ((data[0] << 8) | data[1]) << 16
        elif typ == 3 and len(data) == 4:
            start = (((data[0] << 8) | data[1]) << 4) + ((data[2] << 8) | data[3])
        elif typ == 5 and len(data) == 4:
            start = int.from_bytes(data, "big")
    return {"format": "ihex", "bytes": total, "spans": spans, "bad_checksum": bad_ck, "bad_lines": bad, "start": start}


def parse_srec(text: str) -> dict[str, Any]:
    spans: list[tuple[int, int]] = []
    total = bad_ck = bad = 0
    start = None
    header = ""
    alen = {"0": 2, "1": 2, "2": 3, "3": 4, "5": 2, "6": 3, "7": 4, "8": 3, "9": 2}
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        if len(s) < 4 or s[0] != "S" or s[1] not in alen:
            bad += 1
            continue
        try:
            b = bytes.fromhex(s[2:])
        except ValueError:
            bad += 1
            continue
        if len(b) < 1 or len(b) != b[0] + 1:
            bad += 1
            continue
        if (sum(b) & 0xFF) != 0xFF:
            bad_ck += 1
        al = alen[s[1]]
        addr = int.from_bytes(b[1:1 + al], "big")
        data = b[1 + al:-1]
        if s[1] in "123" and data:
            spans.append((addr, addr + len(data) - 1))
            total += len(data)
        elif s[1] == "0":
            header = data.decode("latin-1", "replace").strip("\x00 ")
        elif s[1] in "789":
            start = addr
    return {"format": "srec", "bytes": total, "spans": spans, "bad_checksum": bad_ck, "bad_lines": bad, "start": start,
            "header_text": "".join(c for c in header if c.isprintable())[:60]}


def process_file(path: str, name: str = "") -> dict[str, Any]:
    with open(path, "rb") as fh:
        raw = fh.read()
    kind = sn.sniff_firmware(raw)
    if not kind:
        return fail("not_recognized")
    text = raw.decode("latin-1")
    r = parse_ihex(text) if kind == "ihex" else parse_srec(text)
    if not r["spans"] and r["bad_lines"]:
        return fail("fw_bad")
    ranges = _merge(r.pop("spans"))
    r["ranges"] = ranges[:TOP_N]
    r["ranges_more"] = max(0, len(ranges) - TOP_N)
    counts = {"bytes": r["bytes"], "ranges": len(ranges)}
    return {"ok": True, "version": VERSION, "summary": r, "counts": counts,
            "warnings": ["bad_checksum"] if r["bad_checksum"] else [], "truncated": False}


def available() -> bool:
    return True


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
