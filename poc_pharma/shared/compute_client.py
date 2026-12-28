"""main 调计算容器。

只经一个 Unix 套接字（计算容器与 main 共挂的小卷里·同事容器不挂）。协议 v1：帧 = 4 字节大端长度 + JSON 头；
二进制块 = 8 字节大端长度 + 字节。一个连接 = 一个作业；代理跑完一个作业就退出、由 Docker 拉起新容器。

**不回落**：没配 LUCIA_COMPUTE_SOCK / 套接字不在 / 代理不应答 → 只报「暂不可用」——与渲染容器「不在就回落本机」刻意相反：
用户代码绝不在 main 或同事进程里执行（测试 test_compute_never_local 锁死：本模块只把字节发到套接字）。

外层总时限：作业时限 + 30 秒，到点断开连接（代理侧连接一断就整组杀）。连不上时最多等 CONNECT_WAIT 秒（容器正在换新）。
env：LUCIA_COMPUTE_SOCK（编排里设 /run/qk/compute/agent.sock·空或 off = 功能不可用·一个文件都不碰）。
"""
from __future__ import annotations

import asyncio
import json
import os
import struct
import time
from dataclasses import dataclass, field
from typing import Any

PROTO = 1
INFO_TTL = 30.0           # 应答了：缓存这么久
NEG_TTL = 5.0             # 没应答：只缓存这么久（容器一作业即退出、换新只要零点几秒）
RECENT_OK = 300.0         # 最近这么久内应答过 → 一时连不上按「正在换新 / 正在跑别人的作业」算可用（作业自己会等 CONNECT_WAIT）
CONNECT_WAIT = float(os.getenv("COMPUTE_CONNECT_WAIT_S", "90"))   # 20→90：连续几趟作业时 Docker 重启间隔会被拉长
OUTER_GRACE = 30.0
MAX_RESULT_HEADER = 8 * 1024 * 1024
MAX_FILE = 16 * 1024 * 1024
MAX_FILES = 8

_INFO: dict[str, Any] = {"at": 0.0, "path": "", "val": None}
_STATE: dict[str, float] = {"last_ok": 0.0}


class ComputeUnavailableError(RuntimeError):
    """计算环境不在 / 不应答（message 不含主机细节）。"""


class ComputeJobError(RuntimeError):
    """代理拒了这个作业或中途断开（message 不含主机细节）。"""


class ComputeOuterDeadlineError(ComputeJobError):
    """外层总时限到了代理还没回结果（代理可能卡住了）。是 ComputeJobError 的子类：原有 except 照常接住；
    compute_api 单独认它，连续出现时报 Argus（中级）。"""


@dataclass
class JobResult:
    header: dict[str, Any]
    files: list[tuple[dict[str, Any], bytes]] = field(default_factory=list)
    outer_s: float = 0.0


def sock_paths() -> list[str]:
    """可以配好几个计算容器（逗号隔开·每个容器一个套接字）→ 能同时跑几个。空 / off = 一个都没有。"""
    v = (os.getenv("LUCIA_COMPUTE_SOCK") or "").strip()
    if not v or v.lower() in ("off", "0", "none"):
        return []
    return [p.strip() for p in v.split(",") if p.strip() and p.strip().lower() not in ("off", "0", "none")][:16]


def sock_path() -> str | None:
    paths = sock_paths()
    return paths[0] if paths else None


def configured() -> bool:
    return sock_path() is not None


async def _write_frame(w: asyncio.StreamWriter, obj: dict[str, Any]) -> None:
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    w.write(struct.pack(">I", len(data)) + data)
    await w.drain()


async def _write_blob(w: asyncio.StreamWriter, data: bytes) -> None:
    w.write(struct.pack(">Q", len(data)))
    view = memoryview(data)
    for i in range(0, len(view), 1 << 20):
        w.write(view[i:i + (1 << 20)])
        await w.drain()
    await w.drain()


async def _read_frame(r: asyncio.StreamReader, limit: int) -> dict[str, Any]:
    (n,) = struct.unpack(">I", await r.readexactly(4))
    if n > limit:
        raise ComputeJobError("response header too large")
    try:
        obj = json.loads((await r.readexactly(n)).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ComputeJobError("bad response") from exc
    if not isinstance(obj, dict):
        raise ComputeJobError("bad response")
    return obj


async def _read_blob(r: asyncio.StreamReader, expect: int, limit: int) -> bytes:
    (n,) = struct.unpack(">Q", await r.readexactly(8))
    if n != expect or n > limit:
        raise ComputeJobError("file size mismatch")
    return await r.readexactly(n)


async def _connect(path: str, wait: float) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """连代理；连不上（容器正在换新 / 正在跑上一个作业）每 0.3 秒重试，最多 wait 秒。"""
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        try:
            return await asyncio.open_unix_connection(path, limit=1 << 20)
        except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, OSError):
            if time.monotonic() >= deadline:
                raise ComputeUnavailableError("compute agent not reachable") from None
            await asyncio.sleep(0.3)


async def info(force: bool = False, timeout: float = 3.0) -> dict[str, Any] | None:
    """代理的能力摘要；连不上 = None。30 秒缓存（连不上也缓存）。没配 = None（不碰文件系统）。"""
    path = sock_path()
    if path is None:
        return None
    now = time.monotonic()
    ttl = INFO_TTL if _INFO["val"] is not None else NEG_TTL
    if not force and _INFO["path"] == path and now - float(_INFO["at"]) < ttl:
        return _INFO["val"]  # type: ignore[no-any-return]
    val: dict[str, Any] | None = None
    if os.path.exists(path):
        try:
            async def _q() -> dict[str, Any]:
                r, w = await asyncio.open_unix_connection(path)
                try:
                    await _write_frame(w, {"v": PROTO, "op": "info"})
                    return await _read_frame(r, 64 * 1024)
                finally:
                    w.close()
            d = await asyncio.wait_for(_q(), timeout)
            val = d if d.get("ok") is True and d.get("v") == PROTO else None
        except (TimeoutError, OSError, ValueError, asyncio.IncompleteReadError, ComputeJobError, struct.error):
            val = None
    _INFO.update(at=time.monotonic(), path=path, val=val)
    if val is not None:
        _STATE["last_ok"] = time.monotonic()
    return val


async def available(wait: float = 0.0) -> bool:
    """这次能不能用计算环境。没配 = 立刻 False（不碰文件系统）。
    一作业即退出：跑作业时代理关了监听、跑完换新容器——这几秒里问不到 info 是常态，不能据此判「不在」：
    最近 RECENT_OK 秒内应答过就算可用（真跑作业时客户端会等新容器起来最多 CONNECT_WAIT 秒，等不到才报暂不可用）。"""
    if not configured():
        return False
    if (await info()) is not None:
        return True
    if _STATE["last_ok"] > 0 and time.monotonic() - _STATE["last_ok"] < RECENT_OK:
        return True
    deadline = time.monotonic() + max(0.0, wait)     # 还没应答过（main 刚起 / 正好撞上换新）：再等一小会儿
    while time.monotonic() < deadline:
        await asyncio.sleep(0.25)
        if (await info(force=True)) is not None:
            return True
    return False


def forget_info() -> None:
    _INFO.update(at=0.0, val=None)
    _STATE["last_ok"] = 0.0


async def run(*, job_id: str, code: bytes, inputs: list[tuple[str, bytes]], limits: dict[str, int],
              extract: bool, trusted: str | None = None, connect_wait: float = CONNECT_WAIT, slot: int = 0) -> JobResult:
    """把一个作业交给计算容器并等结果。没配 / 连不上 → ComputeUnavailableError；代理拒绝 / 中途断开 → ComputeJobError。slot =
    第几个计算容器（排队器分的槽位）；超出配的个数按第一个。"""
    paths = sock_paths()
    path = paths[slot] if 0 <= slot < len(paths) else (paths[0] if paths else None)
    if path is None:
        raise ComputeUnavailableError("compute not configured")
    outer = float(limits.get("timeout_s", 60)) + OUTER_GRACE
    t0 = time.monotonic()

    hdr = {"v": PROTO, "op": "run", "job": job_id, "limits": limits, "code_len": len(code),
           "inputs": [{"name": n, "size": len(b)} for n, b in inputs], "extract": bool(extract), "trusted": trusted}

    async def _handshake(deadline: float) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """连上 + 发完作业 + 拿到「已接收」。确认之前连接被重置（撞上正在退出的旧容器）= 什么都没执行，安全重来。"""
        while True:
            r, w = await _connect(path, max(0.0, deadline - time.monotonic()))
            try:
                await _write_frame(w, hdr)
                if code:
                    await _write_blob(w, code)
                for _n, b in inputs:
                    await _write_blob(w, b)
                ack = await _read_frame(r, 64 * 1024)
            except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError, struct.error):
                try:   # 代理可能是看完作业头就拒了（还没读完我们写的块）：先看看它有没有留下拒绝原因
                    why = await asyncio.wait_for(_read_frame(r, 64 * 1024), 0.5)
                except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, ComputeJobError, struct.error, OSError):
                    why = None
                w.close()
                if isinstance(why, dict) and why.get("ok") is False:
                    raise ComputeJobError(f"agent refused: {str(why.get('error') or '')[:200]}") from None
                if time.monotonic() >= deadline:
                    raise ComputeUnavailableError("compute agent not reachable") from None
                await asyncio.sleep(0.3)
                continue
            if ack.get("ok") is not True:
                w.close()
                raise ComputeJobError(f"agent refused: {str(ack.get('error') or '')[:200]}")
            return r, w

    async def _go() -> JobResult:
        r, w = await _handshake(time.monotonic() + connect_wait)
        try:
            res = await _read_frame(r, MAX_RESULT_HEADER)
            files: list[tuple[dict[str, Any], bytes]] = []
            for f in (res.get("files") or [])[:MAX_FILES]:
                if not isinstance(f, dict) or not isinstance(f.get("size"), int):
                    raise ComputeJobError("bad file entry")
                files.append((f, await _read_blob(r, int(f["size"]), MAX_FILE)))
            return JobResult(header=res, files=files)
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError, struct.error) as exc:
            raise ComputeJobError("agent closed the connection") from exc
        finally:
            w.close()

    try:
        out = await asyncio.wait_for(_go(), outer + connect_wait)
    except TimeoutError:
        forget_info()
        raise ComputeOuterDeadlineError("outer deadline") from None
    _STATE["last_ok"] = time.monotonic()
    out.outer_s = round(time.monotonic() - t0, 3)
    return out
