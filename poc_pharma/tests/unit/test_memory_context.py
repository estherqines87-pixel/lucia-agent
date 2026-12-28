"""分层记忆注入 L1/L6：prime 预取 → context_block 追加；空/关/异常 → 空块（fail-open）。

价格红线正交：注入内容再过 filter_rx_price；分区：摘要按 enterprise、话题按 chat_id。
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest

from poc_pharma.shared import memory_context as mc


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """每个用例前后清空进程级 TTL 缓存 + contextvar，避免用例间串（缓存按 agent:chat_id）。
    并钉单租户（这些用例=单实例场景·digest 走 OR IS NULL 路径），防 is_multi_tenant 打 mock DB 误判。"""
    from poc_pharma.shared import tenant

    async def _single():
        return False
    monkeypatch.setattr(tenant, "is_multi_tenant", _single)
    mc._cache.clear()
    mc.reset()
    yield
    mc._cache.clear()
    mc.reset()


class _FakeConn:
    def __init__(self, digest_row=None, topic_rows=None, boom=False):
        self._digest_row = digest_row
        self._topic_rows = topic_rows or []
        self._boom = boom

    async def fetchrow(self, sql, *args):
        if self._boom:
            raise RuntimeError("db down")
        return self._digest_row

    async def fetch(self, sql, *args):
        if self._boom:
            raise RuntimeError("db down")
        return self._topic_rows


class _FakeCM:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *a):
        return False


def _patch_db(monkeypatch, conn):
    from poc_pharma.db import db_client

    monkeypatch.setattr(db_client, "get_connection", lambda: _FakeCM(conn))


def _patch_crypto_identity(monkeypatch):
    """decrypt = 原样返回（测试里 title/summary 直接是明文）。"""
    from poc_pharma.shared import field_crypto

    monkeypatch.setattr(field_crypto, "decrypt", lambda s: s or "")


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


def test_context_block_empty_by_default():
    mc.reset()
    assert mc.context_block() == []


def test_prime_injects_digest_and_topics(monkeypatch):
    _patch_crypto_identity(monkeypatch)
    conn = _FakeConn(
        digest_row={"summary_enc": "主要话题：报价流程。结论：先审后发。"},
        topic_rows=[{"title": "上次问了报价单怎么开"}, {"title": "客户续约的事"}],
    )
    _patch_db(monkeypatch, conn)
    monkeypatch.setattr(mc, "_enabled", lambda: True)

    async def go():
        await mc.prime("sales", "chat-1")
        return mc.context_block()

    block = _run(go())
    assert len(block) == 1
    text = block[0]["text"]
    assert "历史沉淀·摘要" in text
    assert "先审后发" in text
    assert "过去聊过的话题" in text
    assert "报价单怎么开" in text
    mc.reset()


def test_prime_disabled_gives_empty(monkeypatch):
    monkeypatch.setattr(mc, "_enabled", lambda: False)

    async def go():
        await mc.prime("sales", "chat-1")
        return mc.context_block()

    assert _run(go()) == []


def test_prime_no_chat_id_gives_empty(monkeypatch):
    monkeypatch.setattr(mc, "_enabled", lambda: True)

    async def go():
        await mc.prime("sales", None)
        return mc.context_block()

    assert _run(go()) == []


def test_prime_fail_open_on_db_error(monkeypatch):
    _patch_crypto_identity(monkeypatch)
    _patch_db(monkeypatch, _FakeConn(boom=True))
    monkeypatch.setattr(mc, "_enabled", lambda: True)

    async def go():
        await mc.prime("sales", "chat-1")
        return mc.context_block()

    assert _run(go()) == []      # DB 挂 → 空块，主链路照常
    mc.reset()


def test_empty_history_gives_empty_block(monkeypatch):
    _patch_crypto_identity(monkeypatch)
    _patch_db(monkeypatch, _FakeConn(digest_row=None, topic_rows=[]))
    monkeypatch.setattr(mc, "_enabled", lambda: True)

    async def go():
        await mc.prime("sales", "chat-1")
        return mc.context_block()

    assert _run(go()) == []      # 空租户 → 空块 → 行为零变化
    mc.reset()


def test_cache_hit_skips_db_second_call(monkeypatch):
    """热路径优化：TTL 内同 (agent,chat_id) 第二次 prime 命中缓存、不再查库。"""
    _patch_crypto_identity(monkeypatch)
    calls = {"n": 0}

    class _CountConn(_FakeConn):
        async def fetchrow(self, sql, *args):
            calls["n"] += 1
            return {"summary_enc": "缓存测试摘要"}

        async def fetch(self, sql, *args):
            return []

    _patch_db(monkeypatch, _CountConn())
    monkeypatch.setattr(mc, "_enabled", lambda: True)

    async def go():
        await mc.prime("sales", "chat-cache")
        first = mc.context_block()
        await mc.prime("sales", "chat-cache")   # 应命中缓存
        return first, mc.context_block()

    first, second = _run(go())
    assert first == second and first          # 两次一致且非空
    assert calls["n"] == 1                      # 只查了一次库（第二次走缓存）


def test_eid_partition_from_dash_chat_id():
    assert mc._eid_from_chat_id("dash:42:u1") == 42
    assert mc._eid_from_chat_id("oc_feishu_native") is None
    assert mc._eid_from_chat_id(None) is None


def test_cached_system_appends_memory_block_after_breakpoint(monkeypatch):
    """cached_system：第一块带缓存断点，长期记忆块追加其后（不破前缀缓存）。"""
    _patch_crypto_identity(monkeypatch)
    conn = _FakeConn(digest_row={"summary_enc": "历史结论：走 A 方案。"}, topic_rows=[])
    _patch_db(monkeypatch, conn)
    monkeypatch.setattr(mc, "_enabled", lambda: True)
    # chat_boundary 关（不加员工块），只验记忆块
    from poc_pharma.shared import chat_boundary
    monkeypatch.setattr(chat_boundary, "_enabled", lambda: False)
    from poc_pharma.shared.llm_cache import cached_system

    async def go():
        await mc.prime("sales", "chat-x")
        return cached_system("SYSTEM PROMPT")

    blocks = _run(go())
    assert blocks[0]["text"] == "SYSTEM PROMPT"
    assert blocks[0]["cache_control"]["type"] == "ephemeral"
    assert "cache_control" not in blocks[-1]           # 追加块无断点
    assert "走 A 方案" in blocks[-1]["text"]
    mc.reset()


def test_filter_rx_price_applied_to_injected_block(monkeypatch):
    """注入内容再过价格红线过滤（belt-and-suspenders）：不改价格逻辑，只调用它。"""
    _patch_crypto_identity(monkeypatch)
    called = {}

    def _spy(text, tool_results):
        called["hit"] = True
        return text

    monkeypatch.setattr("poc_pharma.shared.rx_filter.filter_rx_price", _spy)
    conn = _FakeConn(digest_row={"summary_enc": "some summary"}, topic_rows=[])
    _patch_db(monkeypatch, conn)
    monkeypatch.setattr(mc, "_enabled", lambda: True)

    async def go():
        await mc.prime("sales", "chat-1")

    _run(go())
    assert called.get("hit") is True
    mc.reset()


# 清理：确保任何遗漏不污染后续测试
@contextlib.contextmanager
def _clean():
    try:
        yield
    finally:
        mc.reset()
