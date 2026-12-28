"""轻量分步计时：量出一次回复各阶段耗时（「先量后优」用）。

每个阶段 mark() 一次，最后 done() 打一行 [latency] 日志，方便在容器日志里 grep 出
9 秒到底花在哪几步（入口预查 / LLM#1 / 工具+DB / LLM#2 / filter）。纯观测，无副作用。
"""
from __future__ import annotations

import time


class StepTimer:
    """累计分步耗时；mark(name) 记录「距上次 mark 的时间」到该名下。"""

    def __init__(self, label: str) -> None:
        self.label = label
        self._t0 = time.perf_counter()
        self._last = self._t0
        self.steps: dict[str, float] = {}

    def mark(self, name: str) -> None:
        now = time.perf_counter()
        self.steps[name] = self.steps.get(name, 0.0) + (now - self._last)
        self._last = now

    def done(self, extra: str = "") -> dict[str, float]:
        total = time.perf_counter() - self._t0
        parts = " ".join(f"{k}={v * 1000:.0f}ms" for k, v in self.steps.items())
        tail = f" {extra}" if extra else ""
        print(f"[latency] {self.label} total={total * 1000:.0f}ms {parts}{tail}")
        return {**self.steps, "total": total}
