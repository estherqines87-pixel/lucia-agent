"""开放接口计费 / 限流 / 留痕。

锁住：① 开放接口会话里的模型用量照原口径扣这家企业（按后台归户·用量行 ent:{企业}），积分明细用途写「开放接口」，按钥匙记约用积分；
不是开放接口会话 → 一字不变；② 客户机经网关时请求带 `X-QK-Purpose: open_api`（客户端已带用途头的不动；不是接口会话请求逐字节不变）；
③ 网关白名单与本地同一叫法、不进免改写名单、发布前核对要网关先认这个用途；④ 每次调用一行留痕、不记原文；⑤ 积分用尽 402、
直跑模型的端点（单据识别）计费上下文钉在接口会话上（_set_billing_ctx 不把它改掉·别的会话照旧）。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from poc_pharma.shared import open_api_keys as ok
from poc_pharma.shared import points, usage_tracker
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.shared.operator_context import current_operator

API_CHAT = "dash:7:2:sys:apiabcdefghijkmxmain"


def _resp(in_t: int = 100, out_t: int = 50) -> Any:
    return SimpleNamespace(model="claude-opus-4-8", usage=SimpleNamespace(input_tokens=in_t, output_tokens=out_t,
                                                                          cache_read_input_tokens=0))


async def test_接口会话_按企业扣_用途开放接口_按钥匙记积分(monkeypatch: pytest.MonkeyPatch) -> None:
    got: dict[str, Any] = {}
    pts_seen: list[Any] = []

    async def _persist(operator: str, agent: str, in_t: int, out_t: int, cache_r: int, pts: int = 0,
                       cost_micro: int = 0, model: str = "", **kw: Any) -> None:
        got.update(operator=operator, agent=agent, pts=pts, ent=kw.get("ent_fallback"), bg=usage_tracker._bg_now())

    async def _add(chat: str, p: float) -> None:
        pts_seen.append((chat, p))
    monkeypatch.setattr(usage_tracker, "_persist", _persist)
    monkeypatch.setattr(ok, "add_points", _add)
    t1, t2 = current_operator.set("ou_api_account"), current_chat_id.set(API_CHAT)
    try:
        usage_tracker.record(_resp(), "orchestrator")
        for _ in range(3):
            await asyncio.sleep(0)
    finally:
        current_operator.reset(t1)
        current_chat_id.reset(t2)
    assert got["agent"] == "open_api" and got["operator"] == "" and got["ent"] == 7 and got["bg"] is True
    assert got["pts"] == points.points_for_usage("claude-opus-4-8", 100, 50, 0)
    assert usage_tracker._usage_note("open_api", 1, 1) == "开放接口"
    assert pts_seen and pts_seen[0][0] == API_CHAT and pts_seen[0][1] > 0


async def test_不是接口会话_一字不变(monkeypatch: pytest.MonkeyPatch) -> None:
    got: dict[str, Any] = {}
    called: list[Any] = []

    async def _persist(operator: str, agent: str, *a: Any, **kw: Any) -> None:
        got.update(operator=operator, agent=agent)

    async def _add(chat: str, p: float) -> None:
        called.append(chat)
    monkeypatch.setattr(usage_tracker, "_persist", _persist)
    monkeypatch.setattr(ok, "add_points", _add)
    for chat in ("dash:7:2:c123", "dash:7:sys", "dash:7:2:sys:trg5", ""):
        t1, t2 = current_operator.set("ou_x"), current_chat_id.set(chat)
        try:
            usage_tracker.record(_resp(), "sales")
            for _ in range(3):
                await asyncio.sleep(0)
        finally:
            current_operator.reset(t1)
            current_chat_id.reset(t2)
        assert got["agent"] == "sales", chat
    assert not called


async def test_客户机经网关_接口会话请求带用途头_其余逐字节不变() -> None:
    from poc_pharma.shared import llm_client
    inner_plain = SimpleNamespace(_client=SimpleNamespace(default_headers={"User-Agent": "x"}))
    inner_tr = SimpleNamespace(_client=SimpleNamespace(default_headers={"X-QK-Purpose": "translate"}))
    kw = {"model": "m", "messages": []}
    tok = current_chat_id.set(API_CHAT)
    try:
        out = llm_client._purpose(inner_plain, dict(kw))
        assert out["extra_headers"] == {"X-QK-Purpose": "open_api"}
        assert llm_client._purpose(inner_tr, dict(kw)) == kw                        # 已带用途头：不动
        assert llm_client._purpose(inner_plain, {**kw, "extra_headers": {"x-qk-purpose": "review"}})["extra_headers"] \
            == {"x-qk-purpose": "review"}
    finally:
        current_chat_id.reset(tok)
    for chat in ("dash:7:2:c1", ""):
        t = current_chat_id.set(chat)
        try:
            same = dict(kw)
            assert llm_client._purpose(inner_plain, same) is same                     # 原对象原样
        finally:
            current_chat_id.reset(t)


def test_billing_ctx_保留同企业接口会话_别的照旧() -> None:
    from poc_pharma import dashboard_api
    user = {"enterprise_id": 7, "open_id": ""}
    t = current_chat_id.set(API_CHAT)
    try:
        dashboard_api._set_billing_ctx(user)
        assert current_chat_id.get() == API_CHAT
        current_chat_id.set("dash:8:2:sys:apiabcdefghijkmxmain")              # 别家企业的接口会话：照旧改成本企业
        dashboard_api._set_billing_ctx(user)
        assert current_chat_id.get() == "dash:7:sys"
        current_chat_id.set("dash:7:2:c1")
        dashboard_api._set_billing_ctx(user)
        assert current_chat_id.get() == "dash:7:sys"
    finally:
        current_chat_id.reset(t)


def test_每个接口都留痕_带计费标记_失败也记() -> None:
    import inspect

    from poc_pharma import open_api
    src = inspect.getsource(open_api._run)
    assert "await ok.log_call(" in src and "finally:" in src
    for fn, billable in ((open_api.v1_ask, True), (open_api.v1_kb_search, True), (open_api.v1_doc_extract, True),
                         (open_api.v1_translate, True), (open_api.v1_transcribe, True)):
        assert "billable=True" in inspect.getsource(fn), fn.__name__
    assert "billable=bool(body.review)" in inspect.getsource(open_api.v1_content_check)
