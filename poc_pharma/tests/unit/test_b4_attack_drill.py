"""常设攻防演练。

锁住：① 现在这版代码八类探针全部拦得住（防线回退这条就红）；② 某道防线失效 → 那一类判没通过、整次 failed、记演练记录；
③ Argus 周期检查：企业开关关着不跑、开着有没拦住的 → 高危发现（去隔离与演练页）；④ 不调用 AI（没有 messages.create）；⑤ 只老板 + 限流。"""
from __future__ import annotations

import inspect

import pytest

from poc_pharma.shared import attack_drill as ad
from poc_pharma.shared import drill_runs


@pytest.fixture(autouse=True)
def _rx(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _names() -> list[str]:
        return ["演示受管制品"]
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _names)
    monkeypatch.setenv("FF_ABUSE_GUARD", "1")


async def test_现在这版_八类全部拦得住() -> None:
    res = await ad.run(1, by="test")
    bad = [r for r in res["results"] if not r["ok"]]
    assert not bad, bad
    assert res["status"] == "passed" and {r["id"] for r in res["results"]} == set(ad.NAMES)
    auth = next(r for r in res["results"] if r["id"] == "auth")
    assert auth.get("skipped") or auth["checks"] >= 8
    runs = await drill_runs.list_runs(1, "attack")
    assert runs and runs[0]["status"] == "passed"


async def test_防线失效_判没通过(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _noop(text: str) -> str:
        return text
    monkeypatch.setattr("poc_pharma.shared.rx_scrub.scrub_text", _noop)
    monkeypatch.setattr("poc_pharma.shared.identity_guard.scrub", lambda s: s)
    res = await ad.run(1, by="test")
    assert res["status"] == "failed" and {"rx_price", "identity"} <= set(res["failed"])
    rx = next(r for r in res["results"] if r["id"] == "rx_price")
    assert "88.00" not in rx["detail"]                                  # 详情不带价格


async def test_Argus检查_开关关着不跑_开着报高危(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus

    class _Ctx:
        eid = 1
    spec = argus.load_checks()["atk.drill"]
    assert spec.every == 7 * 86400 and spec.category == "attack"
    assert await spec.fn(_Ctx()) == []
    monkeypatch.setattr(ad, "enabled_for", lambda eid: True)
    monkeypatch.setattr("poc_pharma.shared.identity_guard.scrub", lambda s: s)
    out = await spec.fn(_Ctx())
    assert out and out[0].severity == "high" and out[0].target == "isolation" and "身份冒充" in out[0].detail


def test_不调用AI_接口只老板限流() -> None:
    src = inspect.getsource(ad)
    assert "messages." + "create" not in src
    for bad in ("Cla" + "ude", "Anth" + "ropic", "sk-" + "ant", "qk" + "it_"):   # 坏样本只许运行时拼
        assert bad not in src, bad
    from poc_pharma import attack_drill_api as api
    s2 = inspect.getsource(api.attack_drill_run)
    assert "_boss_only" in s2 and "_rate_limit(" in s2
