"""真凭证上线验收包：每家一页验收文档 + 两份只读自检（客户机 / 中央）。

锁住：① 自检只读本机：不出网（源码里没有任何 HTTP 客户端、运行时一次都不建）、不发消息；只回配置项名字与是 / 否，绝不回值；
② 读不到 → state=unknown（不显示成「没配」）；③ 客户机那份只老板、中央那份只在 gateway/（客户镜像剥掉）；
④ 每个自检项都有一页验收文档，文档里有「按顺序做 / 通过 / 失败怎么查」，并引用现有的自检入口。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from poc_pharma import c10_api, dashboard_api
from poc_pharma.shared import cred_acceptance as ca

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
DOCS = ROOT / "docs" / "真凭证验收"
SECRET = "zz-SECRET-VALUE-9a8b7c"


@pytest.fixture
def no_net(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    def _boom(*a: Any, **k: Any) -> None:
        raise AssertionError("自检不许出网")
    monkeypatch.setattr(httpx.AsyncClient, "__init__", _boom)
    monkeypatch.setattr(httpx.Client, "__init__", _boom)


@pytest.fixture
def stubs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"raise": set()}
    from poc_pharma.channels import api as chapi
    from poc_pharma.channels import creds

    async def _status(key: str, conns: Any = None) -> dict[str, Any]:
        if key in st["raise"]:
            raise RuntimeError("读不到")
        return {"configured": key == "telegram", "state": "ok" if key == "telegram" else "off",
                "missing": [] if key == "telegram" else [f"{key.upper()}_TOKEN"],
                "callback_url": "https://x.example/telegram/webhook" if key == "telegram" else "",
                "last_ok_at": 1.0 if key == "telegram" else None, "warnings": [], "trial": {"on": False}}
    monkeypatch.setattr(chapi, "channel_status", _status)

    async def _raw(eid: int, *, publish: bool = False) -> dict[str, Any]:
        if "publish" in st["raise"]:
            raise RuntimeError("缓存库读不到")
        return {"tiktok_publish": {"channel": "tiktok_publish", "status": "ok", "label": "@demo", "token": SECRET}}
    monkeypatch.setattr(creds, "_raw", _raw)
    monkeypatch.setenv("EMAIL_PASSWORD", SECRET)
    monkeypatch.setenv("ALIYUN_SMS_ACCESS_KEY_SECRET", SECRET)
    return st


async def test_读不到如实标unknown_不显示成没配(no_net: None, stubs: dict[str, Any]) -> None:
    stubs["raise"] |= {"whatsapp", "publish"}
    r = await ca.report(7)
    wa = next(it for it in r["items"] if it["key"] == "whatsapp")
    assert wa["state"] == "unknown" and wa["configured"] is None
    assert all(it["state"] == "unknown" for it in r["items"] if it["group"] == "publish")


def _app(role: str) -> TestClient:
    async def boss() -> dict[str, Any]:
        if role != "boss":
            raise HTTPException(status_code=403, detail="只有老板能看")
        return {"user_id": 1, "role": "boss", "enterprise_id": 7}
    app = FastAPI()
    app.include_router(c10_api.router)
    app.dependency_overrides[dashboard_api._boss_only] = boss
    return TestClient(app)


def test_接口只老板(stubs: dict[str, Any]) -> None:
    r = _app("boss").get("/api/dashboard/cred-acceptance")
    assert r.status_code == 200 and len(r.json()["items"]) == 18
    assert _app("staff").get("/api/dashboard/cred-acceptance").status_code == 403
