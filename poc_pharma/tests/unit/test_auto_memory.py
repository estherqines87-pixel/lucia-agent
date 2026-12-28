"""自动记忆行为锁（全清令）。

铁律：①默认关=捕获/注入全 no-op；②无「值得记」信号不送 LLM（省钱防噪声）；③入库内容
过价格红线双保险(filter_rx_price→rx_scrub)；④同内容去重不重复入库；⑤注入块空则 []（零影响
前缀缓存）；⑥开关在面板白名单；⑦端点角色门 boss/manager。
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import poc_pharma.shared.auto_memory as am


async def test_默认关_捕获no_op():
    assert await am.maybe_capture("sales", "记住我们公司规定周五发货", "好的") == 0


async def test_无信号不送LLM(monkeypatch):
    monkeypatch.setattr(am, "_enabled", lambda: True)

    def _boom():
        raise AssertionError("无信号不应建 LLM 客户端")

    monkeypatch.setattr(am, "_client_get", _boom)
    assert await am.maybe_capture("sales", "今天天气不错啊", "是的") == 0


async def test_提取_过价格红线双保险(monkeypatch):
    calls: list[str] = []
    from poc_pharma.shared import rx_filter, rx_scrub

    def _frp(text: str, ctx: str) -> str:
        calls.append("filter_rx_price")
        return text

    async def _scrub(text: str) -> str:
        calls.append("rx_scrub")
        return text + "«净»"

    monkeypatch.setattr(rx_filter, "filter_rx_price", _frp)
    monkeypatch.setattr(rx_scrub, "scrub_text", _scrub)

    class _Client:
        class messages:  # noqa: N801
            @staticmethod
            async def create(**kw: Any):
                return SimpleNamespace(content=[SimpleNamespace(
                    type="text",
                    text='[{"kind":"preference","content":"老板偏好周五收周报"}]')])

    monkeypatch.setattr(am, "_client_get", lambda: _Client())
    items = await am._extract("记住以后周五给我发周报", "好的")
    assert items and items[0]["content"].endswith("«净»")
    assert calls == ["filter_rx_price", "rx_scrub"], "先承重门后补缝"


async def test_捕获_入库与去重与淘汰(monkeypatch):
    monkeypatch.setattr(am, "_enabled", lambda: True)

    # （记忆分人）：「周五给我发周报」是个人偏好、认不出人就不记——这里锁的是公司级入库/去重/淘汰，改用一条公司规定（个人级
    # 另有 test_v1104_memory_per_person 锁）。
    async def _extract(u: str, a: str):
        return [{"kind": "fact", "scope": "company", "content": "公司规定周五交周报"}]

    monkeypatch.setattr(am, "_extract", _extract)
    from poc_pharma.shared import operator_context, tenant

    async def _eid(chat_id=None, operator=None):
        return None

    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr(operator_context, "get_operator", lambda: "")

    sqls: list[tuple[str, tuple]] = []

    class _Conn:
        def __init__(self, dup: bool):
            self.dup = dup

        async def execute(self, q: str, *a: Any):
            sqls.append((q, a))
            return "UPDATE 0"

        async def fetchrow(self, q: str, *a: Any):
            sqls.append((q, a))
            return {"id": 1} if self.dup else None

    class _CM:
        def __init__(self, c):
            self.c = c

        async def __aenter__(self):
            return self.c

        async def __aexit__(self, *a):
            return False

    import poc_pharma.db.db_client as dbc
    conn = _Conn(dup=False)
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM(conn))
    monkeypatch.setattr(am, "_DDL_DONE", True)
    n = await am.maybe_capture("sales", "记住我们公司规定周五交周报", "好的")
    assert n == 1
    assert any("INSERT INTO auto_memories" in q for q, _ in sqls), "必须真入库"
    assert any("OFFSET" in q for q, _ in sqls), "超上限淘汰必须挂着"

    sqls.clear()
    conn2 = _Conn(dup=True)   # 同内容已在库
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM(conn2))
    assert await am.maybe_capture("sales", "记住我们公司规定周五交周报", "好的") == 0
    assert not any("INSERT INTO auto_memories" in q for q, _ in sqls), "重复内容不许再插"


async def test_注入_默认关空块_开了带条目(monkeypatch):
    am.reset()
    await am.prime("sales", "c1")
    assert am.context_block() == [], "默认关=空块零影响前缀缓存"

    monkeypatch.setattr(am, "_enabled", lambda: True)
    from poc_pharma.shared import operator_context, tenant

    async def _eid(chat_id=None, operator=None):
        return None

    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr(operator_context, "get_operator", lambda: "")

    async def _rows(eid, limit, **kw):
        assert kw.get("fresh_only") is True, "注入只取新鲜条目（2026-10-08 新鲜度）"
        return [{"content": "老板偏好周五收周报"}, {"content": "公司统一口径叫Lucia"}]

    monkeypatch.setattr(am, "list_memories", _rows)
    await am.prime("sales", "c1")
    blk = am.context_block()
    assert blk and "企业记忆" in blk[0]["text"] and "周五收周报" in blk[0]["text"]
    am.reset()
    assert am.context_block() == []


def test_开关在面板白名单():
    from poc_pharma.shared.runtime_flags import TOGGLEABLE
    assert "FF_AUTO_MEMORY" in TOGGLEABLE


def test_出厂默认开_老板表过态与env仍优先(monkeypatch):
    """自动记忆出厂默认开；env 显式 0 / 老板在面板关过（Redis 缓存值）仍是关。"""
    from poc_pharma.shared import runtime_flags as rf
    assert "FF_AUTO_MEMORY" in rf._DEFAULT_ON
    monkeypatch.delenv("FF_AUTO_MEMORY", raising=False)
    monkeypatch.setattr(rf, "_CACHE", {})
    assert rf.is_on("FF_AUTO_MEMORY") is True
    monkeypatch.setenv("FF_AUTO_MEMORY", "0")
    assert rf.is_on("FF_AUTO_MEMORY") is False
    monkeypatch.delenv("FF_AUTO_MEMORY", raising=False)
    monkeypatch.setattr(rf, "_CACHE", {"FF_AUTO_MEMORY": False})
    assert rf.is_on("FF_AUTO_MEMORY") is False


async def test_端点角色门(monkeypatch):
    """公司级只给老板/经理；其他角色只能碰**自己的个人条目**（认不出自己 → 什么都没有）。"""
    from poc_pharma import dashboard_api
    seen: list[dict] = []

    async def _keys(user):
        return []          # 认不出本人 → 一把键都没有

    async def _list(eid, **kw):
        seen.append(kw)
        return [{"id": 1}]

    async def _no(*a, **kw):
        raise AssertionError("没有可见范围就不该碰库")

    async def _eid(user):
        return None

    monkeypatch.setattr(am, "owner_keys_for_user", _keys)
    monkeypatch.setattr(am, "list_memories", _list)
    monkeypatch.setattr(am, "update_memory", _no)
    monkeypatch.setattr(am, "delete_memory", _no)
    monkeypatch.setattr(dashboard_api, "_auto_mem_eid", _eid)
    for role in ("sales", "default", None):
        u = {"role": role, "user_id": 2}
        assert (await dashboard_api.dashboard_auto_memory(user=u)) == {"items": []}
        assert (await dashboard_api.dashboard_auto_memory_update(
            body=dashboard_api.AutoMemoryUpdateBody(**{"id": 1, "content": "x"}), user=u))["ok"] is False
        assert (await dashboard_api.dashboard_auto_memory_delete(
            body=dashboard_api.AutoMemoryDeleteBody(**{"id": 1}), user=u))["ok"] is False
    assert seen == []
