"""云端识别先估成本：调 的 cost_estimate（替身）、估不出如实说、只老板能看、界面在开关下面。"""
from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import vision_cost as vc


@pytest.fixture()
def stub(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """shared/cost_estimate 替身（本批不实现它）。"""
    st: dict[str, Any] = {"calls": [], "ret": {"points_low": 300, "points_high": 800, "basis": "按近 30 天 42 份资料估", "known": True}}
    mod = types.ModuleType("poc_pharma.shared.cost_estimate")

    def estimate_monthly_points(feature: str, *, enterprise_id: int, params: dict[str, Any] | None = None) -> dict[str, Any]:
        st["calls"].append((feature, enterprise_id, params))
        if isinstance(st["ret"], Exception):
            raise st["ret"]
        return st["ret"]

    mod.estimate_monthly_points = estimate_monthly_points  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.cost_estimate", mod)
    import poc_pharma.shared as pkg
    monkeypatch.setattr(pkg, "cost_estimate", mod, raising=False)

    async def _vol(eid: Any, days: int = 30) -> dict[str, int]:
        return {"docs": 42, "bytes": 1_000_000, "days": 30}

    monkeypatch.setattr(vc, "recent_volume", _vol)
    return st


async def test_按批4接口估_带上近30天资料量(stub: dict[str, Any]) -> None:
    r = await vc.estimate(7)
    assert r["known"] and (r["points_low"], r["points_high"]) == (300, 800) and r["volume"]["docs"] == 42
    assert stub["calls"] == [("kb_vision_cloud", 7, {"docs": 42, "bytes": 1_000_000, "days": 30})]


async def test_估不出_出错_乱数_都如实说估不出(stub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    stub["ret"] = {"points_low": 0, "points_high": 0, "basis": "", "known": False}
    assert (await vc.estimate(7))["known"] is False
    stub["ret"] = RuntimeError("x")
    assert (await vc.estimate(7))["known"] is False
    stub["ret"] = {"points_low": 900, "points_high": 100, "known": True}
    assert (await vc.estimate(7))["known"] is False
    monkeypatch.delitem(sys.modules, "poc_pharma.shared.cost_estimate")
    import poc_pharma.shared as pkg
    monkeypatch.delattr(pkg, "cost_estimate", raising=False)
    r = await vc.estimate(7)
    assert r["known"] is False and r["basis"] == vc.UNKNOWN["basis"]


def test_接口只老板(stub: dict[str, Any]) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import poc_pharma.doc_api as api
    from poc_pharma.dashboard_api import current_user
    who: dict[str, Any] = {"role": "manager"}

    async def _u() -> dict[str, Any]:
        return {"user_id": 1, "enterprise_id": 2, **who}

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[current_user] = _u
    c = TestClient(app)
    assert c.get("/api/dashboard/kb/vision-cloud-estimate").status_code == 403
    who["role"] = "boss"
    r = c.get("/api/dashboard/kb/vision-cloud-estimate")
    assert r.status_code == 200 and r.json()["points_high"] == 800


def test_界面_资料云端看图开关下面一行_只老板_只积分口径() -> None:
    src = (Path(__file__).resolve().parents[3] / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    assert '{fk === "FF_KB_VISION" && !demo && myRole === "boss" && <CloudVisionEstimate color={T.ink3} />}' in src
    comp = (Path(__file__).resolve().parents[3] / "frontend/src/CloudVisionEstimate.tsx").read_text(encoding="utf-8")
    shown = "".join(__import__("re").findall(r'"([^"]*[\u4e00-\u9fff][^"]*)"', comp))
    for bad in ("token", "USD", "美元", "模型", "tokens"):
        assert bad not in shown, bad
