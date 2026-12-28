"""配置变更订阅的连接泄漏行为锁（主服务每 7 秒漏一个订阅连接，漏到句柄上限后全站 500「Too many open files」·72 小时内报了
64 次·靠健康巡检重启续命）。

根因：本模块 Redis 客户端带 socket_timeout=2，`pubsub.listen()` 空闲 2 秒就抛超时 →
重新订阅却不关旧订阅。锁两件事：①空闲不再触发重订阅 ②任何退出路径都关掉本次订阅。"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from poc_pharma.shared import feishu_provision as fp

_SRC = pathlib.Path(fp.__file__).read_text()
_REAL_SLEEP = asyncio.sleep          # 测试里会把 asyncio.sleep 换成快进版，这里留一份真的


class _PubSub:
    def __init__(self, script: list) -> None:
        self.script = script            # 依次返回：None=空闲 / dict=消息 / Exception=断线
        self.closed = False
        self.subscribed: list[str] = []

    async def subscribe(self, ch: str) -> None:
        self.subscribed.append(ch)

    async def get_message(self, ignore_subscribe_messages: bool = False, timeout: float | None = None):  # noqa: ANN201
        assert timeout is not None and timeout < 2, "轮询超时必须短于客户端 socket_timeout（否则仍会抛超时）"
        await _REAL_SLEEP(0)
        if not self.script:
            await asyncio.Event().wait()   # 脚本放完=一直空闲，等测试取消
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def aclose(self) -> None:
        self.closed = True


class _Redis:
    def __init__(self, scripts: list[list]) -> None:
        self.scripts = scripts
        self.made: list[_PubSub] = []

    def pubsub(self) -> _PubSub:
        assert all(p.closed for p in self.made), "上一个订阅还没关就又开了一个=泄漏"
        ps = _PubSub(self.scripts.pop(0) if self.scripts else [])
        self.made.append(ps)
        return ps


async def _run(monkeypatch: pytest.MonkeyPatch, scripts: list[list], ticks: int = 30) -> tuple[_Redis, list[int]]:
    r = _Redis(scripts)

    async def _get() -> _Redis:
        return r
    monkeypatch.setattr(fp, "_get_redis", _get)

    async def _fast(_s: float) -> None:       # 把断线后的 5 秒等待缩成一拍
        await _REAL_SLEEP(0)
    monkeypatch.setattr(asyncio, "sleep", _fast)
    calls: list[int] = []
    task = asyncio.create_task(fp.listen_changes(lambda: calls.append(1)))
    for _ in range(ticks):
        await _REAL_SLEEP(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return r, calls


async def test_空闲不重订阅_收到消息才回调(monkeypatch: pytest.MonkeyPatch) -> None:
    msg = {"type": "message", "data": "1"}
    r, calls = await _run(monkeypatch, [[None, None, None, msg, None, None]])
    assert len(r.made) == 1, "空闲（get_message 返回 None）绝不该重建订阅"
    assert calls == [1]
    assert r.made[0].subscribed == [fp._CHANGE_CHANNEL]
    assert r.made[0].closed, "任务被取消时也要关掉订阅"


async def test_断线重订阅前先关旧订阅(monkeypatch: pytest.MonkeyPatch) -> None:
    r, _ = await _run(monkeypatch, [[None, ConnectionError("boom")], [None, TimeoutError("t")], [None]], ticks=80)
    assert len(r.made) == 3, f"两次断线应各重订阅一次（实际 {len(r.made)}）"
    assert all(p.closed for p in r.made), "每个订阅（含最后一个）退出时都必须关闭"


def test_源码不再用阻塞式listen() -> None:
    blk = _SRC[_SRC.index("async def listen_changes"):_SRC.index("# ── 业务台账 base")]
    assert ".listen()" not in blk.split('"""', 2)[2], "socket_timeout 客户端上禁用阻塞 listen()"
    assert "finally:" in blk and "await pubsub.aclose()" in blk
    assert "except asyncio.CancelledError:\n            raise" in blk
