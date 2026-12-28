# ruff: noqa: N802
"""对话连续性合并复查三处：老界面「main」会话号不进范围 / 转派时文件规则换成「向派活的同事要」/粘性只在同事真的在等用户回
答时拉长。"""
from __future__ import annotations

import pytest

from poc_pharma.shared import hub_transcript as ht


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FF_CONVO_CONTINUITY", "1")


def test_main会话号不进范围(on):
    assert ht.parse("dash:1:20:abc123") == (1, 20, "abc123")
    assert ht.parse("dash:1:20:main") is None
    assert ht.in_scope("orchestrator", "dash:1:20:main") is False


def test_不在对话中枢会话里转派零变化(on):
    ht._FILES.set("")
    with ht.delegated():
        assert ht.context_block() == []
    assert ht.context_block() == []


def test_Nova转派套上了转派规则():
    import inspect

    from poc_pharma.agents.orchestrator import tool_runner
    src = inspect.getsource(tool_runner.run_route)
    assert "_hub_delegated()" in src and "dispatch_clearance(" in src


async def test_粘性只在等用户回答时拉长(monkeypatch, on):
    from poc_pharma import dashboard_api as d
    monkeypatch.delenv("DASH_STICK_TTL", raising=False)
    got: dict = {}

    class _R:
        async def set(self, k, v, ex=None):
            got[k] = ex

        async def delete(self, k):
            got.pop(k, None)

    async def _r():
        return _R()
    monkeypatch.setattr(d, "_stick_r", _r)
    assert d._awaits_answer("您说的是哪个客户？1. 甲 2. 乙") is True
    assert d._awaits_answer("报价单已生成，见附件。") is False
    await d._set_stick("dash:1:2:c", "sales", "您要哪个？")
    assert got["dashstick:dash:1:2:c"] == d._stick_ttl() > 600
    await d._set_stick("dash:1:2:c", "sales", "已办好。")
    assert got["dashstick:dash:1:2:c"] == 600


async def test_批准后自动续办的结果记进对话(monkeypatch, on):
    from poc_pharma.shared import approval_gate as ag
    got: list = []

    async def _rec(**kw):
        got.append(kw)
        return 1
    monkeypatch.setattr(ht, "record_turn", _rec)
    row = {"chat_id": "dash:1:20:c9", "task_text": "把甲客户协议价改成 90", "ticket_id": 7, "agent": "client"}
    await ag._hub_note_resume(row, {"resumed": True, "reply": "已改好"})
    assert got and got[0]["conv"] == "c9" and "审批单 #7" in got[0]["user_text"] and got[0]["reply"] == "已改好"
    got.clear()
    await ag._hub_note_resume(row, {"resumed": False, "reply": ""})          # 没办成不记
    await ag._hub_note_resume({**row, "chat_id": "oc_feishu"}, {"resumed": True, "reply": "x"})   # 非对话中枢不记
    assert got == []


async def test_本轮附件原件改登记到当前会话_旧会话号也认回来(monkeypatch, on):
    """网页上传带着上一个对话的旧会话号，原件登记在旧会话下 → 新对话里写程序算「没有可用的上传原件」。"""
    import json

    from poc_pharma.shared import upload_vault as uv
    mem = uv.MemBackend()
    vid, other, gone = "a" * 32, "b" * 32, "c" * 32
    mem.rows[vid] = {"owner_uid": 2, "enterprise_id": 1, "conv_id": "cold1", "deleted_at": None}
    mem.rows[other] = {"owner_uid": 9, "enterprise_id": 1, "conv_id": "cold1", "deleted_at": None}   # 别人的：不动
    mem.rows[gone] = {"owner_uid": 2, "enterprise_id": 1, "conv_id": "cold1", "deleted_at": "x"}      # 删了的：不动
    monkeypatch.setattr(uv, "_backend", mem)
    derived = "用户上传文件「图纸.dwg」：\n【CAD 图纸读取结果】R1 199"

    class _KV:
        async def mget(self, keys):
            want = f"hubup:1:2:{ht.derived_key(derived)}"
            return [json.dumps({"v": vid}) if k == want else None for k in keys]

    async def _kv():
        return _KV()
    monkeypatch.setattr(ht, "_kv", _kv)
    assert await ht.bind_turn_uploads(1, 2, "cnew9", [derived]) == [vid]
    assert mem.rows[vid]["conv_id"] == "cnew9"
    assert mem.rows[other]["conv_id"] == "cold1" and mem.rows[gone]["conv_id"] == "cold1"
    assert await uv.bind_to_conv(1, 2, [other], "cnew9") == 0           # 只动本人
    assert await ht.bind_turn_uploads(1, 2, "cnew9", ["没上传过的内容"]) == []
