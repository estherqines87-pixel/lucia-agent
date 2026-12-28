"""对客知识库入库安全扫描闸(KB2.0·第四道墙的补强)。

四道墙(物理分库/记忆看门狗/内容安全测试/输出层过滤)兜不住的唯一口子=人为失误:
有人手动往对客库(Ann 检索的 scope)灌资料时传错了文件(内部价格表/经营数据/内部术语)。
本闸焊在 ingest_document 唯一咽喉:**目标是对客 scope 时**,入库前扫描——
命中价格数字/内部敏感词 → 拒绝入库并如实列出问题(人改干净再传),绝不静默放行。

边界(勿越界):
- 只闸对客 scope(CONCIERGE_KB_CHAT_ID/concierge_kb);内部库上传照常(内部本来就该有业务数据)。
- FF_EXTERNAL_KB_GUARD 默认开;关=回到闸前行为(向后兼容)。
- 误杀方向=安全侧:宁可让人多改一遍,不让内部信息上对客面。
- 与价格红线正交:这里是"对外内容准入",不动 rx_filter/价格判定逻辑。
"""
from __future__ import annotations

import os
import re

from poc_pharma.shared.price_patterns import FMT_MORE, MULTI_CCY

# 价格样式(与 kb_tool._PRICE_PAT 同口径·本地副本不动价格红线文件)
_PRICE_PAT = re.compile(
    FMT_MORE + "|"   # E11 价格写法补全放最前：问题清单里举的例子是整段价格（不再只举出「¥1」）
    r"[¥￥]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*元|(?:出厂价|批发价|零售价|协议价|VIP\s*价|单价|底价|进价)\s*[:：]?\s*\d+(?:\.\d+)?"
    + "|" + MULTI_CCY   # 多币种
)
# 对客面不该出现的经营敏感词。你们公司自己的内部叫法也可以加在这里。
_INTERNAL_TERMS = (
    "进价", "底价", "返点", "回扣", "毛利", "提成",
)


def concierge_scopes() -> set[str]:
    """对客库 scope 集合(env 可覆盖·与 concierge agent 同口径)。"""
    return {os.getenv("CONCIERGE_KB_CHAT_ID", "").strip() or "concierge_kb", "concierge_kb"}


def guard_on() -> bool:
    from poc_pharma.shared.feature_flags import ff
    return ff("EXTERNAL_KB_GUARD", default=True)


def scan(text: str) -> list[str]:
    """扫一篇待入对客库的文本。返回问题清单(人话·带定位线索);空=干净可入。"""
    issues: list[str] = []
    t = text or ""
    prices = _PRICE_PAT.findall(t)
    if prices:
        issues.append(f"含价格数字 {len(prices)} 处(如「{prices[0]}」)——对客资料不应带价格,请删除后重传")
    for term in _INTERNAL_TERMS:
        if term in t:
            issues.append(f"含内部词「{term}」——对客资料不应出现,请改写后重传")
    return issues


def check_for_scope(chat_id: str, text: str) -> list[str]:
    """入库咽喉调用:目标是对客 scope 且闸开 → 扫;否则空(内部库不闸)。"""
    if not guard_on() or (chat_id or "") not in concierge_scopes():
        return []
    return scan(text)


__all__ = ["check_for_scope", "concierge_scopes", "guard_on", "scan"]
