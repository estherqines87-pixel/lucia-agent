# ruff: noqa: N802, N806
"""经开放接口 / AI 工具接入（`/v1/ask`、`ask_colleague`）进来的会话不享受「老板直办」改价。

审计标的是「疑似」（没起同事进程）。这里在改价闸这一处复现并锁：会话号是开放接口的系统会话
（`dash:{企业}:{账号}:sys:api{钥匙}x{会话}`·open_api.ask_once 与 mcp_server 都用它）、发起人是老板 →
修之前 `_gate` 直接放行（写库）；修之后一律落审批单（老板到 Lucia 里批·批准要再验身份），批准后照原来的续办链放行。
界面 / 飞书等别的会话里的老板直办、额度内直办一字没动。
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from poc_pharma.agents.client.capabilities import price_admin as cap
from poc_pharma.db import price_admin as pa
from poc_pharma.shared import open_api_keys as ok

API_CHAT = ok.chat_id_for(1, 1, "abcdef123456", "c1")
MCP_CHAT = ok.chat_id_for(1, 1, "abcdef123456", "c1", via="mcp")
HUB_CHAT = "dash:1:1:c1"


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(cap, "fetch_product_by_id",
                        AsyncMock(return_value={"product_id": "P1", "product_name": "维C", "category": "OTC"}))
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr("poc_pharma.shared.rx_categories.sensitive_categories", lambda: frozenset({"受管制品类"}))
    added = AsyncMock(return_value={"ok": True, "row": {"price_id": 11}})
    monkeypatch.setattr(pa, "add_price", added)
    submitted = AsyncMock(return_value=42)
    monkeypatch.setattr("poc_pharma.shared.approval_gate.submit", submitted)
    monkeypatch.setattr("poc_pharma.shared.approval_gate.consume_approved", AsyncMock(return_value=None))
    monkeypatch.setattr(cap, "_grace_open", AsyncMock(return_value=False))
    monkeypatch.setattr(pa, "change_warnings", AsyncMock(return_value=[]))
    monkeypatch.setattr(cap, "_emit", AsyncMock())
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_kind", AsyncMock(return_value=""))
    return {"added": added, "submitted": submitted, "mp": monkeypatch}


def _as(monkeypatch: pytest.MonkeyPatch, subj: str, role: str, name: str = "") -> None:
    from poc_pharma.shared import rbac
    monkeypatch.setattr(rbac, "subject_key", lambda: subj)
    monkeypatch.setattr(rbac, "role_of", lambda s: role)
    monkeypatch.setattr(rbac, "name_of", lambda s: name)


def _chat(cid: str) -> None:
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set(cid)


def test_会话号形状_接口与AI工具接入都带同一个标记() -> None:
    assert cap._via_api(API_CHAT) and cap._via_api(MCP_CHAT)
    assert not cap._via_api(HUB_CHAT) and not cap._via_api("") and not cap._via_api("oc_abc")
    assert not cap._via_api("dash:1:1:sys:trg12"), "别的系统会话（条件触发等）不算"
    assert ok.key_of_chat(API_CHAT) == (1, "abcdef123456")


@pytest.mark.parametrize("chat", [API_CHAT, MCP_CHAT])
async def test_老板钥匙经接口一句话改价_不直办_落审批单(world: dict[str, Any], chat: str) -> None:
    _as(world["mp"], "web:1", "boss", "王总")
    _chat(chat)
    r = await cap.set_product_price("P1", kind="normal", wholesale_price=1)
    assert r["status"] == "pending_approval" and r["ticket"] == 42
    assert "#42" in r["reply"] and "再验身份" in r["reply"] and "不会直接生效" in r["reply"]
    world["added"].assert_not_awaited()
    args = world["submitted"].await_args
    assert args.args[0] == chat and args.args[1] == "client" and args.args[2].startswith("【改价】")
    # 调用方再回一句「确认」（复述护栏那一步）也一样
    r2 = await cap.set_product_price("P1", kind="normal", wholesale_price=1, confirm=True)
    assert r2["status"] == "pending_approval"
    world["added"].assert_not_awaited()
    _chat("")


async def test_接口来的会话里额度内也不直办(world: dict[str, Any]) -> None:
    from poc_pharma.shared import quota_gate
    _as(world["mp"], "web:2", "manager", "周经理")

    async def _quota(measure: Any) -> dict[str, Any]:
        return {"status": "pass", "item": "price_change_pct", "value": 3.0, "limit": 10.0, "source": "role",
                "measure": {"item": "price_change_pct", "value": 3.0}}
    world["mp"].setattr(quota_gate, "price_quota", _quota)
    _chat(HUB_CHAT.replace(":1:c1", ":2:c1"))
    assert await cap._gate("【改正常价】x", {"item": "price_change_pct", "value": 3.0}) is None, "对话里额度内直办（没改）"
    world["submitted"].assert_not_awaited()
    _chat(ok.chat_id_for(1, 2, "abcdef123456", "c1"))
    g = await cap._gate("【改正常价】x", {"item": "price_change_pct", "value": 3.0})
    assert g and g["status"] == "pending_approval"
    assert world["submitted"].await_args.kwargs["measure"] == {"item": "price_change_pct", "value": 3.0}
    _chat("")


async def test_批准之后_同一句话照原来的续办链放行(world: dict[str, Any]) -> None:
    _as(world["mp"], "web:1", "boss", "王总")
    _chat(API_CHAT)
    world["mp"].setattr(cap, "_grace_open", AsyncMock(return_value=True))      # 老板在 Lucia 里批过这句话
    r = await cap.set_product_price("P1", kind="normal", wholesale_price=32)
    assert r["status"] == "ok"
    world["added"].assert_awaited()
    world["submitted"].assert_not_awaited()
    _chat("")


async def test_界面和飞书会话里的老板直办没变(world: dict[str, Any]) -> None:
    for subj, chat in (("web:1", HUB_CHAT), ("ou_boss", "oc_p2p_1"), ("web:1", "dash:1:sess")):
        _as(world["mp"], subj, "boss", "王总")
        _chat(chat)
        r = await cap.set_product_price("P1", kind="normal", wholesale_price=32)
        assert r["status"] == "ok", chat
    world["submitted"].assert_not_awaited()
    _chat("")


# ── attack ⚪7：开放接口建的审批单不能被同一把钥匙在对话里核销 ─────────────────────────────
def test_审批单的会话号_问同事那条路怎么写都对不上() -> None:
    from poc_pharma import open_api
    for via in ("", "mcp"):
        ctx = {"eid": 7, "user": {"user_id": 2}, "key_id": "abcdefghijkm", "via": via}
        appr = open_api._appr_chat(ctx)
        assert appr.endswith(open_api.APPR_CHAT_TAIL) and ok.key_of_chat(appr) == (7, "abcdefghijkm")
        assert appr.startswith("dash:7:2:sys:api"), "企业 / 账号 / 系统会话口径没变（计费、归属照旧认得出）"
        for conv in ("appr", "appr.appr", "appr.", ".appr", "APPR", "appr appr", "appr\x00.appr", "apprappr", "", "main",
                     "appr.mcp", "appr.mcp.appr"):
            assert open_api._chat(ctx, conv) != appr, conv
        assert "." not in ok.conv_of("appr.appr") and ok.conv_of("a.b-c d") == "abcd"


async def test_建审批单用的是错开的会话号(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import open_api
    from poc_pharma.shared import approval_gate
    seen: list[str] = []

    async def _submit(chat_id: str, agent: str, task: str, reason: str, payload: Any = None,
                      requester_uid: Any = None, measure: Any = None) -> int:
        seen.append(chat_id)
        return 7

    async def _inbound(text: str, eid: int, chat_id: str) -> tuple[str, bool]:
        seen.append(chat_id)
        return text, False
    monkeypatch.setattr(approval_gate, "submit", _submit)
    monkeypatch.setattr(open_api.safety, "inbound", _inbound)
    monkeypatch.setenv("APPROVAL_GATE", "1")
    ctx = {"eid": 7, "user": {"user_id": 2, "role": "sales"}, "key_id": "abcdefghijkm", "key": {"name": "OA"}}
    out = await open_api.approval_create(ctx, open_api.OpenApiApprovalBody(title="采购 50 台电脑"))
    assert out["ticket_id"] == 7 and seen and set(seen) == {open_api._appr_chat(ctx)}
    assert open_api._chat(ctx, "appr") not in seen
