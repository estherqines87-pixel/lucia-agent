# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""隐私批。

锁住：①语义缓存不串前情（对话中枢会话 / 带历史的轮次不读不写·sales 先取历史再查缓存）；②删账户 / 删会话连带删老底账
（conversation_store）；③Argus 一键删除超保存期聊天连带删对话中枢记录 / 生成的文件 / 摘要；④意见反馈：输入框提醒勿填个人信息、
引导不鼓励写客户信息、厂商告警流按天数裁、本机审计不记账号原值与原文、数据去向不再写「不含业务数据」、每人每天封顶、
认不出企业直接拒、反馈编号去重、补发出队按内容摘；⑤Argus 本机级导出检查多租户下只算本企业；⑥原件满额只删本人的；
顺手修：查以前的对话留痕不记查询词、wipe_owner 带企业、删会话时刻 max(客户端, 服务器)、删后落库补删、压缩先拿锁、
删账户补删、判不出群私聊的飞书会话按群、Argus 轮次锁续期 + 恢复原子化、锁定巡查审计兜底缓存、查以前的对话打分进线程。
数据库 / 缓存库一律用内存替身。"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import sys
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import hub_transcript as ht

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


class FakeKV:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.lists: dict[str, list[str]] = {}
        self.h: dict[str, dict[str, Any]] = {}

    async def get(self, k: str) -> Any:
        return self.store.get(k)

    async def set(self, k: str, v: Any, ex: Any = None, nx: bool = False) -> Any:
        if nx and k in self.store:
            return None
        self.store[k] = v
        return True

    async def delete(self, *ks: str) -> int:
        return sum(int(self.store.pop(k, None) is not None) for k in ks)

    async def expire(self, k: str, s: int) -> bool:
        return True

    async def incr(self, k: str) -> int:
        self.store[k] = int(self.store.get(k) or 0) + 1
        return int(self.store[k])

    async def hincrby(self, k: str, f: str, n: int = 1) -> int:
        d = self.h.setdefault(k, {})
        d[f] = int(d.get(f) or 0) + int(n)
        return int(d[f])

    async def hget(self, k: str, f: str) -> Any:
        return self.h.get(k, {}).get(f)

    async def hset(self, k: str, f: str, v: Any) -> int:
        self.h.setdefault(k, {})[f] = v
        return 1

    async def hgetall(self, k: str) -> dict[str, Any]:
        return dict(self.h.get(k, {}))

    async def hdel(self, k: str, *fs: str) -> int:
        d = self.h.get(k, {})
        return sum(1 for f in fs if d.pop(f, None) is not None)

    async def hlen(self, k: str) -> int:
        return len(self.h.get(k, {}))

    async def lpush(self, k: str, *vals: Any) -> int:
        for v in vals:
            self.lists.setdefault(k, []).insert(0, v)
        return len(self.lists[k])

    async def rpush(self, k: str, v: Any) -> int:
        self.lists.setdefault(k, []).append(v)
        return len(self.lists[k])

    async def ltrim(self, k: str, a: int, b: int) -> bool:
        lst = self.lists.get(k, [])
        n = len(lst)
        a2 = a + n if a < 0 else a
        b2 = b + n if b < 0 else b
        self.lists[k] = lst[max(a2, 0):b2 + 1]
        return True

    async def lindex(self, k: str, i: int) -> Any:
        lst = self.lists.get(k, [])
        return lst[i] if -len(lst) <= i < len(lst) else None

    async def rpop(self, k: str) -> Any:
        lst = self.lists.get(k, [])
        return lst.pop() if lst else None

    async def lrange(self, k: str, a: int, b: int) -> list[Any]:
        return list(self.lists.get(k, []))[a:(b + 1 if b >= 0 else None)]

    async def lrem(self, k: str, count: int, v: Any) -> int:
        lst = self.lists.get(k, [])
        if v in lst:
            lst.remove(v)
            return 1
        return 0

    async def llen(self, k: str) -> int:
        return len(self.lists.get(k, []))


class RecConn:
    """假 asyncpg 连接：记下每条 SQL 与参数；handler(sql, args) 决定返回。"""

    def __init__(self, handler: Any = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.handler = handler or (lambda sql, args: None)

    def _run(self, sql: str, args: tuple[Any, ...]) -> Any:
        self.calls.append((sql, args))
        return self.handler(sql, args)

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        r = self._run(sql, args)
        return list(r) if isinstance(r, list) else []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        r = self._run(sql, args)
        return r[0] if isinstance(r, list) and r else (r if isinstance(r, dict) else None)

    async def fetchval(self, sql: str, *args: Any) -> Any:
        return self._run(sql, args)

    async def execute(self, sql: str, *args: Any) -> str:
        r = self._run(sql, args)
        return r if isinstance(r, str) else "DELETE 0"

    def transaction(self) -> Any:
        return contextlib.nullcontext()


def _patch_db(monkeypatch: pytest.MonkeyPatch, conn: RecConn) -> None:
    from poc_pharma.db import db_client

    @contextlib.asynccontextmanager
    async def _gc(*a: Any, **k: Any) -> AsyncIterator[RecConn]:
        yield conn
    monkeypatch.setattr(db_client, "get_connection", _gc)


# ═════════════ ① 语义缓存不串前情 ═════════════
def _wire_cache(monkeypatch: pytest.MonkeyPatch) -> FakeKV:
    from poc_pharma.shared import semantic_cache as sc
    fake = FakeKV()

    async def _get() -> FakeKV:
        return fake
    monkeypatch.setattr(sc, "_get_redis", _get)
    monkeypatch.setenv("FF_SEMCACHE", "1")
    mod = type(sys)("fake_embeddings")
    mod.embed_query = lambda q: [1.0, 0.0, 0.0]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.embeddings", mod)
    monkeypatch.setattr(sc, "_tier", lambda: "f")
    monkeypatch.setattr(sc, "_allowed", lambda: True)
    return fake


_GOOD = "维生素C片 100 片装，零售 ¥25.80，库存充足，欢迎随时下单。—— 销售助理 Aria"


async def test_语义缓存_对话中枢会话与带历史的轮次_不读不写(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import semantic_cache as sc
    from poc_pharma.shared.kb_tool import current_chat_id
    fake = _wire_cache(monkeypatch)
    monkeypatch.setenv("FF_CONVO_CONTINUITY", "1")
    current_chat_id.set("")
    assert await sc.put("sales", "维生素C片多少钱", _GOOD, {"query_product"}) is True     # 没前情的头一句：照常
    assert await sc.get("sales", "维生素C片多少钱") == _GOOD
    hist = [{"role": "user", "content": "我们刚谈的那个客户"}, {"role": "assistant", "content": "好的"}]
    assert await sc.get("sales", "维生素C片多少钱", history=hist) is None, "带历史：不读"
    assert await sc.put("sales", "维生素C片多少钱", "B" + _GOOD, {"query_product"}, history=hist) is False
    assert await sc.get("sales", "维生素C片多少钱", chat_id="dash:1:7:abc123") is None, "对话中枢会话：不读"
    current_chat_id.set("dash:1:7:abc123")
    assert await sc.get("sales", "维生素C片多少钱") is None, "没传会话号就按进程内会话号判"
    assert await sc.put("sales", "维生素C片多少钱", "C" + _GOOD, {"query_product"}) is False
    current_chat_id.set("")
    vals = [json.loads(v)["reply"] for d in fake.h.values() for v in d.values()]
    assert vals == [_GOOD], "带前情的回复一条都没写进去"


async def test_语义缓存_后台写在发起时就判_带历史不建任务(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import semantic_cache as sc
    _wire_cache(monkeypatch)
    before = len(sc._BG)
    sc.put_async("sales", "维生素C片多少钱", _GOOD, {"query_product"}, history=[{"role": "user", "content": "x"}])
    assert len(sc._BG) == before


def test_销售同事_先取历史再查缓存_写缓存也带历史() -> None:
    from poc_pharma.agents.sales import agent as sa
    src = inspect.getsource(sa.PharmaSalesAgent._ask_once)
    i_hist = src.index('_history = await chat_memory.get_history("sales", session_id)')
    i_get = src.index("semantic_cache.get(")
    assert i_hist < i_get, "先取历史、再查缓存"
    assert 'semantic_cache.get("sales", message, chat_id=session_id, history=_history)' in src
    assert "chat_id=session_id, history=_history)" in src[src.index("semantic_cache.put_async("):]
    assert "if _history is None:" in src, "查缓存那一步取过的历史不再取第二遍"
    other = [p for p in (ROOT / "poc_pharma" / "agents").rglob("*.py")
             if "semantic_cache.get(" in p.read_text(encoding="utf-8") and p.name != "agent.py"]
    assert other == [], "别的同事没有走语义缓存（有了要同样带历史与会话号）"


# ═════════════ ② 删账户 / 删会话连带删老底账 ═════════════
async def test_删账户_老底账本人会话与渠道里说的轮次_覆盖到的摘要一并删(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import conversation_store as cs
    monkeypatch.setattr(cs, "_COLS_DONE", True)
    t0, t1 = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)

    def h(sql: str, args: tuple[Any, ...]) -> Any:
        if sql.startswith("DELETE FROM conversations WHERE") and "RETURNING" in sql:
            return [{"lo": t0, "hi": t1}]
        if "WITH gone AS (DELETE FROM chat_messages" in sql:
            return [{"lo": t0, "hi": datetime(2026, 3, 1, tzinfo=UTC)}]
        return []
    conn = RecConn(h)
    n = await cs.wipe_user(conn, 9, 1, "ou_9")
    sqls = [s for s, _ in conn.calls]
    own = next((s, a) for s, a in conn.calls if s.startswith("DELETE FROM conversations WHERE") and cs._UID_SQL in s)
    assert own[1] == (9, 1), "按账号号认本人（新行 user_id 列 / 老行按会话号现解析）·本企业"
    msg = next((s, a) for s, a in conn.calls if "DELETE FROM chat_messages m USING conversations c" in s)
    assert "m.operator = $1" in msg[0] and msg[1] == ("ou_9", 1), "渠道里他说的轮次按 open_id 删（群里别人的留着）"
    assert any("UPDATE conversations c SET operator = NULL, title = NULL" in s for s in sqls)
    dg = next((s, a) for s, a in conn.calls if s.startswith("DELETE FROM conversation_digests"))
    assert dg[1] == (1, t0, datetime(2026, 3, 1, tzinfo=UTC)), "覆盖了被删时间段的摘要清掉"
    assert n == 1


def test_删账户执行里接了老底账_文件头写明() -> None:
    from poc_pharma.shared import account_lifecycle as al
    src = inspect.getsource(al.execute_deletion)
    assert "conversation_store.wipe_user(conn, uid," in src and 'ident.get("feishu_open_id")' in src
    assert "wipe_owner(conn, mem_keys, eid=ident.get(\"enterprise_id\"))" in src
    assert "conversation_store.wipe_user" in (al.__doc__ or "") and "compensate_loop" in (al.__doc__ or "")


async def test_界面删会话_老底账同会话号两条都删_空壳删掉_摘要清掉(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import conversation_store as cs

    def h(sql: str, args: tuple[Any, ...]) -> Any:
        if "WITH d AS" in sql:
            return [{"n": 4, "lo": datetime(2026, 1, 1, tzinfo=UTC), "hi": datetime(2026, 1, 2, tzinfo=UTC)}]
        return None
    conn = RecConn(h)
    _patch_db(monkeypatch, conn)
    assert await cs.forget_hub_convs(1, 7, [("abc", 1_800_000_000_000.0)]) == 4
    w = next(a for s, a in conn.calls if "WITH d AS" in s)
    assert w[0] == ["dash:1:7:abc", "relay:dash:1:7:abc"] and w[1] == [1_800_000_000_000.0] * 2 and w[2] == 1
    assert any("NOT EXISTS (SELECT 1 FROM chat_messages m WHERE m.conversation_id = c.id)" in s for s, _ in conn.calls)
    assert any(s.startswith("DELETE FROM conversation_digests") for s, _ in conn.calls)


async def test_界面删过的会话_之后才收尾的那一轮不落老底账(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import conversation_store as cs
    monkeypatch.setenv("FF_CONVO_ARCHIVE", "1")
    monkeypatch.setattr(cs, "_COLS_DONE", True)
    deleted = {"v": 1}

    def h(sql: str, args: tuple[Any, ...]) -> Any:
        if "FROM hub_conv_deleted" in sql:
            assert args == (7, "abc", 1)
            return deleted["v"]
        return None
    conn = RecConn(h)
    _patch_db(monkeypatch, conn)
    await cs.record_turn("sales", "dash:1:7:abc", "问", "答")
    assert not any("INSERT INTO" in s for s, _ in conn.calls), "删掉的会话：不再写"
    await cs.record_turn("orchestrator", "relay:dash:1:7:abc", "问", "答")
    assert not any("INSERT INTO" in s for s, _ in conn.calls), "转达 relay: 那条同样认"
    deleted["v"] = None
    await cs.record_turn("sales", "dash:1:7:abc", "问", "答")
    assert any("INSERT INTO conversations" in s for s, _ in conn.calls), "没删过的会话照常写"


async def test_chat_sync删会话_三处一起删_按服务器记下的删除时刻(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as da
    from poc_pharma.db import conversation_store as cs
    from poc_pharma.shared import upload_vault
    monkeypatch.setenv("FF_CONVO_CONTINUITY", "1")
    be = ht.MemBackend()
    monkeypatch.setattr(ht, "_backend", be)
    got: dict[str, Any] = {}

    async def _out(eid: Any, uid: Any, dels: Any) -> int:
        got["out"] = dels
        return 0

    async def _old(eid: Any, uid: Any, items: Any) -> int:
        got["old"] = items
        return 0
    monkeypatch.setattr(upload_vault, "forget_convs", _out)
    monkeypatch.setattr(cs, "forget_hub_convs", _old)
    da._HUB_DELS_SEEN.clear()
    client_ms = (time.time() - 3600) * 1000             # 客户端时钟慢了一小时
    t_before = time.time() * 1000
    da._hub_sync_dels({"enterprise_id": 1, "user_id": 7}, json.dumps({"v": 2, "convs": [], "dels": {"c9": client_ms}}))
    await asyncio.gather(*list(da._HUB_TASKS))
    assert got["out"]["c9"] >= t_before and got["old"][0][0] == "c9" and got["old"][0][1] >= t_before
    assert da._HUB_DELS_SEEN.get("1:7")


async def test_chat_sync_隔一会儿按同一删除时刻再删一遍(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as da
    from poc_pharma.db import conversation_store as cs
    from poc_pharma.shared import upload_vault
    calls: list[str] = []

    async def _hub(*a: Any) -> int:
        calls.append("hub")
        return 0

    async def _zero(*a: Any) -> int:
        return 0
    monkeypatch.setattr(ht, "_backend", ht.MemBackend())
    monkeypatch.setattr(ht, "forget_convs", _hub)
    monkeypatch.setattr(upload_vault, "forget_convs", _zero)
    monkeypatch.setattr(cs, "forget_hub_convs", _zero)
    monkeypatch.setenv("HUB_DEL_RECHECK_SEC", "1")
    real_sleep = asyncio.sleep

    async def _fast(s: float) -> None:
        await real_sleep(0)
    monkeypatch.setattr(asyncio, "sleep", _fast)
    da._HUB_DELS_SEEN.clear()
    da._hub_sync_dels({"enterprise_id": 1, "user_id": 7}, json.dumps({"v": 2, "convs": [], "dels": {"c8": 1}}))
    await asyncio.gather(*list(da._HUB_TASKS))
    await asyncio.gather(*list(da._HUB_RECHECK_TASKS))
    assert calls == ["hub", "hub"]


# ═════════════ 删会话时刻 / 删后落库 / 压缩先拿锁 ═════════════
@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("FF_CONVO_CONTINUITY", "1")
    be = ht.MemBackend()
    kv = FakeKV()
    monkeypatch.setattr(ht, "_backend", be)

    async def _kv() -> FakeKV:
        return kv
    monkeypatch.setattr(ht, "_kv", _kv)
    ht._HIST_CACHE.set(None)
    return {"be": be, "kv": kv}


async def _turn(user: str, at: datetime, conv: str = "c1") -> int | None:
    return await ht.record_turn(eid=7, uid=3, conv=conv, user_text=user, reply="答", speakers="sales", started_at=at)


async def test_删会话时刻_第一次见到取服务器此刻_重推不往后推(hub: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    a = await _turn("删前那一轮", now - timedelta(minutes=30))
    assert a
    client_ms = (now - timedelta(hours=1)).timestamp() * 1000      # 客户端时钟慢了一小时
    assert await ht.forget_convs(7, 3, {"c1": client_ms}) == 1, "客户端说的时刻之后、真正删除之前的那一轮也删了"
    gone = await hub["be"].deleted_at(7, 3, "c1")
    assert gone and gone >= now
    later = await _turn("另一台设备删后又接着聊", datetime.now(UTC) + timedelta(minutes=5))
    assert await ht.forget_convs(7, 3, {"c1": client_ms}) == 0 and later in [r["id"] for r in hub["be"].rows]
    assert await hub["be"].deleted_at(7, 3, "c1") == gone, "同一条墓碑重推（含重启后）：删除时刻不动"
    assert ht.del_items({"c1": "nan", "c2": float("inf"), "c3": 1e16, "c 4!": 5}) == [("c4", 5.0)]


async def test_删之后才落库的那一轮_当场补删(hub: dict[str, Any]) -> None:
    started = datetime.now(UTC) - timedelta(seconds=20)            # 这一轮 20 秒前开始，还在跑
    assert await ht.forget_convs(7, 3, {"c1": time.time() * 1000}) == 0
    assert await _turn("删的时候还在跑的那一轮", started) is None
    assert not [r for r in hub["be"].rows if r["conv_id"] == "c1"]
    assert await _turn("删后新开", datetime.now(UTC) + timedelta(seconds=5))


async def test_压缩先拿锁再读_压缩期间会话被删_刚写的摘要删掉(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "2000")
    src = inspect.getsource(ht.maybe_compact)
    assert src.index("got = bool(await r.set(lock") < src.index("gone_at = await _backend.deleted_at"), "先拿锁再读状态"
    old = datetime.now(UTC) - timedelta(hours=1)
    for i in range(16):
        await _turn(f"第{i}问" + "字" * 200, old + timedelta(seconds=i))

    async def llm(system: str, text: str) -> str:
        await ht.forget_convs(7, 3, {"c1": time.time() * 1000})        # 摘要还在写，用户把会话删了
        return "1. 摘要"
    from poc_pharma.shared import rx_scrub

    async def _scrub(t: str) -> str:
        return t
    monkeypatch.setattr(rx_scrub, "scrub_text", _scrub)
    assert await ht.maybe_compact(7, 3, "c1", llm) is False
    assert not [r for r in hub["be"].rows if r["conv_id"] == "c1"], "摘要与轮次都不留"
    assert "hubcompact:7:3:c1" not in hub["kv"].store, "锁放掉了"


# ═════════════ ③ Argus 一键删除超保存期聊天的连带 ═════════════
async def test_Argus一键删除聊天_连带删对话中枢记录_生成文件_摘要(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus_retention as ar
    from poc_pharma.shared import upload_vault
    seen: dict[str, Any] = {}

    async def _hub(eid: Any, days: int) -> int:
        seen["hub"] = (eid, days)
        return 3

    async def _out(eid: Any, days: int) -> int:
        seen["out"] = (eid, days)
        return 2
    monkeypatch.setattr(ht, "purge_expired_for", _hub)
    monkeypatch.setattr(upload_vault, "purge_outputs_for", _out)
    conn = RecConn(lambda sql, args: "DELETE 5" if sql.startswith("DELETE FROM conversation_digests") else None)
    _patch_db(monkeypatch, conn)
    got = await ar._purge_chat_related(4, True)
    days = ar.retain_days("chat")
    assert got == {"hub": 3, "outputs": 2, "digests": 5}
    assert seen == {"hub": (4, days), "out": (4, days)}
    dg = next(a for s, a in conn.calls if s.startswith("DELETE FROM conversation_digests"))
    assert dg == (4, days)
    assert (await ar._purge_chat_related(None, True)) == {"hub": 0, "outputs": 0, "digests": 0}, "多租户认不出企业：什么都不删"
    await ar._purge_chat_related(1, False)
    assert seen["hub"] == (None, days) and seen["out"] == (None, days), "单租户：本机全部（与删 conversations 同范围）"
    src = inspect.getsource(ar.purge)
    assert 'if kind == "chat":' in src and "_purge_chat_related(e, await _multi())" in src


async def test_对话中枢记录与生成文件_按保存期清_可以不分企业(hub: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    await ht.record_turn(eid=7, uid=3, conv="c1", user_text="老的", reply="答", speakers="s", started_at=now - timedelta(days=900))
    await ht.record_turn(eid=8, uid=4, conv="c2", user_text="老的", reply="答", speakers="s", started_at=now - timedelta(days=900))
    await ht.record_turn(eid=8, uid=4, conv="c2", user_text="新的", reply="答", speakers="s", started_at=now)
    assert await ht.purge_expired_for(None, 730) == 2
    assert [r["user_enc"] for r in hub["be"].rows] and len(hub["be"].rows) == 1


# ═════════════ ④ 意见反馈 ═════════════
def test_反馈输入框三处都提醒勿填个人信息_三语齐() -> None:
    fb = (SRC / "feedback.ts").read_text(encoding="utf-8")
    assert 'export const FEEDBACK_PRIVACY = "请勿填写客户资料、手机号等个人信息";' in fb
    for f in ("SettingsPanel.tsx", "LiquidApp.tsx", "AiHelp.tsx"):
        s = (SRC / f).read_text(encoding="utf-8")
        assert "{t(FEEDBACK_PRIVACY)}" in s and s.index("{t(FEEDBACK_PRIVACY)}") < s.index("{t(FEEDBACK_NOTE)}"), f
    for d in ("i18n_en.ts", "i18n_ms.ts"):
        t = (SRC / d).read_text(encoding="utf-8")
        assert '"请勿填写客户资料、手机号等个人信息":' in t, d


def test_数据去向不再写不含业务数据() -> None:
    from poc_pharma.shared import argus_egress as eg
    v = next(d for d in eg.DESTS if d["key"] == "vendor")
    assert "不含业务数据" not in v["name"] and "原样发出" in v["name"] and v["deidentified"] is False
    for d in ("i18n_en.ts", "i18n_ms.ts"):
        t = (SRC / d).read_text(encoding="utf-8")
        assert json.dumps(v["name"], ensure_ascii=False) + ":" in t and "故障信息与你主动提交的意见反馈，不含业务数据" not in t


@pytest.fixture
def fbr(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, FakeKV, list[tuple[str, dict[str, Any]]], list[dict[str, Any]]]:
    from poc_pharma.shared import alert_notify, observability
    from poc_pharma.shared import feedback_relay as fr
    kv = FakeKV()

    async def _r() -> FakeKV:
        return kv
    monkeypatch.setattr(fr, "_redis", _r)
    logged: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(observability, "log_decision", lambda ev, **kw: logged.append((ev, kw)))
    alerts: list[dict[str, Any]] = []

    async def _alert(title: str, detail: str = "", **kw: Any) -> bool:
        alerts.append({"title": title, "detail": detail, **kw})
        return True
    monkeypatch.setattr(alert_notify, "alert", _alert)
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    return fr, kv, logged, alerts


async def test_反馈本机审计_不记账号原值与原文(fbr: Any) -> None:
    fr, _kv, logged, _alerts = fbr
    out = await fr.submit(3, "boss@corp.example", "客户张三 13800138000 说界面卡", "problem", uid=11)
    assert out["ok"] is True
    ev, kw = next(x for x in logged if x[0] == "user_feedback")
    flat = json.dumps(kw, ensure_ascii=False)
    assert "boss@corp.example" not in flat and "13800138000" not in flat and "张三" not in flat
    assert kw["chars"] == len("客户张三 13800138000 说界面卡") and kw["category"] == "problem" and len(kw["sig"]) == 12
    src = inspect.getsource(fr.submit)
    assert "operator=account" not in src and "note=t" not in src


async def test_反馈每人每天封顶_认不出企业直接拒(fbr: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fr, kv, _logged, alerts = fbr
    monkeypatch.setattr(fr, "PERSON_DAY_CAP", 2)
    monkeypatch.setattr(fr, "DAY_CAP", 100)
    res = [await fr.submit(5, "a", f"第{i}条", uid=1) for i in range(3)]
    assert [r["ok"] for r in res] == [True, True, False] and res[2]["limited"] is True
    assert (await fr.submit(5, "b", "同企业别人不受影响", uid=2))["ok"] is True
    assert not any("a" == k.rsplit(":", 1)[-1] or "1" == k.rsplit(":", 1)[-1] for k in kv.store if ":p:" in k), \
        "计数键里不放账号原值"
    no = await fr.submit(None, "x", "旧共享令牌会话", uid=None)
    assert no == {"ok": False, "delivered": False, "queued": False, "limited": False, "noeid": True}
    assert await fr.deliver_central(None, "x") == "empty" and len(alerts) == 3


async def test_补发出队按内容摘_裁剪与补发交错不丢没发过的(fbr: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fr, kv, _logged, _alerts = fbr
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.test")
    now = time.time()
    a = json.dumps({"text": "A", "ts": int(now), "fid": "a" * 16})
    b = json.dumps({"text": "B", "ts": int(now), "fid": "b" * 16})
    kv.lists[fr.OUTBOX] = [a, b]
    sent: list[str] = []

    async def _post(item: dict[str, Any]) -> int:
        sent.append(item["text"])
        if item["text"] == "A":                              # 发 A 的这几秒里提交端满了，把 A 裁掉了
            kv.lists[fr.OUTBOX] = [b]
            return 503
        return 200
    monkeypatch.setattr(fr, "_post", _post)
    await fr.flush(now)
    assert kv.lists[fr.OUTBOX] == [b], "原来 LPOP 会把没发过的 B 弹掉"
    await fr.flush(now)
    assert sent[-1] == "B" and kv.lists[fr.OUTBOX] == []
    assert "ex=10 * (OUTBOX_MAX + 5) + 60" in inspect.getsource(fr.flush)


async def test_厂商告警流按天数裁_读的时候也滤(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import alert_notify as an
    kv = FakeKV()

    async def _r() -> FakeKV:
        return kv
    monkeypatch.setattr(an, "_get_redis", _r)
    old = time.time() - (an._ALERTS_DAYS + 3) * 86400
    kv.lists[an._ALERTS_KEY] = [json.dumps({"title": "用户意见反馈", "detail": "客户原文：「旧」", "ts": old})]
    await an._store_alert({"title": "新告警", "detail": "", "ts": time.time()})
    assert [json.loads(x)["title"] for x in kv.lists[an._ALERTS_KEY]] == ["新告警"], "超过天数的从尾部摘掉"
    kv.lists[an._ALERTS_KEY].append(json.dumps({"title": "漏网的旧条", "ts": old}))
    assert [a["title"] for a in await an.recent_alerts(50)] == ["新告警"], "读的时候再按天数滤一遍"


# ═════════════ ⑤ Argus 本机级导出检查：多租户只算本企业 ═════════════
async def test_导出计数带企业_Argus多租户只算本企业(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import abuse_guard, argus, argus_checks, error_signatures

    async def _no_alert(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(abuse_guard, "_alert", _no_alert)
    r = FakeKV()
    await abuse_guard.note("export_bulk", account="boss5@a", eid=5, r=r)
    for _ in range(5):
        await abuse_guard.note("export_bulk", account="boss6@b", eid=6, r=r)
    hour = error_signatures._hour()
    assert r.h[f"abuse:ent:5:cnt:{hour}"]["export_bulk"] == 1 and r.h[f"abuse:ent:6:cnt:{hour}"]["export_bulk"] == 5
    logs = [json.loads(x) for x in r.lists.get("abuse:log", [])]
    assert logs and all(d.get("eid") == 6 for d in logs), "限流留痕带企业号"
    ctx = argus.Ctx(eid=5, sfx=":5", multi=True, instance=True, now=time.time(), r=r)
    assert await argus_checks.bulk_export(ctx) == [], "别家（6）的整库导出不算到中央自家（5）头上"
    ctx6 = argus.Ctx(eid=6, sfx=":6", multi=True, instance=True, now=time.time(), r=r)
    got = await argus_checks.bulk_export(ctx6)
    assert got and got[0].severity == "high"
    single = argus.Ctx(eid=1, sfx="", multi=False, instance=True, now=time.time(), r=r)
    assert await argus_checks.bulk_export(single), "单租户客户机：整机就是这一家（原样）"
    src = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    assert 'abuse_guard.note("export_bulk", account=_acct, eid=user.get("enterprise_id"))' in src


# ═════════════ ⑥ 原件满额只删本人的 ═════════════
async def test_原件满额只删本人最旧的_本人删光也放不下就不留存(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    from cryptography.fernet import Fernet

    from poc_pharma.shared import upload_vault as uv
    monkeypatch.setenv("UPLOAD_VAULT", "1")
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("UPLOAD_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("UPLOAD_VAULT_ALLOW_UNMOUNTED", "1")
    monkeypatch.setenv("UPLOAD_VAULT_MIN_FREE_MB", "0")
    monkeypatch.setenv("UPLOAD_VAULT_MAX_GB", str(1200 / 1024 ** 3))
    monkeypatch.setattr(uv, "_backend", uv.MemBackend())
    uv._logged.clear()
    a = {"user_id": 7, "enterprise_id": 1, "role": "sales"}
    b = {"user_id": 8, "enterprise_id": 1, "role": "sales"}
    a1 = await uv.store(a, "a1", "", os.urandom(500))
    a2 = await uv.store(a, "a2", "", os.urandom(500))
    assert a1 and a2
    assert await uv.store(b, "b1", "", os.urandom(500)) is None, "B 一份都没有：不删 A 的，这一份不留存"
    rows = uv._backend.rows
    assert rows[a1["id"]]["deleted_at"] is None and rows[a2["id"]]["deleted_at"] is None
    a3 = await uv.store(a, "a3", "", os.urandom(500))
    assert a3 and rows[a1["id"]]["delete_reason"] == "capacity" and rows[a2["id"]]["deleted_at"] is None
    src = inspect.getsource(uv._PgBackend.insert_with_cap)
    assert "AND owner_uid=$2" in src and "return None" in src


# ═════════════ 顺手修 ═════════════
def test_查以前的对话_留痕不记查询词原文_打分进线程() -> None:
    api = (ROOT / "poc_pharma" / "past_chats_api.py").read_text(encoding="utf-8")
    seg = api[api.index('if body.op == "search":'):api.index('if body.op == "recent":')]
    assert "query=" not in seg and "q_sig=" in seg and "q_words=" in seg
    from poc_pharma.shared import past_chats
    assert "await asyncio.to_thread(rank, corpus, q, titles, n)" in inspect.getsource(past_chats.search)


async def test_wipe_owner带企业条件_内存版同语义() -> None:
    from poc_pharma.shared import auto_memory, colleague_habits
    conn = RecConn()
    await auto_memory.wipe_owner(conn, ["w:zhangsan"], eid=5)
    await colleague_habits.wipe_owner(conn, ["w:zhangsan"], 9, eid=5)
    a, b = conn.calls[0], conn.calls[1]
    assert "(enterprise_id IS NULL OR enterprise_id = $2)" in a[0] and a[1] == (["w:zhangsan"], 5)
    assert "(enterprise_id IS NULL OR enterprise_id = $2)" in b[0] and b[1] == (["w:zhangsan"], 5)
    be = colleague_habits.MemBackend()
    be.rows = {1: {"owner_key": "w:zhangsan", "enterprise_id": 5}, 2: {"owner_key": "w:zhangsan", "enterprise_id": 6},
               3: {"owner_key": "w:zhangsan", "enterprise_id": None}}
    be.wipe(["w:zhangsan"], None, 5)
    assert set(be.rows) == {2}, "别家同名员工（6）的不动"


async def test_判不出群私聊的飞书会话按群_学习两头都不学_入口给私聊打标记(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.feishu import colleague
    from poc_pharma.shared import auto_memory as am
    kinds: dict[str, str] = {}

    async def _kind(c: str) -> str:
        return kinds.get(c, "")
    monkeypatch.setattr(colleague, "chat_kind", _kind)
    assert await am.personal_allowed("oc_unknown") is False and await am.kind_unknown_feishu("oc_unknown") is True
    kinds["oc_dm"] = "p2p"
    assert await am.personal_allowed("oc_dm") is True and await am.kind_unknown_feishu("oc_dm") is False
    kinds["oc_g"] = "group"
    assert await am.personal_allowed("oc_g") is False and await am.kind_unknown_feishu("oc_g") is False
    assert await am.personal_allowed("dash:1:2:main") is True, "非飞书会话号判不出：照旧按私聊"
    from poc_pharma.shared import colleague_habits as ch
    assert "kind_unknown_feishu(chat_id)" in inspect.getsource(ch.maybe_learn)
    main_src = (ROOT / "poc_pharma" / "main.py").read_text(encoding="utf-8")
    assert 'if message.get("chat_type") == "p2p" and chat_id:' in main_src
    assert '_colk.mark_chat_kind(chat_id, "p2p")' in main_src


async def test_删账户补删_只认去标识账号_各样都再删一遍(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.db import conversation_store as cs
    from poc_pharma.shared import account_lifecycle as al
    from poc_pharma.shared import compute_runs, upload_vault
    called: dict[str, list[Any]] = {"hub": [], "vault": [], "compute": [], "convos": []}

    async def _accts(limit: int = 500) -> list[tuple[int, Any]]:
        return [(41, 2), (40, 2)]
    monkeypatch.setattr(al, "deleted_accounts", _accts)

    def _mk(key: str) -> Any:
        async def _f(uid: int) -> int:
            called[key].append(uid)
            return 1
        return _f
    monkeypatch.setattr(ht, "forget_user", _mk("hub"))
    monkeypatch.setattr(upload_vault, "forget_user", _mk("vault"))
    monkeypatch.setattr(compute_runs, "forget_user", _mk("compute"))

    async def _conv(pairs: Any) -> int:
        called["convos"].append(pairs)
        return 2
    monkeypatch.setattr(cs, "forget_users", _conv)
    _patch_db(monkeypatch, RecConn())
    patched = al.deleted_accounts
    got = await al.compensate_once()
    assert {k: got[k] for k in ("accounts", "hub", "vault", "compute", "convos")} == \
        {"accounts": 2, "hub": 2, "vault": 2, "compute": 2, "convos": 2}   # 另有 docs / bindings / files / biz 几样
    assert called["hub"] == [41, 40] and called["convos"] == [[(41, 2), (40, 2)]]
    monkeypatch.undo()
    assert patched is not al.deleted_accounts   # 换回真函数再看它的查询条件
    src = inspect.getsource(al.deleted_accounts)
    assert "account LIKE 'deleted-%'" in src and "NOT IN ('boss', 'vendor')" in src
    main_src = (ROOT / "poc_pharma" / "main.py").read_text(encoding="utf-8")
    assert "_relay_tasks.append(asyncio.create_task(_acl.compensate_loop()))" in main_src


async def test_Argus恢复原子化_并发两次只推一遍(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus

    class _SlowRead(FakeKV):
        async def hget(self, k: str, f: str) -> Any:   # 读完让出一次：两边都先读到这一条，再各自去删
            v = self.h.get(k, {}).get(f)
            await asyncio.sleep(0)
            return v
    r = _SlowRead()
    ctx = argus.Ctx(eid=1, sfx="", multi=False, instance=True, now=time.time(), r=r)
    await r.hset(argus._k("open", ""), "k1", json.dumps({"key": "k1", "code": "x", "title": "t"}))
    calls: list[str] = []

    async def _feed(c: Any, kind: str, rec: Any) -> None:
        calls.append(kind)

    async def _vendor(c: Any, rec: Any, *, raised: bool) -> None:
        calls.append("vendor")
    monkeypatch.setattr(argus, "_feed_add", _feed)
    monkeypatch.setattr(argus, "_vendor", _vendor)
    res = await asyncio.gather(argus.resolve(ctx, "k1"), argus.resolve(ctx, "k1"))
    assert sorted(res) == [False, True] and calls == ["recovered", "vendor"], "原来两边都记一条「已恢复」"


def test_Argus轮次锁带令牌_每项检查前续期() -> None:
    from poc_pharma.shared import argus
    src = inspect.getsource(argus.run_round)
    assert "token = secrets.token_hex(8)" in src and "ex=ROUND_LOCK_SEC" in src
    assert "_txt(await ctx.r.get(lock_key)) == token" in src, "只删自己那把"
    loop_src = inspect.getsource(argus._run_round_locked)
    assert loop_src.index("await _renew_lock(ctx)") < loop_src.index("asyncio.wait_for(spec.fn(ctx)")
    assert argus.ROUND_LOCK_SEC >= 2 * argus.CHECK_TIMEOUT


async def test_锁定巡查审计兜底_查一次后读缓存_上锁解锁当场改(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import argus, lockdown
    r = FakeKV()

    async def _g() -> FakeKV:
        return r
    monkeypatch.setattr(argus, "redis", _g)
    n = {"q": 0}

    def h(sql: str, args: tuple[Any, ...]) -> Any:
        if "FROM audit_log WHERE event IN" in sql:
            n["q"] += 1
            return []
        return None
    _patch_db(monkeypatch, RecConn(h))
    assert await lockdown._last_audit_locked(None) is None
    assert await lockdown._last_audit_locked(None) is None and n["q"] == 1, "第二趟读缓存，不再倒扫审计表"
    await lockdown._audit_cache_set(True)
    assert await lockdown._last_audit_locked(None) is True and n["q"] == 1
    src = inspect.getsource(lockdown.lock) + inspect.getsource(lockdown.unlock)
    assert "await _audit_cache_set(True)" in src and "await _audit_cache_set(False)" in src
