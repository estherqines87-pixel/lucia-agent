"""自动记忆新鲜度（太久没用的自动降权，需要的时候再拿出来）。

锁：①常驻注入只取新鲜条目；②过期条目不删、设置页可见、「仍有效」刷新时间戳；③同一条再次出现=刷新时间戳；
④淘汰先剪最久没提起的；⑤本轮问题用得上的过期记忆经 Jev 判相关后带上（没接 Jev=不带）；⑥入口登记原话。
"""
from __future__ import annotations

import pathlib
from typing import Any

import pytest

from poc_pharma.shared import auto_memory as am
from poc_pharma.shared import judge, judge_slots

ROOT = pathlib.Path(__file__).resolve().parents[3]


class _Conn:
    def __init__(self, rows: list[dict] | None = None, dup: bool = False):
        self.sqls: list[tuple[str, tuple]] = []
        self.rows = rows or []
        self.dup = dup

    async def execute(self, q: str, *a: Any):
        self.sqls.append((q, a))
        return "UPDATE 1"

    async def fetchrow(self, q: str, *a: Any):
        self.sqls.append((q, a))
        return {"id": 7} if self.dup else None

    async def fetch(self, q: str, *a: Any):
        self.sqls.append((q, a))
        return self.rows


class _CM:
    def __init__(self, c):
        self.c = c

    async def __aenter__(self):
        return self.c

    async def __aexit__(self, *a):
        return False


@pytest.fixture
def db(monkeypatch):
    import poc_pharma.db.db_client as dbc
    conn = _Conn()
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM(conn))
    monkeypatch.setattr(am, "_DDL_DONE", True)
    return conn


async def test_list_fresh_only_and_stale_flag(db):
    await am.list_memories(None, 12, fresh_only=True)
    q, args = db.sqls[-1]
    assert "last_seen_at >= now() - make_interval(days => COALESCE(ttl_days, $3))" in q and "AS stale" in q and args[2] == am._STALE_DAYS
    assert "ORDER BY last_seen_at DESC" in q, "最近提起的在前"
    await am.list_memories(None, 100)
    assert "last_seen_at >= now()" not in db.sqls[-1][0], "设置页列表含过期条目（可见可捞回）"


async def test_touch_and_update_refresh_timestamp(db):
    assert await am.touch_memory(3, None) is True
    assert "SET last_seen_at=now()" in db.sqls[-1][0] and db.sqls[-1][1][2] == 3650, "仍有效=升长期有效"
    await am.update_memory(3, "以后周报改周一发", None)
    assert "last_seen_at=now()" in db.sqls[-1][0], "编辑=确认仍有效"


async def test_dup_refreshes_and_evict_by_staleness(monkeypatch):
    monkeypatch.setattr(am, "_enabled", lambda: True)

    async def _extract(u, a):   # 记忆分人：用公司级条目锁去重/淘汰（个人偏好认不出人就不记）
        return [{"kind": "fact", "scope": "company", "content": "公司规定周五交周报"}]
    monkeypatch.setattr(am, "_extract", _extract)
    from poc_pharma.shared import operator_context, tenant

    async def _eid(chat_id=None, operator=None):
        return None
    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr(operator_context, "get_operator", lambda: "")
    import poc_pharma.db.db_client as dbc
    conn = _Conn(dup=True)
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM(conn))
    monkeypatch.setattr(am, "_DDL_DONE", True)
    assert await am.maybe_capture("sales", "记住我们公司规定周五交周报", "好的") == 0
    assert any("SET last_seen_at=now() WHERE id=$1" in q for q, _ in conn.sqls), "重复出现=刷新时间戳"
    conn2 = _Conn(dup=False)
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM(conn2))
    await am.maybe_capture("sales", "记住我们公司规定周五交周报", "好的")
    ev = [q for q, _ in conn2.sqls if "OFFSET" in q]
    assert ev and "ORDER BY last_seen_at DESC" in ev[0], "淘汰先剪最久没提起的"


async def test_prime_recalls_stale_only_when_relevant(monkeypatch):
    monkeypatch.setattr(am, "_enabled", lambda: True)
    from poc_pharma.shared import operator_context, tenant

    async def _eid(chat_id=None, operator=None):
        return None
    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr(operator_context, "get_operator", lambda: "")

    async def _rows(eid, limit, **kw):
        if kw.get("fresh_only"):
            return [{"content": "老板偏好周五收周报", "stale": False}]
        return [{"content": "老板偏好周五收周报", "stale": False},
                {"content": "示例连锁药店B的对接人是王经理", "stale": True},
                {"content": "去年年会定在三亚", "stale": True}]
    monkeypatch.setattr(am, "list_memories", _rows)
    asked = {}

    async def rel(question, cands):
        asked["q"] = question
        asked["c"] = list(cands)
        return [0]
    monkeypatch.setattr(judge_slots, "memory_relevant", rel)
    am.reset()
    am.set_query("示例连锁药店B那边谁对接")
    await am.prime("client", "c1")
    txt = am.context_block()[0]["text"]
    # 常驻的留 system；按本轮问题捞回的「较早记的」进本轮用户消息末尾（每轮可能不同·别打掉历史缓存断点）
    tail = am.turn_block()[0]["text"]
    assert "周五收周报" in txt and "较早记的" not in txt and "三亚" not in txt
    assert "较早记的：示例连锁药店B的对接人是王经理" in tail and "周五收周报" not in tail and "三亚" not in tail
    assert asked["c"] == ["示例连锁药店B的对接人是王经理", "去年年会定在三亚"]
    # 没有本轮问题（定时任务等）→ 不拿过期的
    am.reset()
    await am.prime("client", "c1")
    assert "较早记的" not in am.context_block()[0]["text"] and am.turn_block() == []


async def test_memory_relevant_batches_questions(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-test")
    seen = {}

    async def post(payload, timeout):
        seen.update(payload)
        return {"answers": {"m0": {"type": "noul", "noul": 0.95}, "m1": {"type": "noul", "noul": 0.1}},
                "usage": {"input_tokens": 50, "output_tokens": 0}}
    monkeypatch.setattr(judge, "_post", post)
    assert await judge_slots.memory_relevant("示例连锁药店B谁对接", ["示例连锁药店B对接人王经理", "年会在三亚"]) == [0]
    assert set(seen["questions"]) == {"m0", "m1"}, "N 条记忆=一次请求 N 道题"
    monkeypatch.delenv("TYPESAFE_API_KEY")
    assert await judge_slots.memory_relevant("x", ["a"]) == []   # 没接=不拿


def test_wiring_locks():
    sb = (ROOT / "poc_pharma/shared/service_base.py").read_text(encoding="utf-8")
    assert sb.index("_am.set_query(request.message") < sb.index("reply = await agent.ask(\n            request.message, session_id=request.chat_id, content_blocks=request.content"), "入口先登记原话再问 Agent"
    dash = (ROOT / "poc_pharma/dashboard_api.py").read_text(encoding="utf-8")
    assert '@router.post("/api/dashboard/auto-memory/touch")' in dash
    assert '"/api/dashboard/auto-memory/touch"' in (ROOT / "frontend/src/api.ts").read_text(encoding="utf-8")
    app = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    # 「仍有效」的请求挪进 autoMemState.ts（失败会回滚并提示），设置页只调 amemS.touch
    hook = (ROOT / "frontend/src/autoMemState.ts").read_text(encoding="utf-8")
    assert "m.stale" in app and 't("仍有效")' in app and "amemS.touch(m.id)" in app and "api.autoMemTouch(id)" in hook
    src = (ROOT / "poc_pharma/shared/auto_memory.py").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS last_seen_at" in src, "老库幂等补列"


async def test_capture_supersedes_same_thing(monkeypatch):
    """新记一条 → 最近几十条里「同一件事的旧说法」作废（superseded_by=新 id）；不同的事不动。"""
    monkeypatch.setattr(am, "_enabled", lambda: True)

    async def _extract(u, a):
        return [{"kind": "fact", "content": "示例连锁药店B的对接人换成李经理了"}]
    monkeypatch.setattr(am, "_extract", _extract)
    from poc_pharma.shared import operator_context, tenant

    async def _eid(chat_id=None, operator=None):
        return None
    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr(operator_context, "get_operator", lambda: "")

    class _C(_Conn):
        async def fetchrow(self, q, *a):
            self.sqls.append((q, a))
            return {"id": 99} if "RETURNING id" in q else None

        async def fetch(self, q, *a):
            self.sqls.append((q, a))
            return [{"id": 5, "content": "示例连锁药店B的对接人是王经理"}, {"id": 6, "content": "老板偏好周五收周报"}]
    conn = _C()
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM(conn))
    monkeypatch.setattr(am, "_DDL_DONE", True)
    got = {}

    async def sup(new, olds):
        got["new"] = new
        got["olds"] = list(olds)
        return [0]
    monkeypatch.setattr(judge_slots, "memory_supersedes", sup)
    assert await am.maybe_capture("client", "记住示例连锁药店B的对接人换成李经理了", "好的") == 1
    assert got["new"].startswith("示例连锁药店B") and got["olds"][0].startswith("示例连锁药店B")
    ups = [(q, a) for q, a in conn.sqls if "superseded_by=$2" in q]
    assert len(ups) == 1 and ups[0][1] == (5, 99), "只作废王经理那条·周报偏好不动"


async def test_recall_twice_in_window_revives(db):
    await am._note_recall([3], None)
    q, args = db.sqls[-1]
    assert "recalled_at > now() - make_interval(days => COALESCE(ttl_days, $3))" in q and args[2] == am._RECALL_WINDOW_DAYS
    assert "THEN now() ELSE last_seen_at END" in q, "30 天内第二次捞回才升回新鲜"
    assert "THEN NULL ELSE now() END" in q, "第一次只记时间"


async def test_memory_supersedes_strict(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-test")

    async def post(payload, timeout):
        assert set(payload["questions"]) == {"o0", "o1"}
        return {"answers": {"o0": {"type": "noul", "noul": 0.97}, "o1": {"type": "noul", "noul": 0.6}},
                "usage": {"input_tokens": 40, "output_tokens": 0}}
    monkeypatch.setattr(judge, "_post", post)
    assert await judge_slots.memory_supersedes("示例连锁药店B换成李经理", ["示例连锁药店B对接人王经理", "示例连锁药店B地址在昆明"]) == [0]


def test_inject_block_carries_dates():
    src = (ROOT / "poc_pharma/shared/auto_memory.py").read_text(encoding="utf-8")
    assert "（{r['last_seen']}）" in src, "注入块每条带日期=几层记忆打架时模型按日期以新的为准"


async def test_capture_tags_lifespan(monkeypatch):
    """记的时候就分档：一次性→30 天、周期性→400 天、长期→10 年；判不出→NULL=默认档。"""
    monkeypatch.setattr(am, "_enabled", lambda: True)

    async def _extract(u, a):
        return [{"kind": "project", "content": "这周五之前把示例连锁药店B的报价单发出去"}]
    monkeypatch.setattr(am, "_extract", _extract)
    from poc_pharma.shared import operator_context, tenant

    async def _eid(chat_id=None, operator=None):
        return None
    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr(operator_context, "get_operator", lambda: "")
    conn = _Conn()
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM(conn))
    monkeypatch.setattr(am, "_DDL_DONE", True)

    async def life(c):
        return "temporary"
    monkeypatch.setattr(judge_slots, "memory_lifespan", life)
    await am.maybe_capture("sales", "记住这周五之前把示例连锁药店B的报价单发出去", "好的")
    ins = [a for q, a in conn.sqls if "INSERT INTO auto_memories" in q]
    assert ins and ins[0][5] == 30, "一次性 → ttl 30 天"

    async def none_(c):
        return None
    monkeypatch.setattr(judge_slots, "memory_lifespan", none_)
    conn.sqls.clear()
    await am.maybe_capture("sales", "记住这周五之前把示例连锁药店B的报价单发出去", "好的")
    ins = [a for q, a in conn.sqls if "INSERT INTO auto_memories" in q]
    assert ins and ins[0][5] is None, "判不出 → NULL=默认档"
    assert am._TTL_BY_LIFESPAN == {"evergreen": 3650, "seasonal": 400, "temporary": 30}


async def test_memory_lifespan_choice(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-test")

    async def post(payload, timeout):
        assert set(payload["questions"]["life"]["criteria"]) == {"evergreen", "seasonal", "temporary"}
        return {"answers": {"life": {"type": "choice", "choice": "seasonal", "probabilities": {"seasonal": 0.8}, "confidence": 0.7}},
                "usage": {"input_tokens": 30, "output_tokens": 0}}
    monkeypatch.setattr(judge, "_post", post)
    assert await judge_slots.memory_lifespan("每年 12 月办年会，提前一个月订酒店") == "seasonal"
