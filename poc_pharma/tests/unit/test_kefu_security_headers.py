# ruff: noqa: N802
"""对外客服 kefu. 安全响应头（巡检 S2 抓到零安全头）。"""
from __future__ import annotations

from httpx import ASGITransport, AsyncClient


async def _get(path: str = "/health", headers: dict | None = None):
    from poc_pharma.agents.concierge.service import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return await c.get(path, headers=headers or {})


async def test_默认_禁止被嵌入_有基础安全头(monkeypatch) -> None:
    monkeypatch.delenv("KEFU_FRAME_ANCESTORS", raising=False)
    r = await _get(headers={"x-forwarded-proto": "https"})
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert r.headers["strict-transport-security"].startswith("max-age=")
    assert r.headers["server"] == "qk"


async def test_配了客户官网_放行该来源嵌入(monkeypatch) -> None:
    monkeypatch.setenv("KEFU_FRAME_ANCESTORS", "https://shop.example.com")
    r = await _get()
    assert "x-frame-options" not in r.headers
    assert "frame-ancestors https://shop.example.com;" in r.headers["content-security-policy"]
    assert "strict-transport-security" not in r.headers   # http 请求不打 HSTS
