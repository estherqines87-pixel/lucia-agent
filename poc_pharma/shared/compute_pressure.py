"""计算环境跑满 / 排队太久告警。

计算环境同一时刻只跑一个作业（compute_api._SEM·上限由 按机器定），后面的人排队等；排太久 / 等到超时也没排上，原来没人
知道——老板只看到 AI 同事说「计算环境正忙」。这里只**计数与告警**，不改准入、不改限额：
  · compute_api 在排队前后各调一次 `enter()` / `leave()`（最小接线三行）；
  · 排上了但等了 ≥ COMPUTE_QUEUE_ALERT_S（默认 120）秒 → Argus 低级「计算排队太久」（每天一条·事件型 1 天归档）；
  · 等到超时也没排上（= 跑满）→ Argus 中级「计算环境跑满了」；同一小时第 COMPUTE_BUSY_ALERT_N（默认 3）次起升高级；
  · 同时排队的人数 ≥ COMPUTE_QUEUE_ALERT_DEPTH（默认 3）→ 低级「计算排队太久」（说明排队人数）；
  · 中央自家企业（我方托管栈）另走运维值守（alert_notify·节流 30 分钟）。
只带等了多少秒 / 排了几个人 / 本小时几次，不带程序、文件、对话任何内容。总开关 FF_COMPUTE_PRESSURE_ALERT（env 或企业覆盖层·
出厂开·=0 关；只管告警、不改准入）。
main 是单进程（与 compute_api._STUCK 同一前提），计数放进程里。
"""
from __future__ import annotations

import os
import time
from collections import deque
from datetime import UTC, datetime
from typing import Any

FLAG = "FF_COMPUTE_PRESSURE_ALERT"
TITLE_SLOW = "计算排队太久"
TITLE_FULL = "计算环境跑满了"

_STATE: dict[str, Any] = {"waiting": 0, "last_wait_s": 0.0, "max_waiting": 0}
_BUSY: deque[float] = deque(maxlen=200)


def _int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def slow_s() -> int:
    return _int("COMPUTE_QUEUE_ALERT_S", 120)


def depth_n() -> int:
    return _int("COMPUTE_QUEUE_ALERT_DEPTH", 3)


def busy_n() -> int:
    return _int("COMPUTE_BUSY_ALERT_N", 3)


def _day() -> str:
    return datetime.now(UTC).strftime("%Y%m%d")


def _on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(int(eid), FLAG, default=True)   # 出厂开（只告警·不改行为）
    except Exception:  # noqa: BLE001 - 读不到开关按出厂默认（开）
        return True


def _signal(eid: Any, code: str, sev: str, title: str, detail: str) -> None:
    try:
        from poc_pharma.shared import argus
        argus.signal_nowait(eid, argus.Finding(code, f"{code}:{_day()}", sev, title, detail, ttl=86400))
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import hosting, tenant
        if hosting.is_hosted() and tenant.is_home(int(eid)):
            import asyncio

            from poc_pharma.shared import alert_notify
            t = asyncio.get_running_loop().create_task(alert_notify.alert(
                f"计算环境｜{title}", detail, key=f"compute_pressure:{code}", throttle_sec=1800,
                severity="urgent" if sev == "high" else "normal"))
            _BG.add(t)
            t.add_done_callback(_BG.discard)
    except Exception:  # noqa: BLE001
        pass


_BG: set[Any] = set()


def enter(eid: Any) -> dict[str, Any]:
    """开始排队（拿准入之前调）。返回令牌，排完交给 leave()。"""
    _STATE["waiting"] += 1
    _STATE["max_waiting"] = max(int(_STATE["max_waiting"]), int(_STATE["waiting"]))
    n = int(_STATE["waiting"]) - 1          # 前面还有几个在排（含正在跑的那一个之外的）
    if n >= depth_n() and _on(eid):
        _signal(eid, "sys.compute_queue", "low", TITLE_SLOW,
                f"现在有 {n + 1} 个计算任务在排队（计算环境同一时刻只跑一个），AI 同事要多等一会儿。"
                "经常这样可以错开大批量计算，或联系服务方加大计算资源。")
    return {"t0": time.monotonic(), "eid": eid}


def leave(token: dict[str, Any], *, admitted: bool) -> float:
    """排队结束（拿到准入 = admitted，等到超时没排上 = 跑满）。返回等了多少秒。"""
    _STATE["waiting"] = max(0, int(_STATE["waiting"]) - 1)
    waited = round(max(0.0, time.monotonic() - float(token.get("t0") or time.monotonic())), 1)
    _STATE["last_wait_s"] = waited
    eid = token.get("eid")
    if not _on(eid):
        return waited
    if not admitted:
        now = time.time()
        _BUSY.append(now)
        n = sum(1 for t in _BUSY if now - t <= 3600)
        sev = "high" if n >= busy_n() else "medium"
        _signal(eid, "sys.compute_full", sev, TITLE_FULL,
                f"有计算任务排了 {int(waited)} 秒还是没排上（计算环境一直被占着），这一小时已经第 {n} 次。"
                "AI 同事会告诉用户「计算环境正忙」；经常这样请联系服务方加大计算资源。")
    elif waited >= slow_s():
        _signal(eid, "sys.compute_queue", "low", TITLE_SLOW,
                f"有计算任务排了 {int(waited)} 秒才轮到（计算环境同一时刻只跑一个）。经常这样可以错开大批量计算。")
    return waited


def snapshot() -> dict[str, Any]:
    """当前排队情况（给系统页 / 巡检看·只有计数）。"""
    now = time.time()
    return {"waiting": int(_STATE["waiting"]), "max_waiting": int(_STATE["max_waiting"]),
            "last_wait_s": float(_STATE["last_wait_s"]), "busy_1h": sum(1 for t in _BUSY if now - t <= 3600)}


def _reset_for_test() -> None:
    _STATE.update(waiting=0, last_wait_s=0.0, max_waiting=0)
    _BUSY.clear()
