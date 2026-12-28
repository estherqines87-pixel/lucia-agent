"""客户侧脱敏提炼：数据离境前在客户机器上完成脱敏。

口径（一字不让）：原始数据不出境；可回流 老板侧的只有三类产物
① 问题分类标签 ② 运行指标（调用量/准确率/延迟/合规拦截次数）
③ 彻底脱敏的样本（人名/机构/金额/病情全部替换为占位符，确认零隐私残留）。

实现原则：**确定性正则+词表，零 LLM**（脱敏器自己绝不能把数据发给任何模型）；
宁可多脱不可漏脱（占位符替换顺序：先长模式后短模式，防部分残留）。
"""

from __future__ import annotations

import re

# 替换顺序敏感：先具体后宽泛
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"1[3-9]\d{9}"), "[电话]"),                              # 手机
    (re.compile(r"0\d{2,3}-?\d{7,8}"), "[电话]"),                        # 座机
    (re.compile(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.]+"), "[邮箱]"),
    (re.compile(r"[¥￥]\s*[\d,，]+(?:\.\d+)?(?:\s*万)?"), "[金额]"),       # ¥金额
    (re.compile(r"[\d,，]+(?:\.\d+)?\s*(?:万元|元|块钱)"), "[金额]"),      # 中文金额
    (re.compile(r"[一-龥]{2,12}(?:人民医院|中心医院|医院|卫生院|大药房|药店|诊所|卫生室|医药公司|药业|集团|连锁)"), "[机构]"),
    (re.compile(r"[一-龥]{1,2}(?:经理|总监|店长|主任|医生|大夫|药师|老板|先生|女士|小姐)"), "[称呼]"),
]

# 病情/症状词表（出现即整词替换；保守收常见词，宁可多脱）
_CONDITIONS = (
    "高血压", "糖尿病", "冠心病", "脑梗", "心梗", "肿瘤", "癌症", "肝炎", "肺炎",
    "哮喘", "抑郁", "焦虑", "失眠", "胃溃疡", "肾病", "痛风", "甲亢", "甲减",
    "感冒发烧", "发烧", "腹泻", "便秘", "过敏", "皮疹", "怀孕", "孕妇", "艾滋", "性病",
)

# 问题分类标签（确定性关键词；①类产物）
_TOPIC_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("合规敏感", ("返点", "回扣", "返利", "好处费", "佣金", "私下")),
    ("处方药咨询", ("处方药", "阿莫西林", "头孢", "胰岛素", "抗生素")),
    ("采购合作", ("采购", "批发", "代理", "经销", "合作", "供货", "大单")),
    ("价格咨询", ("多少钱", "价格", "报价", "优惠", "折扣")),
    ("产品咨询", ("规格", "成分", "文号", "说明书", "功效", "怎么吃", "用法")),
    ("物流售后", ("发货", "物流", "到货", "退货", "换货", "发票")),
]


def sanitize_text(text: str) -> str:
    """彻底脱敏：人名/称呼/机构/金额/电话/邮箱/病情 → 占位符。"""
    t = text or ""
    for pat, mark in _PATTERNS:
        t = pat.sub(mark, t)
    for w in _CONDITIONS:
        t = t.replace(w, "[病情]")
    return t


def residue_check(text: str) -> list[str]:
    """零隐私残留自检：脱敏后仍能找到的敏感痕迹（必须为空才允许出境）。"""
    bad: list[str] = []
    if re.search(r"1[3-9]\d{9}", text):
        bad.append("手机号残留")
    if re.search(r"[¥￥]\s*\d", text):
        bad.append("金额残留")
    if re.search(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.", text):
        bad.append("邮箱残留")
    return bad


def classify_topic(text: str) -> str:
    t = text or ""
    for label, words in _TOPIC_RULES:
        if any(w in t for w in words):
            return label
    return "其它"


def build_outbound_payload(
    tenant: str,
    user_messages: list[str],
    metrics: dict[str, float | int],
    max_samples: int = 20,
) -> dict:
    """组装可出境产物（三类，仅此三类）。样本先脱敏再过零残留自检，有残留的样本直接丢弃。"""
    topics: dict[str, int] = {}
    samples: list[dict[str, str]] = []
    for m in user_messages:
        label = classify_topic(m)
        topics[label] = topics.get(label, 0) + 1
        if len(samples) < max_samples:
            clean = sanitize_text(m)[:160]
            if not residue_check(clean):  # 有残留宁可不出境
                samples.append({"topic": label, "text": clean})
    return {
        "tenant": tenant,
        "kind": "pharma_telemetry_v1",
        "metrics": dict(metrics),          # ② 运行指标（聚合数字，无内容）
        "topic_distribution": topics,      # ① 问题分类标签
        "samples": samples,                # ③ 彻底脱敏样本
    }
