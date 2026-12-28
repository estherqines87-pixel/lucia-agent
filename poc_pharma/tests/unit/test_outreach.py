"""Iris 定时营销外呼测试：挑客户/价格红线无价/渠道 A 真发·B·C 留接口/fail-open。"""
from __future__ import annotations

import re

import pytest

from poc_pharma.agents.client.capabilities import outreach as o

_ROWS = [
    {"customer_name": "示例连锁药店B", "loyalty": "VIP"},
    {"customer_name": "新芽药房", "loyalty": "新客"},
    {"customer_name": "老友大药房", "loyalty": "老客"},
    {"customer_name": "断联堂", "loyalty": "流失"},
]
_PRICE = re.compile(r"[¥￥]\s*\d|\d+(\.\d+)?\s*元")


@pytest.fixture(autouse=True)
def _mock_loyalty(monkeypatch):
    async def _fake_list(limit: int = 200):
        return list(_ROWS)
    monkeypatch.setattr("poc_pharma.db.customer_loyalty.list_by_loyalty", _fake_list)


async def test_plan_filters_targets_and_scripts():
    plan = await o.build_outreach_plan(kind="团购")
    names = {p["customer"] for p in plan}
    assert names == {"示例连锁药店B", "老友大药房", "断联堂"}   # VIP/老客/流失，排除新客
    assert all(p["script"] for p in plan)


async def test_plan_scripts_carry_no_price():
    """价格红线结构性：营销话术绝不含价格（团购价让销售去谈·不在外呼里出价）。"""
    for kind in ("团购", "活动", "回访"):
        plan = await o.build_outreach_plan(kind=kind)
        for p in plan:
            assert not _PRICE.search(p["script"]), (kind, p["script"])


async def test_channel_a_feishu_sales_sends(monkeypatch):
    sent = {}

    async def _spy(text):
        sent["text"] = text
        return True
    monkeypatch.setattr(o, "_send_feishu", _spy)
    r = await o.run_outreach(kind="团购", channel="feishu_sales")
    assert r["channel"] == "feishu_sales" and r["dispatched"] is True and r["count"] == 3
    assert "示例连锁药店B" in sent["text"] and "团购" in sent["text"]


async def test_channel_b_sms_stub():
    r = await o.run_outreach(kind="活动", channel="sms")
    assert r["channel"] == "sms" and r["dispatched"] is False and "筹备" in r["note"]
    assert not any(w in r["note"] for w in ("API", "token", "2.0", "scope"))   # 去术语(#6)


async def test_channel_c_phone_stub():
    r = await o.run_outreach(kind="回访", channel="phone")
    assert r["channel"] == "phone" and r["dispatched"] is False and "筹备" in r["note"]
    assert not any(w in r["note"] for w in ("API", "token", "2.0", "scope"))


async def test_fail_open_when_loyalty_errors(monkeypatch):
    async def _boom(limit: int = 200):
        raise RuntimeError("db down")
    monkeypatch.setattr("poc_pharma.db.customer_loyalty.list_by_loyalty", _boom)
    r = await o.run_outreach(kind="回访", channel="feishu_sales")   # 不抛
    assert r["count"] == 0 and r["dispatched"] is False
