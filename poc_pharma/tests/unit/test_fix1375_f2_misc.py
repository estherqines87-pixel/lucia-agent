# ruff: noqa: N802, N806
"""小项：金额占位时同条记录的原话 / 备注一并去掉· 个人接入令牌默认 90 天·没有企业号的账号在多租户下一律拒。"""
from __future__ import annotations

import json
from typing import Any

import pytest

from poc_pharma import bizview_api as api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import omni_link
from poc_pharma.tests.unit._stable import stable

EID = 9
MEMBERS = [
    {"user_id": 1, "account": "boss@x.test", "name": "王总", "display_name": "", "role": "boss"},
    {"user_id": 5, "account": "li@x.test", "name": "小李", "display_name": "", "role": "sales"},
]
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
LI = {"user_id": 5, "enterprise_id": EID, "role": "sales", "name": "小李"}


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import biz_store, compute_guard, field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    for k in ("FF_BIZVIEW", "FF_BIZVIEW_STAFF_MONEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OMNI_STORE", "memory")
    omni_link._MEM.__init__()
    store = bv.use_memory()
    biz_store.use_memory()

    async def _names() -> set[str] | None:
        return {"管制品A"}
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)

    async def _members(eid: int) -> list[dict[str, Any]]:
        return [dict(x) for x in MEMBERS]
    monkeypatch.setattr(bo, "load_members", _members)
    bo.reset_cache()
    yield store
    bv.use_postgres()
    biz_store.use_postgres()
    omni_link._MEM.__init__()
    bo.reset_cache()
    field_crypto._reset_for_test()


async def _rec(**kw: Any) -> int:
    a = await bv.record_assertion(EID, **kw)
    assert a is not None
    return int(bv._store.state.assertions[a]["entity_id"])


async def test_金额占位了_同条记录的原话和备注也不出(mem: Any) -> None:
    k = {"lucia_id": "C2", "name": "健安商贸有限公司"}
    c2 = await _rec(source="erp:kingdee", source_ref="k2", entity_kind="customer", entity_key=k, field="receivable",
                    value="4321", evidence={"note": "期末应收 4321 元，账期 60 天", "doc_kind": "对账单"})
    await _rec(source="chat:whatsapp", source_ref="w1", entity_kind="customer", entity_key={"entity_id": c2},
               field="total_amount", value="50000", evidence={"quote": "这单总价 50000 元，单价 12.5 元一盒对吧"}, tainted=True)
    await _rec(source="lucia", source_ref="n1", entity_kind="customer", entity_key=k, field="tier", value="A",
               evidence={"note": "老客户，回访过"})
    await omni_link.store().add_owner(EID, c2, 5, "interaction")          # 小李只是接待过（看得到客户、不是负责人）
    assert await bv.can_see(EID, LI, c2) and not await bv.money_can_see(EID, LI, c2)
    r = await api.bizview_entity(c2, legal_entity="", user=LI)
    assert r["money_scope"] == "none"
    blob = stable(r)
    for v in ("4321", "50000", "12.5"):
        assert v not in blob, f"原话 / 备注里的金额漏了：{v}"
    by = {e["field"]: e for e in r["timeline"]}
    assert by["receivable"]["value"] == bv.BIZ_ONLY and by["receivable"]["evidence"] == {"doc_kind": "对账单"}
    assert by["total_amount"]["evidence"] == {}
    assert by["tier"]["evidence"] == {"note": "老客户，回访过"}, "不是钱的字段，备注照旧"
    t = await api.lookup_for(LI, "健安", "customer", 90)                   # 同事工具那个出口
    tb = stable(t)
    for v in ("4321", "50000", "12.5"):
        assert v not in tb
    # 老板照旧看得到全部（含原话）；负责人看自己客户的白名单金额时原话也在
    full = json.dumps(await api.bizview_entity(c2, legal_entity="", user=BOSS), ensure_ascii=False)
    assert "期末应收 4321 元" in full and "这单总价 50000 元" in full
    await bv.set_owner(EID, c2, 5, by_uid=1)
    mine = await api.bizview_entity(c2, legal_entity="", user=LI)
    assert mine["money_scope"] == "own" and "期末应收 4321 元" in json.dumps(mine, ensure_ascii=False)


def test_占位时只去原话与备注_别的凭证信息留着() -> None:
    ev = {"field": "receivable", "class": "money", "value": "1", "evidence": {"quote": "q", "note": "n", "doc_kind": "对账单"}}
    out = bv.strip_events([ev, {"field": "cost", "class": "text", "value": "9", "evidence": {"note": "成本 9"}},
                           {"field": "status", "class": "status", "value": "已验收", "evidence": {"quote": "已验收"}}])
    assert out[0]["evidence"] == {"doc_kind": "对账单"} and out[1]["evidence"] == {} and out[1]["value"] == bv.BIZ_ONLY
    assert out[2]["evidence"] == {"quote": "已验收"}
    own = bv.strip_events([ev], own=True)
    assert own[0]["evidence"]["note"] == "n" and own[0]["value"] == "1"


# ── 个人接入令牌 ──────────────────────────────────────────────────────────
@pytest.fixture
def tokens(monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma.shared import mcp_tokens as mt
    st = mt.MemBackend()
    monkeypatch.setattr(mt, "_backend", st)
    monkeypatch.setattr(mt, "usable_here", lambda eid: "")

    async def _noop(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(mt, "_argus", _noop)
    return st


async def test_个人接入令牌不传到期天数_默认90天_没有永不过期(tokens: Any) -> None:
    from datetime import UTC, datetime, timedelta

    from poc_pharma.shared import mcp_tokens as mt
    user = {"user_id": 5, "enterprise_id": EID, "role": "sales", "name": "小李"}
    assert mt.DEFAULT_DAYS == 90 and mt.MAX_DAYS == 365
    now = datetime.now(UTC)
    for i, days in enumerate((None, "", 0)):                           # 不传 / 传空 / 传 0 → 90 天
        it = (await mt.create(user, name=f"t{i}", expires_days=days))["item"]
        exp = datetime.fromisoformat(it["expires_at"])
        assert timedelta(days=89, hours=23) < exp - now < timedelta(days=90, hours=1), days
    it = (await mt.create(user, name="一年", expires_days=365))["item"]
    assert timedelta(days=364, hours=23) < datetime.fromisoformat(it["expires_at"]) - now < timedelta(days=365, hours=1)
    for bad in (366, 100000, -1, "abc"):
        with pytest.raises(mt.TokenError):
            await mt.create(user, name="x", expires_days=bad)
    rows = await mt._backend.by_user(EID, 5)
    assert rows and all(r.get("expires_at") is not None for r in rows), "库里没有不会过期的令牌"
    # 界面写的也是 90 天（两边同一个数）
    from pathlib import Path
    ui = (Path(__file__).resolve().parents[3] / "frontend/src/McpTokens.tsx").read_text(encoding="utf-8")
    assert "mcpApi.create(name.trim(), 90)" in ui and "令牌 90 天后自动过期" in ui


# ── 没有企业号的账号，多租户下一律拒（单租户不变）────────────────────────────────
def _multi(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    if on:
        monkeypatch.setenv("FF_MULTI_TENANT", "1")
        monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    else:
        monkeypatch.delenv("FF_MULTI_TENANT", raising=False)


async def _worklog_two_enterprises(monkeypatch: pytest.MonkeyPatch) -> Any:
    from datetime import UTC, datetime, timedelta

    from poc_pharma.shared import ai_worklog as w
    monkeypatch.setattr(w, "enabled", lambda: True)
    be = w.MemBackend()
    monkeypatch.setattr(w, "_backend", be)
    now = datetime.now(UTC)
    for eid, text in ((1, "甲企业：给 华康贸易 发了催收邮件"), (2, "乙企业：把 健安商贸 的跟进写回 CRM")):
        await be.insert({"enterprise_id": eid, "action_key": "dunning_auto_send", "category": "outbound", "level": "mid",
                         "actor": "atlas", "actor_uid": None, "owner_uid": 5, "summary": text, "why": "", "basis": "",
                         "ok": True, "result": "", "undo_kind": "x", "undo_args": "", "undo_status": "open",
                         "undo_until": now + timedelta(hours=1), "created_at": now})
    return w


async def test_AI工作日志_多租户下没有企业号的账号什么也看不到也撤不了(monkeypatch: pytest.MonkeyPatch) -> None:
    _multi(monkeypatch, True)
    w = await _worklog_two_enterprises(monkeypatch)
    mine = await w.list_for({"user_id": 11, "enterprise_id": 1, "role": "boss"})
    assert [r["summary"] for r in mine] == ["甲企业：给 华康贸易 发了催收邮件"]
    for role in ("boss", "manager", "sales"):
        orphan = {"user_id": 99, "enterprise_id": None, "role": role}
        assert await w.list_for(orphan) == []
        for lid in (1, 2):
            with pytest.raises(w.WorklogError) as ei:
                await w.undo(orphan, lid)
            assert ei.value.status == 404 and ei.value.key == "no_entry"
    assert all(r["undo_status"] == "open" for r in w._backend.rows.values()), "一条都没被占用 / 撤销"


async def test_AI工作日志_单租户没有企业号照旧看得到本库的(monkeypatch: pytest.MonkeyPatch) -> None:
    _multi(monkeypatch, False)
    w = await _worklog_two_enterprises(monkeypatch)
    assert len(await w.list_for({"user_id": 99, "enterprise_id": None, "role": "boss"})) == 2


def test_成员表的企业条件_多租户不带企业号为空(monkeypatch: pytest.MonkeyPatch) -> None:
    import inspect
    _multi(monkeypatch, True)
    assert bo._ent_cond() == "enterprise_id=$1" and "IS NULL" not in bo._ent_cond()
    _multi(monkeypatch, False)
    assert bo._ent_cond() == "(enterprise_id=$1 OR enterprise_id IS NULL)"
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "7")           # 钉了本机企业 = 单租户（客户机）
    assert bo._ent_cond() == "(enterprise_id=$1 OR enterprise_id IS NULL)"
    src = inspect.getsource(bo.load_members)
    assert "_ent_cond()" in src and "OR enterprise_id IS NULL" not in src.split('"""')[2]


async def test_成员表_多租户下没有企业号的账号不进别家的名单(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    from poc_pharma.db import db_client
    rows = [{"user_id": 1, "account": "a@x", "name": "甲总", "display_name": "", "role": "boss", "enterprise_id": 1},
            {"user_id": 9, "account": "o@x", "name": "游离账号", "display_name": "", "role": "sales", "enterprise_id": None}]
    seen: list[str] = []

    class _Conn:
        async def fetch(self, sql: str, eid: int) -> list[dict[str, Any]]:
            seen.append(sql)
            null_ok = "enterprise_id IS NULL" in sql
            return [r for r in rows if r["enterprise_id"] == eid or (null_ok and r["enterprise_id"] is None)]

    @asynccontextmanager
    async def _gc() -> Any:
        yield _Conn()
    monkeypatch.setattr(db_client, "get_connection", _gc)
    _multi(monkeypatch, True)
    assert [m["user_id"] for m in await bo.load_members(1)] == [1]
    _multi(monkeypatch, False)
    assert [m["user_id"] for m in await bo.load_members(1)] == [1, 9]


def test_算不算这家企业的人_多租户必须有企业号且相等(monkeypatch: pytest.MonkeyPatch) -> None:
    _multi(monkeypatch, True)
    assert bv.member_of(3, 3) is True
    assert bv.member_of(None, 3) is False and bv.member_of(3, 0) is False and bv.member_of(None, 0) is False
    assert bv.member_of(4, 3) is False
    _multi(monkeypatch, False)                                   # 单租户：与原来的判定一字不差
    for acct, eid in ((None, 3), (3, 3), (3, 0), (None, 0), (4, 3)):
        old = acct is None or int(acct) == int(eid or 0) or not eid
        assert bv.member_of(acct, eid) is old, (acct, eid)


async def _fake_users(monkeypatch: pytest.MonkeyPatch, table: dict[int, dict[str, Any]]) -> None:
    from contextlib import asynccontextmanager

    from poc_pharma.db import db_client

    class _Conn:
        async def fetchrow(self, sql: str, uid: int) -> dict[str, Any] | None:
            return table.get(int(uid))

    @asynccontextmanager
    async def _gc() -> Any:
        yield _Conn()
    monkeypatch.setattr(db_client, "get_connection", _gc)


async def test_业务全景_没有企业号的老板在多租户下不是任何一家的老板(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _fake_users(monkeypatch, {1: {"role": "boss", "status": "active", "enterprise_id": EID},
                                    99: {"role": "boss", "status": "active", "enterprise_id": None}})
    _multi(monkeypatch, True)
    assert await bv._is_boss(EID, 1) is True
    assert await bv._is_boss(EID, 99) is False and await bv._is_boss(0, 99) is False and await bv._is_boss(0, 1) is False
    with pytest.raises(PermissionError):
        await bv.add_company_rule(EID, {"type": "authority", "field": "status", "prefer": ["doc"]}, by_uid=99)
    _multi(monkeypatch, False)
    assert await bv._is_boss(EID, 99) is True and await bv._is_boss(0, 1) is True      # 单租户照旧


async def test_指定负责人_多租户下不能指给没有企业号的账号_停用的也不行(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException
    c1 = await _rec(source="lucia", source_ref="c1", entity_kind="customer",
                    entity_key={"lucia_id": "C1", "name": "华康贸易有限公司"}, field="tier", value="A")
    await _fake_users(monkeypatch, {5: {"enterprise_id": EID, "status": "active"},
                                    6: {"enterprise_id": EID, "status": "disabled"},
                                    7: {"enterprise_id": 12, "status": "active"},
                                    99: {"enterprise_id": None, "status": "active"}})

    async def _set(uid: int) -> Any:
        return await api.bizview_owner(c1, api.BizviewOwnerBody(owner_uid=uid), user=BOSS)
    _multi(monkeypatch, True)
    for uid in (99, 7, 6, 12345):
        with pytest.raises(HTTPException) as ei:
            await _set(uid)
        assert ei.value.status_code == 404, uid
    assert (await _set(5))["ok"] and bv._store.state.entities[c1]["owner_uid"] == 5
    _multi(monkeypatch, False)
    assert (await _set(99))["ok"], "单租户：没有企业号的老账号照旧可以指定"
    with pytest.raises(HTTPException):
        await _set(7)
    with pytest.raises(HTTPException):
        await _set(6)
