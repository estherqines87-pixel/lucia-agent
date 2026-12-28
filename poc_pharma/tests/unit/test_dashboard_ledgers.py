"""台账直达链接端点（2.0 台账中心「打开=秒开飞书」，不绕 LLM 要链接）。"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import dashboard_api
from poc_pharma.feishu import ledger_links


def _client(monkeypatch) -> TestClient:
    async def fake_user() -> dict:
        return {"user_id": 1, "role": "boss", "account": "a@b.c"}

    app = FastAPI()
    app.include_router(dashboard_api.router)
    app.dependency_overrides[dashboard_api.current_user] = fake_user
    return TestClient(app)


def test_ledgers_with_urls(monkeypatch) -> None:
    """已接飞书：named 只含有链接的台账；specials 挂 base 级链接。"""
    monkeypatch.setattr(ledger_links, "all_links", lambda: [
        {"name": "合同台账", "url": "https://f.example/t1"},
        {"name": "报价表", "url": ""},   # 无链接的不进 named（绝不给空链诱发假链）
    ])
    from poc_pharma.feishu import workspace as _ws
    monkeypatch.setattr(_ws, "ledger_base_url", lambda: "https://f.example/base")
    r = _client(monkeypatch).get("/api/dashboard/ledgers")
    assert r.status_code == 200
    d = r.json()
    assert d["ledgers"] == [{"name": "合同台账", "url": "https://f.example/t1"}]
    assert d["base"] == "https://f.example/base"
    assert {"name": "项目进度台账", "url": "https://f.example/base"} in d["specials"]


def test_ledgers_unconfigured_honest_empty(monkeypatch) -> None:
    """未接飞书：全空如实返回（前端引导配置助手），specials 不带空链。"""
    monkeypatch.setattr(ledger_links, "all_links", lambda: [{"name": "合同台账", "url": ""}])
    from poc_pharma.feishu import workspace as _ws
    monkeypatch.setattr(_ws, "ledger_base_url", lambda: "")
    d = _client(monkeypatch).get("/api/dashboard/ledgers").json()
    assert d == {"ledgers": [], "specials": [], "base": ""}


def test_ledgers_failure_no_500(monkeypatch) -> None:
    """链接层抛异常 → 200 空态，绝不 500 卡台账中心。"""
    def boom() -> list:
        raise RuntimeError("redis down")

    monkeypatch.setattr(ledger_links, "all_links", boom)
    r = _client(monkeypatch).get("/api/dashboard/ledgers")
    assert r.status_code == 200
    assert r.json()["ledgers"] == []


def test_all_links_shape() -> None:
    """ledger_links.all_links：覆盖全部登记名、字段齐全。"""
    items = ledger_links.all_links()
    assert {it["name"] for it in items} == set(ledger_links._NAME_SLUG)
    assert all("url" in it for it in items)
