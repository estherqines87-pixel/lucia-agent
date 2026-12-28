"""价格页改价走审批——行为锁。

原来：经理跟 Iris 说改价要老板批，但在「价格管理」页面直接改立刻生效、没人审。
现在：老板直办照旧；经理在页面上的四种写操作（导入提交/撤销导入/改状态/结束活动价）都落审批单，
老板批准后替经办人执行同一段写入代码（do_*），结果推通知中心。
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import price_api
from poc_pharma.shared import approval_gate
from poc_pharma.shared import price_page_approval as ppa

ROOT = Path(__file__).resolve().parents[3]
BOSS = {"role": "boss", "account": "boss@x", "enterprise_id": 7}
MGR = {"role": "manager", "account": "mgr@x", "enterprise_id": 7}


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    async def _submit(user: dict, kind: str, payload: dict, summary: str, reason: str = "",
                      measure: dict | None = None) -> dict:
        out.append({"user": user, "kind": kind, "payload": payload, "summary": summary, "measure": measure})
        return ppa.pending_reply(42)

    monkeypatch.setattr(ppa, "submit", _submit)

    async def _label(pid: str, eid: Any) -> str:
        return f"维生素C片（{pid}）"

    monkeypatch.setattr(price_api, "_product_label", _label)

    async def _prod(pid: str, eid: Any = None) -> dict:
        return {"product_id": pid, "product_name": "维生素C片"}

    monkeypatch.setattr(price_api.db_client, "fetch_product_by_id", _prod)

    class _R:
        async def set(self, *a: Any, **k: Any) -> None:
            return None

    async def _redis() -> _R:
        return _R()

    monkeypatch.setattr(price_api, "_redis", _redis)
    return out


def test_只有老板直办() -> None:
    assert ppa.needs_approval(BOSS) is False
    assert ppa.needs_approval(MGR) is True
    assert ppa.needs_approval({"role": ""}) is True


async def test_经理结束活动价_落单不写库(monkeypatch: pytest.MonkeyPatch, captured: list) -> None:
    async def _boom(*a: Any, **k: Any) -> int:
        raise AssertionError("经理不许直接写库")

    monkeypatch.setattr(price_api.pa, "end_promos", _boom)
    res = await price_api.cancel_promo(price_api.CancelPromoBody(product_id="P1", ui=2), user=MGR)
    assert res["pending_approval"] is True and res["ticket_id"] == 42
    assert captured[0]["kind"] == "cancel_promo" and captured[0]["payload"] == {"product_id": "P1"}
    assert "维生素C片" in captured[0]["summary"], "审批单摘要要让老板看得懂（带品名）"


async def test_老板结束活动价_照旧直办(monkeypatch: pytest.MonkeyPatch, captured: list) -> None:
    calls: list[tuple] = []

    async def _end(pid: str, changed_by: str, eid: Any) -> int:
        calls.append((pid, changed_by, eid))
        return 1

    async def _changed(*a: Any, **k: Any) -> None:
        return None

    from poc_pharma.shared import price_events
    monkeypatch.setattr(price_api.pa, "end_promos", _end)
    monkeypatch.setattr(price_events, "on_price_changed", _changed)
    res = await price_api.cancel_promo(price_api.CancelPromoBody(product_id="P1"), user=BOSS)
    assert res["ok"] and res["ended"] == 1 and not captured
    assert calls == [("P1", "boss@x", 7)]


async def test_经理改状态_先校验再落单_日期规整(captured: list) -> None:
    with pytest.raises(HTTPException) as ei:
        await price_api.set_status(price_api.StatusBody(product_id="P1", status="乱写", ui=2), user=MGR)
    assert ei.value.status_code == 400 and not captured, "注定执行失败的单不许落给老板"
    res = await price_api.set_status(
        price_api.StatusBody(product_id="P1", status="off_shelf", until="2026/11/01", ui=2), user=MGR)
    assert res["pending_approval"] is True
    assert captured[0]["payload"] == {"product_id": "P1", "status": "off_shelf", "until": "2026-11-01"}
    assert "临时下架" in captured[0]["summary"] and "2026-11-01" in captured[0]["summary"]


async def test_经理撤销导入_落单(captured: list) -> None:
    res = await price_api.import_undo(price_api.ImportUndoBody(batch_id=9, ui=2), user=MGR)
    assert res["pending_approval"] is True
    assert captured[0]["kind"] == "import_undo" and captured[0]["payload"] == {"batch_id": 9}
    # 撤销整批价格导入永不下放（设计稿 5.4）→ 带 boss_only，只老板批
    assert captured[0]["measure"] == {"item": "boss_only", "value": None}


async def test_经理导入提交_整批行进单(monkeypatch: pytest.MonkeyPatch, captured: list) -> None:
    rows = [{"row": 1, "action": "new_product", "product_id": "N1"},
            {"row": 2, "action": "price", "product_id": "P1"},
            {"row": 3, "action": "error", "error": "缺价"}]

    async def _take(eid: Any, token: str) -> dict:
        return {"rows": rows, "filename": "十月价目.xlsx"}

    async def _never(**k: Any) -> dict:
        raise AssertionError("经理不许直接导入")

    monkeypatch.setattr(price_api, "_take_preview", _take)
    monkeypatch.setattr(price_api, "do_import_commit", _never)
    res = await price_api.import_commit(
        price_api.ImportCommitBody(batch_token="t1", effective_from="2026.11.01", ui=2), user=MGR)
    assert res["pending_approval"] is True
    p = captured[0]["payload"]
    assert p["rows"] == rows and p["filename"] == "十月价目.xlsx" and p["effective_from"] == "2026-11-01"
    assert "2 条价格、1 个新产品" in captured[0]["summary"]


async def test_经理导入超上限_让老板直导(monkeypatch: pytest.MonkeyPatch, captured: list) -> None:
    async def _take(eid: Any, token: str) -> dict:
        return {"rows": [{"row": i, "action": "price"} for i in range(ppa.MAX_IMPORT_ROWS + 1)],
                "filename": "x.csv"}

    monkeypatch.setattr(price_api, "_take_preview", _take)
    with pytest.raises(HTTPException) as ei:
        await price_api.import_commit(price_api.ImportCommitBody(batch_token="t"), user=MGR)
    assert ei.value.status_code == 413 and not captured


async def test_老板导入提交_走同一段写库(monkeypatch: pytest.MonkeyPatch, captured: list) -> None:
    seen: dict[str, Any] = {}

    async def _take(eid: Any, token: str) -> dict:
        return {"rows": [{"row": 1, "action": "price"}], "filename": "a.csv"}

    async def _do(**k: Any) -> dict:
        seen.update(k)
        return {"batch_id": 1}

    monkeypatch.setattr(price_api, "_take_preview", _take)
    monkeypatch.setattr(price_api, "do_import_commit", _do)
    res = await price_api.import_commit(price_api.ImportCommitBody(batch_token="t9"), user=BOSS)
    assert res == {"batch_id": 1} and not captured
    assert seen["who"] == "boss@x" and seen["eid"] == 7 and seen["token"] == "t9"


async def test_批准后替经办人执行_四种类型(monkeypatch: pytest.MonkeyPatch) -> None:
    got: list[tuple] = []

    async def _imp(**k: Any) -> dict:
        got.append(("imp", k["who"], k["eid"], k["default_from"], k["filename"]))
        return {"inserted_prices": 2, "inserted_products": 1, "skipped": []}

    async def _undo(**k: Any) -> dict:
        got.append(("undo", k["who"], k["bid"]))
        return {"batch_id": k["bid"], "voided_prices": 3}

    async def _st(**k: Any) -> dict:
        got.append(("st", k["who"], k["pid"], k["status"], k["until"]))
        return {"ok": True, "row": {"product_name": "维C", "status": k["status"]}}

    async def _cp(**k: Any) -> dict:
        got.append(("cp", k["who"], k["pid"]))
        return {"ok": True, "ended": 1, "message": "已结束 1 条活动价，今天起回到正常价"}

    monkeypatch.setattr(price_api, "do_import_commit", _imp)
    monkeypatch.setattr(price_api, "do_import_undo", _undo)
    monkeypatch.setattr(price_api, "do_set_status", _st)
    monkeypatch.setattr(price_api, "do_cancel_promo", _cp)
    r1 = await ppa.apply({"kind": "import_commit", "rows": [], "filename": "a.csv",
                          "effective_from": "2026-11-01"}, who="mgr@x", eid=7)
    r2 = await ppa.apply({"kind": "import_undo", "batch_id": 5}, who="mgr@x", eid=7)
    r3 = await ppa.apply({"kind": "status", "product_id": "P1", "status": "off_shelf",
                          "until": "2026-11-02"}, who="mgr@x", eid=7)
    r4 = await ppa.apply({"kind": "cancel_promo", "product_id": "P1"}, who="mgr@x", eid=7)
    assert got == [("imp", "mgr@x", 7, date(2026, 11, 1), "a.csv"), ("undo", "mgr@x", 5),
                   ("st", "mgr@x", "P1", "off_shelf", date(2026, 11, 2)), ("cp", "mgr@x", "P1")]
    assert "新增 2 条价格" in r1["summary"] and "#5" in r2["summary"]
    assert "维C" in r3["summary"] and "正常价" in r4["summary"]
    with pytest.raises(ValueError):
        await ppa.apply({"kind": "乱来"}, who="x", eid=7)


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    out: list[str] = []

    async def _notify(text: str, from_agent: str = "team", eid: Any = None) -> bool:
        out.append(text)
        return True

    async def _names() -> set[str]:
        return set()

    async def _mark_ok(ticket: int, **f: Any) -> bool:
        return True

    from poc_pharma.shared import kb_tool, secretary_outbox
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    monkeypatch.setattr(ppa, "_mark", _mark_ok)
    return out


ROW = {"ticket_id": 12, "agent": "price_page", "enterprise_id": 7, "requester": "mgr@x",
       "task_text": "价格页·结束「维C」的活动价", "payload": '{"kind": "cancel_promo", "product_id": "P1"}',
       "comment": ""}


async def test_批准_执行并通知_用经办人身份(monkeypatch: pytest.MonkeyPatch, notes: list) -> None:
    seen: dict[str, Any] = {}

    async def _apply(payload: dict, *, who: str, eid: Any) -> dict:
        seen.update(payload=payload, who=who, eid=eid)
        return {"summary": "已结束 1 条活动价"}

    monkeypatch.setattr(ppa, "apply", _apply)
    await ppa._run(dict(ROW), approved=True, by="老板")
    assert seen == {"payload": {"kind": "cancel_promo", "product_id": "P1"}, "who": "mgr@x", "eid": 7}
    assert notes and notes[0].startswith("✅ 价格审批单 #12") and "已生效" in notes[0]


async def test_批准但执行失败_如实通知(monkeypatch: pytest.MonkeyPatch, notes: list) -> None:
    async def _apply(payload: dict, *, who: str, eid: Any) -> dict:
        raise HTTPException(status_code=404, detail="批次不存在")

    monkeypatch.setattr(ppa, "apply", _apply)
    await ppa._run(dict(ROW), approved=True, by="老板")
    assert notes[0].startswith("⚠ 价格审批单 #12") and "批次不存在" in notes[0] and "重新提交" in notes[0]


async def test_驳回_不执行(monkeypatch: pytest.MonkeyPatch, notes: list) -> None:
    async def _apply(*a: Any, **k: Any) -> dict:
        raise AssertionError("驳回不许执行")

    monkeypatch.setattr(ppa, "apply", _apply)
    await ppa._run({**ROW, "comment": "先别动"}, approved=False, by="老板")
    assert notes[0].startswith("⛔ 价格审批单 #12") and "先别动" in notes[0]


async def test_落单_企业章与经办人(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    async def _submit(chat_id: str, agent: str, task: str, reason: str, payload: Any = None) -> int:
        from poc_pharma.shared.operator_context import get_operator
        seen.update(chat_id=chat_id, agent=agent, task=task, payload=payload, op=get_operator())
        return 77

    monkeypatch.setattr(approval_gate, "submit", _submit)
    res = await ppa.submit(MGR, "cancel_promo", {"product_id": "P1"}, "价格页·结束活动价")
    assert res == ppa.pending_reply(77)
    assert seen["chat_id"].startswith("dash:7:mgr@x:price:") and seen["agent"] == "price_page"
    assert seen["payload"] == {"kind": "cancel_promo", "product_id": "P1"} and seen["op"] == "mgr@x"
    from poc_pharma.shared import tenant
    assert tenant.eid_from_chat_id(seen["chat_id"]) == 7


async def test_价格页单不拿去对话续办() -> None:
    assert await approval_gate.notify_requester(dict(ROW), approved=True, by="老板") is True


def test_审批分派与结构化列_源码锁() -> None:
    g = (ROOT / "poc_pharma/shared/approval_gate.py").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS payload JSONB" in g
    assert 'if str(row.get("agent") or "") == "price_page":' in g
    assert "price_page_approval.on_decided(dict(row), approved=approved, by=by)" in g


def test_两壳认识已提交审批() -> None:
    for f in ("frontend/src/ModuleDetail.tsx", "frontend/src/LiquidModules.tsx"):
        s = (ROOT / f).read_text(encoding="utf-8")
        assert s.count("pending_approval") >= 4, f
        assert s.count('t("已提交审批，老板批准后自动生效")') >= 4, f
    for f in ("frontend/src/i18n_en.ts", "frontend/src/i18n_ms.ts"):
        assert '"已提交审批，老板批准后自动生效":' in (ROOT / f).read_text(encoding="utf-8"), f


async def test_老桌面端不认待批_回409把说明显示出来(captured: list) -> None:
    """前端不认 pending_approval，会弹假的「状态已更新/已导入 0 条」→ 经理重复提交。"""
    with pytest.raises(HTTPException) as ei:
        await price_api.cancel_promo(price_api.CancelPromoBody(product_id="P1"), user=MGR)
    assert ei.value.status_code == 409 and "已提交审批" in str(ei.value.detail) and "单号 42" in str(ei.value.detail)
    assert captured and captured[0]["kind"] == "cancel_promo", "单子照样建了"


async def test_落单前确认产品存在(monkeypatch: pytest.MonkeyPatch, captured: list) -> None:
    async def _none(pid: str, eid: Any = None) -> None:
        return None

    monkeypatch.setattr(price_api.db_client, "fetch_product_by_id", _none)
    for call in (price_api.cancel_promo(price_api.CancelPromoBody(product_id="NOPE", ui=2), user=MGR),
                 price_api.set_status(price_api.StatusBody(product_id="NOPE", status="off_shelf", ui=2), user=MGR)):
        with pytest.raises(HTTPException) as ei:
            await call
        assert ei.value.status_code == 404
    assert not captured


async def test_导入审批摘要写明大波动_受管制只计数(monkeypatch: pytest.MonkeyPatch, captured: list) -> None:
    rows = [{"row": 1, "action": "price", "product_id": "P1", "product_name": "维C片",
             "warnings": ["批发价比当前价差 45%"], "sensitive": False},
            {"row": 2, "action": "price", "product_id": "R1", "product_name": "管制品X",
             "warnings": ["批发价比当前价差 80%"], "sensitive": True},
            {"row": 3, "action": "price", "product_id": "P2", "product_name": "纸巾", "warnings": [], "sensitive": False}]

    async def _take(eid: Any, token: str) -> dict:
        return {"rows": rows, "filename": "改价.xlsx"}

    monkeypatch.setattr(price_api, "_take_preview", _take)
    await price_api.import_commit(price_api.ImportCommitBody(batch_token="t", ui=2), user=MGR)
    sm = captured[0]["summary"]
    assert "⚠ 1 行波动超 30%：维C片（批发价比当前价差 45%）" in sm
    assert "管制品X" not in sm and "80%" not in sm and "受管制品 1 行（不显示价格）" in sm


async def test_执行失败通知不以已批准开头(monkeypatch: pytest.MonkeyPatch, notes: list) -> None:
    async def _apply(payload: dict, *, who: str, eid: Any) -> dict:
        raise HTTPException(status_code=400, detail="改不了状态")

    monkeypatch.setattr(ppa, "apply", _apply)
    await ppa._run(dict(ROW), approved=True, by="老板")
    assert notes[0].startswith("⚠ 价格审批单 #12 执行失败")
    from poc_pharma.shared import notify_format
    assert not notify_format._RX_APPR_DONE.search(notes[0]), "通知中心不能把它识别成「已批准」"


async def test_改状态成功摘要用中文状态(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _st(**k: Any) -> dict:
        return {"ok": True, "row": {"product_name": "维C", "status": "off_shelf"}}

    monkeypatch.setattr(price_api, "do_set_status", _st)
    r = await ppa.apply({"kind": "status", "product_id": "P1", "status": "off_shelf", "until": ""}, who="m", eid=7)
    assert "临时下架" in r["summary"] and "off_shelf" not in r["summary"]


class _SweepConn:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows, self.sql = rows, ""

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        self.sql = sql
        return self.rows


async def test_补偿_没开始的补跑_中断的只通知不重跑(monkeypatch: pytest.MonkeyPatch, notes: list) -> None:
    import contextlib

    import poc_pharma.db.db_client as dbc
    rows = [{**ROW, "ticket_id": 21, "decided_by": "老板", "payload": '{"kind": "cancel_promo", "product_id": "P1"}'},
            {**ROW, "ticket_id": 22, "decided_by": "老板",
             "payload": '{"kind": "import_commit", "rows": [], "exec_started_at": "2026-10-17T10:00:00+00:00"}'}]
    conn = _SweepConn(rows)

    @contextlib.asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield conn

    ran: list[int] = []
    marks: list[tuple] = []

    async def _run(row: dict, *, approved: bool, by: str) -> None:
        ran.append(int(row["ticket_id"]))

    async def _mark(ticket: int, **f: Any) -> bool:
        marks.append((ticket, f))
        return True

    monkeypatch.setattr(dbc, "get_connection", _gc)
    monkeypatch.setattr(ppa, "_run", _run)
    monkeypatch.setattr(ppa, "_mark", _mark)
    assert await ppa.sweep_unexecuted() == 2
    assert ran == [21], "没开始过的补跑"
    assert marks == [(22, {"exec_error": "执行中断"})] and "执行中断" in notes[0], "执行到一半的不重跑，只通知核对"
    assert "agent=$1 AND status='APPROVED'" in conn.sql and "executed_at" in conn.sql and "exec_error" in conn.sql


def test_命令行批价格单会等执行完_主服务挂补偿循环() -> None:
    adm = (ROOT / "poc_pharma/scripts/approval_admin.py").read_text(encoding="utf-8")
    assert "await price_page_approval.drain()" in adm
    main = (ROOT / "poc_pharma/main.py").read_text(encoding="utf-8")
    assert "_relay_tasks.append(asyncio.create_task(_ppa.sweep_loop()))" in main
    g = (ROOT / "poc_pharma/shared/approval_gate.py").read_text(encoding="utf-8")
    seg = g[g.index("async def list_requests"):g.index("async def ", g.index("async def list_requests") + 10)]
    assert "SELECT *" not in seg and "payload" not in seg, "审批列表不把整批导入行一起拉出来"


async def test_执行标记写不进就不执行_防补偿重跑(monkeypatch: pytest.MonkeyPatch, notes: list) -> None:
    async def _mark_fail(ticket: int, **f: Any) -> bool:
        return False

    async def _apply(*a: Any, **k: Any) -> dict:
        raise AssertionError("开始标记写不进时绝不执行（否则补偿巡检会把同一批导入再跑一遍）")

    monkeypatch.setattr(ppa, "_mark", _mark_fail)
    monkeypatch.setattr(ppa, "apply", _apply)
    await ppa._run(dict(ROW), approved=True, by="老板")
    assert "暂未执行" in notes[0]
