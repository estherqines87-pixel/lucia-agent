"""MCP 标准输入输出客户端（MCP 接入首批）：拉起一次登记过的服务器 → 列工具 → 核对指纹 → 最多调一个工具 → 关掉。

一次请求一个进程（与 规范「无状态、每个请求自带上下文」同思路）：不同人、不同企业之间没有任何进程内状态能串；进程结束
凭证跟着消失。

谁调它：隔离容器里的 mcp_host（正式部署），或开发 / 测试时网关进程内直接调（MCP_TRANSPORT=inproc）。
**本模块自己就把所有硬约束做一遍**——不依赖调用方：
- 代码指纹不对 → 不启动（code_pin_mismatch）；
- 只传登记过的环境变量；子进程用 `python -I -S -B`（不读 PYTHON* 环境变量、不加载第三方包、不写字节码），
  工作目录 /，资源上限：CPU 20 秒、内存 512MB、**不能写任何文件**（RLIMIT_FSIZE=0）、不落 core；
- 先 tools/list，按登记表核对；要调的工具必须「已登记 + 描述指纹一致 + 级别已开放（首批只有只读）」才发 tools/call；
- 整个会话有总时限；回来的字节总数有上限（超了立刻杀进程）；
- 服务器反过来发给客户端的请求（sampling / roots / elicitation 等）一律回「不支持」，绝不代办。

协议：说 （初始化握手）——无状态服务器按规范也接受带初始化的旧客户端；我们自己的两个服务器三个版本都认。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
from typing import Any

from poc_pharma.shared import mcp_registry as reg

CLIENT_INFO = {"name": "lucia-mcp-gateway", "version": "1.0"}
PROTOCOL = "2025-11-25"
_BASE_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}


class McpTransportError(Exception):
    """会话没跑成。code 是稳定英文代号（网关据此出人话、记冻结）；report=已拿到的工具核对结果。"""

    def __init__(self, code: str, report: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.report = report


def _limit_child() -> None:   # pragma: no cover - 在子进程里执行
    import resource
    for lim, val in ((resource.RLIMIT_CPU, 20), (resource.RLIMIT_AS, 512 * 1048576),
                     (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 64)):
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(lim, (val, val))


def child_env(spec: reg.ServerSpec, env: dict[str, str]) -> dict[str, str]:
    """子进程环境 = 最小基础 + 登记过的键。多给一个键都不行（调用方传错 = 直接拒，不静默丢）。"""
    extra = {str(k): str(v) for k, v in (env or {}).items()}
    bad = [k for k in extra if k not in spec.env_keys]
    if bad:
        raise McpTransportError("env_not_allowed")
    return {**_BASE_ENV, **extra}


class _Session:
    def __init__(self, proc: asyncio.subprocess.Process, max_bytes: int) -> None:
        self.proc = proc
        self.max_bytes = max_bytes
        self.used = 0
        self.next_id = 0

    async def send(self, obj: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=True) + "\n").encode("ascii"))
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.next_id += 1
        rid = self.next_id
        await self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        assert self.proc.stdout is not None
        while True:
            try:
                line = await self.proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError):
                raise McpTransportError("too_large") from None
            if not line:
                raise McpTransportError("server_exited")
            self.used += len(line)
            if self.used > self.max_bytes:
                raise McpTransportError("too_large")
            try:
                msg = json.loads(line)
            except (ValueError, RecursionError):   # 嵌套几万层的「JSON」会让解析器递归炸——也是坏消息，不是程序错
                raise McpTransportError("bad_message") from None
            if not isinstance(msg, dict):
                raise McpTransportError("bad_message")
            if "method" in msg:
                if "id" in msg:   # 服务器反向请求（sampling/roots/elicitation…）：一律不支持
                    await self.send({"jsonrpc": "2.0", "id": msg["id"],
                                     "error": {"code": -32601, "message": "not supported by this client"}})
                continue          # 通知：忽略
            if msg.get("id") == rid:
                return msg


async def _run(spec: reg.ServerSpec, call: dict[str, Any] | None, env: dict[str, str],
               max_bytes: int, verify_code: bool, holder: dict[str, Any]) -> dict[str, Any]:
    path = reg.script_path(spec)
    if verify_code and reg.code_fingerprint(path) != spec.code_pin:
        raise McpTransportError("code_pin_mismatch")
    cenv = child_env(spec, env)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-S", "-B", str(path),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env=cenv, cwd="/", limit=max(4096, max_bytes), start_new_session=True,
        preexec_fn=_limit_child)  # nosec B606 - 固定解释器 + 登记表里钉过指纹的脚本 + 不经 shell
    holder["proc"] = proc
    s = _Session(proc, max_bytes)
    init = await s.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": CLIENT_INFO})
    if "error" in init:
        raise McpTransportError("init_failed")
    await s.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    listed = await s.request("tools/list", {})
    if "error" in listed or not isinstance(listed.get("result"), dict):
        raise McpTransportError("list_failed")
    tools = listed["result"].get("tools")
    tools = tools if isinstance(tools, list) else []
    report = reg.verify_listing(spec, tools)
    out: dict[str, Any] = {"report": report, "tools": tools, "result": None}
    if call is None:
        return out
    name = str(call.get("name") or "")
    ts = spec.tool(name)
    if ts is None or reg.forbidden(name):
        raise McpTransportError("not_registered", report)
    if name in report["mismatch"]:
        raise McpTransportError("tool_pin_mismatch", report)
    if name not in report["ok"]:
        raise McpTransportError("tool_missing", report)
    if ts.level not in reg.OPEN_LEVELS:
        raise McpTransportError("write_not_enabled", report)
    args = call.get("arguments") or {}
    if not isinstance(args, dict):
        raise McpTransportError("bad_arguments", report)
    resp = await s.request("tools/call", {"name": name, "arguments": args})
    if "error" in resp or not isinstance(resp.get("result"), dict):
        raise McpTransportError("call_failed", report)
    out["result"] = resp["result"]
    return out


async def _reap(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None:
        return
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), timeout=3)


async def run_session(spec: reg.ServerSpec, *, call: dict[str, Any] | None, env: dict[str, str],
                      timeout: float, max_bytes: int, verify_code: bool = True) -> dict[str, Any]:
    """跑一次会话。返回 {report, tools, result}；没跑成 → McpTransportError(code)。
    verify_code=False 只给厂商算指纹的脚本用（scripts/mcp_pin.py）。"""
    holder: dict[str, Any] = {}
    try:
        return await asyncio.wait_for(_run(spec, call, env, max_bytes, verify_code, holder), timeout=timeout)
    except TimeoutError:
        raise McpTransportError("timeout") from None
    except OSError:
        raise McpTransportError("spawn_failed") from None
    finally:
        await _reap(holder.get("proc"))
