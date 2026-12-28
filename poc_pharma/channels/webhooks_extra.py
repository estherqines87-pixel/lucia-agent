"""新增通道的回调路由 + 后台循环（main.py 只挂一行路由、起一个循环）。

未配齐凭证 / 企业总开关关着 → 404（同企业微信 / 海外四通道「通道不存在」口径）。验签后立即应答、处理丢后台
（router.dispatch·同一会话串行）。回调不进 OpenAPI（前端用不到）。
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from poc_pharma.channels import base, dingtalk, line, meta, slack, teams, zalo
from poc_pharma.channels import router as chrouter

router = APIRouter()


@router.post("/dingtalk/webhook", include_in_schema=False)
async def dingtalk_webhook(request: Request) -> JSONResponse:
    """钉钉机器人 HTTP 回调模式（备选·默认 Stream 模式不走这里）：timestamp + sign 验签 → 后台处理 → 立即 200。"""
    ad = chrouter.adapter("dingtalk")
    if ad is None or not ad.configured() or dingtalk.transport() != "http":
        return JSONResponse({"detail": "not configured"}, status_code=404)
    if not dingtalk.verify_sign(request.headers.get("timestamp", ""), request.headers.get("sign", "")):
        base.bump("dingtalk", "verify_fail")
        return JSONResponse({"detail": "bad sign"}, status_code=403)
    payload = meta.parse_body(await request.body())
    if payload is None:
        return JSONResponse({"detail": "bad request"}, status_code=400)
    for m in ad.parse(payload):
        chrouter.dispatch(m)
    return JSONResponse({})


_TASKS: set[asyncio.Task[Any]] = set()


def _bg(coro: Any) -> None:
    """处理丢后台（持引用防 GC）：回调立即应答。"""
    try:
        t = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        return
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)


async def _dispatch_all(key: str, payload: dict[str, Any], before: Any = None) -> None:
    if before is not None:
        try:
            await before()
        except Exception:  # noqa: BLE001 - 取机器人自己的编号失败不影响处理
            pass
    ad = chrouter.adapter(key)
    if ad is None:
        return
    for m in ad.parse(payload):
        chrouter.dispatch(m)


def _off(key: str) -> JSONResponse | None:
    ad = chrouter.adapter(key)
    if ad is None or not ad.configured():
        return JSONResponse({"detail": "not configured"}, status_code=404)
    return None


@router.post("/line/webhook", include_in_schema=False)
async def line_webhook(request: Request) -> JSONResponse:
    """LINE：x-line-signature 验签 → 后台处理 → 立即 200。"""
    if (off := _off("line")) is not None:
        return off
    raw = await request.body()
    if not line.verify(raw, request.headers.get("x-line-signature", "")):
        base.bump("line", "verify_fail")
        return JSONResponse({"detail": "bad signature"}, status_code=403)
    payload = meta.parse_body(raw)
    if payload is None:
        return JSONResponse({"detail": "bad request"}, status_code=400)
    _bg(_dispatch_all("line", payload, line.ensure_me))
    return JSONResponse({})


@router.post("/slack/events", include_in_schema=False)
async def slack_events(request: Request) -> JSONResponse:
    """Slack Events API：签名 + 时间戳验证 → url_verification 回 challenge / 事件后台处理 → 立即 200。"""
    if (off := _off("slack")) is not None:
        return off
    raw = await request.body()
    if not slack.verify(raw, request.headers.get("x-slack-request-timestamp", ""),
                        request.headers.get("x-slack-signature", "")):
        base.bump("slack", "verify_fail")
        return JSONResponse({"detail": "bad signature"}, status_code=403)
    payload = meta.parse_body(raw)
    if payload is None:
        return JSONResponse({"detail": "bad request"}, status_code=400)
    if payload.get("type") == "url_verification":
        return JSONResponse({"challenge": str(payload.get("challenge") or "")[:200]})
    _bg(_dispatch_all("slack", payload, slack.ensure_me))
    return JSONResponse({})


@router.post("/zalo/webhook", include_in_schema=False)
async def zalo_webhook(request: Request) -> JSONResponse:
    """Zalo OA：X-ZEvent-Signature 验签 → 后台处理 → 立即 200。"""
    if (off := _off("zalo")) is not None:
        return off
    raw = await request.body()
    if not zalo.verify(raw, request.headers.get("x-zevent-signature", "")):
        base.bump("zalo", "verify_fail")
        return JSONResponse({"detail": "bad signature"}, status_code=403)
    payload = meta.parse_body(raw)
    if payload is None:
        return JSONResponse({"detail": "bad request"}, status_code=400)
    _bg(_dispatch_all("zalo", payload))
    return JSONResponse({})


@router.post("/teams/messages", include_in_schema=False)
async def teams_messages(request: Request) -> JSONResponse:
    """Teams（Bot Framework）：JWT 验证（签名 + 签发方 + 受众 + 有效期 + serviceUrl 一致）→ 后台处理 → 立即 200。"""
    if (off := _off("teams")) is not None:
        return off
    payload = meta.parse_body(await request.body())
    if payload is None:
        return JSONResponse({"detail": "bad request"}, status_code=400)
    if not await teams.verify_request(request.headers.get("authorization", ""), payload):
        base.bump("teams", "verify_fail")
        return JSONResponse({"detail": "unauthorized"}, status_code=403)
    _bg(_dispatch_all("teams", payload))
    return JSONResponse({})


async def background_loop() -> None:
    """main 生命周期：钉钉 Stream 长连接 + 邮件收信（没配齐时只定时看一眼·不碰网络）。"""
    from poc_pharma.channels import email_api
    from poc_pharma.shared import ecom_orders
    tasks: list[asyncio.Task[Any]] = [asyncio.create_task(dingtalk.stream_loop(chrouter.dispatch)),
                                      asyncio.create_task(email_api.background_loop()),
                                      asyncio.create_task(ecom_orders.background_loop()),
                                      # 电商买家 / 对账对方户名满保存期清空（每 6 小时一轮）
                                      asyncio.create_task(ecom_orders.pii_prune_loop())]
    try:
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
