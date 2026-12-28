"""Argus · 敏感资料没标「机密」（E）。

知识库里不是「机密」的资料，内容里有身份证号 / 银行卡号（校验位通过）/ 马来西亚身份证号（带连字符的标准写法）/ 合同字样
→ 提醒老板去标机密（机密资料 AI 同事检索不到，也不会送去云端看图）。只读、只数次数（命中串用完即弃·`pii_scan`）；
每 6 小时扫一次、每次最多读 2000 片；手机号不算（业务资料里很常见，提醒了也没意义）。
文件名来自上传者 → 在提醒里一律包成「原文：「…」」并去掉换行、网址、@ 标记，防有人借 Argus 的身份写假提醒。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from poc_pharma.shared import argus, pii_scan
from poc_pharma.shared.argus import Ctx, Finding

MAX_CHUNKS = 2000
TITLE = "有敏感内容的资料没标成机密"
_KIND_CN = {"id_card": "身份证号", "bank_card": "银行卡号", "my_ic": "身份证号", "contract": "合同内容"}
_MY_IC_STRICT = re.compile(r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])-\d{2}-\d{4}(?!\d)")
_URL = re.compile(r"(?i)\b(?:https?|ftp)://\S+|www\.\S+")
_AT = re.compile(r"<at\b[^>]*>.*?</at>|<at\b[^>]*/?>", re.I | re.S)


def quote_outside(text: Any, cap: int = 60) -> str:
    """外来文字 → 「原文：「…」」：去换行 / 网址 / @ 标记 / 引号，截长度。与 argus_checks.outside 同一个实现。"""
    from poc_pharma.shared.argus_checks import outside
    return outside(text, cap) or "原文：「未命名」"


def file_key(name: str) -> str:
    return "kb.sens:" + hashlib.sha256(str(name or "").encode("utf-8")).hexdigest()[:12]


def kinds_in(text: str) -> set[str]:
    """一片文本里有哪几类敏感内容（只类别·不留命中串）。"""
    hits = pii_scan.scan_text_ext(text or "")
    out = {k for k in ("id_card", "bank_card", "contract") if hits.get(k)}
    if hits.get("my_ic") and _MY_IC_STRICT.search(text or ""):
        out.add("my_ic")
    return out


async def _rows(ctx: Ctx) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    q = ("SELECT source_name, text FROM kb_chunks WHERE NOT COALESCE(superseded, FALSE) "
         "AND COALESCE(sensitivity, 'internal') <> 'confidential'")
    args: list[Any] = []
    if ctx.multi:
        if ctx.eid is None:
            return []
        q += " AND (chat_id = $1 OR chat_id LIKE $2)"
        args += [f"internal:{int(ctx.eid)}", f"dash:{int(ctx.eid)}:%"]
    q += f" ORDER BY chunk_id DESC LIMIT {MAX_CHUNKS}"
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(q, *args)
    return [dict(r) for r in rows or []]


@argus.check("kb.unlabeled_sensitive", category="privacy", every=21600, label="资料密级")
async def check_unlabeled(ctx: Ctx) -> list[Finding] | None:
    try:
        rows = await _rows(ctx)
    except Exception:  # noqa: BLE001 - 知识库表还没有 / 读不到 → 这轮判不了
        return None
    per_file: dict[str, set[str]] = {}
    for r in rows:
        k = kinds_in(str(r.get("text") or ""))
        if k:
            per_file.setdefault(str(r.get("source_name") or ""), set()).update(k)
    seen = set(await ctx.mem_get("kb.sens.seen", []) or [])
    out: list[Finding] = []
    now_keys: list[str] = []
    for name, kinds in sorted(per_file.items()):
        key = file_key(name)
        now_keys.append(key)
        labels = "、".join(dict.fromkeys(_KIND_CN[k] for k in sorted(kinds)))
        out.append(Finding(
            code="kb.unlabeled_sensitive", key=key, severity="low" if key in seen else "medium", title=TITLE,
            detail=f"{quote_outside(name)} 里有{labels}，但没标成「机密」。建议到「知识库」把它设为机密——"
                   "机密资料 AI 同事检索不到，也不会送去云端看图。",
            params={"kinds": sorted(kinds)}, target="知识库"))
    await ctx.mem_set("kb.sens.seen", now_keys)   # 只记当前还在的：改成机密后又出现 = 新的一次，再推一次
    return out


__all__ = ["MAX_CHUNKS", "TITLE", "check_unlabeled", "file_key", "kinds_in", "quote_outside"]
