"""老板审批体验（四令）契约锁：
①老板可见消息**零命令行** ②后台一键批/驳 ③飞书回「批准 N」 ④汇总不许比原话乐观
⑤Iris 有逐客户明细数据源（查漏不再靠猜）。
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

_REPO = Path(__file__).resolve().parents[3]


# ── ① 消息零命令行 ──────────────────────────────────────────────────────────

def test_approval_notify_has_no_command_line():
    src = (_REPO / "poc_pharma" / "shared" / "approval_gate.py").read_text(encoding="utf-8")
    # 通知文案段（调用点后 500 字符窗口）绝不出现 docker exec / python -m 等命令行
    notify_seg = src[src.index("await notify_oncall("):][:500]
    assert "docker" not in notify_seg and "python -m" not in notify_seg
    assert "批准" in notify_seg   # 给的是人话入口


def test_loose_ends_summary_not_optimistic():
    """巡检给 Esther 的汇报绝不写死"发现遗漏并已补上"——Iris 可能说的是"查不到数据"。"""
    src = (_REPO / "poc_pharma" / "agents" / "orchestrator" / "loose_ends.py").read_text(encoding="utf-8")
    assert "发现跟进遗漏并已补上" not in src
    assert "结论已发团队群" in src


# ── ② 后台一键审批端点 ──────────────────────────────────────────────────────

async def test_dashboard_approvals_decide_validates():
    import pytest
    from fastapi import HTTPException

    from poc_pharma import dashboard_api
    boss = {"role": "boss", "account": "b@x.com", "name": "老板"}
    with pytest.raises(HTTPException) as e:
        await dashboard_api.approvals_decide(
            dashboard_api.ApprovalDecideBody(ticket="abc"), boss)
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e2:
        await dashboard_api.approvals_decide(
            dashboard_api.ApprovalDecideBody(ticket=5, action="yes"), boss)
    assert e2.value.status_code == 400


async def test_dashboard_approvals_decide_signs_with_login_name():
    from poc_pharma import dashboard_api
    # 批准前先查单子类型、查不到一律拒批（原来查询出错=当成普通单放过去）——这里给一张普通单
    with patch("poc_pharma.shared.approval_gate.decide",
               new=AsyncMock(return_value={"status": "APPROVED"})) as d, \
         patch("poc_pharma.shared.approval_gate.agent_of", new=AsyncMock(return_value="sales")):
        r = await dashboard_api.approvals_decide(
            dashboard_api.ApprovalDecideBody(ticket=7, action="approve"),
            {"role": "boss", "name": "王老板", "account": "w@x"})
    assert r["ok"] is True and r["by"] == "王老板"
    d.assert_awaited_once()


# ── ③ 飞书「批准 N」───────────────────────────────────────────────────────

def _msg(text: str) -> dict:
    import json
    return {"content": json.dumps({"text": text}), "message_type": "text"}


def test_parse_approval_cmd_variants():
    from poc_pharma.main import _parse_approval_cmd
    assert _parse_approval_cmd(_msg("批准 32")) == (True, 32, "")
    assert _parse_approval_cmd(_msg("驳回 #32 价格再谈")) == (False, 32, "价格再谈")
    # 「同意 / 通过 / 拒绝」是日常用语，必须带 # 才认
    assert _parse_approval_cmd(_msg("同意32")) is None
    assert _parse_approval_cmd(_msg("同意 #32")) == (True, 32, "")
    assert _parse_approval_cmd(_msg("拒绝 ＃7")) == (False, 7, "")
    assert _parse_approval_cmd(_msg("帮我查下32号订单")) is None
    assert _parse_approval_cmd(_msg("批准所有")) is None


async def test_feishu_approval_requires_boss():
    from poc_pharma import main as m
    sent: list[str] = []

    async def _fake_send(_client, _chat, text):
        sent.append(text)

    with patch.object(m, "_send_reply", new=_fake_send), \
         patch("poc_pharma.shared.rbac.role_of", return_value="sales"), \
         patch("poc_pharma.shared.approval_gate.decide", new=AsyncMock()) as d:
        await m._do_feishu_approval({"client": None}, "chat1", "ou_x", True, 3, "")
    d.assert_not_awaited()          # 非 boss 绝不触决策
    assert sent and "老板" in sent[0]


async def test_feishu_approval_boss_approves():
    from poc_pharma import main as m
    sent: list[str] = []

    async def _fake_send(_client, _chat, text):
        sent.append(text)

    with patch.object(m, "_send_reply", new=_fake_send), \
         patch("poc_pharma.shared.rbac.role_of", return_value="boss"), \
         patch("poc_pharma.shared.rbac.name_of", return_value="老板"), \
         patch("poc_pharma.shared.approval_gate.decide",
               new=AsyncMock(return_value={"status": "APPROVED"})), \
         patch("poc_pharma.shared.approval_gate.agent_of", new=AsyncMock(return_value="sales")):
        # 批准前先查单子类型（查不到拒批）——这里给一张普通单
        await m._do_feishu_approval({"client": None}, "chat1", "ou_b", True, 32, "")
    assert sent and "已批准" in sent[0] and "#32" in sent[0]


# ── ⑤ Iris 明细数据源 ────────────────────────────────────────────────────────

def test_follow_up_gaps_never_selects_price():
    src = (_REPO / "poc_pharma" / "agents" / "client" / "capabilities" / "follow_up_gaps.py").read_text(encoding="utf-8")
    assert "agreed_price" not in src and "retail_price" not in src and "factory_price" not in src


def test_follow_up_gaps_registered_everywhere():
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS, TOOL_DISPATCH
    from poc_pharma.shared import rbac
    assert "list_follow_up_gaps" in TOOL_DISPATCH
    assert any(t["name"] == "list_follow_up_gaps" for t in CLIENT_TOOLS)
    for role in ("sales", "manager", "ops"):
        allowed = rbac.ROLE_TOOLS[role]
        assert allowed == "*" or "list_follow_up_gaps" in allowed
