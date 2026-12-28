"""新旗舰升级准备·中央网关锁：改写模型后按最终目标适配请求体 + 客户可见面零模型名。

- 现网流量（无适配头、非新旗舰）：转发给上游的请求体与客户端发来的**完全相同**、头不多不少。
- 旧版客户端发 4.8 形状、服务方后台给企业指派了 opus55 → 网关补适配（不然上游 400）。
- 客户端已按新旗舰适配（带 x-qk-compat: v55）→ 网关不重复加工；若被改写成别的模型 → 撤回适配。
- 回执抹名：上游回的真实型号出网关前换代号；扣分备注不含型号。
"""
from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from poc_pharma.shared import brain_tiers as bt
from poc_pharma.shared import model_compat as mc

M48, M55 = bt.MAX, bt.MAX55


class _Resp:
    def __init__(self, status: int, data: dict[str, Any]) -> None:
        self.status_code = status
        self._data = data
        self.text = json.dumps(data)

    def json(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)


class _FakeHTTP:
    def __init__(self, resp: _Resp) -> None:
        self._resp = resp
        self.calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    async def post(self, url: str, json: Any = None, headers: Any = None) -> _Resp:  # noqa: A002
        self.calls.append((url, copy.deepcopy(json), dict(headers or {})))
        return self._resp

    async def aclose(self) -> None:
        pass


def _ok(model: str) -> _Resp:
    return _Resp(200, {"id": "m", "type": "message", "model": model, "stop_reason": "end_turn",
                       "content": [{"type": "text", "text": "ok"}],
                       "usage": {"input_tokens": 10, "output_tokens": 20}})


def _nova48() -> dict[str, Any]:
    return {"model": M48, "max_tokens": 1024, "stream": False, "system": "S",
            "tools": [{"name": "route_to_aria", "description": "d",
                       "input_schema": {"type": "object", "properties": {}}}],
            "tool_choice": {"type": "any"},
            "messages": [{"role": "user", "content": "让 Aria 查库存"}]}


def test_撤回_历史中段的要求消息也剥掉_第二轮不还原强制(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"model": M55, "max_tokens": 10240, "stream": False,
            "thinking": {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
            "output_config": {"effort": "medium"},
            "messages": [{"role": "user", "content": "q"},
                         {"role": "system", "content": mc.steer_text({"type": "any"})},
                         {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "x",
                                                            "input": {}}]},
                         {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t",
                                                       "content": "ok"}]}]}
    out = mc.sanitize_body(bt.STD, body, full=True)
    assert [m["role"] for m in out["messages"]] == ["user", "assistant", "user"]
    assert "tool_choice" not in out
    assert body["messages"][1]["role"] == "system"              # 不改原对象
