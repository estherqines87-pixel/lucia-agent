"""主动上下文压缩行为锁（全清令）。

铁律：①默认关=历史原样（企业级开关·与今天行为一致）；②开了但不够长=原样；
③压缩后 user 开头/assistant 结尾严格交替 + 近期轮次原文保留；④蒸馏失败=原样(fail-open)；
⑤摘要出口过价格红线双保险(filter_rx_price→rx_scrub)；⑥缓存命中不再调 LLM；
⑦开关在 runtime_flags 面板白名单；⑧get_history 出口已接线（六 Agent 单点全覆盖）。
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import poc_pharma.shared.context_squeeze as cs


def _long_history(n: int = 16, size: int = 800) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for i in range(n):
        out.append({"role": "user", "content": f"问{i}" + "x" * size})
        out.append({"role": "assistant", "content": f"答{i}" + "y" * size})
    return out


async def test_默认关_历史原样(monkeypatch):
    # FF_CONTEXT_SQUEEZE 出厂默认开→本测改为「显式关=历史原样」（全量里被前测缓存污染过）
    from poc_pharma.shared import runtime_flags
    monkeypatch.setenv("FF_CONTEXT_SQUEEZE", "0")
    runtime_flags._CACHE.pop("FF_CONTEXT_SQUEEZE", None)
    h = _long_history()
    assert await cs.squeeze("sales", "c1", h) == h


async def test_开了但不够长_原样(monkeypatch):
    monkeypatch.setattr(cs, "_enabled", lambda: True)
    h = _long_history(2, 10)
    assert await cs.squeeze("sales", "c1", h) == h


async def test_压缩_结构与近期原文保留(monkeypatch):
    monkeypatch.setattr(cs, "_enabled", lambda: True)

    async def _sum(a: str, c: str, old: list) -> str:
        return "要点：谈妥了三件事"

    monkeypatch.setattr(cs, "_summarize", _sum)
    h = _long_history()
    r = await cs.squeeze("sales", "c1", h)
    keep_n = cs._KEEP_TURNS * 2
    assert len(r) == 2 + keep_n
    assert r[0]["role"] == "user" and "交接摘要" in r[0]["content"]
    assert r[1]["role"] == "assistant"
    assert r[2:] == h[-keep_n:], "近期轮次必须原文保留"
    roles = [m["role"] for m in r]
    assert all(roles[i] != roles[i + 1] for i in range(len(roles) - 1)), "严格交替"
    assert roles[0] == "user" and roles[-1] == "assistant"


async def test_蒸馏失败_原样failopen(monkeypatch):
    monkeypatch.setattr(cs, "_enabled", lambda: True)

    async def _sum(a: str, c: str, old: list) -> str:
        return ""

    monkeypatch.setattr(cs, "_summarize", _sum)
    h = _long_history()
    assert await cs.squeeze("sales", "c1", h) == h


async def test_摘要出口过价格红线双保险(monkeypatch):
    calls: list[str] = []
    from poc_pharma.shared import chat_memory, rx_filter, rx_scrub

    async def _no_redis():
        raise RuntimeError("cache off")

    monkeypatch.setattr(chat_memory, "_get_redis", _no_redis)

    def _frp(text: str, ctx: str) -> str:
        calls.append("filter_rx_price")
        return text

    async def _scrub(text: str) -> str:
        calls.append("rx_scrub")
        return text + "«已清洗»"

    monkeypatch.setattr(rx_filter, "filter_rx_price", _frp)
    monkeypatch.setattr(rx_scrub, "scrub_text", _scrub)

    class _Client:
        class messages:  # noqa: N801
            @staticmethod
            async def create(**kw: Any):
                return SimpleNamespace(content=[SimpleNamespace(type="text", text="早期要点若干")])

    monkeypatch.setattr(cs, "_client_get", lambda: _Client())
    out = await cs._summarize("sales", "c1", _long_history(4))
    assert out.endswith("«已清洗»"), "摘要必须走文本侧清洗出口"
    assert calls == ["filter_rx_price", "rx_scrub"], "先承重门后补缝，顺序不能反"


async def test_缓存命中_不再调LLM(monkeypatch):
    from poc_pharma.shared import chat_memory

    class _R:
        async def get(self, k: str) -> str:
            return "缓存的摘要"

    async def _r():
        return _R()

    monkeypatch.setattr(chat_memory, "_get_redis", _r)

    def _boom():
        raise AssertionError("缓存命中时不应建 LLM 客户端")

    monkeypatch.setattr(cs, "_client_get", _boom)
    assert await cs._summarize("sales", "c1", _long_history(4)) == "缓存的摘要"


def test_开关在面板白名单():
    from poc_pharma.shared.runtime_flags import TOGGLEABLE
    assert "FF_CONTEXT_SQUEEZE" in TOGGLEABLE


async def test_get_history出口已接线(monkeypatch):
    from poc_pharma.shared import chat_memory
    monkeypatch.setenv("FF_CHAT_MEMORY", "1")   # conftest 默认关·此测试要走真链路

    class _R:
        async def lrange(self, k: str, a: int, b: int) -> list[str]:
            return [json.dumps({"role": "assistant", "content": "答"}),
                    json.dumps({"role": "user", "content": "问"})]

    async def _r():
        return _R()

    monkeypatch.setattr(chat_memory, "_get_redis", _r)
    marker = [{"role": "user", "content": "被压缩过"}, {"role": "assistant", "content": "ok"}]

    async def _sq(agent: str, chat_id: str, hist: list) -> list:
        assert agent == "sales" and hist, "原历史必须先到位再压缩"
        return marker

    monkeypatch.setattr(cs, "squeeze", _sq)
    assert await chat_memory.get_history("sales", "c9") == marker
