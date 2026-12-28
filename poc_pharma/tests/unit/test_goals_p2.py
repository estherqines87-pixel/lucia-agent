"""goals P2 行为锁（软着陆注入/blocked 三轮计数代码化/进展摘要推老板·P2 段落地）。"""
from __future__ import annotations

import contextlib
import pathlib
from typing import Any

import pytest

from poc_pharma.shared import goals

_ROOT = pathlib.Path(__file__).resolve().parents[2]


class _FakeConn:
    """按 SQL 片段匹配返回预设行；记录全部调用。"""

    def __init__(self, rows: list[tuple[str, Any]]) -> None:
        self.rows = rows
        self.calls: list[str] = []

    async def execute(self, sql: str, *a: Any) -> None:
        self.calls.append(sql)

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        self.calls.append(sql)
        for pat, row in self.rows:
            if pat in sql:
                return row
        return None

    async def fetch(self, sql: str, *a: Any) -> list[Any]:
        self.calls.append(sql)
        return []


def _patch_conn(monkeypatch: pytest.MonkeyPatch, conn: _FakeConn) -> None:
    @contextlib.asynccontextmanager
    async def fake_get_connection(*a: Any, **k: Any):  # noqa: ANN202
        yield conn
    monkeypatch.setattr(goals, "get_connection", fake_get_connection)
    monkeypatch.setattr(goals, "_schema_ready", True)


async def test_p2_blocked三轮闸_不足拒收(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型偷懒一轮就想标 blocked——代码闸拒收（原来只在提示词契约里拦不住）。"""
    conn = _FakeConn([("SELECT turns_used, turns_at_resume", {"turns_used": 1, "turns_at_resume": 0})])
    _patch_conn(monkeypatch, conn)
    r = await goals.agent_mark("sales", "blocked", note="客户没回", eid=7)
    assert "error" in r and "还不能标 blocked" in r["error"]
    assert not any("UPDATE agent_goals SET status" in c for c in conn.calls), "拒收就不许落库"


async def test_p2_blocked三轮闸_够轮数放行且推终态通知(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _FakeConn([
        ("SELECT turns_used, turns_at_resume", {"turns_used": 5, "turns_at_resume": 1}),
        ("UPDATE agent_goals SET status", {"goal_id": 9}),
    ])
    _patch_conn(monkeypatch, conn)
    pushed: list[str] = []

    async def spy(text: str, **kw: Any) -> bool:
        pushed.append(text)
        return True
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", spy)
    r = await goals.agent_mark("sales", "blocked", note="供应商三轮未回复", eid=7)
    assert r.get("ok") is True
    assert pushed and "卡住" in pushed[0], "P2：终态须诚实推老板通知中心"


async def test_p2_complete推达成通知(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _FakeConn([("UPDATE agent_goals SET status", {"goal_id": 3})])
    _patch_conn(monkeypatch, conn)
    pushed: list[str] = []

    async def spy(text: str, **kw: Any) -> bool:
        pushed.append(text)
        return True
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", spy)
    r = await goals.agent_mark("client", "complete", note="12 家客户全部回访完毕", eid=7)
    assert r.get("ok") is True
    assert pushed and "达成" in pushed[0]


async def test_p2_resume重置阶段计数_源码锁() -> None:
    src = (_ROOT / "shared" / "goals.py").read_text()
    assert "turns_at_resume=turns_used" in src, "恢复=新阶段起点，三轮闸从头数"
    assert "ADD COLUMN IF NOT EXISTS turns_at_resume" in src, "存量表兼容（ALTER 幂等）"


async def test_p2_软着陆收尾指令_源码锁() -> None:
    """立项方案：越界不硬停——剩余预算逼近单轮成本时注入收尾指令（交接说明再触顶）。"""
    src = (_ROOT / "shared" / "goals.py").read_text()
    assert "【预算收尾】" in src and "交接说明" in src
    seg = src.split("【预算收尾】", 1)[0][-600:]
    assert "remaining <=" in seg, "收尾必须有剩余预算判定（不能每轮都喊收尾）"
    assert "points_used, points_budget" in src, "续跑 SELECT 须带预算列（否则软着陆恒不触发）"


async def test_p2_进展摘要每N轮且过rx_scrub_源码锁() -> None:
    src = (_ROOT / "shared" / "goals.py").read_text()
    seg = src.split("P2 进展摘要", 1)[1][:900]
    assert "turns_now % n == 0" in seg, "每 N 轮推一次（不许每轮刷屏）"
    assert "scrub_text" in seg, "通知是纯文本链路（终审F1 判例）——摘要必过 rx_scrub"
    assert "GOALS_REPORT_EVERY" in src


async def test_p2_摘要与通知失败不反噬(monkeypatch: pytest.MonkeyPatch) -> None:
    """通知通道挂了不许影响状态落库（best-effort）。"""
    conn = _FakeConn([("UPDATE agent_goals SET status", {"goal_id": 3})])
    _patch_conn(monkeypatch, conn)

    async def boom(*a: Any, **k: Any) -> bool:
        raise RuntimeError("通知中心挂了")
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", boom)
    r = await goals.agent_mark("client", "complete", note="全部完成", eid=7)
    assert r.get("ok") is True, "通知失败不许把成功的落库改判失败"
