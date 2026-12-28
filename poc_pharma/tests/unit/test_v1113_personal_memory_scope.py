"""1. 语义缓存：本轮会带 / 已带说话人本人的个人记忆 → 不读也不写（原来只看个人资料块，「王总，…」照样进缓存，
   4 小时内同档其他员工问同一句直接拿到）；
2. 个人记忆不在群里注入（飞书群、海外通道群按入口打的 group 标记；Esther 转达给同事的会话也不带）；
3. 规则①收窄：公司口径里的电话 / 邮箱、「家庭装」这类产品说法不再被强判成个人；真正的个人信息照旧个人；
4. 带发送人的秘书对接会话：个人条目不记也不注入；不带发送人的（经典 WorkBuddy=老板本人）照旧；
5. 「整理记忆」不收 Esther / 秘书对接 / 转达会话，提示词要求不写任何人的私事。
"""
from __future__ import annotations

import re
import sys
from contextlib import asynccontextmanager
from typing import Any

import pytest

from poc_pharma.shared import auto_memory as am
from poc_pharma.shared import semantic_cache as sc
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.shared.operator_context import current_operator, current_web_uid


@pytest.fixture(autouse=True)
def _clean_ctx():
    """每个用例从「无身份、无会话、无注入」开始，结束还原（contextvar 别漏给后面的用例）。"""
    t1, t2, t3 = current_operator.set(""), current_web_uid.set(""), current_chat_id.set("")
    am.reset()
    am._OWNER_CACHE.clear()
    yield
    am.reset()
    am._OWNER_CACHE.clear()
    current_operator.reset(t1)
    current_web_uid.reset(t2)
    current_chat_id.reset(t3)


class _Conn:
    """假库：记录 SQL；fetchval 返回预设值（「这个人有没有个人条目」）。"""

    def __init__(self, val: Any = None) -> None:
        self.val = val
        self.sqls: list[tuple[str, tuple]] = []

    async def execute(self, q: str, *a: Any) -> str:
        self.sqls.append((q, a))
        return "UPDATE 1"

    async def fetchrow(self, q: str, *a: Any) -> Any:
        self.sqls.append((q, a))
        return {"id": 42} if "RETURNING id" in q else None

    async def fetch(self, q: str, *a: Any) -> list:
        self.sqls.append((q, a))
        return []

    async def fetchval(self, q: str, *a: Any) -> Any:
        self.sqls.append((q, a))
        return self.val


class _CM:
    def __init__(self, c: _Conn) -> None:
        self.c = c

    async def __aenter__(self) -> _Conn:
        return self.c

    async def __aexit__(self, *a: Any) -> bool:
        return False


def _use_conn(monkeypatch, conn: _Conn) -> None:
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM(conn))
    monkeypatch.setattr(am, "_DDL_DONE", True)


def _kinds(monkeypatch, kinds: dict[str, str]) -> None:
    """会话种类标记（入口打的 group 标记）：表里没有的会话 = 没标记 = 按私聊。"""
    from poc_pharma.feishu import colleague

    async def _kind(chat_id: str) -> str:
        return kinds.get(chat_id, "")
    monkeypatch.setattr(colleague, "chat_kind", _kind)


def _single_tenant(monkeypatch) -> None:
    from poc_pharma.shared import tenant

    async def _eid(chat_id=None, operator=None):
        return None
    monkeypatch.setattr(tenant, "current_eid", _eid)


def _owner(monkeypatch, key: str = "u:1", keys: list[str] | None = None) -> None:
    async def _cur():
        return key, list(keys or [key])
    monkeypatch.setattr(am, "_current_owner", _cur)


@pytest.fixture
def prime_env(monkeypatch):
    """自动记忆开着、单租户、说话人 u:1（老板）有一条私事、公司级有一条规定。"""
    monkeypatch.setattr(am, "_enabled", lambda: True)
    _single_tenant(monkeypatch)

    async def _rows(eid, limit, **kw):
        if kw.get("include_company") is False:
            keys = kw.get("owner_keys") or []
            return ([{"content": "老板下周三陪家人体检", "scope": "personal", "last_seen": "2026-11-01"}]
                    if "u:1" in keys else [])
        return [{"content": "公司规定周五发货", "scope": "company", "last_seen": "2026-11-01"}]
    monkeypatch.setattr(am, "list_memories", _rows)
    _owner(monkeypatch)


# ══════════ 2. 群里 / 转达 / 多人共用的对接：不带个人条目 ══════════
@pytest.mark.parametrize("chat_id", ["oc_team_group", "whatsapp-0123456789abcdef"])
async def test_group_sessions_get_no_personal_block(prime_env, monkeypatch, chat_id: str) -> None:
    """飞书群、海外通道群里问安排：公司规定照常带，老板私下说过的家事一个字都不带。"""
    _kinds(monkeypatch, {chat_id: "group"})
    await am.prime("orchestrator", chat_id)
    txt = am.context_block()[0]["text"]
    assert "周五发货" in txt
    assert "体检" not in txt and "只对他本人适用" not in txt
    assert am.personal_injected() is False


async def test_group_marker_written_by_entrances_is_what_prime_reads(prime_env, monkeypatch) -> None:
    """飞书 main 与海外通道 router 入口打的是同一个标记（colleague.mark_chat_kind）——prime 读的就是它。"""
    from poc_pharma.feishu import colleague

    class _R:
        def __init__(self) -> None:
            self.kv: dict[str, str] = {}

        async def set(self, k: str, v: str, ex: int | None = None) -> None:
            self.kv[k] = v

        async def get(self, k: str) -> str | None:
            return self.kv.get(k)

    r = _R()

    async def _get():
        return r
    monkeypatch.setattr(colleague, "_get_redis", _get)
    await colleague.mark_chat_kind("oc_g1", "group")
    await am.prime("sales", "oc_g1")
    assert am.personal_injected() is False
    await am.prime("sales", "oc_p1")
    assert am.personal_injected() is False, "1.3.73 审计：没打过标记的飞书会话判不出 → 按群（不带个人条目）"
    await colleague.mark_chat_kind("oc_p1", "p2p")
    await am.prime("sales", "oc_p1")
    assert am.personal_injected() is True


@pytest.mark.parametrize("chat_id,allowed", [
    ("relay:oc_boss_p2p", False),                             # Esther 转达给同事（进群协调会把回答贴进团队群）
    ("relay:dash:1:1:main", False),
    ("secretary-relay", False),
    ("workbuddy-secretary:wechat:0a1b2c3d4e5f", False),        # 多人共用老板身份的对接
    ("relay:workbuddy-secretary:wechat:0a1b2c3d4e5f", False),  # 它再经 Esther 转达给同事的那一跳
    ("workbuddy-secretary:workbuddy", True),                   # 经典 WorkBuddy（老板本人）照旧
    ("workbuddy-secretary", True),
    ("dash:1:1:main", True),
    ("oc_p2p", False),                                         # 飞书会话判不出种类 → 按群（宁可不带个人条目）
])
async def test_personal_allowed_by_session(monkeypatch, chat_id: str, allowed: bool) -> None:
    _kinds(monkeypatch, {})
    assert await am.personal_allowed(chat_id) is allowed


async def test_prime_in_shared_bridge_has_no_personal_block(prime_env, monkeypatch) -> None:
    """微信对接白名单里有好几个人：老板的个人条目不注入给其他发送人。"""
    _kinds(monkeypatch, {})
    await am.prime("secretary", "workbuddy-secretary:wechat:0a1b2c3d4e5f")
    txt = am.context_block()[0]["text"]
    assert "周五发货" in txt and "体检" not in txt and am.personal_injected() is False


def test_shared_bridge_shapes() -> None:
    assert am.is_shared_bridge("workbuddy-secretary:wechat:0a1b2c3d4e5f")
    assert am.is_shared_bridge("relay:workbuddy-secretary:wechat:0a1b2c3d4e5f")
    assert not am.is_shared_bridge("workbuddy-secretary:workbuddy")
    assert not am.is_shared_bridge("workbuddy-secretary")
    assert not am.is_shared_bridge("dash:1:2:main") and not am.is_shared_bridge("")


# ══════════ 4. 带发送人的秘书对接：个人条目不记 ══════════
@pytest.fixture
def capture_env(monkeypatch):
    monkeypatch.setattr(am, "_enabled", lambda: True)
    from poc_pharma.shared import judge_slots

    async def _none(*a: Any, **k: Any):
        return None

    async def _no_sup(*a: Any, **k: Any):
        return []
    monkeypatch.setattr(judge_slots, "worth_remembering", _none)
    monkeypatch.setattr(judge_slots, "memory_lifespan", _none)
    monkeypatch.setattr(judge_slots, "memory_supersedes", _no_sup)
    _single_tenant(monkeypatch)
    conn = _Conn()
    _use_conn(monkeypatch, conn)
    return conn


def _inserts(conn: _Conn) -> list[tuple]:
    return [a for q, a in conn.sqls if "INSERT INTO auto_memories" in q]


async def test_shared_bridge_never_records_personal(capture_env, monkeypatch) -> None:
    """白名单里别的发送人说「叫我小李」：原来会记成老板（代办身份）的个人条目——现在整轮不记、也不花提取的钱。"""
    called: list[str] = []

    async def _extract(u: str, a: str = ""):
        called.append(u)
        return [{"kind": "preference", "scope": "personal", "content": "该同事希望被称呼为小李"}]
    monkeypatch.setattr(am, "_extract", _extract)
    _owner(monkeypatch)
    n = await am.maybe_capture("secretary", "以后叫我小李，记住", "好的",
                               chat_id="workbuddy-secretary:wechat:0a1b2c3d4e5f")
    assert n == 0 and called == [] and _inserts(capture_env) == []
    # 不带发送人的经典 WorkBuddy = 老板本人：个人条目照旧记给他
    n = await am.maybe_capture("secretary", "以后叫我王总，记住", "好的", chat_id="workbuddy-secretary:workbuddy")
    assert n == 1 and _inserts(capture_env)[0][6] == "u:1"


# ══════════ 3. 规则①收窄 ══════════
@pytest.mark.parametrize("model_scope", ["company", ""])
@pytest.mark.parametrize("content,user_text", [
    ("公司对外统一联系电话为400热线", "记住：公司对外统一联系电话为400热线"),
    ("报价单统一发到公司报价邮箱", "以后报价单统一发到公司报价邮箱"),
    ("家庭装下月停产", "记住，家庭装下月停产"),
    ("客户联系方式一律录入系统", "记住：客户联系方式一律录入系统"),
    ("公司客服邮箱是 service@example.com", "记住公司客服邮箱是 service@example.com"),
    ("孩子王门店下周补货", "记住孩子王门店下周补货"),
])
def test_company_facts_not_forced_personal(model_scope: str, content: str, user_text: str) -> None:
    """公司口径里的电话/邮箱/「一律录入」、「家庭装」这类产品说法、「孩子王」这类店名：原来全被关键词强判成个人。"""
    assert am.decide_scope(model_scope, content, user_text) == "company"


@pytest.mark.parametrize("content,user_text", [
    ("王总的手机号是13800000000", "记住王总的手机号是13800000000"),
    ("王总的手机号是13800000000", "记住我们公司王总的手机号是13800000000"),   # 「我们公司」不算公司口径
    ("该同事的邮箱统一用 wang@example.com", "记住我的邮箱统一用 wang@example.com"),   # 讲自己的联系方式
    ("所有报价单都发到老板邮箱 wang@example.com", "记住：所有报价单都发到我邮箱 wang@example.com"),
    ("该同事希望被称呼为小王", "以后大家都叫我小王"),
    ("老板太太下周生日", "记住：我太太下周生日，所有安排都避开"),
    ("家庭住址在滨江路", "记住我家庭住址在滨江路"),
    ("孩子下周开家长会", "记住孩子下周开家长会"),
    ("Wang's phone number is 13800000000", "Remember Wang's phone number is 13800000000"),
])
def test_real_personal_info_stays_personal(content: str, user_text: str) -> None:
    """真正的个人信息：模型说公司也不信（宁可少一条公司事实，绝不把个人信息广播给全公司）。"""
    assert am.decide_scope("company", content, user_text) == "personal"


def test_model_personal_still_wins_for_company_like_text() -> None:
    assert am.decide_scope("personal", "公司对外统一联系电话为400热线", "记住公司对外统一联系电话为400热线") == "personal"


# ══════════ 1. 语义缓存不认个人记忆 → 修 ══════════
class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def get(self, k):
        return self.kv.get(k)

    async def hget(self, k, f):
        return self.hashes.get(k, {}).get(f)

    async def hgetall(self, k):
        return dict(self.hashes.get(k, {}))

    async def hset(self, k, f, v):
        self.hashes.setdefault(k, {})[f] = v

    async def hlen(self, k):
        return len(self.hashes.get(k, {}))

    async def delete(self, k):
        self.hashes.pop(k, None)

    async def expire(self, k, ttl):
        pass


def _wire_cache(monkeypatch) -> _FakeRedis:
    fake = _FakeRedis()

    async def _get():
        return fake
    monkeypatch.setattr(sc, "_get_redis", _get)
    monkeypatch.setenv("FF_SEMCACHE", "1")
    mod = type(sys)("fake_embeddings")
    mod.embed_query = lambda q: [1.0, 0.0, 0.0]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.embeddings", mod)
    monkeypatch.setattr(sc, "_tier", lambda: "f")
    monkeypatch.setattr(sc, "_allowed", lambda: True)
    return fake


def _memory_on(monkeypatch, *, has_personal: bool, kinds: dict[str, str] | None = None) -> _Conn:
    monkeypatch.setattr(am, "_enabled", lambda: True)
    _kinds(monkeypatch, kinds or {})
    _single_tenant(monkeypatch)
    _owner(monkeypatch, "u:5", ["u:5", "o:ou_5"])
    conn = _Conn(val=1 if has_personal else None)
    _use_conn(monkeypatch, conn)
    return conn


_GOOD = "维生素C片 100 片装，零售 ¥25.80，库存充足，欢迎随时下单。—— 销售助理 Aria"


async def test_semcache_not_read_when_speaker_has_personal_memory(monkeypatch) -> None:
    """他有个人条目（会注入称呼 / 私事）→ 这轮回复是给他的 → 不读别人的缓存。"""
    _wire_cache(monkeypatch)
    assert await sc.put("sales", "维生素C片多少钱", _GOOD, {"query_product"}) is True   # 记忆没开：照常写
    assert await sc.get("sales", "维生素C片多少钱") == _GOOD
    conn = _memory_on(monkeypatch, has_personal=True, kinds={"oc_p2p_5": "p2p"})
    current_chat_id.set("oc_p2p_5")
    assert await sc.get("sales", "维生素C片多少钱") is None
    q, a = conn.sqls[-1]
    assert "owner_key = ANY($2::text[])" in q and a[1] == ["u:5", "o:ou_5"], "按说话人自己的几把键查"


async def test_semcache_still_served_without_personal_memory_or_in_group(monkeypatch) -> None:
    """没有个人条目 / 在群里（群里本就不注入个人条目）→ 照常用缓存（不因这次修复把缓存整个废掉）。"""
    _wire_cache(monkeypatch)
    await sc.put("sales", "维生素C片多少钱", _GOOD, {"query_product"})
    _memory_on(monkeypatch, has_personal=False)
    current_chat_id.set("oc_p2p_6")
    assert await sc.get("sales", "维生素C片多少钱") == _GOOD
    _memory_on(monkeypatch, has_personal=True, kinds={"oc_team": "group"})
    current_chat_id.set("oc_team")
    assert await sc.get("sales", "维生素C片多少钱") == _GOOD


async def test_semcache_not_written_after_personal_block_injected(prime_env, monkeypatch) -> None:
    """注入了老板本人的个人条目之后的回复（「王总，…」）不写进缓存；清掉注入后照常写。"""
    fake = _wire_cache(monkeypatch)
    _kinds(monkeypatch, {"oc_boss_p2p": "p2p"})
    await am.prime("sales", "oc_boss_p2p")
    assert am.personal_injected() is True
    personal_reply = "王总，维生素C片 100 片装，零售 ¥25.80，库存充足，欢迎随时下单。—— 销售助理 Aria"
    assert await sc.put("sales", "维生素C片多少钱", personal_reply, {"query_product"}) is False
    assert fake.hashes == {}
    am.reset()
    assert await sc.put("sales", "维生素C片多少钱", _GOOD, {"query_product"}) is True


async def test_semcache_read_fails_closed_when_check_breaks(monkeypatch) -> None:
    """判「这轮会不会带个人记忆」出错 → 不读（宁可现算）。"""
    _wire_cache(monkeypatch)
    await sc.put("sales", "维生素C片多少钱", _GOOD, {"query_product"})
    monkeypatch.setattr(am, "_enabled", lambda: True)
    _kinds(monkeypatch, {})

    async def _boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(am, "_current_owner", _boom)
    assert await sc.get("sales", "维生素C片多少钱") is None


async def test_personal_possible_is_free_when_memory_off(monkeypatch) -> None:
    """自动记忆关着（出厂默认）：不查库、不查缓存库，直接 False（缓存行为与原来逐字节一致）。"""
    monkeypatch.setattr(am, "_enabled", lambda: False)

    async def _no(*a: Any, **k: Any):
        raise AssertionError("不该查")
    monkeypatch.setattr(am, "_current_owner", _no)
    assert await am.personal_possible("sales", "oc_p2p") is False
    assert await am.personal_possible("concierge", "kefu-1") is False


# ══════════ 5. 整理记忆不收老板私人那一侧 ══════════
def _like(pattern: str, s: str) -> bool:
    """SQL LIKE → 正则（% 任意串、_ 单字符）。"""
    rx = "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in pattern)
    return re.fullmatch(rx, s) is not None


async def test_digest_skips_secretary_bridge_and_relay_sessions(monkeypatch) -> None:
    from poc_pharma.shared import memory_digest as md
    from poc_pharma.shared import tenant
    seen: list[tuple[str, tuple]] = []

    class _C:
        async def fetch(self, sql: str, *a: Any) -> list:
            seen.append((sql, a))
            return []

    @asynccontextmanager
    async def _fake():
        yield _C()
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _fake)

    async def _single():
        return False

    async def _ok(eid):
        return True

    async def _noop(eid):
        return None
    monkeypatch.setattr(tenant, "is_multi_tenant", _single)
    monkeypatch.setattr(md, "_acquire_lock", _ok)
    monkeypatch.setattr(md, "_release_lock", _noop)

    r = await md.compact_old(None)
    assert r["conv_count"] == 0
    sql, args = seen[0]
    assert "agent <> ALL($2::text[])" in sql and "chat_id LIKE ANY($3::text[])" in sql
    assert args[1] == ["secretary"]
    pats = args[2]
    for cid in ("workbuddy-secretary", "workbuddy-secretary:wechat:0a1b2c3d4e5f", "relay:oc_boss",
                "relay:dash:1:2:main", "secretary-relay"):
        assert any(_like(p, cid) for p in pats), cid
    for cid in ("oc_team", "dash:1:2:main", "wecom-zhang", "whatsapp-0123456789abcdef"):
        assert not any(_like(p, cid) for p in pats), cid
    seen.clear()
    await md.compact_old(5)   # 带企业号（单租户 OR IS NULL）：参数位顺延
    sql, args = seen[0]
    assert "agent <> ALL($3::text[])" in sql and "chat_id LIKE ANY($4::text[])" in sql and args[1] == 5
