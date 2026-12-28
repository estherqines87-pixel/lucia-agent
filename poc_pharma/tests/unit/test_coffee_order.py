"""给客户点咖啡 安全闸 + 演示/真实双 provider 测试。

默认演示模式(无 token、不真扣钱) → 现在就能跑通流程；配齐 FF+token → 走真实(_mcp 全 mock 不联网)。
下单类两模式都走"人点头 confirm + 金额上限"闸；token 绝不进返回体。
"""
from __future__ import annotations

import pytest

from poc_pharma.agents.client.capabilities import coffee_order as co


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("FF_COFFEE_LIVE", "LUCKIN_MCP_TOKEN", "COFFEE_MAX_CNY"):
        monkeypatch.delenv(k, raising=False)
    yield


# ── 默认 = 演示模式（无配置，现在就能玩）──
async def test_默认演示模式_工具清单():
    r = await co.coffee_tools()
    assert r["mode"] == "mock" and "演示" in r["reply"]


async def test_演示_搜门店_出模拟数据():
    r = await co.coffee_call("search_stores", {"keyword": "成都"})
    assert r["mode"] == "mock" and r["result"]["stores"]


async def test_演示_预览_按菜单算应付():
    r = await co.coffee_call("preview_order", {"items": [{"product_id": "P1", "qty": 2}]})
    assert r["result"]["amount"] == 36  # 生椰拿铁 18 ×2


async def test_下单类_无confirm_拦下等人点头():
    r = await co.coffee_call("create_order", {"items": [{"product_id": "P1", "qty": 1}]}, confirm=False)
    assert r.get("need_confirm") is True and "确认" in r["reply"]


async def test_演示_确认下单_出模拟单未扣钱():
    r = await co.coffee_call("create_order", {"items": [{"product_id": "P1", "qty": 1}]}, confirm=True)
    assert r["mode"] == "mock" and "演示" in r["reply"]
    assert r["result"]["order_id"].startswith("MOCK")


async def test_下单_超金额上限_拦截(monkeypatch):
    monkeypatch.setenv("COFFEE_MAX_CNY", "20")
    r = await co.coffee_call("create_order", {"amount": 88}, confirm=True)
    assert "超过单笔上限" in r["error"]


# ── 配齐 FF+token = 真实模式（_mcp mock，不联网）──
async def test_真实模式_只读_走真实服务(monkeypatch):
    monkeypatch.setenv("FF_COFFEE_LIVE", "1")
    monkeypatch.setenv("LUCKIN_MCP_TOKEN", "tok_test")

    async def _fake_mcp(method, params):
        return {"result": {"echo": params.get("name"), "stores": ["XX路店"]}}

    monkeypatch.setattr(co, "_mcp", _fake_mcp)
    r = await co.coffee_call("searchStores", {"keyword": "成都"})
    assert r["mode"] == "real" and r["result"]["stores"] == ["XX路店"]


async def test_真实模式_工具清单_从服务发现(monkeypatch):
    monkeypatch.setenv("FF_COFFEE_LIVE", "1")
    monkeypatch.setenv("LUCKIN_MCP_TOKEN", "tok_test")

    async def _fake_mcp(method, params):
        return {"result": {"tools": ["searchStores", "createOrder"]}}

    monkeypatch.setattr(co, "_mcp", _fake_mcp)
    r = await co.coffee_tools()
    assert r["mode"] == "real"


# ── 单元 + 安全 ──
def test_工具分类与金额提取():
    assert co._is_money_tool("createOrder") is True
    assert co._is_money_tool("submitOrder") is True
    assert co._is_money_tool("searchStores") is False
    assert co._is_money_tool("queryOrderStatus") is False
    assert co._extract_amount({"应付金额": "28.5"}) == 28.5
    assert co._extract_amount({"qty": 2}) is None


async def test_token绝不进返回体(monkeypatch):
    monkeypatch.setenv("FF_COFFEE_LIVE", "1")
    monkeypatch.setenv("LUCKIN_MCP_TOKEN", "SECRET_TOK_XYZ")
    r = await co.coffee_call("createOrder", {"amount": 9}, confirm=False)  # need_confirm，不触网
    assert "SECRET_TOK_XYZ" not in str(r)
