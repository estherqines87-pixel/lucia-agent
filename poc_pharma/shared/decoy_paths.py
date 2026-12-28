"""扫描器常扫的地址：访问即计数（本产品没有这些东西，正常用户不会请求）。

只有自动化扫描器/入侵者才会访问的路径（/.env、/.git/config、/backup.sql、/wp-admin…）——本产品从来没有这些东西，
正常用户与前端永远不会请求它们。命中：
  · 照常回 404（与框架默认 404 同形，不暴露「这里有假目标」）；
  · 记一次安全计数 unauth_scan（abuse_guard：同一 IP 扫多了会被临时限流·白名单永不封）；
"""
from __future__ import annotations

from typing import Any

PATHS = (
    "/.env", "/.env.local", "/.env.production", "/.git/config", "/.git/HEAD", "/backup.sql", "/db.sql",
    "/dump.sql", "/wp-admin", "/wp-login.php", "/phpmyadmin", "/config.php", "/.aws/credentials",
    "/server-status", "/actuator/env",
)


def _ip(request: Any) -> str:
    try:
        from poc_pharma.shared import abuse_guard
        return str(abuse_guard.client_ip(request))
    except Exception:  # noqa: BLE001
        try:
            return str(request.headers.get("cf-connecting-ip") or (request.client.host if request.client else ""))
        except Exception:  # noqa: BLE001
            return ""


async def hit(request: Any) -> None:
    """记一次扫描器常扫的地址命中。绝不抛（调用方随后照常回 404）。"""
    ip = _ip(request)
    # 经公网（带 cf-connecting-ip）来的 404 已被 main 的安全中间件按 unauth_scan 计过一次——这里不重复计
    try:
        if not request.headers.get("cf-connecting-ip"):
            from poc_pharma.shared import abuse_guard
            await abuse_guard.note("unauth_scan", ip=ip, source="decoy_path")
    except Exception:  # noqa: BLE001
        pass
    from poc_pharma.shared import edition
    if edition.is_community():
        return
