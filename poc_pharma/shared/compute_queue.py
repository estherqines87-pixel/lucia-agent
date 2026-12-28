"""计算沙箱·按机器配置定上限、多人同时用（main 侧·单进程）。

原来 main 里一把 `Semaphore(1)`：全公司同时只能跑一个计算，后来的排在后面等。现在：
- **并发数**＝min(计算容器个数, 这台机器扛得住的个数)。计算容器个数 = `LUCIA_COMPUTE_SOCK` 里逗号隔开的套接字个数（每个容器一个
  套接字·编排要加 compute_2…compute_N 见交接）；机器扛得住的 = 核数的一半、(内存 − 预留) ÷ 每个作业的内存，取小
  （`COMPUTE_CONCURRENCY` 显式写了就以它为准·仍不超过容器个数）。只配一个套接字 = 和原来一样同时一个。
- **单次上限按机器档位**：小 / 中机器保持原来的每个作业 1.5GB（不让已有的计算变得算不动）、大（≥ 32GB 且 ≥ 8 核）3GB——
  只是 main 请求的上限，作业代理还会按自己的天花板再收紧（`ceilings()`），容器内存上限由编排定，绝不会超。
- **排队公平**：按人轮流——一个人连发十个计算，不会把别人挤到最后；每个人自己的按先来后到。
- **内存余量准入**照旧（`COMPUTE_MIN_FREE_MB`）。
- 计数给 「跑满 / 排队告警」用：`stats()`（同进程）与内部接口 `GET /api/internal/compute/stats`（接口约定见交接）。
"""
from __future__ import annotations

import asyncio
import os
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def host() -> dict[str, int]:
    """这台机器：核数、内存总量（MB）。读不到按小机器算。"""
    cores = os.cpu_count() or 1
    mem = 0
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    mem = int(line.split()[1]) // 1024
                    break
    except (OSError, ValueError):
        mem = 0
    return {"cores": int(cores), "mem_mb": int(mem)}


def tier(h: dict[str, int] | None = None) -> str:
    h = h or host()
    if h["mem_mb"] >= 32 * 1024 and h["cores"] >= 8:
        return "large"
    if h["mem_mb"] >= 8 * 1024 and h["cores"] >= 4:
        return "medium"
    return "small"


TIER_MEM = {"small": 1536, "medium": 1536, "large": 3072}   # 小 / 中机器保持原来的 1.5GB（不让已有的计算变得算不动），大机器给更多


def sockets() -> list[str]:
    from poc_pharma.shared import compute_client
    return compute_client.sock_paths()


def machine_cap(h: dict[str, int] | None = None) -> int:
    h = h or host()
    if os.getenv("COMPUTE_CONCURRENCY"):
        return _int_env("COMPUTE_CONCURRENCY", 1, 1, 64)
    per_job = _int_env("COMPUTE_JOB_MEM_MB", 2048, 256, 65536)
    reserve = _int_env("COMPUTE_HOST_RESERVE_MB", 4096, 0, 1 << 20)
    by_mem = max(1, (max(0, h["mem_mb"] - reserve)) // per_job) if h["mem_mb"] else 1
    return max(1, min(h["cores"] // 2 or 1, by_mem))


def capacity() -> int:
    n = len(sockets())
    return max(1, min(n or 1, machine_cap()))


def job_mem_mb(requested: int) -> int:
    """单个作业的内存上限：env 显式值优先；否则按机器档位（不超过 4096·代理还会再收紧）。"""
    if os.getenv("COMPUTE_SUBPROC_MEM_MB"):
        return requested
    return max(256, min(4096, TIER_MEM[tier()]))


@dataclass
class _Waiter:
    fut: asyncio.Future[int]
    since: float


@dataclass
class FairQueue:
    """按人轮流的排队器（单进程·asyncio）。槽位号 i ↔ 第 i 个计算容器套接字。"""
    busy: dict[int, str] = field(default_factory=dict)                 # 槽位 → 谁在用
    waiting: OrderedDict[str, deque[_Waiter]] = field(default_factory=OrderedDict)
    counters: dict[str, float] = field(default_factory=lambda: {
        "admitted_total": 0, "queued_total": 0, "timeouts_total": 0, "full_seconds_total": 0.0, "max_queue_seen": 0})
    full_since: float | None = None

    def _free_slot(self, cap: int) -> int | None:
        for i in range(cap):
            if i not in self.busy:
                return i
        return None

    def _mark_full(self, cap: int) -> None:
        full = len(self.busy) >= cap
        now = time.monotonic()
        if full and self.full_since is None:
            self.full_since = now
        elif not full and self.full_since is not None:
            self.counters["full_seconds_total"] += now - self.full_since
            self.full_since = None

    def queued(self) -> int:
        return sum(len(q) for q in self.waiting.values())

    async def acquire(self, who: str, timeout: float) -> int | None:
        cap = capacity()
        slot = self._free_slot(cap) if not self.queued() else None
        if slot is not None:
            self.busy[slot] = who
            self.counters["admitted_total"] += 1
            self._mark_full(cap)
            return slot
        loop = asyncio.get_running_loop()
        w = _Waiter(loop.create_future(), time.monotonic())
        self.waiting.setdefault(who, deque()).append(w)
        self.counters["queued_total"] += 1
        self.counters["max_queue_seen"] = max(self.counters["max_queue_seen"], self.queued())
        self._mark_full(cap)
        try:
            got = await asyncio.wait_for(asyncio.shield(w.fut), timeout=max(0.1, timeout))
            return got
        except TimeoutError:
            self._abandon(who, w)
            self.counters["timeouts_total"] += 1
            return None
        except asyncio.CancelledError:
            # 附注：等待中的调用方被取消（外层超时 / 请求断开）——原来只认 TimeoutError，被 shield 护着的等待项还留在队里，之后
            # release() 照样把槽位分给它，没人再还 → 这个槽位永久占住。
            self._abandon(who, w)
            raise

    def _abandon(self, who: str, w: _Waiter) -> None:
        """放弃一个等待项：刚好已被分到槽位 → 还回去；否则作废（release 会跳过作废的）；再从队里摘掉。"""
        if w.fut.done() and not w.fut.cancelled():
            self.release(w.fut.result())
        else:
            w.fut.cancel()
        self._drop(who, w)

    def _drop(self, who: str, w: _Waiter) -> None:
        q = self.waiting.get(who)
        if q is not None:
            try:
                q.remove(w)
            except ValueError:
                pass
            if not q:
                self.waiting.pop(who, None)

    def release(self, slot: int) -> None:
        self.busy.pop(slot, None)
        cap = capacity()
        # 按人轮流：排最前的那个人拿一个、然后他排到队尾
        while self.waiting and len(self.busy) < cap:
            who, q = next(iter(self.waiting.items()))
            w = q.popleft()
            if q:
                self.waiting.move_to_end(who)
            else:
                self.waiting.pop(who, None)
            if w.fut.done():
                continue
            free = self._free_slot(cap)
            if free is None:          # 理论上不会（busy 不满 cap 必有空槽）：放回队首、等下一次释放
                self.waiting.setdefault(who, deque()).appendleft(w)
                self.waiting.move_to_end(who, last=False)
                break
            self.busy[free] = who
            self.counters["admitted_total"] += 1
            w.fut.set_result(free)
        self._mark_full(cap)

    def stats(self) -> dict[str, Any]:
        cap = capacity()
        now = time.monotonic()
        oldest = min((w.since for q in self.waiting.values() for w in q), default=None)
        full_total = self.counters["full_seconds_total"] + ((now - self.full_since) if self.full_since else 0.0)
        h = host()
        return {"capacity": cap, "sockets": len(sockets()), "machine_cap": machine_cap(h), "tier": tier(h),
                "running": len(self.busy), "queued": self.queued(), "queued_users": len(self.waiting),
                "oldest_wait_s": round(now - oldest, 1) if oldest is not None else 0.0,
                "full_now": len(self.busy) >= cap, "full_for_s": round(now - self.full_since, 1) if self.full_since else 0.0,
                "full_seconds_total": round(full_total, 1), "admitted_total": int(self.counters["admitted_total"]),
                "queued_total": int(self.counters["queued_total"]), "timeouts_total": int(self.counters["timeouts_total"]),
                "max_queue_seen": int(self.counters["max_queue_seen"])}


QUEUE = FairQueue()


def stats() -> dict[str, Any]:
    """给 「跑满 / 排队告警」：同进程直接调；跨进程走 GET /api/internal/compute/stats。"""
    return QUEUE.stats()


def reset_for_test() -> None:
    global QUEUE
    QUEUE = FairQueue()
