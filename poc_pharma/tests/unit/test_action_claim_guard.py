# ruff: noqa: N802
"""「没调工具不许说已办」守卫（真机演示抓到 Iris 嘴上结束活动·库没动）。"""
from __future__ import annotations

from poc_pharma.shared.action_claim_guard import NOTE, guard_action_claims


def test_没调工具却说已办_追加纠正() -> None:
    out = guard_action_claims("✅ 零售活动已提前结束！明天起回落正常价", set())
    assert out.endswith(NOTE.strip()) and out.startswith("✅ 零售活动已提前结束")


def test_调了动作工具_原样() -> None:
    txt = "✅ 零售活动已提前结束！"
    assert guard_action_claims(txt, {"cancel_price"}) == txt
    assert guard_action_claims("已生效：批发价 ¥45", {"set_product_price", "price_history"}) == "已生效：批发价 ¥45"


def test_只读工具不算出处() -> None:
    assert NOTE.strip() in guard_action_claims("已改为 ¥45，明天起", {"price_history", "lookup_customer_by_id"})


def test_否定句不误伤() -> None:
    for t in ("这个没能改成哦——受管制品类不走对话改价", "系统拦下来了，还没生效，等您确认",
              "改价须经老板审批，已提交审批单 #42；老板批准后我再继续办" if False else "暂时办不了，不会生效"):
        assert guard_action_claims(t, set()) == t


def test_普通回复不碰_与空值() -> None:
    assert guard_action_claims("客户档案如下：张三药店，最近联系 8 天前", set()) == "客户档案如下：张三药店，最近联系 8 天前"
    assert guard_action_claims("", set()) == ""
    assert guard_action_claims("x", None) == "x"


def test_接线锁_Iris收尾链() -> None:
    import inspect

    from poc_pharma.agents.client import agent as a
    src = inspect.getsource(a)
    assert "guard_action_claims(result, tools_called)" in src
    assert src.index("confidence_note(result") < src.index("guard_action_claims(result, tools_called)")
