"""对内面（飞书同事身份 / Nova 进程内转派）每次大模型回包都要过计费咽喉log_cache_usage（→ usage_tracker 按当前经办人扣本
企业积分）。原来只有对外网页面记账，中央这台直连官方时对内用量漏计。"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from poc_pharma.shared import brain_tiers as bt


def _resp(blocks: list[Any], stop: str) -> SimpleNamespace:
    return SimpleNamespace(content=blocks, stop_reason=stop, model="m",
                           usage=SimpleNamespace(input_tokens=10, output_tokens=5,
                                                 cache_creation_input_tokens=0, cache_read_input_tokens=0))


class _Rec:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        return self.script.pop(0)


async def test_internal_face_bills_every_response(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.concierge import agent as m
    from poc_pharma.agents.concierge import internal_face
    monkeypatch.setattr(internal_face, "get_service_brief", AsyncMock(return_value={"今日咨询": 3}))
    seen: list[tuple[Any, str]] = []
    monkeypatch.setattr(m, "log_cache_usage", lambda r, a: seen.append((r, a)))
    r1 = _resp([SimpleNamespace(type="tool_use", id="tu_1", name="get_service_brief", input={})], "tool_use")
    r2 = _resp([SimpleNamespace(type="text", text="今天咨询 3 条，都处理了")], "end_turn")
    out = await m.PharmaConciergeAgent(_Rec([r1, r2]), model=bt.MAX).ask_internal("客服今天怎么样")
    assert "3" in out
    assert [a for _, a in seen] == ["concierge", "concierge"]          # 工具轮 + 作答轮都算
    assert seen[0][0] is r1 and seen[1][0] is r2


async def test_internal_face_billing_reaches_usage_tracker(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.concierge import agent as m
    from poc_pharma.agents.concierge import internal_face
    from poc_pharma.shared import usage_tracker
    monkeypatch.setattr(internal_face, "get_service_brief", AsyncMock(return_value={}))
    rec: list[str] = []
    monkeypatch.setattr(usage_tracker, "record", lambda resp, agent: rec.append(agent))
    r = _resp([SimpleNamespace(type="text", text="在的")], "end_turn")
    await m.PharmaConciergeAgent(_Rec([r]), model=bt.MAX).ask_internal("在吗")
    assert rec == ["concierge"]
