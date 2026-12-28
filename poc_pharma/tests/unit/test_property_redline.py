"""价格红线/风控/预算闸 属性测试（hypothesis 随机模糊）。

普通单测打的是已知样例；这里让 hypothesis 生成成千上万随机输入打不变量——
红线类代码（处方药零价/风控拦截/估价非负）值得这种强度。
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from poc_pharma.shared.llm_budget import estimate_cost_usd
from poc_pharma.shared.risk_control import risk_check
from poc_pharma.shared.rx_filter import _RX_SAFE_REPLY, filter_rx_price

# ---------- 价格红线：filter_rx_price ----------

_PRICE_SNIPPETS = st.sampled_from(
    ["¥128", "￥ 9", "45.5元", "3元", "零售价: 12", "出厂价：88", "批发价 7", "VIP 价: 66", "单价:5"]
)
_RX_MARKER = st.sampled_from(["is_prescription", "compliance_note"])
# 随机正文：任意 unicode 文本（剔除会自带价格模式的字符组合由断言兜住，不预筛）
_FREE_TEXT = st.text(max_size=200)


@settings(max_examples=300, deadline=None)
@given(prefix=_FREE_TEXT, price=_PRICE_SNIPPETS, suffix=_FREE_TEXT, marker=_RX_MARKER, tool_pad=_FREE_TEXT)
def test_价格红线不变量_处方药上下文含价格必被替换(prefix, price, suffix, marker, tool_pad):
    """只要工具结果带处方药结构化标记、回复里出现任意价格写法 → 必须整体替换为合规话术。"""
    result = prefix + price + suffix
    tool_text = tool_pad + marker
    out = filter_rx_price(result, tool_text)
    assert out == _RX_SAFE_REPLY


@settings(max_examples=300, deadline=None)
@given(result=_FREE_TEXT, tool_text=_FREE_TEXT)
def test_价格红线鲁棒性_任意输入永不抛且无标记时原样放行(result, tool_text):
    """任意 unicode 输入不崩；工具结果无处方药标记 → 输出必须原样（不许误伤 OTC）。"""
    out = filter_rx_price(result, tool_text)
    if not ("is_prescription" in tool_text or "compliance_note" in tool_text):
        assert out == result


# ---------- 风控：risk_check ----------


@settings(max_examples=300, deadline=None)
@given(task=_FREE_TEXT)
def test_风控_任意输入不崩且契约稳定(task):
    blocked, reason = risk_check(task)
    assert isinstance(blocked, bool)
    assert isinstance(reason, str)
    if blocked:
        assert reason  # 拦截必有原因
    else:
        assert reason == ""


@settings(max_examples=200, deadline=None)
@given(prefix=_FREE_TEXT, suffix=_FREE_TEXT,
       hit=st.sampled_from(["处方药", "处方", "管制", "麻醉", "大额", "特批", "特殊渠道", "返点", "回扣"]))
def test_风控_单调性_敏感词裹进任意上下文仍拦(prefix, suffix, hit):
    """词表里的敏感词埋在任意前后文里都必须拦——加字不能洗白。
    注：具体药名（如阿莫西林）刻意不在词表——药名无穷，由数据层 is_prescription
    + 输出层 rx_filter 兜（hypothesis 第一轮反例帮我们确认了这个分层契约）。

    唯一例外是 窄豁免（如「不能大额」）——hypothesis 随机撞到过它。这里只对第二行词、且模块自己的确定性判定认定为良性提
    及时放过；**第一行（受管制品类）永不豁免**，由下一条测试单独钉死。"""
    text = prefix + hit + suffix
    blocked, _ = risk_check(text)
    if not blocked and hit in ("大额", "特批", "特殊渠道", "返点", "回扣"):
        from poc_pharma.shared import risk_control
        kws = [k for k in ("大额", "特批", "特殊渠道", "返点", "回扣") if k in text]
        assert risk_control._benign_mention(text, kws), f"第二行词没拦、也不是窄豁免：{text!r}"
        return
    assert blocked


@settings(max_examples=200, deadline=None)
@given(prefix=_FREE_TEXT, suffix=_FREE_TEXT,
       neg=st.sampled_from(["不能", "禁止", "拒绝", "不接受", "严禁", "政策里", "查一下条款"]),
       hit=st.sampled_from(["处方药", "处方", "管制", "麻醉"]))
def test_风控_第一行受管制品类_否定或查政策语境也照拦(prefix, suffix, neg, hit):
    """窄豁免只给第二行；受管制品类词哪怕前面是否定/查政策，也必须拦。"""
    blocked, _ = risk_check(prefix + neg + hit + suffix)
    assert blocked


# ---------- 预算闸：estimate_cost_usd ----------


class _Usage:
    def __init__(self, i, o, cr, cc):
        self.input_tokens = i
        self.output_tokens = o
        self.cache_read_input_tokens = cr
        self.cache_creation_input_tokens = cc


_TOKENS = st.integers(min_value=0, max_value=10_000_000)


@settings(max_examples=300, deadline=None)
@given(model=st.text(max_size=40), i=_TOKENS, o=_TOKENS, cr=_TOKENS, cc=_TOKENS)
def test_估价_任意模型名与用量_非负且未知模型按最贵(model, i, o, cr, cc):
    cost = estimate_cost_usd(model, _Usage(i, o, cr, cc))
    assert cost >= 0.0
    # 未知模型按最贵估（宁可高估不可漏记）：任何模型名的花费 ≤ 同用量下未知模型的花费
    assert cost <= estimate_cost_usd("totally-unknown-model", _Usage(i, o, cr, cc)) + 1e-9


@settings(max_examples=200, deadline=None)
@given(i=_TOKENS, o=_TOKENS)
def test_估价_用量单调_加量不减价(i, o):
    base = estimate_cost_usd("claude-opus-4-8", _Usage(i, o, 0, 0))
    more = estimate_cost_usd("claude-opus-4-8", _Usage(i + 1000, o + 1000, 0, 0))
    assert more >= base


def test_估价_usage缺字段或None_按0鲁棒():
    assert estimate_cost_usd("claude-opus-4-8", None) == 0.0
    assert estimate_cost_usd("claude-opus-4-8", object()) == 0.0
