"""行为锁（借鉴）：派活契约+转派回执 schema / 审批跨渠道补发 /飞书待审批确定性清单。"""
from __future__ import annotations

import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]


# ---------- I1 转派回执 schema ----------

class _BoomWorker:
    async def ask(self, task, **kw):  # noqa: ANN001, ANN003
        raise RuntimeError("worker 炸了" + "x" * 600)


class _OkWorker:
    async def ask(self, task, **kw):  # noqa: ANN001, ANN003
        return "办好了"


async def test_i1_转派失败_结构化回执带下一步(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr

    async def no_pack(chat_id):  # noqa: ANN001
        return ""
    monkeypatch.setattr("poc_pharma.shared.handoff_context.context_pack", no_pack)
    r = await tr.run_route("route_to_iris", {"task": "回访一下客户"}, {"iris": _BoomWorker()})
    assert r["ok"] is False and r["worker"] == "iris"
    assert "RuntimeError" in r["error"] and len(r["error"]) <= 500   # 错误正文按预算截断
    assert "重新指派" in r["next_step"] and "虚构" in r["next_step"]


async def test_i1_转派成功_回执含ok与产出物(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr

    async def no_pack(chat_id):  # noqa: ANN001
        return ""
    monkeypatch.setattr("poc_pharma.shared.handoff_context.context_pack", no_pack)
    r = await tr.run_route("route_to_iris", {"task": "回访一下客户"}, {"iris": _OkWorker()})
    assert r == {"worker": "iris", "ok": True, "reply": "办好了", "pdf_paths": []}


async def test_i1_未知工具与worker未就位_也有next_step() -> None:
    from poc_pharma.agents.orchestrator import tool_runner as tr

    r = await tr.run_route("route_to_nobody", {}, {})
    assert r["ok"] is False and "next_step" in r
    r = await tr.run_route("route_to_iris", {}, {})
    assert r["ok"] is False and "next_step" in r


def test_i1_编排回执JSON化_源码锁() -> None:
    src = (_ROOT / "agents" / "orchestrator" / "agent.py").read_text()
    assert "_json.dumps(routed, ensure_ascii=False" in src, "回执须 JSON 化（repr 对模型是噪音）"


# ---------- I2 审批跨渠道补发 ----------

async def test_i2_dash发起的审批_批复后推通知中心(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import approval_gate as ag

    sent: list[tuple[str, str, object]] = []

    async def fake_notify(text: str, from_agent: str = "team", eid=None, to_uid=None) -> bool:  # noqa: ANN001
        sent.append((text, from_agent, to_uid))
        return True
    monkeypatch.setattr("poc_pharma.shared.secretary_outbox.notify_secretary", fake_notify)
    row = {"chat_id": "dash:14", "ticket_id": 32, "agent": "nova",
           "comment": "下不为例", "enterprise_id": 14, "requester_uid": 9}
    ok = await ag.notify_requester(row, approved=True, by="Alex")
    # 回执只推给发起人本人（to_uid=9）；老板那边另收一句结果
    mine = [s for s in sent if s[2] == 9]
    assert ok is True and len(mine) == 1
    assert "#32" in mine[0][0] and "已批准" in mine[0][0] and "下不为例" in mine[0][0]


async def test_i2_飞书会话回执行为不变(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import approval_gate as ag

    posted: list[tuple[str, str, str]] = []

    async def fake_post(persona: str, chat_id: str, text: str) -> bool:
        posted.append((persona, chat_id, text))
        return True
    monkeypatch.setattr("poc_pharma.feishu.group_post.post_as_persona", fake_post)
    row = {"chat_id": "oc_abc", "ticket_id": 7, "agent": "nova", "comment": ""}
    ok = await ag.notify_requester(row, approved=False, by="Alex")
    assert ok is True and posted[0][1] == "oc_abc" and "已驳回" in posted[0][2]


# ---------- I2 飞书待审批确定性清单 ----------

def test_i2_清单命令识别() -> None:
    from poc_pharma import main as m

    for t in ("待审批", "审批列表", "待我审批", "有哪些待批的", "有什么要批的"):
        assert m._APPROVAL_LIST_RE.match(t), t
    for t in ("批准 32", "帮我看看审批流程怎么配", "今天忙啥"):
        assert not m._APPROVAL_LIST_RE.match(t), t


async def test_i2_清单确定性输出_零LLM(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import main as m
    from poc_pharma.shared import approval_gate, rbac

    monkeypatch.setattr(rbac, "role_of", lambda oid: "boss")

    async def eid_none(operator=None):  # noqa: ANN001
        return None
    monkeypatch.setattr("poc_pharma.shared.tenant.current_eid", eid_none)

    async def fake_list(status="PENDING", eid=None):  # noqa: ANN001
        return [{"ticket_id": 32, "reason": "涉及大额，须经老板审批后再执行。",
                 "task_text": "给连锁客户走一单 8 万的采购"}]
    monkeypatch.setattr(approval_gate, "list_requests", fake_list)

    async def scrub_pass(text: str) -> str:
        return text
    monkeypatch.setattr("poc_pharma.shared.rx_scrub.scrub_text", scrub_pass)
    sent: list[str] = []

    async def fake_send(client, chat_id, text):  # noqa: ANN001
        sent.append(text)
    monkeypatch.setattr(m, "_send_reply", fake_send)
    await m._do_feishu_approval_list({"client": None}, "oc_x", "ou_boss")
    assert len(sent) == 1 and "#32" in sent[0] and "批准 单号" in sent[0]


async def test_i2_清单非boss拒绝(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import main as m
    from poc_pharma.shared import rbac

    monkeypatch.setattr(rbac, "role_of", lambda oid: "manager")
    sent: list[str] = []

    async def fake_send(client, chat_id, text):  # noqa: ANN001
        sent.append(text)
    monkeypatch.setattr(m, "_send_reply", fake_send)
    await m._do_feishu_approval_list({"client": None}, "oc_x", "ou_emp")
    assert len(sent) == 1 and "老板本人" in sent[0]
