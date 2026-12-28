"""内部服务令牌：容器之间的 `/ask`、`/ask_stream`、`/bus/*`、`/scheduler/*`、`/run_task`、`/channel/ask` 原来零鉴权——六位
同事的端口虽只绑 127.0.0.1，但宿主上任何本地账号、同一 docker 内网里任一被打穿的容器，都能带着老板的 open_id 直接向
Nova 下指令（RBAC 按 open_id 放权）。

做法与 selfheal 的本机令牌同款，但不要求「无转发头 + 私网来源」（内部调用都在 docker 内网）：
- 令牌来源：env `INTERNAL_SERVICE_TOKEN`（.env 可钉）> Redis `internal:service:token`（第一个用到的进程
  SET NX 自动生成·所有容器共用同一个 Redis = 自动对齐，装机不用多配一项）。
- 取到过一次就缓存在进程内：Redis 短暂抖动不影响已起来的服务。
- 两边都拿不到（Redis 不可用且 env 没配）：`APP_ENV=dev` 放行（单测/本地开发），其余一律拒（fail-closed）。
- 调用方：`await headers()` 合并进 httpx 请求头；宿主上的验收脚本用 `host_headers()`（env 或 docker exec 取）。
绝不记录令牌本身；比较用常数时间。
"""
from __future__ import annotations

import hmac
import os
import secrets
import subprocess  # nosec B404 - 只在宿主验收脚本里 docker exec 取令牌，参数全为常量
from typing import Any

HEADER = "x-internal-token"
TOKEN_KEY = "internal:service:token"
GUARDED_PREFIXES: tuple[str, ...] = ("/ask", "/ask_stream", "/bus/", "/scheduler/", "/run_task", "/channel/ask")

_cached: str = ""


def _env_token() -> str:
    return (os.getenv("INTERNAL_SERVICE_TOKEN") or "").strip()


def _dev() -> bool:
    return (os.getenv("APP_ENV") or "prod").strip().lower() == "dev"


async def _redis() -> Any:
    from poc_pharma.shared import error_signatures
    return await error_signatures._get_redis()


async def expected_token() -> str:
    """当前应认的令牌：env > 进程内缓存 > Redis（没有就生成）。拿不到 → 空串。"""
    global _cached
    env = _env_token()
    if env:
        return env
    if _cached:
        return _cached
    try:
        r = await _redis()
        await r.set(TOKEN_KEY, secrets.token_urlsafe(32), nx=True)
        got = str(await r.get(TOKEN_KEY) or "")
        if got:
            _cached = got
        return got
    except Exception:  # noqa: BLE001 - Redis 不可用 = 本次拿不到
        return ""


async def headers() -> dict[str, str]:
    """调用方合并进请求头；拿不到令牌时为空字典（dev 下对端放行；prod 下对端会拒，由对端判）。"""
    tok = await expected_token()
    return {HEADER: tok} if tok else {}


async def check(request_headers: Any) -> bool:
    """被调方判定：令牌一致 → True；对不上 → False；两边都没令牌 → 只有 dev 放行。"""
    try:
        got = str(request_headers.get(HEADER) or "")
        want = await expected_token()
        if not want:
            return _dev()
        if not got:
            return False
        return hmac.compare_digest(got.encode(), want.encode())
    except Exception:  # noqa: BLE001 - 判不了 = 拒
        return False


def reset_cache() -> None:
    """单测用：清进程内缓存。"""
    global _cached
    _cached = ""


def host_headers() -> dict[str, str]:
    """宿主上的验收/巡检脚本取令牌：env > `docker exec <缓存库容器> *-cli GET`（本机栈 / 客户机两种容器名都试）。
    拿不到返回空字典（对端 dev 放行、prod 拒）。"""
    env = _env_token()
    if env:
        return {HEADER: env}
    for cname, cli in (("poc_pharma_redis", "redis-cli"), ("poc_pharma_redis", "valkey-cli"),
                       ("qk_redis", "valkey-cli"), ("qk_redis", "redis-cli")):
        try:
            out = subprocess.run(["docker", "exec", cname, cli, "GET", TOKEN_KEY],  # noqa: S603,S607 - 常量参数
                                 capture_output=True, text=True, timeout=5, check=False)  # nosec B603 B607 - 常量参数
            tok = (out.stdout or "").strip()
            if out.returncode == 0 and tok and tok != "(nil)":
                return {HEADER: tok}
        except Exception:  # noqa: BLE001 - 容器不在/没装 docker → 试下一个
            continue
    return {}
