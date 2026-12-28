"""「中央网关组」修复锁。

S5 中央请求体上限 42MiB 没给 /channels/publish/media 开额度 → 几十 MB 成片一律 413（TikTok 默认全走中转=发不出去）；
   修=精确路径单独放到中转上限，客户机 / 中转路由 / 中间件三处同一个数；客户机超限报「文件过大」类别。
T1 中转清理会删别家正在上传的文件 → 修=先写 .part、登记后原子改名、清理不认 .part（1 小时没写入才算残骸）。
S4 中转可当公开文件托管 + 配额先读后登记有竞态 → 修=先占额度再收文件、同家同时在传 ≤2、查磁盘剩余、
   每个文件下载上限、有效期 2 小时、每家文件数 ≥40。
S6 公开回调 _signed_form / _json 先整段读进内存再比大小、中间件只看 content-length（分块传输绕过）
   → 修=边收边数超了立即停；中间件也边收边数。

全部走真实的中央 gateway app（含真实请求体中间件）或真实路由 + 假 Redis；零真网络、不碰线上。
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request

from poc_pharma.shared import body_limit
from poc_pharma.tests.unit.test_publish_meta_1018 import MP4

_MiB = 1024 * 1024
UP = "/channels/publish/media"


def _mp4(n: int) -> bytes:
    return MP4[:24] + b"\x00" * max(0, n - 24)


async def _zeros(total: int, chunk: int, seen: list[int] | None = None,
                 first: bytes = b"") -> AsyncIterator[bytes]:
    """按块产出 total 字节（同一个块对象反复给·不占内存）；seen 记下被拉走了几块。"""
    blk = b"\x00" * chunk
    sent = 0
    if first:
        if seen is not None:
            seen.append(1)
        yield first
        sent = len(first)
    while sent < total:
        n = min(chunk, total - sent)
        if seen is not None:
            seen.append(1)
        yield blk if n == chunk else blk[:n]
        sent += n


async def _up(c: httpx.AsyncClient, body: Any, *, tok: str = "tok-7", mime: str = "video/mp4",
              length: int | None = None) -> httpx.Response:
    h = {"x-lucia-mime": mime, "x-instance-token": tok}
    if length is not None:
        h["content-length"] = str(length)
    return await c.post(UP, content=body, headers=h)


def _relay(w: Any) -> Path:
    return Path(w.tmp) / "relay"


def _reg(w: Any, eid: int = 7) -> dict[str, str]:
    return dict(w.central_redis.h.get(f"mr:eid:{eid}", {}))


async def _hold(c: httpx.AsyncClient, n: int, *, tok: str = "tok-7"
                ) -> tuple[asyncio.Task[httpx.Response], asyncio.Event]:
    """开一个传到一半停住的上传（已占额度、.part 在写）→ (任务, 放行开关)。"""
    started, gate = asyncio.Event(), asyncio.Event()
    body = _mp4(n)

    async def gen() -> AsyncIterator[bytes]:
        yield body[:32]
        started.set()
        await gate.wait()
        yield body[32:]

    task = asyncio.create_task(_up(c, gen(), tok=tok, length=n))
    await asyncio.wait_for(started.wait(), 5)
    return task, gate


def _small_app() -> tuple[FastAPI, list[int]]:
    app = FastAPI()
    got: list[int] = []

    @app.post("/model")
    async def model(body: dict[str, Any]) -> dict[str, Any]:
        return {"n": len(body)}

    @app.post("/swallow")
    async def swallow(request: Request) -> dict[str, Any]:
        try:
            raw = await request.body()
        except Exception:  # noqa: BLE001 - 模拟端点自己吞异常
            return {"swallowed": True}
        return {"n": len(raw)}

    @app.post("/{p:path}")
    async def anyp(p: str, request: Request) -> dict[str, Any]:
        raw = await request.body()
        got.append(len(raw))
        return {"n": len(raw)}

    body_limit.add_body_limit(app, default_bytes=1000, upload_bytes=5000, upload_prefixes=("/up",),
                              exact_paths={"/x": 3000})
    return app, got


async def test_S6_中间件_分块传输也边收边数_超了413() -> None:
    app, _got = _small_app()
    seen: list[int] = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        big = await c.post("/plain", content=_zeros(50_000, 500, seen))
        ok = await c.post("/plain", content=_zeros(900, 300))
        model = await c.post("/model", content=_zeros(50_000, 500),
                             headers={"content-type": "application/json"})
        sw = await c.post("/swallow", content=_zeros(50_000, 500))
    assert big.status_code == 413 and len(seen) <= 3
    assert ok.status_code == 200 and ok.json() == {"n": 900}
    assert model.status_code == 413, "Pydantic 解析请求体时超限也回 413（不是 400）"
    assert sw.status_code == 200 and sw.json() == {"swallowed": True}, "端点吞了异常也不会再往内存里读"


async def test_S6_中间件_精确路径只管这一条_前缀额度照旧() -> None:
    app, _ = _small_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        x_ok = await c.post("/x", content=b"a" * 2500)
        x_sub = await c.post("/x/sub", content=b"a" * 2500)
        up = await c.post("/up/a", content=b"a" * 4000)
        plain = await c.post("/plain", content=b"a" * 1001)
    assert x_ok.status_code == 200 and x_sub.status_code == 413
    assert up.status_code == 200 and plain.status_code == 413
