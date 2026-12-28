"""批行为锁。"""
from __future__ import annotations

import pathlib

_REPO = pathlib.Path(__file__).resolve().parents[3]
_ROOT = _REPO / "poc_pharma"


def test_0909_三闸出厂默认开() -> None:
    from poc_pharma.shared import runtime_flags
    for f in ("FF_GOALS", "FF_REVIEWER", "FF_CONTEXT_SQUEEZE"):
        assert f in runtime_flags._DEFAULT_ON and f in runtime_flags.TOGGLEABLE, \
            f"{f} 出厂默认开且老板面板可关"


def test_0909_goals门_11_12改为积分闸() -> None:
    """所有企业可建长期目标，建之前只过积分闸（积分用尽 → 402 + X-QK-402: points，前端按积分不足提示、不弹全屏）。"""
    src = (_ROOT / "dashboard_api.py").read_text()
    seg = src.split("async def goals_create", 1)[1][:1500]
    assert "experience_allowed" not in seg and "首月免费" not in seg.replace("「普通进化包首月免费」钩子", "")
    assert "await _points_gate(user)" in seg


async def test_0909_goals门_非投射端不门控() -> None:
    """中央/开发/单机形态 experience_allowed 恒 True——本机演示与既有测试不受门影响。"""
    from poc_pharma.shared import soul_evolution
    assert await soul_evolution.experience_allowed() is True


def test_0909_后台任务计费回落本企业_源码锁() -> None:
    src = (_ROOT / "shared" / "usage_tracker.py").read_text()
    seg = src.split("async def _persist", 1)[1]
    assert 'reason="usage_deduct_bg"' in seg, "后台任务须真扣（FIND-8「276 次记 0 分」Boss 拍板计费）"
    assert "is_multi_tenant()" in seg.split("usage_deduct_bg", 1)[0][-700:], \
        "多租户中央栈绝不回落到某一家（错扣别家=事故）"
    assert seg.index("elif ent_fallback:") < seg.index("usage_deduct_bg"), "dash 归户优先于后台回落"
