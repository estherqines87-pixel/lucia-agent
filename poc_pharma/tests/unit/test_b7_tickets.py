"""工单：提交 → 服务方回复 → 客户回复重开 → 确认解决关闭 / 可见范围（提交人看自己的·老板看全公司）/意见反馈转内部跟进单（
客户侧看不到）/ 每企业每天上限 / 告警定级固定普通 / 客户侧接口只发白名单 / 迁移中央专用。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


FP_A, FP_B = "a" * 16, "b" * 16


async def test_客户侧接口_按角色定范围_只发白名单(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import support_api
    from poc_pharma.shared import commerce_client as cc
    sent: list = []

    async def fake_call(method: str, path: str, **kw: Any) -> tuple[int, Any]:
        sent.append((method, path, kw.get("json"), kw.get("params")))
        return 200, {"tickets": [], "ok": True, "ref": "T1"}

    async def no(*a: Any) -> bool:
        return False
    monkeypatch.setattr(cc, "relays", lambda: True)
    monkeypatch.setattr(cc, "call", fake_call)
    monkeypatch.setattr(support_api, "_person_over", no)
    monkeypatch.setattr(support_api, "enabled_for", lambda eid: True)
    boss = {"enterprise_id": 5, "user_id": 1, "role": "boss", "account": "13800000000"}
    emp = {"enterprise_id": 5, "user_id": 2, "role": "sales", "account": "13900000000"}
    assert (await support_api.ticket_list(boss))["scope"] == "all"
    assert (await support_api.ticket_list(emp))["scope"] == "mine"
    assert sent[1][3]["scope"] == "mine" and sent[1][3]["fp"] == cc.op_fingerprint(5, 2)
    await support_api.ticket_create(support_api.TicketBody(title="t", text="x", category="problem"), emp)
    j = sent[-1][2]
    assert set(j) == {"title", "category", "text", "priority", "fp"} and "13900000000" not in str(j)


async def test_客户侧接口_关了开关403_每人每天上限(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import support_api
    monkeypatch.setattr(support_api, "enabled_for", lambda eid: False)
    with pytest.raises(HTTPException) as ei:
        await support_api.ticket_list({"enterprise_id": 5, "user_id": 1, "role": "boss"})
    assert ei.value.status_code == 403

    async def yes(*a: Any) -> bool:
        return True
    monkeypatch.setattr(support_api, "enabled_for", lambda eid: True)
    monkeypatch.setattr(support_api, "_person_over", yes)
    with pytest.raises(HTTPException) as ei:
        await support_api.ticket_create(support_api.TicketBody(title="t", text="x"), {"enterprise_id": 5, "user_id": 1})
    assert ei.value.status_code == 429
