"""客户拜访台账（行程/拜访 → 飞书多维表格 + best-effort 日历）。

核心可验证：拜访真写台账（字段构造正确、对接人=operator 人员字段、时间解析）。
日历=best-effort：mock/失败/无 scope 都不误报"已同步"、绝不阻断台账。
"""

from __future__ import annotations

from poc_pharma.feishu import visit_board
from poc_pharma.shared.operator_context import current_operator


class _FakeFC:
    """假飞书客户端：记录 write_bitable_records 的入参。"""

    def __init__(self) -> None:
        self.written: list = []

    async def get_tenant_access_token(self) -> str:
        return "tok"

    async def write_bitable_records(self, app, tid, records) -> None:
        self.written.append((app, tid, records))


def _patch_table_and_client(monkeypatch, fc) -> None:
    monkeypatch.setattr(visit_board, "_client", lambda: fc)

    async def _tid(_fc):
        return "tbl_test"
    monkeypatch.setattr(visit_board, "_ensure_table", _tid)


async def _no_calendar(monkeypatch) -> None:
    async def _nocal(*a, **k):
        return None
    monkeypatch.setattr(visit_board, "_best_effort_calendar", _nocal)


# ---------------- 台账写入（核心，可验证）----------------

async def test_add_visit_字段构造正确(monkeypatch) -> None:
    current_operator.set("")  # 不带 operator
    fc = _FakeFC()
    _patch_table_and_client(monkeypatch, fc)
    await _no_calendar(monkeypatch)

    out = await visit_board.add_visit("示例连锁药店B", "2026-06-20 15:00", "成都", "签约")
    app, tid, records = fc.written[0]
    rec = records[0]
    assert tid == "tbl_test"
    assert rec["客户"] == "示例连锁药店B" and rec["地点"] == "成都" and rec["事由"] == "签约"
    assert rec["状态"] == "待拜访"
    assert isinstance(rec["拜访时间"], int) and rec["拜访时间"] > 0   # 解析成毫秒
    assert "登记时间" in rec
    assert "对接人" not in rec                                       # 无 operator → 不写人员字段
    assert "已登记拜访" in out["reply"] and "示例连锁药店B" in out["reply"]


async def test_add_visit_带对接人是人员字段(monkeypatch) -> None:
    current_operator.set("ou_emp1")
    fc = _FakeFC()
    _patch_table_and_client(monkeypatch, fc)
    await _no_calendar(monkeypatch)

    await visit_board.add_visit("仁和药房", "2026-06-21", "广州")
    rec = fc.written[0][2][0]
    assert rec["对接人"] == [{"id": "ou_emp1"}]    # 人员字段格式（operator）


async def test_add_visit_时间解析不出_留空且不建日历(monkeypatch) -> None:
    current_operator.set("")
    fc = _FakeFC()
    _patch_table_and_client(monkeypatch, fc)

    called = {"cal": False}

    async def _cal(*a, **k):
        called["cal"] = True
        return "evt_x"
    monkeypatch.setattr(visit_board, "_best_effort_calendar", _cal)

    out = await visit_board.add_visit("某客户", "下周三")   # 解析不出结构化时间
    rec = fc.written[0][2][0]
    assert "拜访时间" not in rec                  # 留空，不写假日期
    assert called["cal"] is False                # 无结构化时间 → 不尝试建日历
    assert "下周三" in out["reply"]               # 原文回显
    assert "已登记拜访" in out["reply"]            # 台账仍登记（客户/地点/事由不丢）


async def test_add_visit_完全无时间_显示待定(monkeypatch) -> None:
    current_operator.set("")
    fc = _FakeFC()
    _patch_table_and_client(monkeypatch, fc)
    await _no_calendar(monkeypatch)
    out = await visit_board.add_visit("某客户")   # 完全没给时间
    assert "时间待定" in out["reply"]


async def test_add_visit_空客户名报错(monkeypatch) -> None:
    fc = _FakeFC()
    _patch_table_and_client(monkeypatch, fc)
    out = await visit_board.add_visit("   ")
    assert "error" in out and not fc.written     # 没写台账


async def test_add_visit_日历成功才说已同步(monkeypatch) -> None:
    current_operator.set("")
    fc = _FakeFC()
    _patch_table_and_client(monkeypatch, fc)

    async def _cal(*a, **k):
        return "evt_real_123"
    monkeypatch.setattr(visit_board, "_best_effort_calendar", _cal)

    out = await visit_board.add_visit("阳光大药房", "2026-06-22 10:00")
    assert out["calendar_event"] == "evt_real_123"
    assert "已同步到你的飞书日历" in out["reply"]


# ---------------- 日历 best-effort（不误报、不阻断）----------------

async def test_best_effort_calendar_mock客户端不误报(monkeypatch) -> None:
    """mock_mode 客户端 → calendar 返回 mock 日程 → 不算真同步（返回 None）。"""
    class _MockClient:
        mock_mode = True
    monkeypatch.setattr(visit_board, "_calendar_client", lambda: _MockClient())
    current_operator.set("")
    eid = await visit_board._best_effort_calendar("拜访", 1_750_000_000_000, "成都")
    assert eid is None


async def test_best_effort_calendar_异常吞掉返回None(monkeypatch) -> None:
    """无 calendar scope / API 失败 → 异常被吞，返回 None，绝不炸穿台账。"""
    class _BoomCal:
        def __init__(self, _c) -> None:
            pass

        async def create_event(self, **k):
            raise RuntimeError("no calendar scope")
    monkeypatch.setattr("poc_pharma.feishu.calendar.FeishuCalendar", _BoomCal)
    monkeypatch.setattr(visit_board, "_calendar_client", lambda: object())
    current_operator.set("")
    eid = await visit_board._best_effort_calendar("拜访", 1_750_000_000_000, "成都")
    assert eid is None


# ---------------- 工具注册 + RBAC ----------------

def test_工具已注册到Iris() -> None:
    from poc_pharma.agents.client import tool_runner
    assert "schedule_customer_visit" in tool_runner.TOOL_DISPATCH
    assert "schedule_customer_visit" in [t["name"] for t in tool_runner.CLIENT_TOOLS]


def test_rbac_拜访权限_销售运营可用_基础员工不可(monkeypatch) -> None:
    from poc_pharma.shared import rbac
    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.setenv("RBAC_MEMBERS", '{"ou_s":"sales","ou_o":"ops"}')
    for op, expect in [("ou_s", True), ("ou_o", True), ("ou_unknown", False)]:
        current_operator.set(op)
        assert rbac.can_use("schedule_customer_visit") is expect, op
