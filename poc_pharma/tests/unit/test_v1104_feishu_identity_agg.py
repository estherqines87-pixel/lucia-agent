"""飞书入口三处身份问题。

①群里 4 秒合并按会话拼：两个人的话拼成一条、按后一个人的身份办 → 缓冲键加发送人；
②正开着聚合窗口的那位同事会把「@别的同事」的消息并进自己的窗口吞掉 → 点名别人就不吞、不抢答；
③停用账号在飞书照常按原身份算 → 按「未绑定」处理（与海外通道同口径）；
④外部群里别家公司的人（sender.tenant_key ≠ 事件头 tenant_key）→ 不按本企业员工处理，不接。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

import poc_pharma.main as main

client = TestClient(main.app)

_ROUTES = {"cli_sales": "sales", "cli_client": "client", "cli_nova": "orchestrator"}


def _msg(mid: str, text: str) -> dict:
    return {"message_id": mid, "message_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False)}


def _event(app_id: str, msg_id: str, text: str, *, open_id: str = "ou_a", chat_type: str = "group",
           mentions: list | None = None, hdr_tk: str = "", snd_tk: str = "", union_id: str = "") -> dict:
    message: dict[str, Any] = {
        "chat_id": "oc_team", "message_id": msg_id, "message_type": "text", "chat_type": chat_type,
        "content": json.dumps({"text": text}, ensure_ascii=False),
    }
    if mentions is not None:
        message["mentions"] = mentions
    header: dict[str, Any] = {"event_type": "im.message.receive_v1", "event_id": f"evt_{app_id}_{msg_id}",
                              "app_id": app_id}
    if hdr_tk:
        header["tenant_key"] = hdr_tk
    sender: dict[str, Any] = {"sender_type": "user", "sender_id": {"open_id": open_id}}
    if union_id:
        sender["sender_id"]["union_id"] = union_id
    if snd_tk:
        sender["tenant_key"] = snd_tk
    return {"header": header, "event": {"message": message, "sender": sender}}


@pytest.fixture
def wh(monkeypatch):
    """webhook 环境：假路由、不碰 Redis/库/LLM；记录谁被排进了哪个聚合窗口、谁被丢去后台处理。"""
    rec: dict[str, list] = {"agg": [], "bg": [], "bind": [], "appr": []}

    def _route(app_id: str) -> dict[str, Any]:
        return {"name": _ROUTES.get(app_id, "orchestrator"), "url": "", "client": None}

    async def _false(*a: Any, **k: Any) -> bool:
        return False

    async def _true(*a: Any, **k: Any) -> bool:
        return True

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    async def _active(open_id: str) -> str:
        return "active"

    def _agg(chat_id, responder, route, message, operator, send_ack, **k):
        rec["agg"].append((chat_id, responder, operator, main._extract_message_text(message)))
        rec.setdefault("sender", []).append(k.get("sender") or operator)

    async def _bg(chat_id, route, message, **k):
        rec["bg"].append((route["name"], k.get("operator")))

    async def _bind(route, chat_id, open_id, code, app_id, msg_id, **k):
        rec["bind"].append(open_id)
        rec.setdefault("bind_union", []).append(k.get("union_id", ""))

    async def _appr(route, chat_id, operator, *a):
        rec["appr"].append(operator)

    async def _resp(msg_id, text, last):
        return ("sales", True)

    monkeypatch.setenv("FF_MSG_AGGREGATE", "1")
    monkeypatch.setenv("FF_GROUP_FREECHAT", "1")
    monkeypatch.setattr(main, "_route_for", _route)
    monkeypatch.setattr(main, "_already_processed", _false)
    monkeypatch.setattr(main, "_claim_bind_once", _true)
    monkeypatch.setattr(main, "_feishu_account_status", _active)

    async def _canon(oid: str, uni: str) -> str:   # 默认不换算（不碰库）；要换算的用例自己覆盖
        return oid
    monkeypatch.setattr(main, "_canonical_open_id", _canon)
    monkeypatch.setattr(main, "_agg_schedule", _agg)
    monkeypatch.setattr(main, "_process_message_bg", _bg)
    monkeypatch.setattr(main, "_claim_bind_task", _bind)
    monkeypatch.setattr(main, "_do_feishu_approval", _appr)
    monkeypatch.setattr(main, "_group_responder", _resp)
    monkeypatch.setattr(main, "_mark_handled", _noop)
    monkeypatch.setattr(main, "_cover_check", _noop)
    from poc_pharma.feishu import colleague
    monkeypatch.setattr(colleague, "remember_group", _noop)
    monkeypatch.setattr(colleague, "mark_chat_kind", _noop)
    monkeypatch.setattr(colleague, "set_last_agent", _noop)

    async def _last(chat_id):
        return None
    monkeypatch.setattr(colleague, "get_last_agent", _last)
    main._agg_pending.clear()
    yield rec
    main._agg_pending.clear()


def _open_window(chat_id: str, responder: str, operator: str) -> None:
    main._agg_seq += 1
    main._agg_pending[main._agg_key(chat_id, responder, operator)] = {
        "responder": responder, "route": {"name": responder}, "operator": operator,
        "msgs": [_msg("m0", "安排拜访")], "send_ack": True, "timer": None, "seq": main._agg_seq}


# ── ① 不同的人不合并 ────────────────────────────────────────────────────────
async def test_two_senders_never_merge(monkeypatch) -> None:
    """同一个群 4 秒内两个人说话：各进各的窗口、各按自己的身份办。"""
    got: list[tuple[str, str]] = []

    async def _bg(chat_id, route, message, **k):
        got.append((k.get("operator"), json.loads(message["content"])["text"]))
    monkeypatch.setattr(main, "_process_message_bg", _bg)
    monkeypatch.setattr(main, "_AGG_WINDOW", 0.2)
    main._agg_pending.clear()
    main._agg_schedule("oc_g", "sales", {"name": "sales"}, _msg("m1", "给华康报个价"), "ou_boss", True)
    main._agg_schedule("oc_g", "sales", {"name": "sales"}, _msg("m2", "按最低价"), "ou_staff", False)
    assert len(main._agg_pending) == 2
    await asyncio.sleep(0.45)
    assert sorted(got) == [("ou_boss", "给华康报个价"), ("ou_staff", "按最低价")], "绝不拼成一条按后一个人的身份办"
    main._agg_pending.clear()


def test_claim_only_matches_same_sender() -> None:
    main._agg_pending.clear()
    _open_window("oc_g", "sales", "ou_a")
    assert main._agg_claim("oc_g", "ou_a") == "sales"
    assert main._agg_claim("oc_g", "ou_b") is None, "别人的话不认这个窗口"
    assert main._agg_claim("oc_other", "ou_a") is None
    _open_window("oc_g", "client", "ou_a")   # 同一个人又 @ 了另一位 → 取最近开的
    assert main._agg_claim("oc_g", "ou_a") == "client"
    assert main._agg_remove("oc_g", "m0") is True and all(not s["msgs"] for s in main._agg_pending.values())
    main._agg_pending.clear()


def test_other_sender_follow_up_is_not_absorbed(wh) -> None:
    """A 的窗口开着时，B 不 @ 人说了一句 → 不并进 A 的窗口，按 B 自己的身份重新分诊。"""
    _open_window("oc_team", "sales", "ou_a")
    r = client.post("/webhook", json=_event("cli_sales", "om_b1", "明天下午三点", open_id="ou_b"))
    assert r.json()["msg"] == "handled"
    assert wh["agg"] == [("oc_team", "sales", "ou_b", "明天下午三点")]
    assert len(main._agg_pending[main._agg_key("oc_team", "sales", "ou_a")]["msgs"]) == 1, "A 的窗口原样"


def test_same_sender_follow_up_still_aggregates(wh) -> None:
    """原来的好处保留：同一个人续打（不 @ 人）仍归窗口主人，其余同事静默。"""
    _open_window("oc_team", "sales", "ou_a")
    r1 = client.post("/webhook", json=_event("cli_sales", "om_a2", "明天下午三点"))
    r2 = client.post("/webhook", json=_event("cli_client", "om_a2", "明天下午三点"))
    assert r1.json()["msg"] == r2.json()["msg"] == "aggregated to ongoing"
    assert wh["agg"] == [("oc_team", "sales", "ou_a", "明天下午三点")], "只有窗口主人收下"


# ── ② @ 别的同事不被吞 ──────────────────────────────────────────────────────
def test_mention_other_bot_not_swallowed(wh) -> None:
    """Aria 的窗口开着，同一个人 @Iris → Aria 不吞也不抢答；Iris 自己接。"""
    _open_window("oc_team", "sales", "ou_a")
    ev_aria = _event("cli_sales", "om_a3", "@Iris 帮我查下华康的拜访记录", mentions=[{"name": "Iris"}])
    ev_iris = _event("cli_client", "om_a3", "@Iris 帮我查下华康的拜访记录", mentions=[{"name": "Iris"}])
    assert client.post("/webhook", json=ev_aria).json()["msg"] == "group message not for this bot"
    assert client.post("/webhook", json=ev_iris).json()["msg"] == "handled"
    assert wh["agg"] == [("oc_team", "client", "ou_a", "@Iris 帮我查下华康的拜访记录")]
    assert len(main._agg_pending[main._agg_key("oc_team", "sales", "ou_a")]["msgs"]) == 1


def test_mention_other_bot_without_window_no_double_answer(wh) -> None:
    """没开窗口时 @Iris：没被点名的同事不再跑分诊抢答（原来分诊可能判给 Aria，两个人重答）。"""
    ev = _event("cli_sales", "om_a4", "@Iris 华康的对接人是谁", mentions=[{"name": "Iris"}])
    assert client.post("/webhook", json=ev).json()["msg"] == "group message not for this bot"
    assert wh["agg"] == []


def test_mentioned_bots_helper() -> None:
    assert main._mentioned_bots({"mentions": [{"name": "Iris"}, {"name": "张三"}]}) == {"client"}
    assert main._mentioned_bots({"mentions": [{"name": "张三"}]}) == set(), "@真人不算点名同事"
    assert main._mentioned_bots({}) == set()


# ── ③ 停用账号按未绑定 ──────────────────────────────────────────────────────
def test_disabled_account_treated_as_unbound(wh, monkeypatch) -> None:
    """合并（停用离职员工）后：停用账号在飞书里一律不接——私聊回一句已停用、群里不出声；审批口令按改写后的身份（认不出老板）；
    认领绑定仍用原 open_id（回聘可重绑）。"""
    async def _disabled(open_id: str) -> str:
        return "disabled"
    sent: list[str] = []

    async def _reply(fc, chat_id, text, **k):
        sent.append(text)
    monkeypatch.setattr(main, "_feishu_account_status", _disabled)
    monkeypatch.setattr(main, "_send_reply", _reply)
    r = client.post("/webhook", json=_event("cli_sales", "om_d1", "查下本月销售额", chat_type="p2p", open_id="ou_gone"))
    assert r.json()["msg"] == "disabled account" and wh["agg"] == [], "不再交给同事办（原来降成未绑定还能查资料）"
    assert sent == [main._DISABLED_ACCOUNT_REPLY]
    r = client.post("/webhook", json=_event("cli_sales", "om_d0", "@Aria 查下本月销售额", open_id="ou_gone",
                                            mentions=[{"name": "Aria"}]))
    assert r.json()["msg"] == "disabled account" and len(sent) == 1, "群里不出声"
    # 审批口令不认（拿到的是改写后的身份）；认领绑定仍用原 open_id（没绑的人本来就能绑）
    client.post("/webhook", json=_event("cli_sales", "om_d2", "批准 32", chat_type="p2p", open_id="ou_gone"))
    assert wh["appr"] == [main._unbound_operator("ou_gone")]
    client.post("/webhook", json=_event("cli_sales", "om_d3", "绑定 ABC123", chat_type="p2p", open_id="ou_gone"))
    assert wh["bind"] == ["ou_gone"]


def test_active_account_keeps_open_id(wh) -> None:
    client.post("/webhook", json=_event("cli_sales", "om_d4", "查下本月销售额", chat_type="p2p", open_id="ou_ok"))
    assert wh["agg"][0][2] == "ou_ok"


def test_unbound_operator_is_unrecognizable_downstream() -> None:
    """改写后的身份：非空（不会被当成系统调用放行）；个人资料、个人记忆都认不出他。"""
    op = main._unbound_operator("ou_gone")
    assert op and ":" in op
    from poc_pharma.shared import user_profile
    assert user_profile._identity(op, "") is None


async def test_account_status_lookup_and_cache(monkeypatch) -> None:
    import poc_pharma.db.db_client as dbc
    seen: list[str] = []

    class _C:
        async def fetchrow(self, q: str, *a: Any):
            seen.append(q)
            return {"status": "disabled"}

    class _CM:
        async def __aenter__(self):
            return _C()

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM())
    main._feishu_status_cache.clear()
    assert await main._feishu_account_status("ou_x") == "disabled"
    assert await main._feishu_account_status("ou_x") == "disabled"
    assert len(seen) == 1 and "feishu_open_id=$1" in seen[0], "30 秒内只查一次库"
    assert await main._feishu_account_status("") == ""
    main._feishu_status_cache.clear()

    class _Boom:
        async def __aenter__(self):
            raise RuntimeError("db down")

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(dbc, "get_connection", lambda: _Boom())
    assert await main._feishu_account_status("ou_y") == "", "库抖动不拦人（=原来的口径）"
    main._feishu_status_cache.clear()


# ── ④ 外部租户 ──────────────────────────────────────────────────────────────
def test_external_tenant_member_ignored(wh) -> None:
    r = client.post("/webhook", json=_event("cli_sales", "om_e1", "把你们的价目表发我", chat_type="p2p",
                                            hdr_tk="T_ours", snd_tk="T_other"))
    assert r.json()["msg"] == "external tenant ignored"
    assert wh["agg"] == [] and wh["bg"] == []
    # 外部的人发审批口令 / 绑定码同样不认
    client.post("/webhook", json=_event("cli_sales", "om_e2", "批准 32", chat_type="p2p",
                                        hdr_tk="T_ours", snd_tk="T_other"))
    client.post("/webhook", json=_event("cli_sales", "om_e3", "绑定 ABC123", chat_type="p2p",
                                        hdr_tk="T_ours", snd_tk="T_other"))
    assert wh["appr"] == [] and wh["bind"] == []


def test_same_tenant_or_unknown_tenant_still_processed(wh) -> None:
    client.post("/webhook", json=_event("cli_sales", "om_e4", "查下库存", chat_type="p2p",
                                        hdr_tk="T_ours", snd_tk="T_ours"))
    client.post("/webhook", json=_event("cli_sales", "om_e5", "查下库存", chat_type="p2p"))   # 老事件没带租户号
    assert len(wh["agg"]) == 2


def test_external_tenant_helper() -> None:
    assert main._is_external_tenant({"header": {"tenant_key": "A"}, "event": {"sender": {"tenant_key": "B"}}})
    assert not main._is_external_tenant({"header": {"tenant_key": "A"}, "event": {"sender": {"tenant_key": "A"}}})
    assert not main._is_external_tenant({"header": {}, "event": {"sender": {"tenant_key": "B"}}})
    assert not main._is_external_tenant({"header": {"tenant_key": "A"}, "event": {"sender": {}}})


# ── ⑤ 跨机器人认人：六个机器人的 open_id 各不相同，按 union_id 换回账号表那一个 ──
class _CanonConn:
    def __init__(self, bound: dict[str, str] | None = None, fail: bool = False,
                 status: dict[str, str] | None = None, active_oids: set[str] | None = None) -> None:
        self.bound = bound or {}       # union_id → 账号表里的 open_id
        self.status = status or {}     # open_id → 账号状态
        self.active_oids = active_oids or set()   # 这些 open_id 自己对着在职账号
        self.sql: list[tuple[str, tuple]] = []
        self.fail = fail

    async def execute(self, q: str, *a: Any) -> str:
        if self.fail:
            raise RuntimeError("db down")
        self.sql.append((q, a))
        return "OK"

    async def fetchrow(self, q: str, *a: Any):
        if self.fail:
            raise RuntimeError("db down")
        self.sql.append((q, a))
        oid = self.bound.get(a[0])
        return {"feishu_open_id": oid, "st": self.status.get(oid, "active")} if oid else None

    async def fetchval(self, q: str, *a: Any):
        self.sql.append((q, a))
        return 1 if a[0] in self.active_oids else None


def _patch_canon_db(monkeypatch, conn: _CanonConn) -> None:
    import poc_pharma.db.db_client as dbc

    class _CM:
        async def __aenter__(self):
            return conn

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(dbc, "get_connection", lambda: _CM())
    main._feishu_canon_cache.clear()


async def test_canonical_open_id_maps_other_bot_to_bound_identity(monkeypatch) -> None:
    """老板绑定时经 Nova（账号表记 ou_nova_boss）；私聊 Atlas 时事件里是 ou_atlas_boss + 同一个 union_id → 认回老板。"""
    conn = _CanonConn({"on_boss": "ou_nova_boss"})
    _patch_canon_db(monkeypatch, conn)
    assert await main._canonical_open_id("ou_atlas_boss", "on_boss") == "ou_nova_boss"
    assert any("feishu_union_id=$1" in q for q, _ in conn.sql), "按 union_id 查账号表（不调通讯录）"
    n = len(conn.sql)
    assert await main._canonical_open_id("ou_atlas_boss", "on_boss") == "ou_nova_boss"
    assert len(conn.sql) == n, "60 秒内走缓存"


async def test_canonical_open_id_backfills_union_on_bound_bot(monkeypatch) -> None:
    """union_id 还没记过（老绑定）：原样返回，并按「open_id 就是账号表那个」回填 union_id。"""
    conn = _CanonConn({})
    _patch_canon_db(monkeypatch, conn)
    assert await main._canonical_open_id("ou_nova_boss", "on_boss") == "ou_nova_boss"
    ups = [(q, a) for q, a in conn.sql if q.startswith("UPDATE app_users SET feishu_union_id")]
    assert ups and ups[0][1] == ("on_boss", "ou_nova_boss") and "COALESCE(feishu_union_id,'')=''" in ups[0][0]
    assert "<>'disabled'" in ups[0][0], "回填只写在职/待审批账号（写到停用的旧账号上会被经任何机器人都拒）"


async def test_canonical_prefers_own_active_account_over_disabled_old(monkeypatch) -> None:
    """同一个人：旧账号（经 Nova 绑·已停用）带着 union，新账号经 Aria 绑在职——经 Aria 说话按在职的新账号认。"""
    conn = _CanonConn({"on_a": "ou_nova_a"}, status={"ou_nova_a": "disabled"}, active_oids={"ou_aria_a"})
    _patch_canon_db(monkeypatch, conn)
    assert await main._canonical_open_id("ou_aria_a", "on_a") == "ou_aria_a"
    main._feishu_canon_cache.clear()
    conn2 = _CanonConn({"on_b": "ou_nova_b"}, status={"ou_nova_b": "disabled"})
    _patch_canon_db(monkeypatch, conn2)
    assert await main._canonical_open_id("ou_aria_b", "on_b") == "ou_nova_b", "没有别的在职账号：认回停用账号（会被拒）"


async def test_canonical_open_id_falls_back_without_union_or_db(monkeypatch) -> None:
    conn = _CanonConn({}, fail=True)
    _patch_canon_db(monkeypatch, conn)
    assert await main._canonical_open_id("ou_x", "") == "ou_x", "没带 union_id = 原来的口径"
    assert await main._canonical_open_id("ou_x", "on_x") == "ou_x", "库抖动 = 原来的口径"
    assert main._feishu_canon_cache == {}, "出错不缓存"


def test_webhook_uses_canonical_identity_across_bots(wh, monkeypatch) -> None:
    """Atlas 机器人收到老板私聊：交给同事办时带的是账号表里的身份（权限/停用/积分都认得上）。"""
    async def _canon(oid: str, uni: str) -> str:
        return "ou_nova_boss" if uni == "on_boss" else oid
    monkeypatch.setattr(main, "_canonical_open_id", _canon)
    client.post("/webhook", json=_event("cli_sales", "om_u1", "出一份本月销售分析", chat_type="p2p",
                                        open_id="ou_aria_boss", union_id="on_boss"))
    assert wh["agg"][0][2] == "ou_nova_boss"


def test_webhook_disabled_detected_from_any_bot(wh, monkeypatch) -> None:
    """离职员工经绑定以外的机器人发消息：换算后照样认出已停用 → 不接。"""
    async def _canon(oid: str, uni: str) -> str:
        return "ou_nova_gone" if uni == "on_gone" else oid

    async def _status(oid: str) -> str:
        return "disabled" if oid == "ou_nova_gone" else "active"

    async def _reply(fc, chat_id, text, **k):
        return None
    monkeypatch.setattr(main, "_canonical_open_id", _canon)
    monkeypatch.setattr(main, "_feishu_account_status", _status)
    monkeypatch.setattr(main, "_send_reply", _reply)
    r = client.post("/webhook", json=_event("cli_client", "om_u2", "查下客户名单", chat_type="p2p",
                                            open_id="ou_iris_gone", union_id="on_gone"))
    assert r.json()["msg"] == "disabled account" and wh["agg"] == []


def test_aggregation_window_keyed_by_union_across_bots(wh) -> None:
    """同一个人续打：群里每个机器人各收一份（open_id 各不相同、union_id 相同）——窗口主人 Aria 收下，
    Iris 认得出这是同一个人开着的窗口、静默（原来按 open_id 认不出，会另起一次分诊、可能重答）。"""
    _open_window("oc_team", "sales", "on_a")
    r1 = client.post("/webhook", json=_event("cli_sales", "om_u3", "明天下午三点", open_id="ou_aria_a",
                                             union_id="on_a"))
    r2 = client.post("/webhook", json=_event("cli_client", "om_u3", "明天下午三点", open_id="ou_iris_a",
                                             union_id="on_a"))
    assert r1.json()["msg"] == r2.json()["msg"] == "aggregated to ongoing"
    assert wh["agg"] == [("oc_team", "sales", "ou_aria_a", "明天下午三点")] and wh["sender"] == ["on_a"]


async def test_record_union_id_on_bind_moves_union_to_new_account(monkeypatch) -> None:
    """认领绑定当场记 union_id；同一个人先后绑过两个账号时，union_id 只留在刚绑的这一行。"""
    conn = _CanonConn({})
    _patch_canon_db(monkeypatch, conn)
    await main._record_union_id("ou_nova_new", "on_p")
    ups = [(q, a) for q, a in conn.sql if q.startswith("UPDATE app_users SET feishu_union_id")]
    assert ups[0] == ("UPDATE app_users SET feishu_union_id='' WHERE feishu_union_id=$1 AND feishu_open_id<>$2",
                      ("on_p", "ou_nova_new"))
    assert ups[1] == ("UPDATE app_users SET feishu_union_id=$1 WHERE feishu_open_id=$2", ("on_p", "ou_nova_new"))


def test_bind_task_receives_union_id(wh) -> None:
    client.post("/webhook", json=_event("cli_nova", "om_b9", "绑定 ABC123", chat_type="p2p", open_id="ou_nova_p",
                                        union_id="on_p"))
    assert wh["bind"] == ["ou_nova_p"] and wh["bind_union"] == ["on_p"]


async def test_canonical_miss_cached_briefly(monkeypatch) -> None:
    """没认出来的只缓存 10 秒（回填/绑定后其它机器人很快认得出）；认出来的缓存 60 秒。"""
    conn = _CanonConn({})
    _patch_canon_db(monkeypatch, conn)
    await main._canonical_open_id("ou_iris_p", "on_p")
    ts, canon, found = main._feishu_canon_cache["ou_iris_p|on_p"]
    assert canon == "ou_iris_p" and found is False and main._FEISHU_CANON_MISS_TTL <= 10
