"""表格文件读取（第 100 / 101 项共用）：电商订单导出、银行流水、微信 / 支付宝账单——CSV 或 Excel → 表头 + 行。

各家导出的坑在这里一次处理掉：
- 编码：UTF-8（带不带 BOM）/ GB18030（淘宝、银行常见 GBK）依次试；
- 淘宝 / 千牛导出的订单号常写成 `="123456789"`（防 Excel 吃掉前导零）→ 剥掉；
- 微信 / 支付宝账单前面有十几行说明、表头不在第一行 → 自动找「含最多已知列名」的那一行当表头；尾部的统计 / 说明行自动丢；
- 金额：去掉 ¥ / ￥ / 千分位逗号 / 首尾空白，`(12.00)` 记负数；**一律 Decimal**（绝不经 float，免得 0.1 + 0.2 这类分位误差进对账）。
只许标准库 + openpyxl（镜像已有）；Excel 只读值不执行公式（openpyxl data_only）。不读的列不保留。
"""
from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

MAX_ROWS = 20000
MAX_BYTES = 10 * 1024 * 1024


class TableError(ValueError):
    """读不了（格式不对 / 太大 / 加密 / 空）。args[0] = 类别：too_large / bad_format / empty / too_many_rows。"""


def _clean_cell(v: Any) -> str:
    s = "" if v is None else str(v)
    s = s.replace("﻿", "").replace("\t", " ").strip()
    m = re.fullmatch(r'="?(.*?)"?', s)            # ="123" / =123
    if m and s.startswith("="):
        s = m.group(1)
    if len(s) >= 2 and s[0] == s[-1] == "`":
        s = s[1:-1]
    return s.strip()


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise TableError("bad_format")


def _rows_csv(raw: bytes) -> list[list[str]]:
    text = _decode(raw)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;")
        delim = dialect.delimiter
    except csv.Error:
        delim = ","
    return [[_clean_cell(c) for c in row] for row in csv.reader(io.StringIO(text), delimiter=delim)]


def _rows_xlsx(raw: bytes) -> list[list[str]]:
    try:
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - 坏文件 / 加密 / 不是 xlsx
        raise TableError("bad_format") from exc
    try:
        ws = wb.worksheets[0]
        out: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            out.append([_clean_cell(c) for c in row])
            if len(out) > MAX_ROWS + 50:
                break
        return out
    finally:
        wb.close()


def read_rows(name: str, raw: bytes) -> list[list[str]]:
    if not raw:
        raise TableError("empty")
    if len(raw) > MAX_BYTES:
        raise TableError("too_large")
    low = (name or "").lower()
    if low.endswith((".xlsx", ".xlsm")) or raw[:2] == b"PK":
        return _rows_xlsx(raw)
    if low.endswith(".xls") or raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise TableError("bad_format")            # 老 .xls：请另存为 .xlsx 或 CSV（不引 xlrd）
    return _rows_csv(raw)


def norm_header(h: str) -> str:
    return re.sub(r"[\s_（）()\[\]【】:：/\\-]+", "", str(h or "")).lower()


def find_header(rows: list[list[str]], aliases: dict[str, Iterable[str]], *, scan: int = 30) -> tuple[int, dict[str, int]]:
    """在前 scan 行里找表头：对上已知列名最多的那一行。返回 (表头行号, 字段 → 列号)；一列都对不上 → (-1, {})。"""
    want = {f: {norm_header(a) for a in al} for f, al in aliases.items()}
    best, best_map = -1, {}
    for i, row in enumerate(rows[:scan]):
        heads = [norm_header(c) for c in row]
        mp: dict[str, int] = {}
        for f, al in want.items():
            for j, h in enumerate(heads):
                if h and h in al and j not in mp.values():
                    mp[f] = j
                    break
        if len(mp) > len(best_map):
            best, best_map = i, mp
    return best, best_map


def records(name: str, raw: bytes, aliases: dict[str, Iterable[str]], *, required: Iterable[str] = ()) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """读成 [{字段: 文字}]（只留认得的列）+ 说明 {header_row, columns, missing, skipped}。缺必需列 → TableError('bad_format')。"""
    rows = read_rows(name, raw)
    hi, mp = find_header(rows, aliases)
    miss = [f for f in required if f not in mp]
    if hi < 0 or miss:
        raise TableError("bad_format", miss)
    out: list[dict[str, str]] = []
    skipped = 0
    for row in rows[hi + 1:]:
        if not any(c for c in row):
            continue
        rec = {f: (row[j] if j < len(row) else "") for f, j in mp.items()}
        if any(not rec.get(f) for f in required):
            skipped += 1                       # 账单尾部的统计行 / 说明行
            continue
        out.append(rec)
        if len(out) > MAX_ROWS:
            raise TableError("too_many_rows")
    return out, {"header_row": hi, "columns": sorted(mp), "missing": miss, "skipped": skipped}


def money(v: Any) -> Decimal | None:
    """金额文字 → Decimal（保留两位·去符号与千分位·括号 = 负数）；认不出 → None。"""
    s = str(v or "").strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[¥￥$,，\s元]|RMB|CNY|USD|MYR|RM", "", s.strip("()"), flags=re.I)
    if s.startswith("+"):
        s = s[1:]
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    d = d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return -d if neg else d
