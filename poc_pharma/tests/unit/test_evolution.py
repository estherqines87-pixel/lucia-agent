"""匿名统计·改进 backlog（闭环最后一环）测试。

状态机 idea→planned→building→shipped；suggest_from_flywheel 从失败热点+样本备注自动提建议、
去重已在 backlog 的。只 vendor·无 PII·与计费/价格红线正交。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from poc_pharma.shared import evolution


def _conn_factory(monkeypatch, *, fetchval=None, fetch_seq=None, execute_ret="UPDATE 1"):
    calls = {"execute": [], "fetch": 0}

    class _Conn:
        async def fetchval(self, *a, **k):
            return fetchval

        async def fetch(self, *a, **k):
            i = calls["fetch"]
            calls["fetch"] += 1
            seq = fetch_seq or [[]]
            return seq[min(i, len(seq) - 1)]

        async def execute(self, sql, *a):
            calls["execute"].append((sql, a))
            return execute_ret

    @asynccontextmanager
    async def fake_conn():
        yield _Conn()

    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    return calls


async def test_add_item_sanitizes_source(monkeypatch):
    _conn_factory(monkeypatch, fetchval=42)
    nid = await evolution.add_item("改进合同工具", "偶发超时", source="瞎写的来源")
    assert nid == 42   # 非法 source 内部归 manual（不抛）


async def test_set_item_status_validates(monkeypatch):
    calls = _conn_factory(monkeypatch, execute_ret="UPDATE 1")
    assert await evolution.set_item_status(1, "building") is True
    assert await evolution.set_item_status(1, "瞎写") is False     # 非法状态拒绝
    # shipped 时带 shipped_at
    await evolution.set_item_status(1, "shipped")
    assert any("shipped_at" in sql for sql, _ in calls["execute"])


async def test_suggest_from_flywheel(monkeypatch):
    # 失败热点 → 建议；已在 backlog 的同标题去重
    async def fake_hot(days=30):
        return [{"agent": "sales", "tool": "contract_gen", "quality": "error", "count": 6}]

    async def fake_list(status=None, limit=200):
        return [{"title": "已经在做的项"}]

    import poc_pharma.shared.signals as sig
    monkeypatch.setattr(sig, "failure_hotspots", fake_hot)
    monkeypatch.setattr(evolution, "list_items", fake_list)
    # 样本备注查询返回空
    _conn_factory(monkeypatch, fetch_seq=[[]])
    sugg = await evolution.suggest_from_flywheel(30)
    assert len(sugg) == 1
    assert "contract_gen" in sugg[0]["title"] and sugg[0]["source"] == "failure"


async def test_suggest_dedups_existing(monkeypatch):
    async def fake_hot(days=30):
        return [{"agent": "sales", "tool": "x", "quality": "error", "count": 3}]

    title = "改进 sales·x：出错 3 次"

    async def fake_list(status=None, limit=200):
        return [{"title": title}]    # 已在 backlog

    import poc_pharma.shared.signals as sig
    monkeypatch.setattr(sig, "failure_hotspots", fake_hot)
    monkeypatch.setattr(evolution, "list_items", fake_list)
    _conn_factory(monkeypatch, fetch_seq=[[]])
    sugg = await evolution.suggest_from_flywheel(30)
    assert all(s["title"] != title for s in sugg)   # 去重了
