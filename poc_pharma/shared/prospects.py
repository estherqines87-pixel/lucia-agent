"""整理潜在客户名单（⚠ 启用前请自行确认当地合规要求·**出厂默认关**）。

按行业、地区、规模整理一份「潜在客户公司」清单，**只用公开信息、只到公司层面、不收集任何个人信息**：
  · 每条只有 公司名 / 行业 / 地区 / 规模 / 官网 / 信息来源 / 备注 七个字段——其余列（联系人、电话、手机、邮箱、微信、身份证…）
    导入时一律丢掉；所有文字再过一遍去个人信息（电话 / 邮箱 / 证件号 / 社交账号）；
  · 来源两种：① 老板导入一份公开名录（CSV 文本·例如展会公开名录、行业协会公开名单）；② 联网查公开信息
    （复用日常联网查询 web_lookup·搜索词护栏照旧：带公司客户名 / 个人信息的不出网），查到的回答再由模型整理成上面那几个字段
    （积分明细「潜在客户整理」+ 联网查询各自按积分扣）；
  · 同一家公司（去掉空格标点、「有限公司 / Sdn Bhd / Ltd」等后缀后相同）只留一条，后来的只补空字段。
只老板能用（导入 / 查 / 看 / 删）。总开关 FF_PROSPECTS（企业级·出厂关·合规确认前不要打开）。
"""
from __future__ import annotations

import csv
import io
import re
from typing import Any

FLAG = "FF_PROSPECTS"
KIND = "prospect"
FIELDS = ("company", "industry", "region", "size", "website", "source", "notes")
FIELD_CN = {"company": "公司", "industry": "行业", "region": "地区", "size": "规模", "website": "官网", "source": "信息来源",
            "notes": "备注"}
MAX_ROWS, MAX_TOTAL = 500, 5000
PURPOSE = "prospects"

# 表头认法（只认这几种·认不出的列整列丢掉）
_HEADER: dict[str, tuple[str, ...]] = {
    "company": ("公司", "企业", "公司名称", "企业名称", "单位", "名称", "company", "company name", "name", "syarikat"),
    "industry": ("行业", "所属行业", "类别", "industry", "sector", "industri"),
    "region": ("地区", "城市", "省份", "所在地", "地址", "国家", "region", "city", "state", "country", "location", "negeri"),
    "size": ("规模", "人数", "员工数", "员工人数", "营收", "size", "employees", "headcount", "saiz"),
    "website": ("官网", "网站", "网址", "website", "web", "url", "homepage"),
    "source": ("来源", "信息来源", "source"),
    "notes": ("备注", "说明", "简介", "notes", "note", "description", "catatan"),
}
_PII = re.compile(
    r"(?<![\w.+-])[\w.+-]+@[\w-]+\.[\w.-]+"                       # 邮箱
    r"|(?<!\d)(?:\+?\d[\d\s-]{6,16}\d)(?!\d)"                      # 电话
    r"|(?<!\d)\d{15}(?:\d{2}[\dXx])?(?!\d)"                        # 证件号
    r"|(?:微信|wechat|whatsapp|telegram|line|qq)\s*[:：号]?\s*[\w.-]{3,}", re.I)
_SUFFIX = re.compile(r"(股份)?有限(责任)?公司|集团|公司|sdn\.?\s*bhd\.?|berhad|pte\.?\s*ltd\.?|co\.?,?\s*ltd\.?|ltd\.?|inc\.?|llc|corp\.?|gmbh", re.I)

MSG = {
    "off": "潜在客户名单功能没有打开（合规确认前默认关闭）",
    "role": "只有老板能整理潜在客户名单",
    "empty": "没认出任何公司（表头要有「公司 / 企业名称 / company」这样的列）",
    "too_many": "一次最多导入 500 行",
    "full": "名单最多 5000 家，请先删掉一些",
    "ask": "请至少写一个条件：行业、地区或规模",
    "web": "联网没查到可用的公开信息",
    "not_found": "没有这条",
}


class ProspectError(ValueError):
    pass


def strip_pii(text: Any, limit: int = 200) -> str:
    s = _PII.sub("", str(text or ""))
    return re.sub(r"\s+", " ", s).strip(" ,，;；|")[:limit]


def company_key(name: str) -> str:
    return re.sub(r"[\s\W_]+", "", _SUFFIX.sub("", str(name or "").lower()))


def _website(v: Any) -> str:
    s = str(v or "").strip()[:200]
    if not s or _PII.search(s) or " " in s:
        return ""
    if not re.match(r"^(https?://)?[\w-]+(\.[\w-]+)+(/[\w./%-]*)?$", s, re.I):
        return ""
    return s if s.lower().startswith(("http://", "https://")) else f"https://{s}"


def clean_row(r: dict[str, Any], *, source: str = "") -> dict[str, str] | None:
    """一行 → 只留七个字段、去个人信息。没有公司名 → None。"""
    out = {k: strip_pii(r.get(k), 120 if k != "notes" else 300) for k in FIELDS if k not in ("website",)}
    out["website"] = _website(r.get("website"))
    if not out.get("source"):
        out["source"] = strip_pii(source, 120)
    if len(company_key(out.get("company", ""))) < 2:
        return None
    return out


def parse_csv(text: str) -> list[dict[str, str]]:
    """CSV / 制表符文本 → 认得的列（其余列整列丢掉）。"""
    raw = str(text or "").lstrip("﻿")
    if not raw.strip():
        return []
    try:
        dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(raw), dialect))
    if not rows:
        return []
    cols: dict[int, str] = {}
    for i, h in enumerate(rows[0]):
        hn = str(h or "").strip().lower()
        for k, names in _HEADER.items():
            if hn in names and k not in cols.values():
                cols[i] = k
                break
    if "company" not in cols.values():
        return []
    out = []
    for row in rows[1:]:
        out.append({k: row[i] for i, k in cols.items() if i < len(row)})
    return out


# ── 存 ────────────────────────────────────────────────────────────────────────
def _boss(user: dict[str, Any]) -> None:
    if user.get("role") != "boss":
        raise ProspectError(MSG["role"])


async def _merge(user: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, int]:
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    existing = await biz_store.store().list(KIND, eid, limit=MAX_TOTAL)
    by_key = {d.get("ref"): d for d in existing}
    added = merged = 0
    for r in rows:
        key = company_key(r["company"])[:80]
        if key in by_key:
            d = by_key[key]
            data = dict(d.get("data") or {})
            filled = {k: v for k, v in r.items() if v and not data.get(k)}
            if filled:
                data.update(filled)
                await biz_store.store().update(KIND, eid, d["id"], {"data": data})
                merged += 1
            continue
        if len(by_key) >= MAX_TOTAL:
            raise ProspectError(MSG["full"])
        did = await biz_store.store().insert(KIND, eid, r, status="new", owner_uid=None, ref=key)
        by_key[key] = {"id": did, "data": r, "ref": key}
        added += 1
    return {"added": added, "merged": merged}


async def import_csv(user: dict[str, Any], text: str, source: str = "") -> dict[str, int]:
    _boss(user)
    raw = parse_csv(text)
    if len(raw) > MAX_ROWS:
        raise ProspectError(MSG["too_many"])
    rows = [x for x in (clean_row(r, source=source or "导入的公开名录") for r in raw) if x]
    if not rows:
        raise ProspectError(MSG["empty"])
    res = await _merge(user, rows)
    _audit("prospects_imported", eid=user.get("enterprise_id"), rows=len(rows), **res)
    return {**res, "rows": len(rows)}


async def search_public(user: dict[str, Any], *, industry: str = "", region: str = "", size: str = "") -> dict[str, int]:
    """联网查公开信息（调用方已过积分闸并钉好计费）。只问公司层面，回答再整理成七个字段。"""
    from poc_pharma.shared import biz_llm, web_lookup
    _boss(user)
    cond = [x for x in (strip_pii(industry, 40), strip_pii(region, 40), strip_pii(size, 40)) if x]
    if not cond:
        raise ProspectError(MSG["ask"])
    q = (f"列出{strip_pii(region, 40)}{strip_pii(industry, 40)}行业" + (f"、规模{strip_pii(size, 40)}" if size else "")
         + "的公司，最多 15 家：只要公司名称、所在城市、大致规模、官网网址，不要任何个人姓名或联系方式。")
    res = await web_lookup.web_lookup(q)
    if res.get("error") or not res.get("answer"):
        raise ProspectError(str(res.get("error") or MSG["web"]))
    material, _flag = biz_llm.as_material(str(res["answer"]), 12_000)
    system = ('把下面的公开资料整理成公司清单 JSON：{"companies": [{"company": "公司名", "industry": "行业", "region": "地区",'
              ' "size": "规模", "website": "官网"}]}。只写公司层面的信息，任何个人姓名、电话、邮箱一律不要写；没有就留空。')
    parsed = await biz_llm.structure(user.get("enterprise_id"), system, material, purpose=PURPOSE, max_tokens=1500,
                                     tag="public_info")
    src = "联网查的公开信息" + (f"：{res['sources'][0]}" if res.get("sources") else "")
    rows = [x for x in (clean_row({**c, "industry": c.get("industry") or industry, "region": c.get("region") or region},
                                  source=src)
                        for c in ((parsed or {}).get("companies") or []) if isinstance(c, dict)) if x][:15]
    if not rows:
        raise ProspectError(MSG["web"])
    out = await _merge(user, rows)
    _audit("prospects_searched", eid=user.get("enterprise_id"), rows=len(rows), **out)
    return {**out, "rows": len(rows)}


async def list_for(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    _boss(user)
    rows = await biz_store.store().list(KIND, user.get("enterprise_id"), limit=MAX_TOTAL)
    return [{"id": r["id"], **{k: (r.get("data") or {}).get(k, "") for k in FIELDS}, "created_at": biz_store.iso(r.get("created_at"))}
            for r in rows]


async def remove(user: dict[str, Any], did: int) -> None:
    from poc_pharma.shared import biz_store
    _boss(user)
    if not await biz_store.store().delete(KIND, user.get("enterprise_id"), int(did)):
        raise ProspectError(MSG["not_found"])


async def clear(user: dict[str, Any]) -> int:
    from poc_pharma.shared import biz_store
    _boss(user)
    n = 0
    for r in await biz_store.store().list(KIND, user.get("enterprise_id"), limit=MAX_TOTAL):
        if await biz_store.store().delete(KIND, user.get("enterprise_id"), r["id"]):
            n += 1
    return n


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass
