"""更多方言：四川话、闽南话、上海话等的转写路由与企业设置（不下载任何模型·适配器 + 规则）。

现状（识别容器的三轮分流）：先用多语种模型判语种 → 判成「中文」的段再交中文专用模型精转。问题：方言段常被判成「中文」，
再交给普通话专用模型 = 方言词被硬改成普通话同音字，反而更糟。这里给出三样东西（识别容器的分流归识别那一批·接口见交接）：
1. **方言名单**（`DIALECTS`）：每种方言的中文名、识别模型可能报出的语种标签（大小写不敏感·可在 env 补）、出厂建议用哪个引擎。
2. **分流规则** `route(tag)`：判成方言的段——**保留多语种模型那一遍的结果、不再交普通话专用模型**（keep_first）；以后接了方言专用
   模型（env `KB_ASR_DIALECT_ENGINE` 写引擎名）就交给它（dialect_engine）。纯函数。
3. **企业设置**：老板勾选公司里常见的方言（缓存库 `asr:dialects:{企业}`）→ `hint(eid)` 给识别一个提示（例如强制按粤语转）；
   只勾一种时才强制，勾了多种只作为热词与路由提示（不强制·免得把普通话也按方言转）。
开关：随企业「功能开关」里的 `FF_ASR_DIALECTS`（出厂开·只改路由与提示·不加任何外部调用）。
"""
from __future__ import annotations

import json
import os
from typing import Any

FLAG = "FF_ASR_DIALECTS"
DIALECTS: dict[str, dict[str, Any]] = {
    "cantonese": {"name": "粤语", "tags": ["cantonese", "yue", "粤语"], "force": "yue"},
    "sichuan": {"name": "四川话", "tags": ["sichuanese", "sichuan", "southwestern mandarin", "四川话", "西南官话"]},
    "minnan": {"name": "闽南话", "tags": ["minnan", "hokkien", "southern min", "taiwanese", "闽南语", "闽南话"]},
    "shanghai": {"name": "上海话", "tags": ["shanghainese", "wu", "吴语", "上海话"]},
    "hakka": {"name": "客家话", "tags": ["hakka", "客家话"]},
    "hunan": {"name": "湖南话", "tags": ["xiang", "hunanese", "湘语", "湖南话"]},
    "dongbei": {"name": "东北话", "tags": ["northeastern mandarin", "dongbei", "东北话"]},
    "henan": {"name": "河南话", "tags": ["henanese", "zhongyuan mandarin", "河南话", "中原官话"]},
    "shaanxi": {"name": "陕西话", "tags": ["shaanxi", "陕西话"]},
    "teochew": {"name": "潮汕话", "tags": ["teochew", "chaozhou", "潮汕话", "潮州话"]},
}


def _extra_tags() -> dict[str, list[str]]:
    """env `KB_ASR_DIALECT_TAGS`（JSON：{"sichuan": ["xxx"]}）补识别模型报出的新标签——换了模型标签写法变了不用改代码。"""
    try:
        d = json.loads(os.getenv("KB_ASR_DIALECT_TAGS") or "{}")
        return {k: [str(x).lower() for x in v] for k, v in d.items() if k in DIALECTS and isinstance(v, list)}
    except ValueError:
        return {}


def dialect_of(tag: str) -> str:
    """识别模型报出的语种标签 → 方言代码（不是方言 → ''）。"""
    t = (tag or "").strip().lower()
    if not t:
        return ""
    extra = _extra_tags()
    for code, d in DIALECTS.items():
        if t in [x.lower() for x in d["tags"]] or t in extra.get(code, []):
            return code
    return ""


def route(tag: str) -> str:
    """这一段转写怎么走：'' = 按原来的（不是方言）/ 'keep_first' = 保留第一遍多语种模型的结果、不交普通话专用模型 /
    'dialect_engine' = 交方言专用引擎（env KB_ASR_DIALECT_ENGINE 配了才有）。"""
    if not dialect_of(tag):
        return ""
    return "dialect_engine" if (os.getenv("KB_ASR_DIALECT_ENGINE") or "").strip() else "keep_first"


def flag_on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid), FLAG, default=True)) if eid else True
    except Exception:  # noqa: BLE001
        return True


async def get_dialects(eid: int) -> list[str]:
    try:
        from poc_pharma.shared.webauth import _get_redis
        raw = await (await _get_redis()).get(f"asr:dialects:{int(eid)}")
        v = json.loads(raw) if raw else []
        return [x for x in v if x in DIALECTS]
    except Exception:  # noqa: BLE001
        return []


async def set_dialects(eid: int, codes: list[str]) -> list[str]:
    clean = [c for c in dict.fromkeys(codes or []) if c in DIALECTS][:6]
    from poc_pharma.shared.webauth import _get_redis
    await (await _get_redis()).set(f"asr:dialects:{int(eid)}", json.dumps(clean))
    return clean


async def hint(eid: Any) -> dict[str, Any]:
    """给识别的提示：{lang: 强制语种（只勾一种且该方言有强制写法时才给）, dialects: [...], hot_terms: [...]}。"""
    if not eid or not flag_on(eid):
        return {"lang": "", "dialects": [], "hot_terms": []}
    ds = await get_dialects(int(eid))
    lang = DIALECTS[ds[0]].get("force", "") if len(ds) == 1 else ""
    terms: list[str] = []
    try:
        from poc_pharma.shared import recognition_corrections as rc
        terms = await rc.hot_terms(eid, "asr")
    except Exception:  # noqa: BLE001
        terms = []
    return {"lang": lang, "dialects": ds, "hot_terms": terms}


__all__ = ["DIALECTS", "FLAG", "dialect_of", "get_dialects", "hint", "route", "set_dialects"]
