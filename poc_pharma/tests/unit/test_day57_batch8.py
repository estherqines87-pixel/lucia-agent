"""回归：操作归因（碰钱操作可追溯到人）。

链路：main 提取 sender.open_id → /ask body operator → service_base 入口 set contextvar →
台账写入器 get_operator() 写「操作者」。本测试覆盖 contextvar 行为 + 写入器读取 + 透传。
"""

from __future__ import annotations

from typing import Any

import pytest


@pytest.fixture(autouse=True)
def _restore_operator():  # noqa: ANN202
    """本文件多处 current_operator.set 不复原 → 串到后跑的测试（内容中心计费测试读到残留操作人）。每条测完复原。"""
    from poc_pharma.shared.operator_context import current_operator
    tok = current_operator.set(current_operator.get(""))
    yield
    current_operator.reset(tok)


# ---------------- 1. contextvar 基本行为 ----------------


def test_operator_contextvar_默认空与读写() -> None:
    from poc_pharma.shared.operator_context import current_operator, get_operator

    current_operator.set("")
    assert get_operator() == ""           # 拿不到（定时任务/无 sender）→ 空
    current_operator.set("ou_abc123")
    assert get_operator() == "ou_abc123"


def test_operator_field_value_人员字段格式与防御() -> None:
    from poc_pharma.shared.operator_context import current_operator, operator_field_value

    current_operator.set("ou_abc123")
    assert operator_field_value() == [{"id": "ou_abc123"}]  # 人员字段值格式
    current_operator.set("")
    assert operator_field_value() is None                   # 拿不到→留空
    current_operator.set("不是open_id")
    assert operator_field_value() is None                   # 非 ou_ 开头→留空(防拖垮整行写入)


# ---------------- 2. 碰钱台账写入器写「操作者」 ----------------


class _FakeClient:
    last: dict[str, Any] = {}

    def __init__(self, **_kw: object) -> None:
        pass

    async def write_bitable_records(self, app_token, table_id, records):  # noqa: ANN001
        _FakeClient.last = {"records": records}
        return {"code": 0}


@pytest.mark.asyncio
async def test_合同台账_有operator写操作者(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.sales.capabilities import contract_to_bitable as ctb
    from poc_pharma.shared.operator_context import current_operator

    monkeypatch.setattr(ctb, "FeishuClient", _FakeClient)
    current_operator.set("ou_sales_zhang")
    await ctb.record_contract_to_bitable("示例连锁药店B", 190000.0, 3)
    rec = _FakeClient.last["records"][0]
    assert rec["操作者"] == [{"id": "ou_sales_zhang"}]   # 人员字段格式，19 万合同可追溯到人
    assert rec["合同总额"] == 190000.0


@pytest.mark.asyncio
async def test_报价台账_有operator写操作者(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.sales.capabilities import quotation_to_bitable as qtb
    from poc_pharma.shared.operator_context import current_operator

    monkeypatch.setattr(qtb, "FeishuClient", _FakeClient)
    current_operator.set("ou_op_li")
    await qtb.record_quotation_to_bitable("济世堂", 8800.0, 2)
    assert _FakeClient.last["records"][0]["操作者"] == [{"id": "ou_op_li"}]


@pytest.mark.asyncio
async def test_台账_无operator不写操作者字段(monkeypatch: pytest.MonkeyPatch) -> None:
    """定时任务/晨会等无 sender 场景：留空不写，不报错（不写错型/不编造）。"""
    from poc_pharma.agents.sales.capabilities import quotation_to_bitable as qtb
    from poc_pharma.shared.operator_context import current_operator

    monkeypatch.setattr(qtb, "FeishuClient", _FakeClient)
    current_operator.set("")  # 拿不到发起人
    await qtb.record_quotation_to_bitable("某客户", 5000.0, 1)
    assert "操作者" not in _FakeClient.last["records"][0]


# ---------------- 3. /ask 入口把 request.operator 设进 contextvar ----------------


def test_ask_request_接受operator字段() -> None:
    """AskRequest extra=forbid，operator 必须是声明字段（否则 main 传 operator 会 422）。"""
    from poc_pharma.shared.service_base import AskRequest

    r = AskRequest(message="hi", chat_id="oc_1", operator="ou_x")
    assert r.operator == "ou_x"
    r2 = AskRequest(message="hi")          # 可选，默认 None（不破旧调用）
    assert r2.operator is None


# ---------------- 4. 审批单记申请人 ----------------


@pytest.mark.asyncio
async def test_审批单_记申请人requester(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import approval_gate as ag
    from poc_pharma.shared import ops_notify
    from poc_pharma.shared.operator_context import current_operator

    monkeypatch.setattr(ag, "_schema_ready", True)

    captured: dict[str, Any] = {}

    class _Conn:
        async def fetchval(self, sql: str, *a: Any) -> Any:
            if "INSERT" in sql:
                captured["insert_sql"] = sql
                captured["args"] = a
                return 9
            return None
        async def execute(self, *a: Any) -> str:
            return "OK"

    class _Acq:
        async def __aenter__(self) -> _Conn:
            return _Conn()
        async def __aexit__(self, *_e: Any) -> None:
            return None

    monkeypatch.setattr(ag, "get_connection", lambda: _Acq())

    async def _noop(_t: str) -> bool:
        return True
    monkeypatch.setattr(ops_notify, "notify_oncall", _noop)

    current_operator.set("ou_requester_wang")
    await ag.submit("oc_9", "sales", "给XX出30万合同", "大额须经老板审批")
    assert "requester" in captured["insert_sql"]
    assert "ou_requester_wang" in captured["args"]   # 申请人随单落库
