"""主题页板块门行为锁（立·计费只按积分改写）。

背景：distill_topic 函数本身不设门；主题页「立即重蒸」直接调它。取消后改成：所有企业可重蒸、按积分扣，但**必须过积分闸
**（积分用尽 / 透支封顶 → 402，不能因为拆付费档位而松掉）。本锁钉死三件事：
1. distill 动作必须过积分闸（_points_gate·402 + X-QK-402: points，不再有「未开通 403」）；
2. distill 动作必须钉计费上下文（_set_billing_ctx·消耗记到本企业）；
3. 查看/标记失效/删除不设门——「已沉淀资产永远归客户」铁律。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from poc_pharma import dashboard_api

_SRC = Path(dashboard_api.__file__).read_text(encoding="utf-8")


def _action_block() -> str:
    """截出主题页 action 端点函数体（从定义到下一个 @router）。"""
    i = _SRC.index("async def kb_topic_page_action")
    j = _SRC.index("@router", i)
    return _SRC[i:j]


def test_distill分支必须有积分闸与计费归因():
    block = _action_block()
    assert "experience_allowed" not in block, "11-12 进化包已取消，不该再按付费档位拦"
    assert "await _points_gate(user)" in block, "distill 真调 LLM，积分用尽/透支封顶必须拦"
    assert "_set_billing_ctx" in block, "distill 真调 LLM 却不钉计费上下文=消耗落不到企业头上"
    assert block.index("await _points_gate(user)") < block.index("distill_topic(")


async def test_积分用尽时distill被402拦住_未买包企业积分够就能重蒸(monkeypatch):
    class _User(dict):
        pass

    async def _fake_scope(body, user=None):
        return "internal"

    monkeypatch.setattr(dashboard_api, "_kb_scope", _fake_scope)

    from poc_pharma.shared import points
    monkeypatch.setattr(points, "is_projection_client", lambda: False)

    async def _broke(eid):
        return {"ok": False, "balance": -25000, "in_grace": False}

    monkeypatch.setattr(points, "points_state", _broke)
    with pytest.raises(HTTPException) as ei:
        await dashboard_api.kb_topic_page_action(
            body=dashboard_api.TopicPageActionBody(**{"topic": "测试主题", "action": "distill"}),
            user=_User(enterprise_id=1))
    assert ei.value.status_code == 402 and ei.value.headers == {"X-QK-402": "points"}

    async def _ok(eid):
        return {"ok": True, "balance": 900}

    monkeypatch.setattr(points, "points_state", _ok)
    import poc_pharma.shared.topic_pages as tp

    async def _distill(sc, topic):
        return {"ok": True, "topic": topic}

    monkeypatch.setattr(tp, "distill_topic", _distill)
    r = await dashboard_api.kb_topic_page_action(
        body=dashboard_api.TopicPageActionBody(**{"topic": "测试主题", "action": "distill"}),
        user=_User(enterprise_id=1))
    assert r == {"ok": True, "topic": "测试主题"}


async def test_管理动作不设门_已生成资产归客户(monkeypatch):
    """mark_poor/delete 不设门（管理旧资产≠产新内容）。"""
    async def _fake_scope(body, user=None):
        return "internal"

    monkeypatch.setattr(dashboard_api, "_kb_scope", _fake_scope)

    import poc_pharma.shared.soul_evolution as se

    async def _not_allowed():
        return False

    monkeypatch.setattr(se, "experience_allowed", _not_allowed)

    import poc_pharma.shared.topic_pages as tp
    calls: list[str] = []

    async def _mark(sc, topic):
        calls.append("mark_poor")
        return {"ok": True}

    async def _delete(sc, topic):
        calls.append("delete")
        return {"ok": True}

    monkeypatch.setattr(tp, "mark_poor", _mark)
    monkeypatch.setattr(tp, "delete_page", _delete)
    for action in ("mark_poor", "delete"):
        r = await dashboard_api.kb_topic_page_action(
            body=dashboard_api.TopicPageActionBody(**{"topic": "测试主题", "action": action}),
            user={"enterprise_id": 1})
        assert r.get("ok")
    assert calls == ["mark_poor", "delete"]
