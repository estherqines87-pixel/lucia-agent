# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""（中央英文实测审批单 #55）：针对一张报价单的让价派给出报价单的 Aria。

起因：「Sample Trading wants another 5% off this order. Please approve it as a special case」被对话中枢分拣员派给了 Iris——
她只能改长期协议价，批准后续办只能心算折后价、被兜底换成固定话术。现在：
- 对话中枢分拣（dashboard_api._split_tasks）：「这单再让 N 个点 / 再打 N 折 / another N% off this order」直接派 sales，不进分拣模型、
  不论上一轮是谁答的；用户点名锁定了某位同事照旧听用户的；长期价格（以后都按… / from now on）与一句里还有别的事的不抢；
- 分拣提示词、Nova 的 route_to_aria / route_to_iris 描述、三份人设的职责行、花名册都写明（长期协议价照旧归 Iris）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared.order_discount import is_order_discount

PKG = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("text", [
    "Sample Trading wants another 5% off this order. Please approve it as a special case",
    "这单再让 5 个点", "示例贸易这单再让五个点，特批一下", "再打 95 折吧", "Can you give a special discount on this quote?",
    "give them an extra 3% off", "Pelanggan minta diskaun tambahan 5%",
])
def test_这一单再让价_认得(text):
    assert is_order_discount(text)


@pytest.mark.parametrize("text", [
    "以后给示例贸易都按 80 块", "From now on give Sample Trading 10% off", "示例贸易协议价改成 8 折",
    "这单再让 5 个点，然后帮我看下库存", "Give another 5% off this order and also check the stock",
    "报价单发我一下", "让利 5%", "", "x" * 700,
])
def test_长期价格_一句多件事_没说让价_都不抢(text):
    assert not is_order_discount(text)


# ══════════════ E7-2 派工 ══════════════
@pytest.fixture
def no_llm(monkeypatch):
    from poc_pharma import dashboard_api as da
    calls: list[Any] = []

    class _C:
        class messages:  # noqa: N801
            @staticmethod
            async def create(**kw: Any) -> Any:
                calls.append(kw)
                raise RuntimeError("分拣模型不该被调")
    monkeypatch.setattr(da, "_multi_client", lambda: _C())
    return calls


@pytest.mark.parametrize("msg", ["Sample Trading wants another 5% off this order. Please approve it as a special case",
                                 "示例贸易这单再让 5 个点，特批一下", "再打 95 折"])
@pytest.mark.parametrize("stick", [None, "sales", "client", "cockpit"])
async def test_这一单再让价_直接派Aria_不论上一轮是谁(no_llm, msg, stick):
    from poc_pharma import dashboard_api as da
    assert await da._split_tasks(msg, None, stick=stick) == [{"agent": "sales", "task": msg}]
    assert no_llm == [], "不进分拣模型"


async def test_用户锁定的同事照旧听用户的_长期价格与多件事不抢(no_llm):
    from poc_pharma import dashboard_api as da
    msg = "示例贸易这单再让 5 个点，特批一下"
    assert await da._split_tasks(msg, "client") == [{"agent": "client", "task": msg}]
    for m in ("以后给示例贸易都按 80 块，长期这么报", "这单再让 5 个点，然后帮我看下这个月的库存"):
        no_llm.clear()
        got = await da._split_tasks(m, None, stick="sales")
        assert no_llm, "交给分拣员（这里替身抛错 → 退回原来的兜底）"
        assert got == [{"agent": "sales", "task": m}]
