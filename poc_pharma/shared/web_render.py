"""隔离浏览器渲染（只在 kbvision 隔离容器里运行）。

为什么单独成模块、单独成容器：纯 canvas/JS 动画简历要**跑脚本**才画得出来，而候选人脚本是
外部不可信代码。主服务持有数据库口令/授权令牌，绝不在那里起浏览器——本模块只在 kbvision 容器
（不读 .env·只读根·去全部权限·非 root·内部网络不出网）里被调用；进程环境里没有
`LUCIA_RENDER_SANDBOX=1` 就拒绝启动浏览器（主服务里调用会直接报错，回归锁钉死）。

纵深防护（容器之外再加一层）：
- DNS 全部指向不存在 + 死代理兜住所有漏网连接（含本机回环）+ WebRTC 禁 UDP + WebSocket 全拦；
- 离线模式只回放交来的文件；链接模式每个请求回调主服务代取（主服务逐个 SSRF 校验）；
- 浏览器进程只拿最小环境变量；V8 关 JIT；禁下载/弹窗/对话框/Service Worker；硬超时；一次一个浏览器。
"""
from __future__ import annotations

import asyncio
import base64
import os
from typing import Any

_SHOT_TIMES = tuple(float(x) for x in os.getenv("RESUME_WEB_SHOT_TIMES", "0.5,2,4").split(",") if x.strip())
_SHOT_MAX = int(os.getenv("RESUME_WEB_SHOT_MAX", "8"))
_VIEW_W, _VIEW_H = 1280, 900
_SHOT_TIMEOUT = float(os.getenv("RESUME_WEB_SHOT_TIMEOUT", "25"))
_LINK_SHOT_TIMEOUT = float(os.getenv("RESUME_LINK_SHOT_TIMEOUT", "40"))
_SEM: asyncio.Semaphore | None = None

# 浏览器启动参数（回归锁逐条核对）
LAUNCH_ARGS = [
    "--host-resolver-rules=MAP * ~NOTFOUND",          # 浏览器自己解析不了任何域名
    "--proxy-server=http://127.0.0.1:9",              # 漏网连接（含直连 IP）全进死代理
    "--proxy-bypass-list=<-loopback>",                # 连本机回环也不许绕过死代理
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-background-networking", "--disable-component-update", "--disable-sync",
    "--disable-default-apps", "--disable-extensions", "--no-first-run", "--deny-permission-prompts",
    "--disable-dev-shm-usage", "--disable-gpu", "--mute-audio",
    "--js-flags=--jitless --max-old-space-size=256",
]
_FALLBACK_ARGS = ["--no-zygote", "--single-process"]   # 少数 arm64 环境多进程起不来时的备用

_MIME = {".html": "text/html", ".htm": "text/html", ".css": "text/css", ".js": "application/javascript",
         ".mjs": "application/javascript", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml", ".woff": "font/woff",
         ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf", ".json": "application/json",
         ".mp4": "video/mp4", ".webm": "video/webm", ".wasm": "application/wasm"}


class SandboxRequiredError(RuntimeError):
    """不在隔离容器里——拒绝跑候选人脚本。"""


def sandbox_ok() -> bool:
    return os.getenv("LUCIA_RENDER_SANDBOX", "") == "1"


def _js_allowed() -> bool:
    return os.getenv("RESUME_WEB_JS", "1") != "0"


def _sem() -> asyncio.Semaphore:
    global _SEM
    if _SEM is None:
        _SEM = asyncio.Semaphore(int(os.getenv("RESUME_WEB_SHOT_CONCURRENCY", "1")))
    return _SEM


def _ext(name: str) -> str:
    i = name.rfind(".")
    return name[i:].lower() if i >= 0 else ""


def browser_env() -> dict[str, str]:
    """浏览器进程只拿最小环境（不继承任何密钥）。"""
    keep = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp",
            "TMPDIR": "/tmp", "LANG": "C.UTF-8"}
    pw = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if pw:
        keep["PLAYWRIGHT_BROWSERS_PATH"] = pw
    return keep


async def _launch(p: Any) -> Any:
    if not sandbox_ok():                                  # 主服务里永远走不到浏览器
        raise SandboxRequiredError("render outside sandbox")
    try:
        return await p.chromium.launch(args=LAUNCH_ARGS, env=browser_env(), timeout=15000)
    except Exception:  # noqa: BLE001
        return await p.chromium.launch(args=LAUNCH_ARGS + _FALLBACK_ARGS, env=browser_env(), timeout=15000)


async def _harden_context(ctx: Any) -> None:
    """脚本弹出的新窗口即关；WebSocket 全部直接关掉（不接真服务器）。"""
    async def _close_popup(pg: Any) -> None:
        try:
            if await pg.opener() is not None:            # 只关脚本弹出的新窗口，不关主页面
                await pg.close()
        except Exception:  # noqa: BLE001
            pass
    ctx.on("page", _close_popup)
    if hasattr(ctx, "route_web_socket"):
        async def _ws(ws_route: Any) -> None:
            try:
                await ws_route.close(code=1008, reason="offline")
            except Exception:  # noqa: BLE001
                pass
        await ctx.route_web_socket("**/*", _ws)


def _dedupe(shots: list[bytes]) -> list[bytes]:
    try:
        from poc_pharma.shared.vision_read import dedupe_images
        return dedupe_images(shots, _SHOT_MAX)
    except Exception:  # noqa: BLE001
        return shots[:_SHOT_MAX]


async def _capture(page: Any) -> list[bytes]:
    """多时间点首屏（动画中途/画完）+ 向下逐屏滚动（含整页翻屏式简历）→ 去重。"""
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    shots: list[bytes] = []
    for t in _SHOT_TIMES:
        wait = t - (loop.time() - t0)
        if wait > 0:
            await page.wait_for_timeout(int(wait * 1000))
        shots.append(await page.screenshot(type="png", timeout=5000))
    try:
        height = int(await page.evaluate(
            "() => Math.max(document.body ? document.body.scrollHeight : 0,"
            " document.documentElement ? document.documentElement.scrollHeight : 0)"))
    except Exception:  # noqa: BLE001
        height = _VIEW_H
    y = _VIEW_H
    while y < height and len(shots) < _SHOT_MAX + 4:
        try:
            await page.evaluate(f"() => window.scrollTo(0, {y})")
        except Exception:  # noqa: BLE001
            break
        await page.wait_for_timeout(700)                  # 滚动触发的入场动画
        shots.append(await page.screenshot(type="png", timeout=5000))
        y += _VIEW_H
    if height <= int(_VIEW_H * 1.1):                      # 整页翻屏式（fullpage）：滚轮/翻页键试三次
        for _ in range(3):
            try:
                await page.mouse.wheel(0, _VIEW_H)
                await page.keyboard.press("PageDown")
            except Exception:  # noqa: BLE001
                break
            await page.wait_for_timeout(900)
            shots.append(await page.screenshot(type="png", timeout=5000))
    return _dedupe(shots)


async def render_files(files: dict[str, bytes], entry: str) -> list[bytes]:
    """离线渲染：只回放 `files` 里的文件，其余请求一律 route.abort()。"""
    from playwright.async_api import async_playwright
    base = "http://resume.invalid/"
    norm = {k.lstrip("/"): v for k, v in files.items()}

    async def _run() -> list[bytes]:
        async with async_playwright() as p:
            browser = await _launch(p)
            try:
                ctx = await browser.new_context(java_script_enabled=_js_allowed(),
                                                viewport={"width": _VIEW_W, "height": _VIEW_H},
                                                accept_downloads=False, service_workers="block")
                await _harden_context(ctx)

                async def _route(route: Any) -> None:
                    url = route.request.url
                    if url.startswith(base):
                        rel = url[len(base):].split("?")[0].split("#")[0]
                        body = norm.get(rel)
                        if body is not None:
                            await route.fulfill(status=200, body=body,
                                                content_type=_MIME.get(_ext(rel), "application/octet-stream"))
                            return
                    await route.abort()

                await ctx.route("**/*", _route)
                page = await ctx.new_page()
                page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
                await page.goto(base + entry.lstrip("/"), wait_until="load", timeout=10000)
                return await _capture(page)
            finally:
                await browser.close()

    async with _sem():
        return await asyncio.wait_for(_run(), timeout=_SHOT_TIMEOUT)


async def render_url(url: str, callback: str, token: str, *, transport: Any = None) -> list[bytes]:
    """链接渲染：每个请求都回调主服务代取（主服务做 SSRF 校验与预算），本容器自己不出网。"""
    import httpx
    from playwright.async_api import async_playwright

    async def _run() -> list[bytes]:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False, transport=transport) as cb, \
                async_playwright() as p:
            browser = await _launch(p)
            try:
                ctx = await browser.new_context(viewport={"width": _VIEW_W, "height": _VIEW_H},
                                                accept_downloads=False, service_workers="block")
                await _harden_context(ctx)

                async def _route(route: Any) -> None:
                    req = route.request
                    if req.resource_type in ("media", "websocket", "eventsource", "manifest"):
                        await route.abort()
                        return
                    try:
                        body = req.post_data_buffer
                        r = await cb.post(callback, json={
                            "token": token, "method": req.method, "url": req.url,
                            "headers": await req.all_headers(),
                            "body_b64": base64.b64encode(body).decode("ascii") if body else ""})
                        if r.status_code != 200:
                            await route.abort()
                            return
                        d = r.json()
                        await route.fulfill(status=int(d["status"]), body=base64.b64decode(d["body_b64"]),
                                            headers={str(k): str(v) for k, v in d.get("headers") or []})
                    except Exception:  # noqa: BLE001
                        await route.abort()

                await ctx.route("**/*", _route)
                page = await ctx.new_page()
                page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
                await page.goto(url, wait_until="load", timeout=20000)
                return await _capture(page)
            finally:
                await browser.close()

    async with _sem():
        return await asyncio.wait_for(_run(), timeout=_LINK_SHOT_TIMEOUT)


__all__ = ["LAUNCH_ARGS", "SandboxRequiredError", "browser_env", "render_files", "render_url", "sandbox_ok"]
