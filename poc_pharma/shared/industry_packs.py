"""行业→知识包包映射 + 企业专属店铺层构造。

设计（终局形态）：
- 默认人设配置=通用（generic 三层·零行业味）；医药从"默认"降级为行业包之一。
- 客户往知识库传资料 → 客户实例自动识别行业+生成专属店铺层（shared/soul_builder.py）
  → 回传中央（gateway POST /soul/store）→ 中央存管（enterprise_souls 表）
  → 之后 /soul 投射下发的就是这家企业自己的人设配置。
- 服务端权威：/soul 按企业行业/专属层覆盖请求参数，客户机零改动、旧版客户端也生效。

安全边界：
- 专属店铺层只收**结构化字段**（白名单+长度上限），yaml 由 safe_dump 构造——
  绝不接受任意 YAML/文本，知识库内容注入不进 system prompt 结构。
- 店铺层永远压不过通用层铁律（load_jinnang 合并顺序既有语义）。
价格红线正交：只选"人设包"，不碰任何价格/权限逻辑；药企实例照旧拿 pharma 包（Rx 红线原样）。
"""
from __future__ import annotations

from typing import Any

# 行业标签 → (universal, industry, store) 三层包名
PACKS: dict[str, tuple[str, str, str]] = {
    "pharma": ("pharma_base", "pharma_wholesale", "demo_company"),
    "edu": ("edu_base", "edu_training", "edu_demo"),
    "medaes": ("medaes_base", "medaes_clinic", "medaes_demo"),
    "generic": ("generic_base", "generic_business", "generic_demo"),
}

# 已支持的规范行业标签（识别器输出/服务方后台展示用）
KNOWN_LABELS = ("医药健康", "教育培训", "医美", "通用")


def current_label() -> str:
    """本实例的行业标签(单一真相=env JINNANG_INDUSTRY·行业分身一处切换全跟随)。"""
    import os
    return normalize_label(os.getenv("JINNANG_INDUSTRY", ""))


# 各行业「绝不能漏」的关键信号(KB2.0·按行业检索有用的东西,不遗漏行业的东西)
_INDUSTRY_SIGNALS = {
    "医药健康": "合规/资质/GSP/渠道政策/医院药店动态/品类监管",
    "教育培训": "续费/退费/转介绍/课耗/家长关切/招生政策",
    "医美": "咨询转化/复购/项目安全告知/机构资质/客诉处理",
}


def industry_hint() -> str:
    """行业视角提示(接提炼/审核/蒸馏三处提示词·通用行业=空串零变化)。"""
    label = current_label()
    signals = _INDUSTRY_SIGNALS.get(label)
    if not signals:
        return ""
    return (f"\n你服务的是「{label}」行业企业:按该行业视角判断信息价值,"
            f"行业关键信号({signals}等)绝不能遗漏;与本行业无关的杂音不要硬留。")


def normalize_label(label: str) -> str:
    """任意行业说法 → 规范标签。识别不出/空 → 通用（绝不默认医药）。"""
    s = (label or "").strip().lower()
    if not s:
        return "通用"
    if any(k in s for k in ("医药", "药品", "药房", "药店", "制药", "pharma")):
        return "医药健康"
    if any(k in s for k in ("教育", "培训", "学校", "课程", "edu")):
        return "教育培训"
    if any(k in s for k in ("医美", "整形", "美容诊所", "轻医美", "medaes")):
        return "医美"
    return "通用"


def resolve_packs(label: str) -> tuple[str, str, str]:
    """行业标签 → 三层包名。未知一律通用。"""
    key = {"医药健康": "pharma", "教育培训": "edu", "医美": "medaes"}.get(
        normalize_label(label), "generic")
    return PACKS[key]


def decide_effective_label(prev_label: str, prev_source: str, new_label: str,
                           pending: str) -> tuple[str, str]:
    """自动识别的行业标签落库决策（纯函数·复核 C 整改）。返回 (生效标签, 新pending)。

    规则（防误识别翻转整套人设）：
    1. 手动标注（prev_source='manual'）＝最高权威，自动识别**永不覆盖**。
    2. 自动"通用"（拿不准）不覆盖已有明确行业。
    3. 明确→**不同**明确（如医药→教育）要**连续两次一致识别**才生效——防员工往群里
       随手发一份别的行业文件就把全实例人设翻了；第一次先记 pending，第二次一致才切。
    4. 其余（首次识别/同标签/通用→明确升级）直接生效。
    """
    prev = normalize_label(prev_label) if (prev_label or "").strip() else ""
    new = normalize_label(new_label)
    if prev_source == "manual" and prev:
        return prev, ""
    if new == "通用" and prev and prev != "通用":
        return prev, ""
    if prev and prev != "通用" and new != "通用" and new != prev:
        if pending == new:
            return new, ""              # 第二次一致 → 允许切换
        return prev, new                # 第一次 → 记 pending、保持原行业
    return new, ""


# ===== 企业专属店铺层：结构化字段 → 安全 YAML =====
# 白名单字段 + 单值长度上限（防知识库内容注入 prompt 结构/塞大段话术）
_STORE_FIELDS: dict[str, int] = {
    "company_name": 60, "short_name": 30, "slogan": 80,
    "thank_you": 120, "consultation": 120, "signature": 60,
}
_STORE_LIST_FIELDS: dict[str, tuple[int, int]] = {   # 字段 → (条数上限, 单条长度上限)
    "main_categories": (10, 40), "service_cities": (10, 20),
}


def _clean(v: Any, cap: int) -> str:
    s = str(v or "").replace("\n", " ").replace("\r", " ").strip()
    return s[:cap]


def build_store_yaml(fields: dict[str, Any], *, industry_label: str = "") -> str:
    """把识别出的企业信息构造成店铺层 YAML（safe_dump·结构固定·内容全走白名单清洗）。"""
    import yaml

    label = normalize_label(industry_label)
    _, industry_pack, _ = resolve_packs(label)
    doc: dict[str, Any] = {
        "version": "v1.0",
        "layer": "store",
        "parent": industry_pack,
        "store_id": "auto_generated",
        "brand": {
            "company_name": _clean(fields.get("company_name"), _STORE_FIELDS["company_name"]),
            "short_name": _clean(fields.get("short_name"), _STORE_FIELDS["short_name"]),
            "slogan": _clean(fields.get("slogan"), _STORE_FIELDS["slogan"]),
        },
        "business_scope": {},
        "custom_phrases": {
            "signature": _clean(fields.get("signature"), _STORE_FIELDS["signature"]),
            "thank_you": _clean(fields.get("thank_you"), _STORE_FIELDS["thank_you"])
                         or "感谢您的信任，期待与您合作",
            "consultation": _clean(fields.get("consultation"), _STORE_FIELDS["consultation"])
                            or "如有疑问，随时联系我们",
        },
        "notes": ["本店铺层由系统根据企业知识库自动生成；事实以知识库/台账为准，绝不编造。"],
    }
    for key, (n_cap, len_cap) in _STORE_LIST_FIELDS.items():
        vals = fields.get(key) or []
        if isinstance(vals, str):
            vals = [vals]
        if not isinstance(vals, (list, tuple)):   # B-low：标量/数字不可迭代 → 别 500，忽略
            vals = []
        doc["business_scope"][key] = [_clean(v, len_cap) for v in list(vals)[:n_cap] if _clean(v, len_cap)]
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
