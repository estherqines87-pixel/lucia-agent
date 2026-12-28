"""查毒引擎（外来文件查病毒）——可插拔接口：主服务只通过本模块问「这份文件有没有病毒」。

为什么做成可插拔：引擎选哪家要 （开源的 ClamAV 是 GPL-2，按项目惯例只能在**独立进程 / 独立容器**里跑、主服务经网络协议
问它，不链接任何 GPL 代码——这一点本模块已经这样写好了，见 ClamdEngine）。
- 没配引擎（出厂）→ `available=False`，界面如实显示「未启用查毒」，**绝不假装安全**；
- 配了 `VIRUS_SCAN_ENGINE=clamd` + `CLAMD_ADDR`（tcp://主机:端口 或 unix:///路径）→ 用 clamd 的公开协议
  （INSTREAM 流式送字节 / VERSION 取病毒库版本与日期 / PING / RELOAD）。本模块不 import 任何查毒库。
- 测试引擎（认 EICAR 国际标准测试串）只在单元测试里经 `set_engine()` 装上；环境变量写 `test` 不认（防止生产误配后显示「安全」）。

扫描结果：Verdict(state, signature, engine, version)。state 只有五种：
  clean（引擎扫过·没发现）/ infected（发现病毒·signature=病毒名）/ too_large（超过上限·没扫）/
  error（引擎不可用或出错·没扫完）/ skipped（没配引擎）。
永不抛：任何意外都落成 error / skipped。不碰任何价格、价格红线、审批逻辑。
"""
from __future__ import annotations

import asyncio
import os
import re
import struct
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

# EICAR 国际标准测试串（无害）：运行时拼起来——源码 / 编译产物里都不出现连续的整串，客户用杀毒软件扫我们的镜像不会误报。
EICAR = b"".join((b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$", b"EICAR-STANDARD-", b"ANTIVIRUS-TEST-FILE!$H+H*"))

CLEAN, INFECTED, TOO_LARGE, ERROR, SKIPPED = "clean", "infected", "too_large", "error", "skipped"
STATES = (CLEAN, INFECTED, TOO_LARGE, ERROR, SKIPPED)


@dataclass(frozen=True)
class Verdict:
    state: str
    signature: str = ""
    engine: str = ""
    version: str = ""


def max_bytes() -> int:
    """单份送查毒的上限（字节）：`VIRUS_SCAN_MAX_MB`（默认 100）。超过 → too_large（如实显示「文件太大·未查毒」）。clamd 侧的
    StreamMaxLength 要不小于它。"""
    try:
        return max(1, int(os.getenv("VIRUS_SCAN_MAX_MB", "100"))) * 1024 * 1024
    except ValueError:
        return 100 * 1024 * 1024


def _timeout() -> float:
    try:
        return max(1.0, float(os.getenv("VIRUS_SCAN_TIMEOUT", "60")))
    except ValueError:
        return 60.0


class Engine(Protocol):
    name: str

    async def scan_bytes(self, raw: bytes) -> Verdict: ...

    async def scan_path(self, path: str) -> Verdict: ...

    async def info(self) -> dict[str, Any]: ...


# ── clamd（独立容器里的开源查毒守护进程·只走它的公开网络协议）──────────────────────────────────────

_RX_VERSION = re.compile(r"^(?P<prod>[^/]+)/(?P<db>\d+)/(?P<date>.+)$")


def parse_version(reply: str) -> dict[str, Any]:
    """`ClamAV 1.4.1/27452/Thu Nov 13 09:25:42 2026` → {engine_version, db_version, db_time(epoch), db_age_days}。
    解析不了 → 只回 engine_version 原样（其余空）。"""
    out: dict[str, Any] = {"engine_version": "", "db_version": "", "db_time": None, "db_age_days": None}
    s = (reply or "").strip().strip("\x00")
    m = _RX_VERSION.match(s)
    if not m:
        out["engine_version"] = s[:80]
        return out
    out["engine_version"] = m.group("prod").strip()[:80]
    out["db_version"] = m.group("db")
    try:
        dt = datetime.strptime(m.group("date").strip(), "%a %b %d %H:%M:%S %Y").replace(tzinfo=UTC)
        out["db_time"] = int(dt.timestamp())
        out["db_age_days"] = max(0, int((time.time() - dt.timestamp()) // 86400))
    except ValueError:
        pass
    return out


def parse_scan_reply(reply: str) -> tuple[str, str]:
    """INSTREAM 回包 → (state, signature)。`stream: OK` / `stream: 名字 FOUND` / `… size limit exceeded. ERROR` / 其它 ERROR。"""
    s = (reply or "").strip().strip("\x00").strip()
    if s.endswith("FOUND"):
        sig = s[:-5].strip()
        if sig.startswith("stream:"):
            sig = sig[7:].strip()
        return INFECTED, sig[:160] or "未知病毒"
    if s.endswith("OK"):
        return CLEAN, ""
    if "size limit exceeded" in s.lower():
        return TOO_LARGE, ""
    return ERROR, ""


class ClamdEngine:
    """clamd 客户端：tcp://host:port 或 unix:///path。每次一条新连接（clamd 默认一条连接一个命令）。"""

    name = "clamd"

    def __init__(self, addr: str) -> None:
        self.addr = (addr or "").strip()

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        a = self.addr
        if a.startswith("unix://"):
            return await asyncio.open_unix_connection(a[len("unix://"):])
        if a.startswith("tcp://"):
            a = a[len("tcp://"):]
        host, _, port = a.rpartition(":")
        return await asyncio.open_connection(host or "127.0.0.1", int(port or 3310))

    async def _command(self, cmd: bytes) -> str:
        r, w = await asyncio.wait_for(self._open(), timeout=10)
        try:
            w.write(b"z" + cmd + b"\x00")
            await w.drain()
            data = await asyncio.wait_for(r.read(4096), timeout=_timeout())
            return data.decode("utf-8", "replace")
        finally:
            w.close()
            try:
                await w.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    async def _instream(self, chunks: Any) -> Verdict:
        r, w = await asyncio.wait_for(self._open(), timeout=10)
        try:
            w.write(b"zINSTREAM\x00")
            for chunk in chunks:
                if not chunk:
                    continue
                w.write(struct.pack("!L", len(chunk)) + chunk)
                await w.drain()
            w.write(struct.pack("!L", 0))
            await w.drain()
            data = await asyncio.wait_for(r.read(4096), timeout=_timeout())
        finally:
            w.close()
            try:
                await w.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        state, sig = parse_scan_reply(data.decode("utf-8", "replace"))
        return Verdict(state, sig, self.name)

    async def scan_bytes(self, raw: bytes) -> Verdict:
        if len(raw) > max_bytes():
            return Verdict(TOO_LARGE, "", self.name)
        step = 256 * 1024
        try:
            return await self._instream(raw[i:i + step] for i in range(0, len(raw), step))
        except Exception:  # noqa: BLE001 连不上 / 超时 / 协议错 → 没扫完（如实）
            return Verdict(ERROR, "", self.name)

    async def scan_path(self, path: str) -> Verdict:
        try:
            if Path(path).stat().st_size > max_bytes():
                return Verdict(TOO_LARGE, "", self.name)

            def _gen() -> Any:
                with open(path, "rb") as fh:
                    while True:
                        b = fh.read(256 * 1024)
                        if not b:
                            return
                        yield b
            return await self._instream(_gen())
        except Exception:  # noqa: BLE001
            return Verdict(ERROR, "", self.name)

    async def info(self) -> dict[str, Any]:
        try:
            pong = await self._command(b"PING")
            if "PONG" not in pong:
                return {"available": False}
            ver = parse_version(await self._command(b"VERSION"))
            return {"available": True, **ver}
        except Exception:  # noqa: BLE001
            return {"available": False}

    async def reload(self) -> bool:
        """病毒库更新后让 clamd 重新加载（主服务把新库写进共享卷后调用·「病毒库怎么更新」）。"""
        try:
            return "RELOADING" in (await self._command(b"RELOAD"))
        except Exception:  # noqa: BLE001
            return False


class EicarTestEngine:
    """单元测试专用：认 EICAR 测试串（国际通用、无害）。只能经 set_engine() 装上。"""

    name = "test"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def scan_bytes(self, raw: bytes) -> Verdict:
        self.calls += 1
        if self.fail:
            return Verdict(ERROR, "", self.name)
        if len(raw) > max_bytes():
            return Verdict(TOO_LARGE, "", self.name)
        if EICAR in raw:
            return Verdict(INFECTED, "Eicar-Test-Signature", self.name)
        return Verdict(CLEAN, "", self.name)

    async def scan_path(self, path: str) -> Verdict:
        try:
            return await self.scan_bytes(Path(path).read_bytes())
        except Exception:  # noqa: BLE001
            return Verdict(ERROR, "", self.name)

    async def info(self) -> dict[str, Any]:
        if self.fail:
            return {"available": False}
        return {"available": True, "engine_version": "test", "db_version": "1", "db_time": int(time.time()),
                "db_age_days": 0}


_override: Engine | None = None


def set_engine(engine: Engine | None) -> None:
    """单元测试装替身引擎（None = 卸下，回到按环境变量）。"""
    global _override
    _override = engine


def configured_engine() -> Engine | None:
    """当前配置的引擎；没配 / 配了不认识的 → None（= 未启用查毒）。"""
    if _override is not None:
        return _override
    kind = (os.getenv("VIRUS_SCAN_ENGINE") or "").strip().lower()
    if kind == "clamd":
        addr = (os.getenv("CLAMD_ADDR") or "").strip()
        if addr:
            return ClamdEngine(addr)
    return None


_INFO_CACHE: dict[str, Any] = {"at": 0.0, "val": None}


async def engine_info(*, fresh: bool = False) -> dict[str, Any]:
    """引擎状态（给界面）：{configured, available, label, engine_version, db_version, db_time, db_age_days, stale}。
    缓存 60 秒。没配 → configured=False（界面「未启用查毒」）。"""
    eng = configured_engine()
    if eng is None:
        return {"configured": False, "available": False}
    now = time.monotonic()
    if not fresh and _INFO_CACHE["val"] is not None and now - float(_INFO_CACHE["at"]) < 60:
        return dict(_INFO_CACHE["val"])
    try:
        info = await asyncio.wait_for(eng.info(), timeout=15)
    except Exception:  # noqa: BLE001
        info = {"available": False}
    age = info.get("db_age_days")
    try:
        stale_days = int(os.getenv("VIRUS_DB_STALE_DAYS", "7"))
    except ValueError:
        stale_days = 7
    val = {"configured": True, "available": bool(info.get("available")), "label": "开源查毒引擎",
           "engine_version": str(info.get("engine_version") or ""), "db_version": str(info.get("db_version") or ""),
           "db_time": info.get("db_time"), "db_age_days": age,
           "stale": bool(age is not None and age > stale_days)}
    _INFO_CACHE.update(at=now, val=val)
    return dict(val)


def reset_cache() -> None:
    _INFO_CACHE.update(at=0.0, val=None)


async def scan_bytes(raw: bytes) -> Verdict:
    eng = configured_engine()
    if eng is None:
        return Verdict(SKIPPED)
    try:
        return await asyncio.wait_for(eng.scan_bytes(raw), timeout=_timeout() + 15)
    except Exception:  # noqa: BLE001
        return Verdict(ERROR, "", getattr(eng, "name", ""))


async def scan_path(path: str) -> Verdict:
    eng = configured_engine()
    if eng is None:
        return Verdict(SKIPPED)
    try:
        return await asyncio.wait_for(eng.scan_path(path), timeout=_timeout() + 15)
    except Exception:  # noqa: BLE001
        return Verdict(ERROR, "", getattr(eng, "name", ""))


__all__ = ["CLEAN", "EICAR", "ERROR", "INFECTED", "SKIPPED", "STATES", "TOO_LARGE", "ClamdEngine", "EicarTestEngine",
           "Verdict", "configured_engine", "engine_info", "max_bytes", "parse_scan_reply", "parse_version",
           "reset_cache", "scan_bytes", "scan_path", "set_engine"]
