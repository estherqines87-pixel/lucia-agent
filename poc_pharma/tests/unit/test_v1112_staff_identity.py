"""逐项锁住：
1. Esther 读老板消息 / 转达团队 / 进群协调只给老板本人（按账号表认人·不看 FF_RBAC），群里署真实发起人；
2. Esther 转达带网页身份 web_uid；Esther 自己的工具过 rbac.guard；
3. 语义缓存按「看不看得到出厂价」分两档，被关了查产品能力的人拿不到缓存；
4. 历史会话按账号号（user_id）认本人 / 认老板——老板没绑飞书经理也看不到，没绑飞书的员工看得到自己的；
5. 改角色每次请求回库读、在职员工角色变了踢掉旧会话；
6. 停用离职员工（接口 + 再验身 + 踢会话 + AI 同事不再干活 + 前端按钮 + 闲置提醒指过去），重置密码也踢会话；
7. 权限管控出厂默认开（销售补齐只读基础、小秘工具进角色表、默认开不去飞书建台账、装机配的老板身份认成老板）；
8. 高危操作补再验身（整库导出 / 保留天数 / 云存储凭证 / 关闭受信任设备）；
9. 「标已核实」by 取会话账号、operator 校验本企业、按企业过滤；
10. 兑 CDK 只给老板、角色能力页反映现行设置；
11. 能力权限的角色列与可分配角色一致（hr 暂不进·理由见测试）。
"""
from __future__ import annotations

import json
import pathlib
import re
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import dashboard_api
from poc_pharma.agents.secretary import tool_runner as sec_tr
from poc_pharma.agents.secretary.capabilities import team_relay
from poc_pharma.db import conversation_store as cs
from poc_pharma.shared import caller_identity, rbac, runtime_flags
from poc_pharma.shared import semantic_cache as sc
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.shared.operator_context import current_operator, current_web_uid

ROOT = pathlib.Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"


# ── 公共夹具 ─────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def _clean_ctx():
    """每个用例从「无身份」开始，结束还原（别的用例 set 了不 reset 会漏进来）；
    角色缓存（假库刷新会改写）用完原样还回去，不漏给后面的用例。"""
    t1, t2, t3 = current_operator.set(""), current_web_uid.set(""), current_chat_id.set("")
    saved = {name: dict(getattr(rbac, name)) for name in ("_USER_ROLES", "_MEMBER_NAMES", "_ROLE_CACHE")}
    yield
    current_operator.reset(t1)
    current_web_uid.reset(t2)
    current_chat_id.reset(t3)
    for name, snap in saved.items():
        d = getattr(rbac, name)
        d.clear()
        d.update(snap)


class _Conn:
    """按 SQL 片段路由的假连接：handler(kind, sql, args) → 返回值。记录全部 SQL。"""

    def __init__(self, handler=None):
        self.handler = handler or (lambda kind, sql, args: None)
        self.calls: list[tuple[str, str, tuple]] = []

    async def _do(self, kind, sql, args):
        self.calls.append((kind, sql, args))
        return self.handler(kind, sql, args)

    async def fetch(self, sql, *a):
        r = await self._do("fetch", sql, a)
        return r if r is not None else []

    async def fetchrow(self, sql, *a):
        return await self._do("fetchrow", sql, a)

    async def fetchval(self, sql, *a):
        return await self._do("fetchval", sql, a)

    async def execute(self, sql, *a):
        await self._do("execute", sql, a)
        return "UPDATE 1"

    async def executemany(self, sql, rows):
        await self._do("executemany", sql, (rows,))

    @asynccontextmanager
    async def transaction(self):
        yield


def _use_conn(monkeypatch, conn: _Conn) -> None:
    @asynccontextmanager
    async def fake():
        yield conn
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", fake)


def _actors(monkeypatch, table: dict[str, dict[str, Any]]) -> None:
    """caller_identity 按 open_id / web:uid 认人（不连库）。"""
    async def fake_resolve(operator=None, web_uid=None):
        if operator is None and web_uid is None:
            operator, web_uid = caller_identity._ids()
        if web_uid and f"web:{web_uid}" in table:
            return table[f"web:{web_uid}"]
        return table.get(operator or "")
    monkeypatch.setattr(caller_identity, "resolve_actor", fake_resolve)


_BOSS = {"user_id": 1, "role": "boss", "enterprise_id": 1, "name": "张总"}
_SALES = {"user_id": 9, "role": "sales", "enterprise_id": 1, "name": "小王"}


# ══════════ 1. Esther：读老板消息 / 转达 只给老板本人（B1） ══════════
async def test_check_my_updates_denied_for_staff_and_not_drained(monkeypatch):
    """员工问「有我的消息吗」：拒绝、队列一条都不取（原来读走即清空，老板再也收不到）。"""
    from poc_pharma.shared import secretary_outbox
    drained = []

    async def fake_drain(limit=50):
        drained.append(1)
        return [{"from": "Aria", "text": "老板的通知"}]

    monkeypatch.setattr(secretary_outbox, "drain_updates", fake_drain)
    _actors(monkeypatch, {"ou_sales": _SALES})
    current_operator.set("ou_sales")
    r = await team_relay.check_my_updates()
    assert r["updates"] == [] and r.get("boss_only") is True and drained == []


async def test_check_my_updates_boss_by_web_uid_without_feishu(monkeypatch):
    """老板没绑飞书、从网页问：按网页账号认出老板，照常取走。不看 FF_RBAC。"""
    from poc_pharma.shared import secretary_outbox

    async def fake_drain(limit=50):
        return [{"from": "Aria", "text": "产品图好了"}]

    monkeypatch.setattr(secretary_outbox, "drain_updates", fake_drain)
    monkeypatch.setenv("FF_RBAC", "0")
    _actors(monkeypatch, {"web:1": _BOSS})
    current_web_uid.set("1")
    r = await team_relay.check_my_updates()
    assert r["updates"][0]["text"] == "产品图好了"


async def test_check_my_updates_system_only_via_workbuddy_bridge(monkeypatch):
    """没有个人身份：只认 WorkBuddy 秘书接入那一路；长期目标续跑等后台任务不许取走老板的消息。"""
    from poc_pharma.shared import secretary_outbox

    async def fake_drain(limit=50):
        return [{"from": "Nova", "text": "x"}]

    monkeypatch.setattr(secretary_outbox, "drain_updates", fake_drain)
    current_chat_id.set("dash:1:goal:secretary")
    assert (await team_relay.check_my_updates())["updates"] == []
    current_chat_id.set("workbuddy-secretary")
    assert (await team_relay.check_my_updates())["updates"][0]["from"] == "Nova"


async def test_check_my_updates_refuses_in_multi_tenant(monkeypatch):
    """多企业托管：这条队列还没按企业分开 → 老板也不取（请看通知中心），绝不把别家通知交出去。"""
    from poc_pharma.shared import secretary_outbox
    called = []

    async def fake_drain(limit=50):
        called.append(1)
        return []

    monkeypatch.setattr(secretary_outbox, "drain_updates", fake_drain)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    _actors(monkeypatch, {"ou_boss": _BOSS})
    current_operator.set("ou_boss")
    r = await team_relay.check_my_updates()
    assert r["updates"] == [] and called == []


async def test_relay_denied_for_staff_no_http_no_group_post(monkeypatch):
    """员工让 Esther 转达 / 进群协调：直接拒绝，不调同事、不在群里以老板名义发言。"""
    import httpx

    from poc_pharma.feishu import colleague, group_post
    posts, hits = [], []

    async def fake_group(*a):
        return "oc_group"

    async def fake_post(*a):
        posts.append(a)
        return True

    class _C:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            hits.append(1)

    monkeypatch.setattr(colleague, "agent_group_chat_id", fake_group)
    monkeypatch.setattr(group_post, "post_as_persona", fake_post)
    monkeypatch.setattr(httpx, "AsyncClient", _C)
    _actors(monkeypatch, {"ou_sales": _SALES})
    current_operator.set("ou_sales")
    for fn in (team_relay.relay_to_team, team_relay.relay_in_group):
        r = await fn("把本月销售额发群里", "Atlas")
        assert r.get("boss_only") is True and "老板" in r["error"]
    assert posts == [] and hits == []


async def test_relay_in_group_signs_real_requester(monkeypatch):
    """群里开场署真实发起人（原来一律「老板交办」）；后台任务署「后台任务」。"""
    import httpx

    from poc_pharma.feishu import colleague, group_post
    posts: list = []

    async def fake_group(*a):
        return "oc_group"

    async def fake_post(persona, chat_id, text):
        posts.append((persona, text))
        return True

    class _R:
        status_code = 200

        def json(self):
            return {"reply": "好的"}

    class _C:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            return _R()

    monkeypatch.setattr(colleague, "agent_group_chat_id", fake_group)
    monkeypatch.setattr(group_post, "post_as_persona", fake_post)
    monkeypatch.setattr(httpx, "AsyncClient", _C)
    _actors(monkeypatch, {"ou_boss": _BOSS})
    current_operator.set("ou_boss")
    await team_relay.relay_in_group("看下库存", "Atlas")
    assert posts[0][0] == "secretary" and posts[0][1].startswith("📋 张总（老板）交办：看下库存")
    posts.clear()
    current_operator.set("")
    current_chat_id.set("dash:1:goal:secretary")
    await team_relay.relay_in_group("推进目标", "Atlas")
    assert posts[0][1].startswith("📋 后台任务交办：")


async def test_caller_identity_resolves_web_feishu_wecom_and_env_boss(monkeypatch):
    """认人：网页账号 / 飞书 open_id / 企业微信 wecom:<id>；whatsapp 这类未绑定通道认不出；
    装机配的老板飞书身份（库里还没这一行）认成老板；库里有这一行以库为准。"""
    seen: list[str] = []

    def h(kind, sql, args):
        seen.append(sql)
        if "user_id=$1" in sql and args == (5,):
            return {"user_id": 5, "role": "manager", "enterprise_id": 1, "name": "李经理"}
        if "feishu_open_id=$1" in sql and args == ("ou_db_sales",):
            return {"user_id": 6, "role": "sales", "enterprise_id": 1, "name": "小王"}
        if "wecom_userid=$1" in sql and args == ("zhang",):
            return {"user_id": 1, "role": "boss", "enterprise_id": 1, "name": "张总"}
        return None

    _use_conn(monkeypatch, _Conn(h))
    assert (await caller_identity.resolve_actor("", "5"))["role"] == "manager"
    assert (await caller_identity.resolve_actor("ou_db_sales", ""))["role"] == "sales"
    assert (await caller_identity.resolve_actor("wecom:zhang", ""))["role"] == "boss"
    assert await caller_identity.resolve_actor("whatsapp:abc", "") is None
    assert all("status='active'" in s for s in seen)          # 停用 / 待审批的一律认不出
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_env_boss")
    current_operator.set("ou_env_boss")
    # 装机配的老板身份只在秘书对接请求里认（飞书 / 网页里认老板只靠账号表）
    assert (await caller_identity.caller())[0] == caller_identity.STAFF
    current_chat_id.set("workbuddy-secretary:workbuddy")
    assert (await caller_identity.caller())[0] == caller_identity.BOSS
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_db_sales")   # 配错了：库里这人是销售 → 以库为准
    current_operator.set("ou_db_sales")
    assert (await caller_identity.caller())[0] == caller_identity.STAFF
    current_operator.set("")
    assert (await caller_identity.caller())[0] == caller_identity.SYSTEM


# ══════════ 2. Esther 转达带网页身份 + 自己的工具过权限闸（B7） ══════════
async def test_relay_http_forwards_web_uid(monkeypatch):
    """转达时把网页身份一起带上（原来丢了，老板没绑飞书时对口同事按「系统」办：权限全放、底价不裁）。"""
    import httpx
    cap: dict = {}

    class _R:
        status_code = 200

        def json(self):
            return {"reply": "ok"}

    class _C:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **k):
            cap.update(k["json"])
            return _R()

    monkeypatch.setattr(httpx, "AsyncClient", _C)
    _actors(monkeypatch, {"web:1": _BOSS})
    current_web_uid.set("1")
    current_chat_id.set("dash:1:1:main")
    out = await team_relay.relay_to_team("本周销售额", "Atlas")
    assert out["reply"] == "ok"
    assert cap["web_uid"] == "1" and cap["operator"] == "" and cap["chat_id"] == "relay:dash:1:1:main"


async def test_secretary_run_tool_goes_through_rbac_guard(monkeypatch):
    """小秘的工具也过 rbac.guard（原来一个都不过）：只读员工存团队资产被拦；人人能用的花名册放行。"""
    monkeypatch.delenv("FF_RBAC", raising=False)
    runtime_flags._CACHE.pop("FF_RBAC", None)
    monkeypatch.setitem(rbac._USER_ROLES, "web:30", "default")
    current_web_uid.set("30")
    r = await sec_tr.run_tool("save_team_asset", {"title": "t", "content": "c"})
    assert r.get("rbac_denied") is True
    t = await sec_tr.run_tool("list_team", {})
    assert "team" in t
    src = (ROOT / "poc_pharma" / "agents" / "secretary" / "tool_runner.py").read_text(encoding="utf-8")
    assert "denied = rbac.guard(tool_name)" in src and "denied = tool_risk.guard(tool_name)" in src


# ══════════ 3. 语义缓存分人（B2） ══════════
class _FakeRedis:
    def __init__(self):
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


def _wire_cache(monkeypatch):
    import sys
    fake = _FakeRedis()

    async def _get():
        return fake

    monkeypatch.setattr(sc, "_get_redis", _get)
    monkeypatch.setenv("FF_SEMCACHE", "1")
    mod = type(sys)("fake_embeddings")
    mod.embed_query = lambda q: [1.0, 0.0, 0.0]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.embeddings", mod)
    monkeypatch.setitem(rbac._USER_ROLES, "ou_boss", "boss")
    monkeypatch.setitem(rbac._USER_ROLES, "ou_mgr", "manager")
    monkeypatch.setitem(rbac._USER_ROLES, "ou_sales", "sales")
    return fake


_GOOD = "维生素C片 100 片装，零售 ¥25.80，出厂价 ¥12.00，库存充足。—— 销售助理 Aria"


async def test_semcache_boss_answer_never_served_to_sales(monkeypatch):
    """老板问过的价（含出厂价）存在老板档；销售问同一句拿不到（原来 4 小时内直接拿到出厂价）。经理同档共享。"""
    fake = _wire_cache(monkeypatch)
    current_operator.set("ou_boss")
    assert await sc.put("sales", "维生素C片多少钱", _GOOD, {"query_product"}) is True
    assert list(fake.hashes) == ["semcache:sales:0"]               # 老板档键与原来逐字节相同（存量不失效）
    current_operator.set("ou_mgr")
    assert await sc.get("sales", "维生素C片多少钱") == _GOOD
    current_operator.set("ou_sales")
    assert await sc.get("sales", "维生素C片多少钱") is None
    staff_reply = "维生素C片 100 片装，零售 ¥25.80，库存充足。—— 销售助理 Aria"
    assert await sc.put("sales", "维生素C片多少钱", staff_reply, {"query_product"}) is True
    assert "semcache:sales:0:s" in fake.hashes
    assert await sc.get("sales", "维生素C片多少钱") == staff_reply


async def test_semcache_respects_capability_switch(monkeypatch):
    """被老板关了「报价与产品资料」的人：缓存里有答案也不给，也不往缓存里写。"""
    fake = _wire_cache(monkeypatch)
    current_operator.set("ou_sales")
    await sc.put("sales", "维生素C片多少钱", "维生素C片 100 片装，零售 ¥25.80，库存充足，欢迎随时下单。—— 销售助理 Aria", {"query_product"})
    assert await sc.get("sales", "维生素C片多少钱")
    monkeypatch.setattr(rbac, "can_use", lambda tool: tool != "query_product")
    assert await sc.get("sales", "维生素C片多少钱") is None
    fake.hashes.clear()
    assert await sc.put("sales", "钙片多少钱", "钙片三款可选，零售 ¥30.80 起，库存充足，欢迎随时下单。—— 销售助理 Aria", {"query_product"}) is False


def test_sees_factory_price_matches_sales_tool_trim(monkeypatch):
    """缓存分档口径与 Aria 查价工具裁出厂价同一口径：老板/经理/系统看得到，其余看不到。"""
    from poc_pharma.agents.sales import tool_runner as sales_tr
    res = {"factory_price": 20}
    for subj, role in (("ou_a", "boss"), ("ou_b", "manager"), ("ou_c", "sales"), ("ou_d", "default"), ("", "x")):
        monkeypatch.setattr(rbac, "subject_key", lambda s=subj: s)
        monkeypatch.setattr(rbac, "role_of", lambda _s, r=role: r)
        visible = sales_tr._hide_factory_price(res)["factory_price"] == 20
        assert rbac.sees_factory_price() is visible, (subj, role)


# ══════════ 4. 历史会话按账号认人（B3） ══════════
def test_uid_from_chat_id_parses_trusted_dash_ids_only():
    """只认服务端派生的会话号：dash:{eid}:{uid}:… 与 Esther 转达的 relay:dash:…；后台会话 / 飞书群号不认。"""
    assert cs._uid_from_chat_id("dash:1:5:main") == 5
    assert cs._uid_from_chat_id("relay:dash:1:5:main") == 5
    assert cs._eid_from_chat_id("relay:dash:3:5:main") == 3
    for c in ("dash:1:goal:sales", "dash:1:sys", "oc_123", "", None, "xdash:1:5"):
        assert cs._uid_from_chat_id(c) is None, c


def test_uid_sql_regex_agrees_with_python_parser():
    """SQL 里现解析旧行会话号的正则与 Python 解析逐条一致（加列前的老会话照样按账号认）。"""
    pat = re.search(r"from '(.+?)'\)", cs._UID_SQL).group(1)
    rx = re.compile(pat)
    for c in ("dash:1:5:main", "relay:dash:1:5:main", "dash:1:5", "dash:1:goal:x", "dash:12:345:abc", "oc_1",
              "dash:1:5x:main", "relay:x:dash:1:5"):
        m = rx.match(c)
        py = cs._uid_from_chat_id(c)
        assert (int(m.group(1)) if m else None) == py, c
    assert "agent = 'concierge'" in cs._UID_SQL                    # 对外客服的会话号是访客侧的，绝不拿它认人


async def test_manager_lists_only_own_history(monkeypatch):
    """组织架构：经理收窄为只看自己的（「看本组」过滤整个拿掉）——按账号号 + open_id 认本人。"""
    assert not hasattr(cs, "_NOT_BOSS_SUB")
    conn = _Conn(lambda k, s, a: [] if k == "fetch" else None)
    _use_conn(monkeypatch, conn)
    await cs.list_conversations(role="manager", open_id="ou_mgr", enterprise_id=1, user_id=5)
    sql, args = [(s, a) for k, s, a in conn.calls if k == "fetch"][0]
    assert cs._UID_SQL in sql and 5 in args and "ou_mgr" in args and "role='boss'" not in sql


async def test_record_turn_stores_user_id_from_chat_or_web_uid(monkeypatch):
    """入库记 user_id：可信会话号优先；飞书群里的网页账号用网页身份线；没绑飞书按账号表补企业。"""
    monkeypatch.setattr(cs, "_enabled", lambda: True)
    inserts: list = []

    def h(kind, sql, args):
        if kind == "fetchval" and sql.startswith("INSERT INTO conversations"):
            inserts.append((sql, args))
            return 77
        if kind == "fetchval" and "SELECT enterprise_id FROM app_users WHERE user_id" in sql:
            return 4
        return None

    _use_conn(monkeypatch, _Conn(h))
    await cs.record_turn("secretary", "dash:4:12:main", "在吗", "在的")
    sql, args = inserts[-1]
    assert "user_id" in sql and args[0] == 4 and args[-1] == 12
    current_web_uid.set("13")
    await cs.record_turn("sales", "oc_group", "报个价", "好的")
    sql, args = inserts[-1]
    assert args[0] == 4 and args[-1] == 13                        # 企业按账号表补上（原来 NULL＝谁也看不到）
    current_web_uid.set("")
    await cs.record_turn("concierge", "dash:4:12:main", "hi", "hello")
    assert inserts[-1][1][-1] is None                              # 对外客服：会话号不认人


async def test_staff_without_feishu_lists_own_history(monkeypatch):
    """没绑飞书的员工：按自己的账号号查，看得到自己的历史（原来直接返回空）。"""
    conn = _Conn(lambda k, s, a: [] if k == "fetch" else None)
    _use_conn(monkeypatch, conn)
    await cs.list_conversations(role="sales", open_id="", enterprise_id=1, user_id=9)
    sql, args = [(s, a) for k, s, a in conn.calls if k == "fetch"][0]
    assert cs._UID_SQL in sql and 9 in args and "operator =" not in sql


async def test_manager_cannot_open_unbound_boss_conversation(monkeypatch):
    """老板没绑飞书（operator 空）：经理按编号直取也打不开（按账号号认出是老板的）。"""
    def h(kind, sql, args):
        if kind == "fetchrow" and "FROM conversations WHERE id" in sql:
            return {"id": 3, "agent": "secretary", "operator": None, "enterprise_id": 1, "title": "plain:v1:t",
                    "started_at": None, "last_at": None, "owner_uid": 1}
        if kind == "fetchval" and "user_id=$1" in sql and "role='boss'" in sql:
            return 1
        return None

    _use_conn(monkeypatch, _Conn(h))
    assert await cs.get_conversation(3, role="manager", open_id="ou_mgr", enterprise_id=1, user_id=5) is None


async def test_staff_opens_own_conversation_by_user_id(monkeypatch):
    """普通员工按账号号打开自己的会话；别人的打不开。"""
    def h(kind, sql, args):
        if kind == "fetchrow":
            return {"id": 8, "agent": "sales", "operator": None, "enterprise_id": 1, "title": "plain:v1:我的",
                    "started_at": None, "last_at": None, "owner_uid": 9}
        if kind == "fetch":
            return [{"role": "user", "content_enc": "plain:v1:在吗", "created_at": None}]
        return None

    _use_conn(monkeypatch, _Conn(h))
    out = await cs.get_conversation(8, role="sales", open_id="", enterprise_id=1, user_id=9)
    assert out is not None and out["title"] == "我的"
    assert await cs.get_conversation(8, role="sales", open_id="", enterprise_id=1, user_id=10) is None


def test_history_endpoints_pass_user_id():
    src = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    seg = src[src.index("async def list_history"):src.index("async def delete_history_one")]
    assert seg.count('user_id=user.get("user_id")') == 2


# ══════════ 5. 降级角色立即生效（B4） ══════════
def _session_env(monkeypatch, sess: dict, row: dict | None):
    async def gs(tok):
        return dict(sess) if tok == "TOK" else None

    async def active(eid):
        return True

    monkeypatch.setattr(dashboard_api.webauth, "get_session", gs)
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", active)
    from poc_pharma.shared import account_security, instance_gate
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)

    async def touch(*a, **k):
        return None
    monkeypatch.setattr(account_security, "touch", touch)
    conn = _Conn(lambda k, s, a: row if (k == "fetchrow" and "FROM app_users WHERE user_id" in s) else None)
    _use_conn(monkeypatch, conn)
    return conn


async def test_current_user_reads_role_from_db_each_request(monkeypatch):
    """会话里写的还是经理，库里已降成销售 → 本次请求就按销售；状态与角色一次查询合并。"""
    conn = _session_env(monkeypatch, {"user_id": 5, "role": "manager", "enterprise_id": 1},
                        {"status": "active", "role": "sales"})
    u = await dashboard_api.current_user(x_session_token="TOK")
    assert u["role"] == "sales"
    q = [s for k, s, a in conn.calls if "FROM app_users WHERE user_id" in s]
    assert q == ["SELECT status, role FROM app_users WHERE user_id = $1"]
    dep = dashboard_api._require_role({"boss", "manager"})
    with pytest.raises(HTTPException) as e:
        await dep(user=u)
    assert e.value.status_code == 403


async def test_current_user_rejects_disabled_and_keeps_role_on_db_error(monkeypatch):
    """停用的账号旧会话立刻 403；读不到这一行（库抖动 / 查无此行）沿用会话里的角色、不误锁。"""
    _session_env(monkeypatch, {"user_id": 5, "role": "manager", "enterprise_id": 1},
                 {"status": "disabled", "role": "manager"})
    with pytest.raises(HTTPException) as e:
        await dashboard_api.current_user(x_session_token="TOK")
    assert e.value.status_code == 403 and "停用" in e.value.detail
    _session_env(monkeypatch, {"user_id": 5, "role": "manager", "enterprise_id": 1}, None)
    assert (await dashboard_api.current_user(x_session_token="TOK"))["role"] == "manager"


async def test_role_change_revokes_sessions_only_for_active_role_change(monkeypatch):
    """在职员工角色真的变了 → 踢掉他全部会话；没变 / 待审批的批准 → 不踢。改完各进程角色缓存同步。"""
    from poc_pharma.shared import account_security, capability_policy
    kicked, bumped = [], []

    async def revoke_all(uid):
        kicked.append(uid)
        return 2

    async def bump_roles():
        bumped.append(1)

    async def approve(user_id, role, enterprise_id=None):
        return {"ok": True, "user": {"user_id": user_id, "role": role}}

    monkeypatch.setattr(account_security, "revoke_all", revoke_all)
    monkeypatch.setattr(capability_policy, "bump_roles", bump_roles)
    monkeypatch.setattr(dashboard_api.webauth, "approve_member", approve)
    boss = {"user_id": 1, "role": "boss", "enterprise_id": 1, "account": "b"}
    for cur, new, expect in ((("manager", "active"), "sales", [7]), (("sales", "active"), "sales", []),
                             (("default", "pending"), "sales", [])):
        kicked.clear()
        _use_conn(monkeypatch, _Conn(lambda k, s, a, c=cur: {"role": c[0], "status": c[1]} if k == "fetchrow" else None))
        await dashboard_api.approve_employee(dashboard_api.ApproveEmployeeBody(user_id=7, role=new), user=boss)
        assert kicked == expect, (cur, new)
    assert bumped


async def test_capability_version_bump_also_refreshes_roles(monkeypatch):
    """其它进程靠能力版本号几秒内跟上：版本变了顺手重读账号表里的角色与停用名单（原来要等 60 秒）。"""
    from poc_pharma.shared import capability_policy as cp
    called = []

    async def refresh():
        return 0

    async def roles():
        called.append(1)
        return 0

    class _R:
        async def get(self, k):
            return "9"

    async def redis():
        return _R()

    monkeypatch.setattr(cp, "refresh", refresh)
    monkeypatch.setattr(cp, "_redis", redis)
    monkeypatch.setattr(rbac, "refresh_roles_from_app_users", roles)
    monkeypatch.setitem(cp._VER, "checked", 0.0)
    monkeypatch.setitem(cp._VER, "ver", "8")
    await cp.maybe_refresh()
    assert called == [1] and cp._VER["ver"] == "9"


# ══════════ 6. 停用离职员工（B5） ══════════
async def test_disable_employee_endpoint(monkeypatch):
    """老板停用员工：状态写 disabled、踢掉全部会话、各进程角色同步；不能停自己、不能停老板、别家的找不到。"""
    from poc_pharma.shared import account_security, capability_policy
    kicked, bumped = [], []

    async def revoke_all(uid):
        kicked.append(uid)
        return 3

    async def bump_roles():
        bumped.append(1)

    monkeypatch.setattr(account_security, "revoke_all", revoke_all)
    monkeypatch.setattr(capability_policy, "bump_roles", bump_roles)
    rows = {(7, 1): {"role": "sales", "status": "active", "account": "a", "name": "小王"},
            (2, 1): {"role": "boss", "status": "active", "account": "b2", "name": "另一位老板"}}
    conn = _Conn(lambda k, s, a: rows.get((a[0], a[1])) if k == "fetchrow" else None)
    _use_conn(monkeypatch, conn)
    boss = {"user_id": 1, "role": "boss", "enterprise_id": 1, "account": "b"}
    disable_body = dashboard_api.DisableEmployeeBody
    r = await dashboard_api.disable_employee(disable_body(user_id=7), user=boss)
    assert r["status"] == "disabled" and r["sessions_revoked"] == 3 and kicked == [7] and bumped
    upd = [s for k, s, a in conn.calls if k == "execute"]
    assert upd and "status='disabled'" in upd[0] and "enterprise_id=$2" in upd[0] and "role<>'boss'" in upd[0]
    for uid, code in ((1, 400), (2, 400), (99, 404)):
        with pytest.raises(HTTPException) as e:
            await dashboard_api.disable_employee(disable_body(user_id=uid), user=boss)
        assert e.value.status_code == code, uid
    import inspect
    assert "Depends(_boss_only_stepup)" in inspect.getsource(dashboard_api.disable_employee)


async def test_reset_password_revokes_sessions(monkeypatch):
    """老板替员工重置密码：旧密码登录的设备一并踢下线。"""
    from poc_pharma.shared import account_security
    kicked = []

    async def revoke_all(uid):
        kicked.append(uid)
        return 1

    async def reset(account, new, enterprise_id=None):
        return {"ok": True, "user_id": 7}

    monkeypatch.setattr(account_security, "revoke_all", revoke_all)
    monkeypatch.setattr(dashboard_api.webauth, "admin_reset_password", reset)
    boss = {"user_id": 1, "role": "boss", "enterprise_id": 1}
    out = await dashboard_api.reset_employee_password(
        dashboard_api.ResetEmployeePasswordBody(account="a", new="Abcd1234!"), user=boss)
    assert out == {"ok": True} and kicked == [7]
    src = (ROOT / "poc_pharma" / "shared" / "webauth.py").read_text(encoding="utf-8")
    assert 'return {"ok": True, "user_id": row["user_id"]}' in src


async def test_disabled_subject_blocked_everywhere(monkeypatch):
    """停用名单随角色刷新收进来（飞书 open_id / 网页账号 / 没绑飞书的企业微信身份）；停用的人即使权限管控关着
    也一个工具都用不了；/ask 入口直接回绝。"""
    def h(kind, sql, args):
        if "wecom_userid" in sql and "status='disabled'" in sql:
            return [{"wecom_userid": "lisi"}]
        if "status='disabled'" in sql:
            return [{"user_id": 7, "feishu_open_id": "ou_left"}]
        if "status='active'" in sql and kind == "fetch":
            return [{"user_id": 1, "feishu_open_id": "", "role": "boss", "name": "张总"}]
        return []

    _use_conn(monkeypatch, _Conn(h))
    await rbac.refresh_roles_from_app_users()
    assert {"web:7", "ou_left", "wecom:lisi"} <= rbac._DISABLED
    monkeypatch.setenv("FF_RBAC", "0")
    current_operator.set("ou_left")
    assert rbac.can_use("query_product") is False
    from poc_pharma.shared import service_base
    assert service_base._rbac_disabled() is True
    current_operator.set("wecom:lisi")
    assert service_base._rbac_disabled() is True and rbac.can_use("query_product") is False
    current_operator.set("")
    current_web_uid.set("1")
    assert service_base._rbac_disabled() is False and rbac.can_use("query_product") is True
    sb = (ROOT / "poc_pharma" / "shared" / "service_base.py").read_text(encoding="utf-8")
    assert sb.count("if _rbac_disabled():") == 2                  # /ask 与 /ask_stream 两个入口都挡


def test_idle_notice_points_to_disable_button():
    from poc_pharma.shared import account_watch
    text = account_watch.compose_notice([{"name": "小王", "account": "13900000001", "last_login_at": None}], 90)
    assert "员工与权限" in text and "「停用」" in text and "员工管理" not in text


def test_frontend_disable_button_and_i18n():
    """前端：团队成员行有「停用」（确认后调接口·withReauth 统一再验身），已停用的显示「已停用」；三语齐全。"""
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    assert 'withReauth(() => req("/api/dashboard/employees/disable"' in api
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert "api.disableEmployee(" in app and app.count('{t("停用")}') >= 2 and "confirm: tf(" in app
    assert '["disabled", "已停用"]' in app
    keys = ("停用", "已停用", "已停用 {x}，他的登录已全部下线", "只有老板可以导出全部数据",
            "停用 {x}？停用后他立刻被踢下线、不能再登录，AI 同事也不再替他办事。停用后不能在界面里恢复。",
            "如果已经离职，可以到「员工与权限」的团队成员里点他那一行的「停用」：账号立刻下线、不能再登录，免得闲着的账号留风险。")
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        s = (SRC / f).read_text(encoding="utf-8")
        for k in keys:
            assert f"{json.dumps(k, ensure_ascii=False)}:" in s, (f, k)


# ══════════ 7. 权限管控出厂默认开（B6） ══════════
def test_rbac_default_on_and_env_zero_still_wins(monkeypatch):
    """env 与后台都没表过态 → 开；env 显式 0 → 关（存量客户的选择不被覆盖）。"""
    monkeypatch.delenv("FF_RBAC", raising=False)
    runtime_flags._CACHE.pop("FF_RBAC", None)
    assert "FF_RBAC" in runtime_flags._DEFAULT_ON and rbac._enabled() is True
    monkeypatch.setenv("FF_RBAC", "0")
    assert rbac._enabled() is False


def test_every_role_has_readonly_basics_and_sales_has_kb():
    """各角色都并了人人该有的只读基础（销售原来漏了查知识库 / 项目看板 / 流程进度 / 自己的目标）。"""
    for role, tools in rbac.ROLE_TOOLS.items():
        if tools == rbac._ALL:
            continue
        assert rbac._READONLY <= tools, (role, sorted(rbac._READONLY - tools))
    assert "search_knowledge_base" in rbac.ROLE_TOOLS["sales"]


def test_secretary_tools_are_in_role_tables():
    """小秘的工具进了角色表（开着权限管控时不至于全员被拦）：花名册 / 找团队资产人人可用；
    攒团队资产给经理·销售·运营；转达与读老板消息只有老板（代码里另有不看开关的硬闸）。"""
    for role in ("manager", "sales", "ops", "hr", "default"):
        tools = rbac.ROLE_TOOLS[role]
        assert {"list_team", "find_team_assets"} <= tools
        assert not ({"relay_to_team", "relay_in_group", "check_my_updates"} & tools)
        assert ("save_team_asset" in tools) is (role in ("manager", "sales", "ops"))


async def test_default_on_does_not_touch_feishu_ledger(monkeypatch):
    """靠出厂默认开着的实例不去读飞书「员工权限台账」（读它会在客户飞书里自动建表）；有人明确开过才读。"""
    called = []

    async def load():
        called.append(1)
        return {"ou_x": "boss"}

    monkeypatch.setattr("poc_pharma.feishu.rbac_board.load_member_roles", load)
    monkeypatch.delenv("FF_RBAC", raising=False)
    runtime_flags._CACHE.pop("FF_RBAC", None)
    await rbac.refresh_roles_from_bitable()
    assert called == []
    monkeypatch.setenv("FF_RBAC", "1")
    await rbac.refresh_roles_from_bitable()
    assert called == [1]
    rbac._ROLE_CACHE.clear()


def test_env_configured_boss_open_id_is_boss_lowest_priority(monkeypatch):
    """装机配的老板身份（秘书对接用的那个）只在秘书对接请求里认成老板（飞书 / 网页里不认）；账号表里有这人就以账号表为准。"""
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_cfg_boss")
    assert rbac.role_of("ou_cfg_boss") == "default"
    current_chat_id.set("workbuddy-secretary:workbuddy")
    assert rbac.role_of("ou_cfg_boss") == "boss"
    monkeypatch.setitem(rbac._USER_ROLES, "ou_cfg_boss", "sales")
    assert rbac.role_of("ou_cfg_boss") == "sales"


# ══════════ 8. 高危操作补再验身 ══════════
def test_high_risk_endpoints_require_stepup():
    import inspect

    from poc_pharma import mcp_api
    for fn in (dashboard_api.export_all_data, dashboard_api.set_history_settings, dashboard_api.redeem_cdk):
        assert "Depends(_boss_only_stepup)" in inspect.getsource(fn), fn.__name__
    assert "Depends(_boss_only)" in inspect.getsource(dashboard_api.get_history_settings)   # 看设置不拦
    for fn in (mcp_api.mcp_save_cloud, mcp_api.mcp_clear_cloud):
        assert "Depends(_boss_only_stepup)" in inspect.getsource(fn), fn.__name__
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    for frag in ('exportAllData: (): Promise<void> => withReauth(',
                 'withReauth(() => req("/api/dashboard/history-settings"',
                 'withReauth(() => req("/api/dashboard/mcp/cloud"',
                 'withReauth(() => req("/api/dashboard/mcp/cloud/clear"',
                 'withReauth(() => req("/api/dashboard/me/security/trusted-required"'):
        assert frag in api, frag
    seg = api[api.index("exportAllData:"):api.index("diagBundleDownload:")]
    assert 'e.reauth = r.headers.get("X-QK-Reauth") === "1"' in seg   # 裸 fetch 也带上分型，withReauth 才认得


async def test_turning_off_trusted_devices_requires_stepup(monkeypatch):
    """关闭「只允许受信任设备登录」要先再验身；打开只加保护，不拦。"""
    from poc_pharma import profile_api
    from poc_pharma.shared import account_security
    calls = []

    async def set_req(uid, on):
        calls.append(on)

    async def mark(*a, **k):
        return None

    async def bindings(uid):
        return {"feishu": True, "wecom": False}

    monkeypatch.setattr(account_security, "set_personal_required", set_req)
    monkeypatch.setattr(account_security, "mark_trusted", mark)
    monkeypatch.setattr(account_security, "bindings", bindings)
    user = {"user_id": 5, "role": "sales", "enterprise_id": 1, "dh": "dev1"}
    with pytest.raises(HTTPException) as e:
        await profile_api.me_trusted_required(profile_api.ToggleBody(on=False), user=user)
    assert e.value.status_code == 428 and calls == []
    import time
    out = await profile_api.me_trusted_required(profile_api.ToggleBody(on=False),
                                                user={**user, "reauth_at": time.time()})
    assert out["require_trusted"] is False and calls == [False]
    out = await profile_api.me_trusted_required(profile_api.ToggleBody(on=True), user=user)
    assert out["require_trusted"] is True


# ══════════ 9. 员工监控「标已核实」 ══════════
async def test_monitor_ack_by_from_session_and_operator_must_belong(monkeypatch):
    """by 一律取登录账号（请求体写什么都不认）；被核实的人不是本企业的 → 404；记下企业号。"""
    from poc_pharma.shared import employee_monitor as em
    em._acks_ready = False
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    members = {(1, "ou_mine")}

    def h(kind, sql, args):
        if kind == "fetchrow" and "FROM app_users WHERE enterprise_id=$1" in sql:
            return {"1": 1} if (args[0], args[1]) in members else None
        return None

    conn = _Conn(h)
    _use_conn(monkeypatch, conn)
    boss = {"user_id": 1, "role": "boss", "enterprise_id": 1, "account": "13800000000", "name": "张总"}
    body = dashboard_api.MonitorAckBody(operator="ou_mine", event="risk_block", by="伪造的人", note="ok")
    r = await dashboard_api.employee_monitor_ack(body, user=boss)
    assert r["ok"] is True
    ins = [a for k, s, a in conn.calls if k == "execute" and "INSERT INTO monitor_acks" in s][0]
    assert ins[2] == "张总" and ins[4] == 1
    with pytest.raises(HTTPException) as e:
        await dashboard_api.employee_monitor_ack(
            dashboard_api.MonitorAckBody(operator="ou_other_ent", event="risk_block"), user=boss)
    assert e.value.status_code == 404


async def test_monitor_board_acks_filtered_by_enterprise(monkeypatch):
    """看板只认本企业的核实：多企业严格按企业号；单企业连同加列前的旧记录。"""
    from poc_pharma.shared import employee_monitor as em
    em._acks_ready = False
    conn = _Conn(lambda k, s, a: [])
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    await em.aggregate(conn, days=7, eid=5)
    acks = [s for k, s, a in conn.calls if k == "fetch" and "FROM monitor_acks" in s][-1]
    assert "WHERE enterprise_id = 5 " in acks and "IS NULL" not in acks
    await em.aggregate(conn, days=7, eid=None)
    acks = [s for k, s, a in conn.calls if k == "fetch" and "FROM monitor_acks" in s][-1]
    assert "WHERE FALSE" in acks
    monkeypatch.delenv("FF_MULTI_TENANT")
    await em.aggregate(conn, days=7, eid=5)
    acks = [s for k, s, a in conn.calls if k == "fetch" and "FROM monitor_acks" in s][-1]
    assert "(enterprise_id = 5 OR enterprise_id IS NULL)" in acks
    ddl = [s for k, s, a in conn.calls if k == "execute"][0]
    assert "ADD COLUMN IF NOT EXISTS enterprise_id" in ddl


async def test_single_tenant_ack_accepts_operator_seen_in_audit_log(monkeypatch):
    """单企业客户机：账号表里没有的老名单身份（台账/环境变量配的），只要真在本机留痕里出现过也能核实。"""
    from poc_pharma.shared import employee_monitor as em

    def h(kind, sql, args):
        if "FROM audit_log" in sql:
            return {"1": 1} if args[0] == "ou_legacy" else None
        return None

    conn = _Conn(h)
    assert await em.operator_in_enterprise(conn, "ou_legacy", 1) is True
    assert await em.operator_in_enterprise(conn, "ou_made_up", 1) is False
    assert await em.operator_in_enterprise(conn, "", 1) is False


# ══════════ 10. 兑 CDK 只给老板 / 角色能力页反映现行设置 ══════════
async def test_role_capabilities_reflect_current_policy(monkeypatch):
    """老板按角色开关过的能力，角色能力页照现行设置显示（原来只展示出厂表）。"""
    from poc_pharma.shared import capability_policy as cp

    async def view(eid):
        roles = {r: {g: {"on": cp.default_allowed(r, g), "custom": False} for g in cp.GROUPS} for r in cp.ROLES}
        roles["sales"]["biz_data"] = {"on": True, "custom": True}
        roles["sales"]["quote"] = {"on": False, "custom": True}
        return {"roles": roles}

    monkeypatch.setattr(cp, "view", view)
    out = await dashboard_api.role_capabilities(user={"user_id": 1, "role": "boss", "enterprise_id": 1})
    sales = next(r for r in out["roles"] if r["key"] == "sales")
    assert "销售分析" in sales["capabilities"] and "生成报价单" not in sales["capabilities"]
    assert sales["customized"] is True
    mgr = next(r for r in out["roles"] if r["key"] == "manager")
    assert "销售分析" in mgr["capabilities"] and mgr["customized"] is False


def test_redeem_cdk_boss_only():
    import inspect
    src = inspect.getsource(dashboard_api.redeem_cdk)
    assert "Depends(_boss_only_stepup)" in src and "_user_stepup" not in src


# ══════════ 11. 能力权限的角色列 vs 可分配角色（hr 暂不进） ══════════
def test_capability_roles_equal_assignable_roles_hr_via_person():
    """能力权限按角色的列 = 老板在界面上能分配的角色（去掉老板）。hr 目前没有任何界面能分配（审批选项、
    白名单、飞书台账都没有，只有裸注册接口收它），所以不单开一列；真有 HR 账号时「单独给某个人设置」照样生效。
    以后把 hr 放进审批选项，这条测试会提醒同时把它加进能力权限的角色列。"""
    from poc_pharma.shared import capability_policy as cp
    from poc_pharma.shared import rbac_admin
    assert set(cp.ROLES) == set(rbac_admin.ROLES) - {"boss"}
    cp._CACHE.clear()
    cp._CACHE[None] = {("user", "40", "web"): False, ("user", "40", "biz_data"): True}
    try:
        assert cp.decide("web:40", "hr", "web_lookup") is False
        assert cp.decide("web:40", "hr", "analyze_sales") is True
    finally:
        cp._CACHE.clear()
