"""常态Agent 独立微服务（容器化）——第 7 个 Agent 从"进程内模块"升级成独立容器。

定位不变：隐形常驻「设备代理」（客户不可见），干开箱/运维杂活（知识库检索分类、飞书接入、将来自愈/更新）。
容器化只改「跑在哪」——从别的进程里被调，变成自己一个加固容器（no-new-privileges/cap_drop/read_only/非root），
被 dashboard/onboarding 经 HTTP 调用（`constant_agent.dispatch` 有进程内兜底=URL 没配/容器没起就本地跑·零回归）。

能力实现仍在 `shared/constant_agent.py`（单一真相）；本服务只是把它的 run_task/identity/capabilities 挂上 HTTP。
软停门：实例被远程停用/欠费→不干活（和别的 Agent 一致）。价格红线/权限正交（本 Agent 不碰价格/工具权限）。
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from poc_pharma.shared import constant_agent


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    import asyncio as _aio

    from poc_pharma.shared.observability import init_sentry, setup_logging
    setup_logging()
    init_sentry()

    # 软停门同步（和别的 Agent 一致：被远程停用/欠费→不干活）。自建轻循环（不走 service_base）。
    async def _gate_refresh_loop() -> None:
        from poc_pharma.shared import instance_gate
        while True:
            try:
                await instance_gate.refresh()
            except Exception as e:  # noqa: BLE001
                print(f"[Constant] 软停门刷新异常(忽略): {type(e).__name__}")
            await _aio.sleep(60)

    _gate_task = _aio.create_task(_gate_refresh_loop())


    print("[Constant] 常态Agent（设备代理）就绪")
    yield
    _gate_task.cancel()


app = FastAPI(title="设备代理", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "service": "constant"}


@app.get("/ready")
async def ready() -> dict[str, Any]:
    return {"status": "ready", "service": "constant"}


class TaskRequest(BaseModel):
    name: str = Field(max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


@app.middleware("http")
async def _internal_token_guard(request: Request, call_next):  # type: ignore[no-untyped-def]
    """run_task 要带内部服务令牌（main 经 constant_agent.dispatch 调用时自动带）；只看请求头。"""
    if request.method == "POST" and request.url.path.startswith("/run_task"):
        from poc_pharma.shared import internal_auth
        if not await internal_auth.check(request.headers):
            return JSONResponse({"detail": "forbidden"}, status_code=403)
    return await call_next(request)


@app.post("/run_task")
async def run_task(req: TaskRequest) -> JSONResponse:
    """领一件任务执行。软停时拒活（返回 ok=False·让调用方兜底/回退本地）。"""
    from poc_pharma.shared import instance_gate
    if not instance_gate.is_active():
        return JSONResponse({"ok": False, "capability": req.name, "error": "实例已停用/欠费"})
    return JSONResponse(await constant_agent.run_task(req.name, req.params))


@app.get("/identity")
async def identity() -> JSONResponse:
    return JSONResponse(await constant_agent.identity())


@app.get("/capabilities")
async def capabilities() -> JSONResponse:
    return JSONResponse({"capabilities": constant_agent.capabilities()})
