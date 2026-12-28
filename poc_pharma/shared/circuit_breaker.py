"""轻量异步熔断器（第五章 韧性）。

外部依赖（Claude / 飞书）持续挂掉时，别让每个请求都白等到死线——连续失败 N 次就「跳闸」，
之后一段时间直接快速失败（降级），冷却后半开放一个试探：成功→合闸恢复，失败→继续跳闸。
作用：① 爆炸半径——挂掉的依赖不拖垮整条链路（不堆积慢请求）；② 降级活着——快速回兜底而非干等。

纯内存、单进程、无外部依赖。clock 可注入便于单测。
"""

from __future__ import annotations

import time


class CircuitOpenError(Exception):
    """熔断打开期间调用被快速拒绝（调用方应走降级/兜底）。"""


class AsyncCircuitBreaker:
    """三态熔断器：closed(正常) → open(跳闸快速失败) → half_open(冷却后试探)。"""

    def __init__(
        self,
        name: str,
        *,
        fail_threshold: int = 5,
        reset_timeout: float = 30.0,
        clock=time.monotonic,  # type: ignore[assignment]
    ) -> None:
        self.name = name
        self.fail_threshold = max(1, fail_threshold)
        self.reset_timeout = reset_timeout
        self._clock = clock
        self._fails = 0
        self._state = "closed"
        self._opened_at = 0.0

    @property
    def state(self) -> str:
        return self._state

    def allow(self) -> bool:
        """现在允许放行吗？open 且冷却已到 → 转 half_open 放一个试探；open 未到 → 拒绝。"""
        if self._state == "open":
            if self._clock() - self._opened_at >= self.reset_timeout:
                self._state = "half_open"
                return True
            return False
        return True

    def record_success(self) -> None:
        """成功 → 清零、合闸。"""
        self._fails = 0
        self._state = "closed"

    def record_failure(self) -> None:
        """失败 → 累计；half_open 试探失败或达阈值 → 跳闸。"""
        self._fails += 1
        if self._state == "half_open" or self._fails >= self.fail_threshold:
            self._state = "open"
            self._opened_at = self._clock()
