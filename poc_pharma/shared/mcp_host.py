"""MCP 隔离容器里的执行端（MCP 接入首批）：拉起登记过的 MCP 服务器进程，跑一次会话就关。

部署（docker-compose 两个服务·同一个 agents 镜像换启动命令·照 kbvision 的隔离做法）：
- `mcpfiles`：公司文件服务器。只挂公司共享文件夹（LUCIA_IMPORT_DIR → /import:ro）；网络只有内部网 mcpnet
  （internal=不能出网·只有 main 与 Atlas 所在的 cockpit 能访问它）；
- `mcpcloud`：云存储。不挂任何目录；网络 = mcpnet + 只有它自己的出网网 mcpegress（要连客户的对象存储）。
两者都：不读 .env（**零密钥**——云存储凭证由调用方每次现解密、随请求带来，只给这一次的子进程，进程结束就没）、
只读根、去全部权限、非 root、no-new-privileges、限内存与进程数。

本端**不信调用方**，自己再把硬约束做一遍：MCP_HOST_SERVERS 之外的服务器不跑；只跑登记表里的服务器；
要调的工具必须已登记且级别已开放（首批只读）；文件服务器的根目录由本容器自己定，调用方说了不算；
代码指纹 / 描述指纹 / 超时 / 字节上限都在 mcp_stdio 里做。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.shared import mcp_registry as reg
from poc_pharma.shared import mcp_stdio

TIMEOUT = float(os.getenv("MCP_TIMEOUT", "15"))
MAX_BYTES = int(os.getenv("MCP_MAX_BYTES", str(512 * 1024)))
_SEM = asyncio.Semaphore(int(os.getenv("MCP_HOST_CONCURRENCY", "4")))

app = FastAPI(title="lucia-mcp-host", docs_url=None, redoc_url=None, openapi_url=None)


class CallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=200)
    arguments: dict[str, Any] = Field(default_factory=dict)


class SessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server: str = Field(max_length=64)
    call: CallBody | None = None
    env: dict[str, str] = Field(default_factory=dict)


def allowed() -> set[str]:
    """本容器肯跑哪些服务器（compose 里写死·没写 = 一个都不跑）。"""
    return {s.strip() for s in (os.getenv("MCP_HOST_SERVERS") or "").split(",") if s.strip()}


def fs_root() -> str:
    return os.getenv("MCP_FS_ROOT", "/import")


def self_cidrs(route_path: str = "/proc/net/route", inet6_path: str = "/proc/net/if_inet6") -> list[str]:
    """本容器各网卡直连的子网（CIDR 列表·纯标准库·读 /proc）。读不了 → 空列表（= 不加这道拒绝）。

    给云存储服务器当 S3_BLOCK_CIDRS：对象存储地址落在容器自己的子网里（mcpnet / mcpegress 的 docker 网段）= 不是客户的
    对象存储、而是在拿签名请求去探同网段别的容器。/proc/net/route：Destination / Gateway / Mask 都是小端十六进制；只取
    「没有网关」（直连）且非默认路由的行。"""
    import ipaddress
    out: set[str] = set()
    try:
        with open(route_path, encoding="ascii") as f:
            next(f, None)
            for line in f:
                p = line.split()
                if len(p) < 8 or p[2] != "00000000" or p[7] == "00000000":
                    continue
                dest = ipaddress.IPv4Address(int(p[1], 16).to_bytes(4, "little"))
                bits = bin(int(p[7], 16)).count("1")
                if dest.is_loopback:
                    continue
                out.add(str(ipaddress.IPv4Network((dest, bits), strict=False)))
    except (OSError, ValueError):
        pass
    try:
        with open(inet6_path, encoding="ascii") as f:
            for line in f:
                p = line.split()
                if len(p) < 3:
                    continue
                addr = ipaddress.IPv6Address(int(p[0], 16).to_bytes(16, "big"))
                if addr.is_loopback or addr.is_link_local:
                    continue
                out.add(str(ipaddress.IPv6Network((addr, int(p[2], 16)), strict=False)))
    except (OSError, ValueError):
        pass
    return sorted(out)


_SELF_CIDRS: list[str] | None = None


def block_cidrs() -> str:
    """启动后算一次、常驻（容器网卡不会变）。"""
    global _SELF_CIDRS
    if _SELF_CIDRS is None:
        _SELF_CIDRS = self_cidrs()
    return ",".join(_SELF_CIDRS)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "servers": sorted(allowed()), "registry_problems": len(reg.validate())}


def _no(code: str, status: int = 400, report: dict[str, Any] | None = None) -> JSONResponse:
    return JSONResponse({"ok": False, "code": code, "report": report}, status_code=status)


@app.post("/v1/session")
async def run(body: SessionBody) -> Any:
    spec = reg.get(body.server)
    if spec is None or spec.id not in allowed():
        return _no("not_registered", 404)
    env = dict(body.env)
    if spec.needs == "import_dir":
        env["MCP_FS_ROOT"] = fs_root()          # 根目录由本容器定
    if spec.needs == "s3":
        blocked = block_cidrs()                 # 自身子网一律拒：调用方说了不算（传了也覆盖）
        if blocked:
            env["S3_BLOCK_CIDRS"] = blocked
        else:
            env.pop("S3_BLOCK_CIDRS", None)
    call: dict[str, Any] | None = None
    if body.call is not None:
        ts = spec.tool(body.call.name)
        if ts is None or reg.forbidden(ts.name):
            return _no("not_registered", 404)
        if ts.level not in reg.OPEN_LEVELS:
            return _no("write_not_enabled", 403)
        call = {"name": ts.name, "arguments": body.call.arguments}
    async with _SEM:
        try:
            res = await mcp_stdio.run_session(spec, call=call, env=env, timeout=TIMEOUT, max_bytes=MAX_BYTES)
        except mcp_stdio.McpTransportError as exc:
            return _no(exc.code, 200, exc.report)
    return {"ok": True, "report": res["report"], "result": res["result"]}
