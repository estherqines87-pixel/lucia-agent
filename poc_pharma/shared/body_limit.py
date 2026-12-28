"""请求体大小上限中间件（方向3 资源防护）。

main app 有 `_limit_body_size`，但 **concierge / gateway / worker 三个独立 FastAPI app没挂**——公网的 concierge(/chat)
和 gateway(/v1/messages) 可被匿名/持 token 的超大 body 打 OOM（Starlette 在 pydantic 校验/限流之前就把整段 body 缓冲进
RAM）。此处抽成共享中间件，各 app 复用。

两道：
1. 按 content-length 头预检（在 body 缓冲之前拒），超限直接 413，绝不进 request.json()。
2. **边收边数**：不带 content-length 的分块传输（Transfer-Encoding: chunked）原来一路放行，端点 `await request.body()`
   会把整段读进内存。现在中间件包住 receive，累计收到的字节一超上限就抛 413（端点还没开始回应 → 回 413；端点自己吞了异
   常 → 至少不会再往内存里读）。上传类路径给大额度（真要传文件），其余给小额度。
- upload_prefixes：前缀匹配（如 concierge 的 /ask）。
- exact_paths：**精确路径**单独给额度（中央 /channels/publish/media 要放到中转上限，但前缀匹配会连带放开
  /channels/publish/media/release 这类只该收几 KB 的接口）。
"""
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


class BodyTooLargeError(HTTPException):
    """边收边数超了上限：HTTPException 子类 → FastAPI/Starlette 的异常处理会回 413（不会被当成 400 解析失败）。"""

    def __init__(self, detail: str = "request body too large") -> None:
        super().__init__(status_code=413, detail=detail or "request body too large")


class _BodyLimit:
    """纯 ASGI 中间件（不用 BaseHTTPMiddleware：要包住 receive 才能数分块传输的字节）。"""

    def __init__(self, app: Any, *, default_bytes: int, upload_bytes: int,
                 upload_prefixes: tuple[str, ...], exact_paths: dict[str, int],
                 cap_fn: Callable[[str], int] | None = None,
                 detail_fn: Callable[[str], str] | None = None) -> None:
        self.app = app
        self.default_bytes = int(default_bytes)
        self.upload_bytes = int(upload_bytes)
        self.upload_prefixes = tuple(upload_prefixes)
        self.exact_paths = {str(k): int(v) for k, v in exact_paths.items()}
        # main 的上限表带正则路径（草稿号/任务号在路径中间），前缀表登记不了——允许传一个「路径 → 上限」函数，上限表只在调用方定
        # 义一处；detail_fn 给 413 配人话（ask 路径「附件太大」）。
        self.cap_fn = cap_fn
        self.detail_fn = detail_fn

    def cap_for(self, path: str) -> int:
        if self.cap_fn is not None:
            return int(self.cap_fn(path))
        if path in self.exact_paths:
            return self.exact_paths[path]
        if self.upload_prefixes and path.startswith(self.upload_prefixes):
            return self.upload_bytes
        return self.default_bytes

    def detail_for(self, path: str) -> str:
        if self.detail_fn is not None:
            try:
                return str(self.detail_fn(path) or "request body too large")
            except Exception:  # noqa: BLE001 - 文案函数出错不影响拦截
                pass
        return "request body too large"

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or str(scope.get("method") or "").upper() not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        cap = self.cap_for(path)
        cl = ""
        for k, v in scope.get("headers") or []:
            if k == b"content-length":
                cl = v.decode("latin-1").strip()
                break
        if cl and cl.isdigit() and int(cl) > cap:
            await JSONResponse({"detail": self.detail_for(path)}, status_code=413)(scope, receive, send)
            return
        got = 0
        started = False

        async def counted_receive() -> Any:
            nonlocal got
            msg = await receive()
            if msg.get("type") == "http.request":
                got += len(msg.get("body") or b"")
                if got > cap:
                    raise BodyTooLargeError(self.detail_for(path))
            return msg

        async def tracked_send(msg: Any) -> None:
            nonlocal started
            if msg.get("type") == "http.response.start":
                started = True
            await send(msg)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except BaseException as exc:   # noqa: BLE001 - 只认超限异常（含被 anyio 任务组包成 ExceptionGroup 的），其余原样抛
            if not _is_too_large(exc):
                raise
            # 正常路径里异常处理层已回了 413；走到这里说明它没接住（本中间件挂在 BaseHTTPMiddleware 外侧时，
            # 超限异常在它的任务组里抛出会被包成 ExceptionGroup，内层异常处理层认不出）——还没开始回应就补一个 413
            if not started:
                await JSONResponse({"detail": self.detail_for(path)}, status_code=413)(scope, receive, send)


def _is_too_large(exc: BaseException) -> bool:
    if isinstance(exc, BodyTooLargeError):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_too_large(e) for e in exc.exceptions)
    return False


def add_body_limit(app: Any, *, default_bytes: int, upload_bytes: int | None = None,
                   upload_prefixes: tuple[str, ...] = (),
                   exact_paths: dict[str, int] | None = None,
                   cap_fn: Callable[[str], int] | None = None,
                   detail_fn: Callable[[str], str] | None = None,
                   innermost: bool = False) -> None:
    """给 FastAPI/Starlette app 挂请求体上限中间件。

    default_bytes：非上传 POST 的字节上限；upload_prefixes 命中的路径用 upload_bytes；
    exact_paths={路径: 上限}：只对这一条路径（逐字相等）单独给额度，优先于前缀。
    cap_fn：给了就整张上限表由它定（main 用·含正则路径），前三项不再参与；detail_fn：按路径给 413 文案。
    innermost：挂到现有中间件栈的最里层（紧贴路由）。app 已经挂了 @app.middleware("http") 这类 BaseHTTPMiddleware
    时必须这样挂：超限异常才会在端点自己的任务里抛、由异常处理层回 413；挂在外侧会被 anyio 任务组包成
    ExceptionGroup（__call__ 里另有兜底回 413，但那是最后一道）。
    content-length 发了就预检；没发（分块传输）就边收边数。
    """
    up = upload_bytes if upload_bytes is not None else default_bytes
    kw: dict[str, Any] = dict(default_bytes=default_bytes, upload_bytes=up,
                              upload_prefixes=tuple(upload_prefixes), exact_paths=dict(exact_paths or {}),
                              cap_fn=cap_fn, detail_fn=detail_fn)
    if innermost:
        from starlette.middleware import Middleware
        if getattr(app, "middleware_stack", None) is not None:
            raise RuntimeError("Cannot add middleware after an application has started")
        app.user_middleware.append(Middleware(_BodyLimit, **kw))
        return
    app.add_middleware(_BodyLimit, **kw)


# 各面合理上限（env 可覆盖）：
#  - 对外客服**公网 /chat**：正文本就小，256KB 足够——公网面绝不放大（防大 body 缓冲打满内存）。对内飞书面 /ask（main 转
#    发·带多模态块 base64·一张压缩图 ~6MB）单独放 42MB，见挂载处upload_prefixes=("/ask")。
CONCIERGE_BODY_BYTES = int(os.getenv("CONCIERGE_MAX_BODY_BYTES", str(256 * 1024)))
CONCIERGE_ASK_BODY_BYTES = int(os.getenv("CONCIERGE_ASK_MAX_BODY_BYTES", str(42 * 1024 * 1024)))
#  - 中央网关 /v1/messages：Anthropic 消息含图/文档 base64。自家摄取层按 Claude 32MB 标定31MB PDF 上限 → base64 后
#    ~41MB；网关 20MB 会把客户实例的扫描件/多图挡在中央（客户 LLM 全走网关）。抬到 42MB 对齐 Anthropic 32MB 原始上限的
#    base64 膨胀（安全审计）。唯一例外：媒体中转上传 /channels/publish/media 按中转上限单独放（exact_paths·见
#    gateway/service.py 挂载处）。
GATEWAY_BODY_BYTES = int(os.getenv("GATEWAY_MAX_BODY_BYTES", str(42 * 1024 * 1024)))
#  - worker /ask：多模态块 base64，给 42MB（与网关对齐；main 已按 2MB 预检普通、512MB 上传兜底）
WORKER_BODY_BYTES = int(os.getenv("WORKER_MAX_BODY_BYTES", str(42 * 1024 * 1024)))
