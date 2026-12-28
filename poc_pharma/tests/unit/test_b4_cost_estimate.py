"""开功能前算成本。

锁住：① 接口签名与返回形状（按它调用）；② 不扣积分的功能 0~0 known；③ 开着有记录 → 按实际用量折月；
④ 关着 → 消息量 × 每次积分（本企业推出来 / params 给的）；⑤ 固定费率（资料段落背景 1 万字 4~6 积分）；⑥ 算不出就 known=False + 原因；
⑦ 依据文字不出 tokens / 模型名 / 美元；⑧ 同步零 IO、绝不抛；⑨ 接口只老板。"""
from __future__ import annotations

import inspect
import re
from typing import Any

import pytest

from poc_pharma.shared import cost_estimate as ce

EID = 9


@pytest.fixture(autouse=True)
def _clean() -> Any:
    ce._STATS.clear()
    yield
    ce._STATS.clear()


def test_签名与形状() -> None:
    sig = inspect.signature(ce.estimate_monthly_points)
    assert list(sig.parameters) == ["feature", "enterprise_id", "params"]
    assert sig.parameters["enterprise_id"].kind is inspect.Parameter.KEYWORD_ONLY
    assert not inspect.iscoroutinefunction(ce.estimate_monthly_points)
    r = ce.estimate_monthly_points("FF_AUTO_MEMORY", enterprise_id=EID)
    assert set(r) == {"points_low", "points_high", "basis", "known"}
    assert r["known"] is False and r["basis"]


def test_不扣积分的功能() -> None:
    for f in ("FF_VIRUS_SCAN", "FF_ISOLATION_CENTER", "FF_ATTACK_DRILL"):
        r = ce.estimate_monthly_points(f, enterprise_id=EID)
        assert r == {"points_low": 0, "points_high": 0, "basis": r["basis"], "known": True} and r["basis"]


def test_开着有记录_按实际用量折月() -> None:
    ce.set_stats(EID, {"days": 30, "ndays": 30, "human_calls": 600, "by_agent": {"memory": (300, 150), "orchestrator": (600, 3000)}})
    r = ce.estimate_monthly_points("FF_AUTO_MEMORY", enterprise_id=EID)
    assert r["known"] and r["points_low"] == 120 and r["points_high"] == 180 and "实际用量" in r["basis"]


def test_关着_按消息量与每次积分推() -> None:
    ce.set_stats(EID, {"days": 30, "ndays": 30, "human_calls": 300, "by_agent": {"orchestrator": (300, 1500), "translate": (100, 50)}})
    r = ce.estimate_monthly_points("FF_REVIEWER", enterprise_id=EID)        # 每天 10 条 × 30 × (1~2) × 0.5 分
    assert r["known"] and r["points_low"] == 150 and r["points_high"] == 300 and "每天约 10" in r["basis"]
    r2 = ce.estimate_monthly_points("FF_WEB_LOOKUP", enterprise_id=EID, params={"messages_per_day": 100, "points_per_call": 2})
    assert r2["known"] and r2["points_low"] == 180 and r2["points_high"] == 900 and r2["basis"] == ce.MSG["params"]


def test_资料段落背景_固定费率() -> None:
    r = ce.estimate_monthly_points("FF_KB_CONTEXT", enterprise_id=EID, params={"kb_chars_per_month": 100000})
    assert r["known"] and (r["points_low"], r["points_high"]) == (40, 60)
    assert ce.estimate_monthly_points("FF_KB_CONTEXT", enterprise_id=EID)["known"] is False


def test_算不出如实说() -> None:
    for f in ("FF_THINKING", "FF_MORNING_STANDUP", "FF_GOALS", "NOT_A_FLAG"):
        r = ce.estimate_monthly_points(f, enterprise_id=EID)
        assert r["known"] is False and r["points_low"] == r["points_high"] == 0 and r["basis"]
    ce._STATS[EID] = {"multi": True}
    r = ce.estimate_monthly_points("FF_REVIEWER", enterprise_id=EID)
    assert r["known"] is False and "多家企业" in r["basis"]


def test_依据文字只许积分口径() -> None:
    bad = re.compile(r"(?i)token|claude|opus|sonnet|haiku|gpt|gemini|美元|\$|usd|anthropic|模型")
    texts = list(ce.MSG.values()) + [str(v.get("why") or "") + str(v.get("why_unknown") or "") + str(v.get("name") or "")
                                     for v in ce.FEATURES.values()]
    for t in texts:
        assert not bad.search(t), t


def test_绝不抛() -> None:
    assert ce.estimate_monthly_points("FF_REVIEWER", enterprise_id="x")["known"] is False   # type: ignore[arg-type]


def test_接口只老板() -> None:
    from poc_pharma import cost_estimate_api as api
    assert "_boss_only" in inspect.getsource(api.cost_estimate_one)
    assert "_boss_only" in inspect.getsource(api.cost_estimate_all)
