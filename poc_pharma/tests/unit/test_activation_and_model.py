"""CDK 激活门 + 「点什么=什么」模型解析测试。

- _blocked_until_activated：企业未激活→拦(True)；active/解析不到/异常→放行(False·fail-open)。
- model_registry：chat_id `dash:{eid}` 优先按企业解析→杜绝没绑飞书就悄悄回落默认。
"""
from __future__ import annotations

from poc_pharma.shared import model_registry, service_base


# ── CDK 激活门 ──
async def test_gate_blocks_pending_enterprise(monkeypatch):
    async def _eid(op, cid):
        return 7

    async def _status(eid):
        return "pending"

    monkeypatch.setattr("poc_pharma.shared.webauth.enterprise_id_of", _eid)
    monkeypatch.setattr("poc_pharma.shared.webauth.enterprise_status", _status)
    assert await service_base._blocked_until_activated("op", "dash:7:u1") is True


async def test_gate_allows_active_enterprise(monkeypatch):
    async def _eid(op, cid):
        return 7

    async def _status(eid):
        return "active"

    monkeypatch.setattr("poc_pharma.shared.webauth.enterprise_id_of", _eid)
    monkeypatch.setattr("poc_pharma.shared.webauth.enterprise_status", _status)
    assert await service_base._blocked_until_activated("op", "dash:7:u1") is False


async def test_gate_allows_when_no_enterprise(monkeypatch):
    async def _eid(op, cid):
        return None       # 单实例/未绑/demo → 解析不到

    monkeypatch.setattr("poc_pharma.shared.webauth.enterprise_id_of", _eid)
    assert await service_base._blocked_until_activated("", "") is False


async def test_gate_failopen_on_error(monkeypatch):
    async def _boom(op, cid):
        raise RuntimeError("db down")

    monkeypatch.setattr("poc_pharma.shared.webauth.enterprise_id_of", _boom)
    assert await service_base._blocked_until_activated("op", "cid") is False  # 不误锁


# ── 模型「点什么=什么」：chat_id 企业解析优先 ──
def test_eid_from_chat_id():
    assert model_registry._eid_from_chat_id("dash:5:u1") == 5
    assert model_registry._eid_from_chat_id("oc_feishu_chat") is None
    assert model_registry._eid_from_chat_id("dash:abc:x") is None
    assert model_registry._eid_from_chat_id(None) is None


async def test_set_request_model_prefers_enterprise(monkeypatch):
    """Dashboard chat_id 带 eid → 用企业选定模型，不看 operator（没绑飞书也生效）。"""
    seen = {}

    async def _by_ent(eid):
        seen["ent"] = eid
        return "claude-sonnet-4-6"

    async def _by_op(op):
        seen["op"] = op
        return "should-not-be-used"

    monkeypatch.setattr(model_registry, "resolve_for_enterprise", _by_ent)
    monkeypatch.setattr(model_registry, "resolve_for_operator", _by_op)
    await model_registry.set_request_model("someone", "dash:9:u2")
    assert model_registry.current_model.get("") == "claude-sonnet-4-6"
    assert seen.get("ent") == 9 and "op" not in seen   # 企业解析命中就不再看 operator


async def test_set_request_model_falls_back_to_operator(monkeypatch):
    """飞书路径(chat_id 非 dash)→ 回退按 operator open_id 解析。"""
    async def _by_ent(eid):
        return None

    async def _by_op(op):
        return "claude-opus-4-8"

    monkeypatch.setattr(model_registry, "resolve_for_enterprise", _by_ent)
    monkeypatch.setattr(model_registry, "resolve_for_operator", _by_op)
    await model_registry.set_request_model("openid123", "oc_feishu")
    assert model_registry.current_model.get("") == "claude-opus-4-8"
