"""会话历史库 L1：双写接线 + 权限可见(老板全看/其余看自己) + 留存设置 + 硬删 + FF 闸。

价格红线正交：本库只搬运 worker 已过滤的安全文本 + 加密落库，不碰价格逻辑（不在此测）。
这里钉死的是：①FF 关/空对不写 ②非老板只能按 operator 看自己 ③老板看全企业 ④硬删/设置走对 SQL。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from poc_pharma.db import conversation_store as cs


class FakeConn:
    """记录 execute/fetch/fetchrow/fetchval；按队列返回预设。支持 transaction()/executemany。"""

    def __init__(self, *, fetch=None, fetchrow=None, fetchval=None, execute_ret="DELETE 1"):
        self._fetch = list(fetch or [])
        self._fetchrow = list(fetchrow or [])
        self._fetchval = list(fetchval or [])
        self.execute_ret = execute_ret
        self.fetch_sql: list[tuple] = []
        self.executed: list[tuple] = []
        self.many: list[tuple] = []

    async def fetch(self, sql, *a):
        self.fetch_sql.append((sql, a))
        return self._fetch.pop(0) if self._fetch else []

    async def fetchrow(self, sql, *a):
        self.fetch_sql.append((sql, a))
        return self._fetchrow.pop(0) if self._fetchrow else None

    async def fetchval(self, sql, *a):
        self.fetch_sql.append((sql, a))
        return self._fetchval.pop(0) if self._fetchval else None

    async def execute(self, sql, *a):
        self.executed.append((sql, a))
        return self.execute_ret

    async def executemany(self, sql, rows):
        self.many.append((sql, rows))

    @asynccontextmanager
    async def transaction(self):
        yield


def _patch_conn(monkeypatch, conn: FakeConn) -> None:
    @asynccontextmanager
    async def fake():
        yield conn
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake)


def _flag(monkeypatch, on: bool) -> None:
    monkeypatch.setattr(cs, "_enabled", lambda: on)


# ---------------- FF 闸 / 空对 ----------------

async def test_FF关_不写库(monkeypatch) -> None:
    _flag(monkeypatch, False)
    conn = FakeConn()
    _patch_conn(monkeypatch, conn)
    await cs.record_turn("sales", "oc_1", "你好", "您好")
    assert conn.executed == [] and conn.many == []   # 根本没碰库


async def test_空对_不写库(monkeypatch) -> None:
    _flag(monkeypatch, True)
    conn = FakeConn()
    _patch_conn(monkeypatch, conn)
    await cs.record_turn("sales", "oc_1", "  ", "有回复")     # user 空
    await cs.record_turn("sales", "oc_1", "有问题", "  ")     # assistant 空
    assert conn.many == []


async def test_记一轮_新会话_写两条消息(monkeypatch) -> None:
    _flag(monkeypatch, True)
    # 无既有会话(fetchrow None) → 解析企业(fetchrow None) → 新建会话(fetchval=7)
    conn = FakeConn(fetchrow=[None, None], fetchval=[7])
    _patch_conn(monkeypatch, conn)
    await cs.record_turn("sales", "oc_1", "在吗", "在的")
    # executemany 写了 user+assistant 两条
    assert len(conn.many) == 1
    _, rows = conn.many[0]
    assert len(rows) == 2 and rows[0][1] == "user" and rows[1][1] == "assistant"


# ---------------- 权限可见 ----------------

async def test_非老板_只看自己_SQL带operator过滤(monkeypatch) -> None:
    conn = FakeConn(fetch=[[]])
    _patch_conn(monkeypatch, conn)
    await cs.list_conversations(role="sales", open_id="ou_me", enterprise_id=1, days=30)
    sql, args = conn.fetch_sql[0]
    assert "operator =" in sql
    assert "ou_me" in args


async def test_非老板_没绑open_id_看不到任何(monkeypatch) -> None:
    conn = FakeConn(fetch=[[{"id": 1}]])
    _patch_conn(monkeypatch, conn)
    out = await cs.list_conversations(role="sales", open_id="", enterprise_id=1)
    assert out == [] and conn.fetch_sql == []   # 直接返回空、不查库


async def test_老板_看全企业_SQL无operator过滤(monkeypatch) -> None:
    conn = FakeConn(fetch=[[]])
    _patch_conn(monkeypatch, conn)
    await cs.list_conversations(role="boss", open_id="ou_boss", enterprise_id=1)
    sql, _ = conn.fetch_sql[0]
    assert "operator =" not in sql
    assert "enterprise_id" in sql


async def test_经理_只看自己的_SQL按本人过滤(monkeypatch) -> None:
    """组织架构：经理收窄为只看自己的聊天原文（原来看本企业除老板外所有人）。"""
    conn = FakeConn(fetch=[[]])
    _patch_conn(monkeypatch, conn)
    await cs.list_conversations(role="manager", open_id="ou_mgr", enterprise_id=1)
    sql, args = conn.fetch_sql[0]
    assert "operator =" in sql and "ou_mgr" in args
    assert "role='boss'" not in sql and "NOT IN" not in sql


async def test_经理_看团队成员会话_拒绝(monkeypatch) -> None:
    """组织架构：员工的会话经理打不开了（原来放行）——上级看团队只看工作元数据。"""
    conn = FakeConn(
        fetchrow=[{"id": 9, "agent": "sales", "operator": "ou_staff", "enterprise_id": 1,
                   "title": "plain:v1:Aria 的会话", "started_at": None, "last_at": None}],
        fetchval=[None],
        fetch=[[{"role": "user", "content_enc": "plain:v1:问", "created_at": None}]])
    _patch_conn(monkeypatch, conn)
    out = await cs.get_conversation(9, role="manager", open_id="ou_mgr", enterprise_id=1)
    assert out is None


async def test_经理_看老板私人会话_拒绝(monkeypatch) -> None:
    # operator 是老板（is_boss 查询返回 1）→ 经理看不了
    conn = FakeConn(
        fetchrow=[{"id": 10, "agent": "sales", "operator": "ou_boss", "enterprise_id": 1,
                   "title": "plain:v1:老板私人会话", "started_at": None, "last_at": None}],
        fetchval=[1])
    _patch_conn(monkeypatch, conn)
    out = await cs.get_conversation(10, role="manager", open_id="ou_mgr", enterprise_id=1)
    assert out is None


async def test_get会话_非老板看别人的_拒绝(monkeypatch) -> None:
    conn = FakeConn(fetchrow=[{
        "id": 5, "agent": "sales", "operator": "ou_other", "enterprise_id": 1,
        "title": "别人的会话", "started_at": None, "last_at": None}])
    _patch_conn(monkeypatch, conn)
    out = await cs.get_conversation(5, role="sales", open_id="ou_me", enterprise_id=1)
    assert out is None     # operator 不是自己 → 看不了


async def test_get会话_本人可看_解密内容(monkeypatch) -> None:
    conn = FakeConn(
        fetchrow=[{"id": 5, "agent": "sales", "operator": "ou_me", "enterprise_id": 1,
                   "title": "plain:v1:我的会话", "started_at": None, "last_at": None}],
        fetch=[[{"role": "user", "content_enc": "plain:v1:在吗", "created_at": None},
                {"role": "assistant", "content_enc": "plain:v1:在的", "created_at": None}]])
    _patch_conn(monkeypatch, conn)
    out = await cs.get_conversation(5, role="sales", open_id="ou_me", enterprise_id=1)
    assert out is not None
    assert out["title"] == "我的会话"
    assert [m["content"] for m in out["messages"]] == ["在吗", "在的"]


# ---------------- 删除 / 设置 ----------------

async def test_can_see_all() -> None:
    assert cs._can_see_all("boss") and cs._can_see_all("vendor")
    assert not cs._can_see_all("sales") and not cs._can_see_all("manager")


async def test_硬删一次会话_连摘要一起清(monkeypatch) -> None:
    conn = FakeConn(fetchrow=[{"enterprise_id": 1, "last_at": None}], execute_ret="DELETE 1")
    _patch_conn(monkeypatch, conn)
    assert await cs.delete_conversation(5, enterprise_id=1) is True
    sqls = " ".join(s for s, _ in conn.executed)
    assert "DELETE FROM conversations" in sqls
    assert "DELETE FROM conversation_digests" in sqls   # PIPL：连派生摘要一起清


async def test_硬删_越权别家_拒绝(monkeypatch) -> None:
    conn = FakeConn(fetchrow=[{"enterprise_id": 2, "last_at": None}])  # 会话属企业2
    _patch_conn(monkeypatch, conn)
    assert await cs.delete_conversation(5, enterprise_id=1) is False   # 企业1 删不了别家
    assert conn.executed == []   # 没执行删除


async def test_删某人_连企业摘要一起清(monkeypatch) -> None:
    conn = FakeConn(execute_ret="DELETE 3")
    _patch_conn(monkeypatch, conn)
    n = await cs.delete_by_operator("ou_x", enterprise_id=1)
    sqls = " ".join(s for s, _ in conn.executed)
    assert "DELETE FROM conversations WHERE operator" in sqls
    assert "DELETE FROM conversation_digests" in sqls   # 此人可能在任一摘要 → 全清
    assert n == 3


async def test_设置默认_无企业给永久不删() -> None:
    d = await cs.get_settings(None)
    assert d["convo_retention_days"] == 0    # 0=永久（企业自定，默认永久）


async def test_recent_dialogues_成段解密(monkeypatch) -> None:
    """自动语料：批量取会话→成段解密成「用户：…/AI：…」供经验引擎分析。"""
    convs = [{"id": 1, "chat_id": "oc_1", "agent": "sales", "last_at": None}]  # 返回含 chat_id（污染过滤用）
    msgs = [{"conversation_id": 1, "role": "user", "content_enc": "plain:v1:在吗"},
            {"conversation_id": 1, "role": "assistant", "content_enc": "plain:v1:在的"}]
    conn = FakeConn(fetch=[convs, msgs])
    _patch_conn(monkeypatch, conn)
    out = await cs.recent_dialogues(1, days=90, limit=10)
    assert len(out) == 1
    assert "用户：在吗" in out[0]["text"] and "AI：在的" in out[0]["text"]
