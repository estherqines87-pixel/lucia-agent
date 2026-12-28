"""共享 httpx 连接池 + 统一超时（第五章 韧性）。

原来飞书每个 API 调用都 `async with httpx.AsyncClient(timeout=30) as c`——每次新建连接池、
重做 TCP+TLS 握手、用完即弃，高频下纯浪费且易堆文件描述符。改成进程级共享 client：
连接复用（keep-alive）、有连接上限、超时集中配（env 可调）。

DEFAULT_TIMEOUT 一般 API；DOWNLOAD_TIMEOUT 下载/上传；调用方按需在单次请求覆盖 time.
"""

from __future__ import annotations

import os

import httpx

CONNECT_TIMEOUT = float(os.getenv("HTTP_CONNECT_TIMEOUT", "10"))
DEFAULT_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "30"))
DOWNLOAD_TIMEOUT = float(os.getenv("HTTP_DOWNLOAD_TIMEOUT", "60"))

_LIMITS = httpx.Limits(
    max_connections=int(os.getenv("HTTP_MAX_CONNS", "100")),
    max_keepalive_connections=int(os.getenv("HTTP_KEEPALIVE", "20")),
)

_client: httpx.AsyncClient | None = None


def get_client() -> httpx.AsyncClient:
    """进程级共享 AsyncClient（懒建、连接复用）。被关掉过则重建。"""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            limits=_LIMITS,
            timeout=httpx.Timeout(DEFAULT_TIMEOUT, connect=CONNECT_TIMEOUT),
        )
    return _client


async def aclose() -> None:
    """应用关闭时优雅释放连接池（FastAPI lifespan 调用）。

    尽力而为：关闭连接池本身绝不该抛——半开连接/连接绑在别的事件循环上等场景，
    aclose 内部可能报错，但那不该让 lifespan 关闭或调用方崩。先摘掉全局引用再关，
    保证即便关闭抛错，下次 get_client() 也拿到全新 client。"""
    global _client
    c = _client
    _client = None
    if c is not None and not c.is_closed:
        try:
            await c.aclose()
        except Exception:  # noqa: BLE001 - 释放连接池尽力而为，异常吞掉
            pass
