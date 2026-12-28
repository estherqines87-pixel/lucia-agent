"""审批批准后自动续办行为锁。

锁：①批准=系统替经办人重发原请求给拦截它的 Agent，成功与否**以库里状态变 CONSUMED 为准**；
②没成/开关关/服务不在 → 回退旧话术「再发一遍」，批复本身不受影响；③驳回不续办；
④飞书侧批复改后台任务且同群发起的单也续办；⑤风控/核销纪律文件零改动。
"""
from __future__ import annotations

import pathlib

import pytest

from poc_pharma.shared import approval_gate as ag

ROOT = pathlib.Path(__file__).resolve().parents[3]
ROW = {"ticket_id": 35, "agent": "sales", "chat_id": "dash:1:x", "task_text": "给测试客户出一份30万的合同",
       "reason": "金额约 ¥300,000…", "enterprise_id": 1, "requester": "ou_sales_001"}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")
    yield


async def test_resume_success_requires_consumed(on, monkeypatch):
    sent = {}

    async def ask(url, message, chat_id, operator=""):
        sent.update(url=url, message=message, chat_id=chat_id, operator=operator)
        return "合同已生成，见附件"
    monkeypatch.setattr(ag, "_ask_agent", ask)
    monkeypatch.setattr(ag, "_status_of", lambda t: _ret("CONSUMED"))
    r = await ag.resume_after_approval(ROW)
    assert r["resumed"] is True and r["reply"] == "合同已生成，见附件"
    assert sent["url"].endswith("sales:8000/ask") and sent["message"] == ROW["task_text"] and sent["chat_id"] == "dash:1:x"
    # 续办以经办人身份重发（角色/计费/留痕照本人算·审批只豁免那一道）
    assert sent["operator"] == "ou_sales_001"


async def test_resume_fails_when_not_consumed(on, monkeypatch):
    """Agent 回了话但单子没被核销（比如重发又被拦出新单）→ 不算续办成功 → 回退旧话术。"""
    monkeypatch.setattr(ag, "_ask_agent", lambda *a, **k: _ret("涉及大额，须经老板审批"))
    monkeypatch.setattr(ag, "_status_of", lambda t: _ret("APPROVED"))
    r = await ag.resume_after_approval(ROW)
    assert r["resumed"] is False and "APPROVED" in r["why"]


async def test_resume_off_or_broken_is_safe(monkeypatch):
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "0")
    assert (await ag.resume_after_approval(ROW))["why"] == "off"
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")

    async def boom(*a, **k):
        raise ConnectionError("down")
    monkeypatch.setattr(ag, "_ask_agent", boom)
    r = await ag.resume_after_approval(ROW)
    assert r["resumed"] is False and r["why"] == "ConnectionError"
    assert (await ag.resume_after_approval({**ROW, "chat_id": ""}))["why"] == "no-route"


async def test_notify_dash_text_switches(on, monkeypatch):
    """网页单的回执只推给发起人本人（to_uid），老板只收一句结果。"""
    got: dict = {}

    async def ns(text, from_agent="", eid=None, to_uid=None):
        got[to_uid] = text
        return True
    monkeypatch.setattr("poc_pharma.shared.secretary_outbox.notify_secretary", ns)
    row = {**ROW, "requester_uid": 21}
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _ret({"resumed": True, "reply": "报价单已出", "why": ""}))
    assert await ag.notify_requester(row, approved=True, by="老板", by_uid=1)
    assert "Aria 已继续办" in got[21] and "报价单已出" in got[21] and "再发一遍" not in got[21]
    assert got[1] == "审批单 #35 已批准并已办好。"
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _ret({"resumed": False, "reply": "", "why": "status=APPROVED"}))
    await ag.notify_requester(row, approved=True, by="老板", by_uid=1)
    assert "再发一遍" in got[21] and got[1] == "审批单 #35 已批准，执行未完成。"
    # 驳回：不续办
    called = []
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: (called.append(1), _ret({}))[1])
    await ag.notify_requester(row, approved=False, by="老板")
    assert not called and "已驳回" in got[21]


def test_main_and_discipline_locks():
    main = (ROOT / "poc_pharma/main.py").read_text(encoding="utf-8")
    assert "我这就让经办同事继续办" in main and "经办同事把原请求再发一遍就能继续办了" not in main
    assert '(approved or str(row.get("chat_id")) != chat_id)' in main, "批准时同群发起的单也要续办"
    assert "create_task(\n                approval_gate.notify_requester" in main, "续办可能跑一两分钟·必须后台任务"
    src = (ROOT / "poc_pharma/shared/approval_gate.py").read_text(encoding="utf-8")
    body = src.split("async def consume_approved(")[1].split("\nasync def ")[0]
    # 核销只认同句（归一化同文或 ≥0.9·复用 _same_sentence）；0.55 的松阈值永不回来
    assert "CONSUMED" in body and "_same_sentence(" in body and ">= 0.55" not in body, "核销纪律=只认同句"
    assert "judge" not in (ROOT / "poc_pharma/shared/risk_control.py").read_text(encoding="utf-8")


def _ret(v):
    async def _c(*a, **k):
        return v
    return _c()
