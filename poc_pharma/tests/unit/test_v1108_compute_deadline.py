# ruff: noqa: N802
"""写程序算图纸三四分钟，按普通问答定的作答上限把已经算出的结果掐掉、还整轮重来。锁住：计算开跑时外层上限往后推（有封顶）
/ 算过就不整轮重来 / 要算的带附件直接交 Atlas / 转发上限 600。"""
from __future__ import annotations

import asyncio
import inspect

import pytest

from poc_pharma.shared import llm_retry


async def test_计算开跑往后推作答上限_算得完就不超时():
    async def produce():
        llm_retry.extend_deadline(1.0)        # 原上限 0.1 秒，推到 1 秒
        await asyncio.sleep(0.3)
        return "算完了"
    assert await llm_retry.reply_with_retry(produce, attempts=1, deadline=0.1, label="t") == "算完了"


async def test_推后有封顶(monkeypatch):
    monkeypatch.setenv("REPLY_DEADLINE_EXTEND_CAP", "60")
    calls = {"n": 0}

    async def produce():
        calls["n"] += 1
        loop = asyncio.get_running_loop()
        llm_retry.extend_deadline(10_000)
        cm, t0 = llm_retry._DEADLINES.get()[-1]
        assert cm.when() <= t0 + 60.0 + 0.01 and cm.when() > loop.time() + 30
        return "ok"
    assert await llm_retry.reply_with_retry(produce, attempts=1, deadline=0.2, label="t") == "ok"


def test_不在作答计时里调用不出错():
    assert llm_retry.extend_deadline(30) == 0


async def test_嵌套两层都往后推_Nova里进程内转派的专员():
    async def inner():
        assert llm_retry.extend_deadline(1.0) == 2   # 专员一层 + Nova 一层
        await asyncio.sleep(0.3)
        return "专员算完"

    async def outer():
        r = await llm_retry.reply_with_retry(inner, attempts=1, deadline=0.1, label="专员")
        return "Nova：" + r
    assert await llm_retry.reply_with_retry(outer, attempts=1, deadline=0.15, label="Nova") == "Nova：专员算完"


async def test_算过就标副作用_超时也不整轮重算(monkeypatch):
    from poc_pharma.shared import compute_tool
    seen: dict = {}

    async def _post(path, payload, timeout):
        seen["timeout"] = timeout
        return {"ok": True, "run_id": "c_x", "files": [], "summary": "ok"}
    monkeypatch.setattr(compute_tool, "_post", _post)
    monkeypatch.setattr(compute_tool, "_chat_id", lambda: "dash:1:2:c1")
    ext: list = []
    monkeypatch.setattr(llm_retry, "extend_deadline", lambda s: ext.append(s) or 0)
    llm_retry._SIDE_EFFECTS.set(False)
    out = await compute_tool.compute_sandbox(code="print(1)", purpose="t")
    assert out["ok"] and ext and ext[0] >= seen["timeout"] and llm_retry._SIDE_EFFECTS.get() is True


@pytest.mark.parametrize("msg,want", [
    ("把天花灯具布置图里的 R1 按房间分一下，标出位置，给我一张表", "cockpit"),
    ("这份表帮我画个图", "cockpit"),
    ("图纸里一共多少个 R1", None),
    ("帮我看看这张图", None),
])
def test_要算的带附件直接交Atlas(msg, want):
    from poc_pharma import dashboard_api as d
    assert d._compute_route_target(msg) == want


def test_转发上限放宽到1000_两个对话入口都用上():
    from poc_pharma import dashboard_api as d
    src = inspect.getsource(d)
    assert src.count("httpx.AsyncClient(timeout=1000, headers=await internal_auth.headers() | slo_hop_headers())") == 3
    assert "locked or _compute_route_target(message) or stick" in inspect.getsource(d.dashboard_ask_multi)
    assert "_compute_route_target(message)" in inspect.getsource(d.dashboard_ask)
