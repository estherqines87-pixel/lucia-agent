"""隔离区状态统一显示。

锁住：① 六个隔离区都有一行；② 没配 = 没装、连不上 = 没在跑、在跑 = 在跑；③ 资源用量只认各区自己上报的 usage（没报 = None·不猜）；
④ 看状态不去拉起媒体解码进程；⑤ 某区卡住不拖垮整张表；⑥ cgroup 读法；⑦ 只老板。"""
from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import isolation_zones as iz


async def test_默认环境_六区都有_没配就是没装() -> None:
    rows = await iz.overview(1)
    assert [r["key"] for r in rows] == ["kbvision", "render", "compute", "mcp", "media_worker", "filescan"]
    by = {r["key"]: r for r in rows}
    assert by["filescan"]["state"] == "not_installed" and by["filescan"]["usage"] is None
    assert all(r["state"] in ("running", "stopped", "not_installed", "disabled") for r in rows)


async def test_在跑_上报用量才显示(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import compute_client, render_remote
    monkeypatch.setattr(render_remote, "configured", lambda: True)
    monkeypatch.setattr(render_remote, "info", lambda *a, **k: {"ffmpeg": {"version": "9.0.2", "major": 9},
                                                                "usage": {"mem_mb": 210.5, "cpu_s": 3.2, "secret": "x"}})
    monkeypatch.setattr(compute_client, "configured", lambda: True)

    async def _none(*a: Any, **k: Any) -> None:
        return None

    async def _no(*a: Any, **k: Any) -> bool:
        return False
    monkeypatch.setattr(compute_client, "info", _none)
    monkeypatch.setattr(compute_client, "available", _no)
    by = {r["key"]: r for r in await iz.overview(1)}
    assert by["render"]["state"] == "running" and by["render"]["usage"] == {"mem_mb": 210.5, "cpu_s": 3.2}
    assert "9.0.2" in by["render"]["detail"]
    assert by["compute"]["state"] == "stopped" and by["compute"]["usage"] is None


async def test_某区卡住不拖垮(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _hang() -> dict[str, Any]:
        await asyncio.sleep(60)
        return {}
    monkeypatch.setattr(iz, "_kbvision", _hang)
    monkeypatch.setattr(asyncio, "wait_for", _fast_wait_for(asyncio.wait_for))
    rows = await iz.overview(1)
    assert rows[0]["key"] == "kbvision" and rows[0]["state"] == "stopped"


def _fast_wait_for(orig: Any) -> Any:
    async def _w(coro: Any, timeout: float) -> Any:
        return await orig(coro, timeout=min(timeout, 0.05))
    return _w


async def test_看状态不拉起媒体解码进程() -> None:
    from poc_pharma.media_worker import client as mw
    before = mw._POOL
    await iz._media_worker()
    assert mw._POOL is before


def test_cgroup读法(tmp_path: Path) -> None:
    (tmp_path / "memory.current").write_text("104857600\n")
    (tmp_path / "cpu.stat").write_text("usage_usec 2500000\nuser_usec 1\n")
    (tmp_path / "cgroup.procs").write_text("1\n7\n")
    assert iz.cgroup_usage(str(tmp_path)) == {"mem_mb": 100.0, "cpu_s": 2.5, "procs": 2}
    assert iz.cgroup_usage(str(tmp_path / "none")) is None


def test_接口只老板() -> None:
    from poc_pharma import preview_api
    assert "_boss_only" in inspect.getsource(preview_api.isolation_zones)
