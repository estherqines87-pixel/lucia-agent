# ruff: noqa: N802
"""公网飞书入口形状闸（巡检模糊测试抓到：非对象 JSON → 500）。"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient


@pytest.mark.parametrize("payload", [b"[]", b"[1,2]", b'"x"', b"123", b"null",
                                     b'{"header": [1], "event": {}}', b'{"header": {}, "event": "x"}'])
async def test_非对象或坏形状_拒绝而不是500(payload: bytes) -> None:
    from poc_pharma.main import app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/webhook", content=payload, headers={"Content-Type": "application/json"})
    assert r.status_code == 200
    assert r.json() == {"code": 1, "msg": "bad json"}
