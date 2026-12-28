"""联网搜索的地区范围。

判定顺序（`resolve`）：
1. 话里明说「全球 / 国际 / 海外 / worldwide…」→ 全球；明说某个国家（中国、马来西亚、美国…）→ 那个国家；
2. 老板设过本公司所在地区（对话里说「我们公司在马来西亚」→ 确认卡 → `set_enterprise_region`）→ 按设置；
3. 都没有 → 按提问的语言：中文→中国、马来语→马来西亚、其它→全球。

用法：深度研究联网 lane 与日常「联网查」都把 `user_location(code)` 交给模型的服务端搜索工具（让搜索结果按该地区
本地化），并在系统提示里加 `instruction(code)`（优先该地区的本地来源与语言）。
"""
from __future__ import annotations

import re
from typing import Any

GLOBAL = "GLOBAL"
# 代码 → (中文名, 当地主要语言提示)
REGIONS: dict[str, tuple[str, str]] = {
    "CN": ("中国", "优先中文资料和中国本地来源（政府与监管部门、行业协会、上市公司公告、券商研报、主流财经媒体）"),
    "MY": ("马来西亚", "优先马来西亚本地来源（政府与监管部门、本地财经媒体、行业协会），中英马三语资料都可以"),
    "SG": ("新加坡", "优先新加坡本地来源"),
    "ID": ("印度尼西亚", "优先印尼本地来源"),
    "TH": ("泰国", "优先泰国本地来源"),
    "VN": ("越南", "优先越南本地来源"),
    "PH": ("菲律宾", "优先菲律宾本地来源"),
    "JP": ("日本", "优先日本本地来源"),
    "KR": ("韩国", "优先韩国本地来源"),
    "US": ("美国", "优先美国本地来源"),
    "GB": ("英国", "优先英国本地来源"),
    "AU": ("澳大利亚", "优先澳大利亚本地来源"),
}
_NAMES: dict[str, str] = {
    # 「国内」不认（马来西亚华人说国内指马来西亚）；「大陆」不认（欧洲大陆/新大陆）——审查 误判
    "中国": "CN", "china": "CN",
    "马来西亚": "MY", "malaysia": "MY",
    "新加坡": "SG", "singapore": "SG",
    "印尼": "ID", "印度尼西亚": "ID", "indonesia": "ID",
    "泰国": "TH", "thailand": "TH",
    "越南": "VN", "vietnam": "VN",
    "菲律宾": "PH", "philippines": "PH",
    "日本": "JP", "japan": "JP",
    "韩国": "KR", "korea": "KR",
    "美国": "US", "united states": "US", "usa": "US", "america": "US",
    "英国": "GB", "united kingdom": "GB",
    "澳大利亚": "AU", "澳洲": "AU", "australia": "AU",
}
_GLOBAL_WORDS = ("全球", "全世界", "世界范围", "国际市场", "海外市场", "跨国", "worldwide", "global", "international")
# 清单之外的地区/多国区域：不按某一国本地化（不带 user_location、不加「结论只针对 X」），按全球口径查（港澳台怎么归口径
# 待定，先按中性处理）
_OTHER_PLACES = ("香港", "澳门", "台湾", "东南亚", "欧洲", "北美", "南美", "拉美", "中东", "非洲", "印度", "国际",
                 "hong kong", "macau", "taiwan", "europe", "southeast asia", "north america", "latin america",
                 "middle east", "africa", "india", "indochina")
_CJK = re.compile(r"[一-鿿]")
_KANA = re.compile(r"[\u3040-\u30ff]")      # 日文假名（「東京の天気」原来按汉字判成中国）
_HANGUL = re.compile(r"[\uac00-\ud7af]")
# 「dan」单独不算（Dan Brown）：要至少两个不同的马来语常用词才判马来语
_MALAY = re.compile(r"\b(yang|dan|untuk|dengan|pasaran|syarikat|harga|cuaca|hari ini|berapa|ialah|tidak|saya|kami)\b", re.I)


def label(code: str) -> str:
    return "全球" if code == GLOBAL else REGIONS.get(code, (code, ""))[0]


def _has_name(low: str, name: str) -> bool:
    """英文名按词边界（「Busan」「API usage」里的 usa 不算美国）；中文名照常包含。"""
    if re.search(r"[a-z]", name):
        return re.search(r"(?<![a-z])" + re.escape(name) + r"(?![a-z])", low) is not None
    return name in low


def detect_explicit(text: str) -> str | None:
    """话里明说的范围：全球 / 某国；没说 → None。全球词优先（「中国和全球对比」按全球）；
    清单外的地区（港澳台/东南亚/欧洲…）→ 全球口径（不按某一国本地化）。"""
    low = (text or "").lower()
    if any(w in low for w in _GLOBAL_WORDS):
        return GLOBAL
    if any(_has_name(low, w) for w in _OTHER_PLACES):
        return GLOBAL
    hits = [code for name, code in _NAMES.items() if _has_name(low, name)]
    return hits[0] if hits and len(set(hits)) == 1 else (GLOBAL if hits else None)


def from_language(text: str) -> str:
    if _KANA.search(text or ""):
        return "JP"
    if _HANGUL.search(text or ""):
        return "KR"
    if _CJK.search(text or ""):
        return "CN"
    if len({m.lower() for m in _MALAY.findall(text or "")}) >= 2:
        return "MY"
    return GLOBAL


def _key(eid: Any) -> str:
    return f"market_region:{int(eid)}" if eid is not None else "market_region:self"


async def enterprise_region(eid: Any) -> str | None:
    try:
        from poc_pharma.shared.webauth import _get_redis
        v = await (await _get_redis()).get(_key(eid))
        v = v.decode() if isinstance(v, bytes) else v
        return v if v in REGIONS or v == GLOBAL else None
    except Exception:  # noqa: BLE001
        return None


async def set_enterprise_region(eid: Any, code: str | None) -> None:
    from poc_pharma.shared.webauth import _get_redis
    r = await _get_redis()
    if not code:
        await r.delete(_key(eid))
        return
    if code not in REGIONS and code != GLOBAL:
        raise ValueError("不认识这个地区")
    await r.set(_key(eid), code)


def parse(name: str) -> str | None:
    """「中国」「马来西亚」「全球」「CN」→ 代码；认不出 → None。"""
    s = (name or "").strip()
    if s.upper() in REGIONS or s.upper() == GLOBAL:
        return s.upper()
    if s in ("全球", "全世界", "国际") or s.lower() in ("global", "worldwide"):
        return GLOBAL
    return _NAMES.get(s) or _NAMES.get(s.lower())


def _current_eid() -> Any:
    try:
        from poc_pharma.shared.runtime_flags import _current_eid as ce
        return ce.get()
    except Exception:  # noqa: BLE001
        return None


async def resolve(text: str, eid: Any = None) -> str:
    exp = detect_explicit(text)
    if exp:
        return exp
    ent = await enterprise_region(eid if eid is not None else _current_eid())
    if ent:
        return ent
    return from_language(text)


def user_location(code: str) -> dict[str, Any] | None:
    """给服务端搜索工具的地区参数（全球 → 不带）。"""
    return {"type": "approximate", "country": code} if code in REGIONS else None


def instruction(code: str) -> str:
    if code == GLOBAL:
        return "搜索范围：全球。按问题需要查各国资料，注明数据属于哪个国家或地区。"
    name, hint = REGIONS.get(code, (code, ""))
    return f"搜索范围：{name}市场。{hint}；除非对方另有要求，结论只针对{name}。"


def tool_with_location(tool: dict[str, Any], code: str) -> dict[str, Any]:
    loc = user_location(code)
    return {**tool, "user_location": loc} if loc else tool
