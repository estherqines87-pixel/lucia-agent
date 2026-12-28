"""多机器人分发器测试：app_id→Agent 路由、未知兜底 Nova、(app_id,message_id) 去重。"""

from __future__ import annotations

import pytest

import poc_pharma.main as m


def test_build_routes_registers_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FEISHU_SALES_APP_ID", "cli_sales_test")
    monkeypatch.setenv("FEISHU_SALES_APP_SECRET", "sec")
    monkeypatch.setenv("SALES_URL", "http://sales:8000/ask")
    routes = m._build_agent_routes()
    assert "cli_sales_test" in routes
    assert routes["cli_sales_test"]["name"] == "sales"
    assert routes["cli_sales_test"]["url"] == "http://sales:8000/ask"


def test_build_routes_skips_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    """未填凭证的 Agent 不注册（优雅降级到兜底 Nova）。"""
    for var in ("FEISHU_CLIENT_APP_ID", "FEISHU_CLIENT_APP_SECRET"):
        monkeypatch.delenv(var, raising=False)
    routes = m._build_agent_routes()
    assert not any(v["name"] == "client" for v in routes.values())


def test_route_for_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "_AGENT_ROUTES", {"cli_x": {"name": "sales", "url": "u", "client": object()}})
    assert m._route_for("cli_x")["name"] == "sales"


def test_route_for_unknown_falls_back_to_orchestrator(monkeypatch: pytest.MonkeyPatch) -> None:
    """未知/未注册 app_id → 兜底 Nova （有输出过滤=价格红线安全）。"""
    monkeypatch.setattr(m, "_AGENT_ROUTES", {})
    r = m._route_for("cli_unknown")
    assert r["name"] == "orchestrator-fallback"
    assert r["url"] == m.ORCHESTRATOR_URL


def test_route_for_empty_app_id_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "_AGENT_ROUTES", {})
    assert m._route_for("")["name"] == "orchestrator-fallback"


async def test_dedup_keyed_by_app_id_and_message_id() -> None:
    """同 message_id 不同 app_id（群里多 bot 各收一份）→ 不能当重复丢弃。"""
    m._processed_event_ids.clear()
    assert await m._already_processed("appA:msg1") is False   # 首次
    assert await m._already_processed("appA:msg1") is True    # 同 app 同消息 → 重复
    assert await m._already_processed("appB:msg1") is False    # 同消息不同 app → 不算重复
    m._processed_event_ids.clear()
