"""群发预演。

锁住：① 挑 3 个真实客户、尽量每种身份一个；② 营销外呼用 Iris 同一套话术与挑人规则、如实说「实际是发到销售群」；③ 自写文字按占位填；
④ 每份过价格红线（受管制品名 + 价格 → 抹价且标「会被拦」）+ 发布安全闸（绝对化用语会被拦）；⑤ 不调审查员（review=False·不扣积分）；⑥ 只老板。"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma.shared import broadcast_preview as bp

ROWS = [{"customer_id": "C1", "customer_name": "华康连锁", "contact_person": "王经理", "province": "华东", "tier": "A", "loyalty": "VIP"},
        {"customer_id": "C2", "customer_name": "健安商贸", "contact_person": "李总", "province": "华南", "tier": "B", "loyalty": "VIP"},
        {"customer_id": "C3", "customer_name": "康宁药房", "contact_person": "赵店长", "province": "华北", "tier": "B", "loyalty": "老客"},
        {"customer_id": "C4", "customer_name": "新开店", "contact_person": "", "province": "西南", "tier": "C", "loyalty": "新客"},
        {"customer_id": "C5", "customer_name": "久未下单", "contact_person": "孙", "province": "东北", "tier": "C", "loyalty": "流失"}]


@pytest.fixture(autouse=True)
def _world(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    async def _custs(eid: Any) -> list[dict[str, Any]]:
        return [dict(r) for r in ROWS]
    monkeypatch.setattr(bp, "_customers", _custs)

    async def _names() -> list[str]:
        return ["演示受管制品"]
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _names)
    calls: list[dict[str, Any]] = []
    from poc_pharma.shared import publish_guard
    orig = publish_guard.check

    async def _check(texts: dict[str, str], *a: Any, **k: Any) -> dict[str, Any]:
        calls.append(k)
        return await orig(texts, *a, **k)
    monkeypatch.setattr(publish_guard, "check", _check)
    return calls


async def test_外呼_每种身份一个_新客不打扰_如实说发到销售群(_world: list[dict[str, Any]]) -> None:
    r = await bp.preview(1, "回访")
    assert [s["loyalty"] for s in r["samples"]] == ["VIP", "老客", "流失"]
    assert r["total_recipients"] == 4 and "销售群" in r["note"]
    from poc_pharma.agents.client.capabilities import outreach
    assert r["samples"][0]["text"] == outreach._SCRIPTS["回访"]["VIP"]
    assert all(k.get("review") is False for k in _world)            # 不请审查员 = 不扣积分


async def test_自写文字按占位填() -> None:
    r = await bp.preview(1, "custom", "{客户名}的{联系人}您好，{省份}区新品到了")
    assert r["samples"][0]["text"] == "华康连锁的王经理您好，华东区新品到了" and r["total_recipients"] == 5
    assert all(s["ok"] for s in r["samples"])


async def test_价格红线_受管制品带价_抹价且会被拦() -> None:
    r = await bp.preview(1, "custom", "{客户名}您好，演示受管制品 本周特价 ¥30.00 元")
    s = r["samples"][0]
    assert "30" not in s["text"] and s["changed"] is True and s["ok"] is False and r["blocked_any"]
    assert any("受管制" in b["label"] for b in s["blocked"])
    assert all("30.00" not in b["snippet"] for b in s["blocked"])


async def test_绝对化用语_会被拦() -> None:
    r = await bp.preview(1, "custom", "{客户名}您好，我们的产品全网第一、绝对有效")
    assert not r["samples"][0]["ok"]


async def test_拒绝情形() -> None:
    for kind, tpl in (("推销", ""), ("custom", ""), ("custom", "x" * 2001)):
        with pytest.raises(bp.PreviewError):
            await bp.preview(1, kind, tpl)


def test_接口只老板_有总开关() -> None:
    from poc_pharma import preview_api
    src = inspect.getsource(preview_api.preview_broadcast)
    assert "_boss_only" in src and "isolation_center.require(user)" in src
