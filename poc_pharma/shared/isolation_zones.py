"""隔离区状态统一显示：系统页一张卡看每个隔离区在不在跑、用了多少资源。只读、只问各区自己的健康接口。

隔离区 = 不让外来内容 / AI 写的东西碰到主服务的那些独立进程或容器：识别区（kbvision·本机看图认字 / 语音 / 跑候选人网页
  的隔离浏览器）、渲染区（render·成片 FFmpeg）、计算区（compute·AI 写的程序）、文件只读区（mcpfiles / mcpcloud·公司文
  件服务器与云存储）、媒体解码助手（media_worker·主服务里的独立子进程）、查毒区（filescan）。每区：state = running（在
  跑）/ stopped（装了但没应答）/ not_installed（这台机器没装 / 没配）/ disabled（开关关着）；usage = 这一区**自己上报
  **的资源（内存 MB / CPU 秒 / 进程数）——没上报就是 None，界面写「这一区不上报资源用量」（主服务碰不到 docker，不猜）。
  约定（给拥有各区的批次）：各区的健康 / info 回包里带 `"usage": {"mem_mb": 数, "cpu_s": 数, "procs": 数}` 就会显示；
  容器里取用量可以直接用本模块的 `cgroup_usage()`（只读 /sys/fs/cgroup·不依赖任何库）。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

ZONES: dict[str, tuple[str, str]] = {
    "kbvision": ("识别区", "本机看图认字、语音转写、跑候选人网页的隔离浏览器；不出网"),
    "render": ("渲染区", "视频成片；不出网"),
    "compute": ("计算区", "AI 同事写的程序在这里算；不出网、不碰数据库、一作业一容器"),
    "mcp": ("文件只读区", "读公司文件服务器和云存储（只读）"),
    "media_worker": ("媒体解码助手", "解手机照片和音视频的独立子进程；崩了不连累主服务"),
    "filescan": ("查毒区", "外来文件识别之前先在这里查毒"),
}


def cgroup_usage(root: str = "/sys/fs/cgroup") -> dict[str, Any] | None:
    """当前容器（cgroup v2）的内存与 CPU 用量。读不到 → None。给各隔离区在自己的健康接口里上报用。"""
    try:
        base = Path(root)
        mem = int((base / "memory.current").read_text().strip())
        cpu_us = 0
        for line in (base / "cpu.stat").read_text().splitlines():
            k, _, v = line.partition(" ")
            if k == "usage_usec":
                cpu_us = int(v)
        out: dict[str, Any] = {"mem_mb": round(mem / 1048576, 1), "cpu_s": round(cpu_us / 1e6, 1)}
        try:
            out["procs"] = len((base / "cgroup.procs").read_text().split())
        except OSError:
            pass
        return out
    except (OSError, ValueError):
        return None


def _usage(d: Any) -> dict[str, Any] | None:
    u = d.get("usage") if isinstance(d, dict) else None
    if not isinstance(u, dict):
        return None
    out = {k: u[k] for k in ("mem_mb", "cpu_s", "procs", "gpu") if k in u}
    return out or None


def _z(key: str, state: str, detail: str = "", usage: dict[str, Any] | None = None) -> dict[str, Any]:
    name, desc = ZONES[key]
    return {"key": key, "name": name, "desc": desc, "state": state, "detail": detail, "usage": usage}


async def _kbvision() -> dict[str, Any]:
    from poc_pharma.shared import kb_vision
    if not kb_vision.local_configured(None):
        return _z("kbvision", "not_installed")
    ok = await kb_vision.local_available(None)
    st = await kb_vision.local_status() if ok else {}
    return _z("kbvision", "running" if ok else "stopped", usage=_usage(st))


async def _render() -> dict[str, Any]:
    from poc_pharma.shared import render_remote
    if not render_remote.configured():
        return _z("render", "not_installed")
    d = await asyncio.to_thread(render_remote.info)
    if not d:
        return _z("render", "stopped")
    ff = (d.get("ffmpeg") or {}).get("version") or ""
    return _z("render", "running", detail=f"FFmpeg {ff}" if ff else "", usage=_usage(d))


async def _compute() -> dict[str, Any]:
    from poc_pharma.shared import compute_client
    if not compute_client.configured():
        return _z("compute", "not_installed")
    d = await compute_client.info()
    if d is None and await compute_client.available():
        return _z("compute", "running", detail="正在跑作业或刚换新容器")
    return _z("compute", "running" if d else "stopped", usage=_usage(d))


async def _mcp(eid: int | None) -> dict[str, Any]:
    from poc_pharma.shared import mcp_gateway
    if not mcp_gateway.globally_on():
        return _z("mcp", "disabled")
    try:
        servers = await mcp_gateway.overview(int(eid) if eid is not None else 0)
    except Exception:  # noqa: BLE001
        return _z("mcp", "stopped")
    if not servers:
        return _z("mcp", "not_installed")
    live = [s for s in servers if str(s.get("state") or "") not in ("off", "not_configured")]
    if not live:
        return _z("mcp", "not_installed", detail="没有启用的文件来源")
    up = [s for s in live if str(s.get("state") or "") == "ok"]
    return _z("mcp", "running" if up else "stopped", detail=f"{len(up)}/{len(live)}")


async def _media_worker() -> dict[str, Any]:
    """媒体解码助手是主服务按需拉起的子进程池：只看池子在不在、几个空闲（不为了看状态去拉起进程）。"""
    try:
        from poc_pharma.media_worker import client as mw
    except Exception:  # noqa: BLE001
        return _z("media_worker", "not_installed")
    if not (mw.available("pillow_heif") or mw.available("av")):
        return _z("media_worker", "not_installed")
    pool = getattr(mw, "_POOL", None)
    if pool is None:
        return _z("media_worker", "running", detail="按需启动（现在没有在解码的文件）")
    try:
        st = mw.stats()
    except Exception:  # noqa: BLE001
        st = {}
    idle = st.get("idle") if isinstance(st, dict) else None
    return _z("media_worker", "running", usage={"procs": idle} if isinstance(idle, int) else None)


async def _filescan() -> dict[str, Any]:
    from poc_pharma.shared import file_guard, virus_scan
    if not file_guard.enabled():
        return _z("filescan", "disabled")
    info = await virus_scan.engine_info()
    if not info.get("configured"):
        return _z("filescan", "not_installed", detail="未启用查毒")
    return _z("filescan", "running" if info.get("available") else "stopped",
              detail=(f"病毒库 {info.get('db_version')}" if info.get("db_version") else ""), usage=_usage(info))


async def overview(eid: int | None) -> list[dict[str, Any]]:
    """每个隔离区一行（并发问·每区最多等 6 秒·问不到 = stopped）。"""
    async def _safe(key: str, coro: Any) -> dict[str, Any]:
        try:
            return await asyncio.wait_for(coro, timeout=6)
        except Exception:  # noqa: BLE001
            return _z(key, "stopped")
    return list(await asyncio.gather(
        _safe("kbvision", _kbvision()), _safe("render", _render()), _safe("compute", _compute()),
        _safe("mcp", _mcp(eid)), _safe("media_worker", _media_worker()), _safe("filescan", _filescan())))


__all__ = ["ZONES", "cgroup_usage", "overview"]
