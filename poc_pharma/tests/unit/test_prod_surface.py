"""上线公网暴露面收口测试：生产关 /docs，/metrics 拒公网。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from poc_pharma import main as m
from poc_pharma.shared.observability import install_observability


async def _get(app, path, headers=None):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        return await ac.get(path, headers=headers or {})


async def test_生产模式_API文档全关():
    if not m._IS_PROD:
        pytest.skip("APP_ENV=dev：本地调试允许 /docs")
    for path in ("/docs", "/redoc", "/openapi.json"):
        resp = await _get(m.app, path)
        assert resp.status_code == 404, f"{path} 在生产仍暴露"


async def test_metrics_拒绝隧道公网请求_放行内网():
    app = FastAPI()
    install_observability(app, "t")
    # 经 cloudflared 来的公网请求带 cf-connecting-ip → 403
    pub = await _get(app, "/metrics", headers={"cf-connecting-ip": "1.2.3.4"})
    assert pub.status_code == 403
    # 内网 Prometheus 直连无该头 → 200 且是 prometheus 文本
    internal = await _get(app, "/metrics")
    assert internal.status_code == 200
    assert "pharma" in internal.text or "# HELP" in internal.text
