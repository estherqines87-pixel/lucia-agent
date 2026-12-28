"""企业产品知识库加载器（store 层）——"调知识库而非现编"的机制核心。

防 AI 瞎编医药信息（第10章·上线阻塞级）：
- AI 回答 卖点/参数/适用/效果 只能用这里【verified: true】的核实资料。
- 查不到（或未核实/不可外露）→ 返回 None → 上层用 _UNVERIFIED_REPLY 安全占位，**绝不调 LLM 编医学内容**。
- 处方药临床/疗效默认 shareable_external=false → 对外部客户调用时硬丢（代码门控，不信任 LLM）。
- 示例数据(example: true)的任何输出都带 _EXAMPLE_DISCLAIMER 免责，绝不把示例当真临床资料。

与价格价格红线正交：本模块只处理文本"软知识"，不含任何价格；处方药价仍由 query_product+filter_rx_price 管。
"""
from __future__ import annotations

import os
import re
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

_KB_PATH = Path(__file__).parent / "store" / "product_knowledge.yaml"

# 无核实资料时的统一安全回复（合规占位常量）。
# ⚠️ 精确监管措辞上线前由企业/合规确定后替换这一句即可。
_UNVERIFIED_REPLY = (
    "该产品暂无经核实的卖点/资料，需企业人工补充后才能提供，"
    "我们不提供未经核实的产品信息。"
)

# 示例数据免责前缀：示例条目的任何输出都带它。
_EXAMPLE_DISCLAIMER = "【示例数据·待企业核实，非正式资料】"

# 注入 LLM 时随事实一起带的硬约束（让能力层与 agent 汇总层都看到）。
_FACTS_CONSTRAINT = (
    "⚠️只能使用上面【已核实】资料来组织语言；资料里没有的功效/参数/适用/效果，"
    "一个字都不许新增或凭知识脑补；禁止「保证/绝对/100%/包治/根治/最/第一」等绝对化或疗效保证表述。"
)

_cache: dict[str, Any] | None = None
_lock = threading.Lock()


def _load_all() -> dict[str, Any]:
    """读并缓存知识库（products 段）。读失败安全降级为空（不阻断、走拒答）。"""
    global _cache
    if _cache is None:
        with _lock:
            if _cache is None:
                try:
                    data = yaml.safe_load(_KB_PATH.read_text(encoding="utf-8")) or {}
                    products = data.get("products", {})
                    _cache = dict(products) if isinstance(products, dict) else {}
                except Exception:
                    _cache = {}
    return _cache


def _normalize(name: str) -> str:
    """取通用名主干：去掉末尾 (优品)/(特惠) 等括号修饰。"""
    return re.sub(r"\s*[\(（].*?[\)）]\s*$", "", (name or "")).strip()


def get_product_knowledge(name: str, *, external: bool = True) -> dict[str, Any] | None:
    """按通用名取核实知识。

    返回 None（视为"无核实资料"）的情况：
    - 查不到该产品；
    - 条目 verified 非 True（未核实）；
    - external=True 且 shareable_external 非 True（如处方药临床默认不外露）。

    Args:
        name: 产品名/通用名（自动去 (优品)/(特惠) 后缀归一）。
        external: 是否面向外部客户（默认 True=安全：会门控处方药临床/疗效）。
    """
    if not name:
        return None
    kb = _load_all()
    entry = kb.get(_normalize(name)) or kb.get(name)
    if not isinstance(entry, dict) or entry.get("verified") is not True:
        return None
    if external and entry.get("shareable_external") is not True:
        return None
    return dict(entry)


def _stale_days() -> int:
    """口径多少天没复核算「旧」（D3·默认 365；写坏/≤0 退回默认）。"""
    try:
        v = int(str(os.getenv("KNOWLEDGE_STALE_DAYS", "")).strip() or 365)
    except Exception:  # noqa: BLE001
        return 365
    return v if v > 0 else 365


def verified_at_str(entry: dict[str, Any] | None) -> str:
    """条目的 `verified_at` 规整成 'YYYY-MM-DD'；没填/格式不对 → 空串（绝不猜日期）。

    YAML 里不带引号的 会被解析成 date 对象，带引号的是字符串——两种都接。
    """
    raw = (entry or {}).get("verified_at")
    if raw is None or raw == "":
        return ""
    try:
        if isinstance(raw, datetime):
            return raw.date().isoformat()
        if isinstance(raw, date):
            return raw.isoformat()
        return date.fromisoformat(str(raw).strip()[:10]).isoformat()
    except Exception:  # noqa: BLE001
        return ""


def verified_at_line(entry: dict[str, Any] | None) -> str:
    """「（口径核实）」；超过 KNOWLEDGE_STALE_DAYS 再加「已超过一年，建议复核」。

    没填 verified_at → 空串（事实块逐字节不变=旧条目零影响）。
    """
    s = verified_at_str(entry)
    if not s:
        return ""
    try:
        from poc_pharma.shared.clock import days_ago, tz
        d = days_ago(datetime.combine(date.fromisoformat(s), datetime.min.time(), tzinfo=tz()))
    except Exception:  # noqa: BLE001
        d = None
    limit = _stale_days()
    if d is not None and d > limit:
        span = "一年" if limit == 365 else f"{limit} 天"
        return f"（口径核实于 {s}·已超过{span}，建议复核）"
    return f"（口径核实于 {s}）"


def render_facts_block(entry: dict[str, Any]) -> str:
    """把核实知识渲染成给 LLM 的"只能用这些"事实块。

    合规不变式：空字段【整段省略】（不留空标题，避免诱导模型补全编造）；
    示例条目带免责前缀。永不输出价格。
    D3：条目填了 verified_at → 末尾加一行「（口径核实于 …）」，太久没核实再提示复核。
    """
    parts: list[str] = []
    if entry.get("example"):
        parts.append(_EXAMPLE_DISCLAIMER)
    sp = entry.get("selling_points") or []
    if sp:
        parts.append("【已核实卖点】" + "；".join(str(s) for s in sp))
    ind = entry.get("indications") or []
    if ind:
        parts.append("【已核实适用说明】" + "；".join(str(s) for s in ind))
    cd = entry.get("clinical_data") or []
    if cd:
        items = []
        for c in cd:
            if isinstance(c, dict):
                items.append(f"{c.get('claim', '')}（来源:{c.get('source', '')}）")
            else:
                items.append(str(c))
        parts.append("【已核实数据支撑】" + "；".join(items))
    bs = entry.get("brand_story")
    if bs:
        parts.append("【品牌主张】" + str(bs))
    va = verified_at_line(entry)
    if va:
        parts.append(va)
    return "\n".join(parts)


def has_clinical(entry: dict[str, Any]) -> bool:
    """该条目是否真有核实临床数据（用于条件化"强调临床数据"风格，杜绝无中生有）。"""
    return bool(entry.get("clinical_data"))


# 文档里"无核实资料"的统一占位（绝不留伪装空白，也绝不编）。
_DOC_PLACEHOLDER = "—（待企业核实）"


def knowledge_for_doc(name: str, *, external: bool = True) -> dict[str, str]:
    """给文档生成器（PPT/合同/产品图）用：返回可直接渲染的 卖点/适应症 字符串 + 示例免责。

    合规：无核实知识（含处方药对外被门控）→ 占位"—（待企业核实）"，绝不编、绝不空白伪装。
    """
    kb = get_product_knowledge(name, external=external)
    if not kb:
        return {"selling": _DOC_PLACEHOLDER, "indication": _DOC_PLACEHOLDER, "disclaimer": "",
                "verified_at": ""}
    sp = kb.get("selling_points") or []
    ind = kb.get("indications") or []
    return {
        "selling": "；".join(str(s) for s in sp) if sp else _DOC_PLACEHOLDER,
        "indication": "；".join(str(s) for s in ind) if ind else _DOC_PLACEHOLDER,
        "disclaimer": (_EXAMPLE_DISCLAIMER + " ") if kb.get("example") else "",
        "verified_at": verified_at_str(kb),   # D3：口径核实日期（没填=空串）
    }


def reset_cache_for_tests() -> None:
    """测试用：清缓存（改了 YAML 或 monkeypatch 后重载）。"""
    global _cache
    _cache = None
