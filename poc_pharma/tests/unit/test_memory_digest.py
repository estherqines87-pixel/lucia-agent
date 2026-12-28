"""长期摘要记忆 L6（老板一键「整理记忆」）：归纳旧对话不删原文 + 价格红线兜底 + 容错。

钉死：①无旧对话→不调 LLM ②有旧对话→归纳+存摘要+打 digested 标记(不删) ③价格红线过 filter_rx_price
④LLM 失败→不打标记可重试 ⑤list_digests 解密。
"""
from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from poc_pharma.shared import memory_digest as md


@pytest.fixture(autouse=True)
def _fast_lock(monkeypatch):
    """测试里别真连 Redis 拿锁（2s 超时拖慢）：默认放行。
    并钉单租户（这些用例的既有场景=单实例·OR IS NULL 保留），避免 is_multi_tenant 打到 mock DB 误判。"""
    async def _ok(eid):
        return True

    async def _noop(eid):
        return None
    monkeypatch.setattr(md, "_acquire_lock", _ok)
    monkeypatch.setattr(md, "_release_lock", _noop)
    from poc_pharma.shared import tenant

    async def _single():
        return False
    monkeypatch.setattr(tenant, "is_multi_tenant", _single)


class FakeConn:
    def __init__(self, *, fetch=None):
        self._fetch = list(fetch or [])
        self.executed: list[tuple] = []

    async def fetch(self, sql, *a):
        return self._fetch.pop(0) if self._fetch else []

    async def execute(self, sql, *a):
        self.executed.append((sql, a))
        return "OK"

    @asynccontextmanager
    async def transaction(self):
        yield


def _patch_conn(monkeypatch, conn) -> None:
    @asynccontextmanager
    async def fake():
        yield conn
    import poc_pharma.db.db_client as db_client
    monkeypatch.setattr(db_client, "get_connection", fake)


class FakeBlock:
    def __init__(self, t):
        self.type = "text"
        self.text = t


class FakeResp:
    def __init__(self, t):
        self.content = [FakeBlock(t)]


class FakeClient:
    def __init__(self, reply="要点：1）话题…", boom=False):
        self.reply, self.boom, self.calls = reply, boom, 0

        class _M:
            async def create(_s, **k):  # noqa: ANN001
                self.calls += 1
                if self.boom:
                    raise RuntimeError("api down")
                return FakeResp(self.reply)
        self.messages = _M()


async def test_无旧对话_不调LLM(monkeypatch) -> None:
    conn = FakeConn(fetch=[[]])   # 没有未归纳的旧会话
    _patch_conn(monkeypatch, conn)
    c = FakeClient()
    r = await md.compact_old(1, anthropic_client=c)
    assert r["conv_count"] == 0 and c.calls == 0
    assert conn.executed == []   # 没写摘要、没打标记


async def test_有旧对话_归纳并打标记不删(monkeypatch) -> None:
    convs = [{"id": 1, "agent": "sales", "title": "t", "last_at": None},
             {"id": 2, "agent": "client", "title": "t", "last_at": None}]
    msgs = [{"conversation_id": 1, "role": "user", "content_enc": "plain:v1:你好"},
            {"conversation_id": 1, "role": "assistant", "content_enc": "plain:v1:您好"}]
    conn = FakeConn(fetch=[convs, msgs])
    _patch_conn(monkeypatch, conn)
    c = FakeClient(reply="1）主要话题：报价")
    r = await md.compact_old(1, anthropic_client=c)
    assert r["ok"] and r["conv_count"] == 2 and c.calls == 1
    sqls = " ".join(s for s, _ in conn.executed)
    assert "INSERT INTO conversation_digests" in sqls   # 存了摘要
    assert "UPDATE conversations SET digested_at" in sqls  # 只打标记
    assert "DELETE" not in sqls                          # 绝不删原文


async def test_价格红线_摘要过filter(monkeypatch) -> None:
    convs = [{"id": 1, "agent": "sales", "title": "t", "last_at": None}]
    conn = FakeConn(fetch=[convs, [{"conversation_id": 1, "role": "user", "content_enc": "plain:v1:x"}]])
    _patch_conn(monkeypatch, conn)
    seen = {}
    import poc_pharma.shared.rx_filter as rxf
    monkeypatch.setattr(rxf, "filter_rx_price", lambda t, x: (seen.update(c=1) or t))
    await md.compact_old(1, anthropic_client=FakeClient())
    assert seen.get("c") == 1   # 出口前过了价格红线


async def test_LLM失败_不打标记可重试(monkeypatch) -> None:
    convs = [{"id": 1, "agent": "sales", "title": "t", "last_at": None}]
    conn = FakeConn(fetch=[convs, [{"conversation_id": 1, "role": "user", "content_enc": "plain:v1:x"}]])
    _patch_conn(monkeypatch, conn)
    r = await md.compact_old(1, anthropic_client=FakeClient(boom=True))
    assert "error" in r
    assert conn.executed == []   # 没写、没打标记 → 下次可重试


async def test_正在整理中_提示稍候_不烧token(monkeypatch) -> None:
    async def _busy(eid):
        return False
    monkeypatch.setattr(md, "_acquire_lock", _busy)   # 锁被占
    c = FakeClient()
    r = await md.compact_old(1, anthropic_client=c)
    assert "note" in r and "稍候" in r["note"]
    assert c.calls == 0   # 没重复调 LLM


async def test_list_digests_解密(monkeypatch) -> None:
    conn = FakeConn(fetch=[[{"id": 1, "summary_enc": "plain:v1:归纳要点", "conv_count": 3,
                             "covered_from": None, "covered_to": None, "created_at": None}]])
    _patch_conn(monkeypatch, conn)
    out = await md.list_digests(1)
    assert out and out[0]["summary"] == "归纳要点" and out[0]["conv_count"] == 3


async def test_成功返回整理了哪些对话_花名标题日期(monkeypatch) -> None:
    """弹窗「整理了哪些」：额外字段 conversations/covered_from/covered_to/older_than_days，原字段不变。"""
    from datetime import UTC, datetime
    t1 = datetime(2026, 8, 1, 9, 0, tzinfo=UTC)
    t2 = datetime(2026, 8, 20, 18, 30, tzinfo=UTC)
    convs = [{"id": 11, "agent": "sales", "title": "plain:v1:" + "报价" * 30, "last_at": t1},
             {"id": 12, "agent": "secretary", "title": None, "last_at": t2},
             {"id": 13, "agent": "weird", "title": "原样标题", "last_at": t2}]
    conn = FakeConn(fetch=[convs, [{"conversation_id": 11, "role": "user", "content_enc": "plain:v1:x"}]])
    _patch_conn(monkeypatch, conn)
    r = await md.compact_old(1, older_than_days=45, anthropic_client=FakeClient(reply="要点"))
    assert r["ok"] and r["conv_count"] == 3 and r["summary"] == "要点"
    assert r["older_than_days"] == 45
    assert r["covered_from"] == t1.isoformat() and r["covered_to"] == t2.isoformat()
    cs = r["conversations"]
    assert [c["id"] for c in cs] == [11, 12, 13]
    assert [c["agent_name"] for c in cs] == ["Aria", "Esther", "weird"]
    assert cs[0]["title"] == ("报价" * 30)[:40] and len(cs[0]["title"]) == 40   # 解密+截 40
    assert cs[1]["title"] == "" and cs[2]["title"] == "原样标题"
    assert cs[0]["last_at"] == t1.isoformat()


async def test_无旧对话_note带天数(monkeypatch) -> None:
    conn = FakeConn(fetch=[[]])
    _patch_conn(monkeypatch, conn)
    r = await md.compact_old(1, older_than_days=30, anthropic_client=FakeClient())
    assert r["conv_count"] == 0 and r["older_than_days"] == 30
    assert "30 天以前" in r["note"] and "目前没有" in r["note"]
    assert "conversations" not in r
