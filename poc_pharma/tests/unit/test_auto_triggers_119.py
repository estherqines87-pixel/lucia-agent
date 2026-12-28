# ruff: noqa: N802
"""条件触发自动做事：确定性查库不带价格 / 冷却期只处理一次 / 以设规则的人身份交同事（显示不了确认卡）/积分与每日上限 / 设
规则的人停用即暂停。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest

from poc_pharma.shared import auto_triggers as at
from poc_pharma.shared import biz_store

BOSS = {"user_id": 1, "enterprise_id": 7, "role": "boss", "open_id": ""}
MGR = {"user_id": 2, "enterprise_id": 7, "role": "manager", "open_id": ""}
SALES = {"user_id": 5, "enterprise_id": 7, "role": "sales", "open_id": ""}


class _Conn:
    def __init__(self, rows):
        self.rows, self.sql, self.args = rows, [], []

    async def fetch(self, sql, *args):
        self.sql.append(sql)
        self.args.append(args)
        return self.rows


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    biz_store.use_memory()
    at._LOCAL.clear()
    sent: list[tuple] = []

    async def _notify(text, from_agent="team", eid=None, **kw):
        sent.append((text, kw.get("to_uid")))
        return True
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)

    async def _creator(eid, uid):
        return {**{1: BOSS, 2: MGR}.get(uid, SALES), "account": "x", "name": "x"} if uid in (1, 2) else None
    monkeypatch.setattr(at, "_creator", _creator)

    async def _quota(eid):
        return True
    monkeypatch.setattr(at, "_quota_ok", _quota)
    monkeypatch.delenv("FF_AUTO_TRIGGERS", raising=False)
    yield sent
    biz_store.use_postgres()


def _db(monkeypatch, rows):
    conn = _Conn(rows)

    @asynccontextmanager
    async def _gc():
        yield conn
    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _gc)
    return conn


def test_规范化_条件动作都是固定几种() -> None:
    r = at.normalize({"name": "老客户回访", "condition": "customer_no_order_days", "days": 9999})
    assert r["days"] == 365 and r["action"] == "notify"
    with pytest.raises(at.TriggerError):
        at.normalize({"name": "x", "condition": "run_sql"})
    with pytest.raises(at.TriggerError):
        at.normalize({"name": "x", "condition": "inventory_below", "action": "ask_agent", "agent": "client"})
    with pytest.raises(at.TriggerError):
        at.normalize({"name": "x", "condition": "inventory_below", "action": "ask_agent", "agent": "concierge",
                      "instruction": "补货"})


async def test_只老板经理能建() -> None:
    with pytest.raises(at.TriggerError):
        await at.create(SALES, {"name": "x", "condition": "inventory_below"})
    r = await at.create(MGR, {"name": "缺货提醒", "condition": "inventory_below", "threshold": 20})
    assert r["status"] == "active" and r["owner_uid"] == 2
    assert [x["id"] for x in await at.list_for(MGR)] == [r["id"]]


async def test_价格红线_库存条件只取名字和库存_不碰价格_多租户按企业过滤(monkeypatch) -> None:
    conn = _db(monkeypatch, [{"product_id": "P1", "product_name": "某处方药", "stock": 3}])
    hits = await at.evaluate(7, {"condition": "inventory_below", "threshold": 10})
    assert hits == [{"key": "p:P1", "label": "某处方药（库存 3）"}]
    assert "price" not in conn.sql[0].lower() and "¥" not in hits[0]["label"]
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    await at.evaluate(7, {"condition": "inventory_below", "threshold": 10})
    assert "p.enterprise_id = $2" in conn.sql[-1] and conn.args[-1] == (10, 7)
    await at.evaluate(None, {"condition": "customer_no_order_days", "days": 30})
    assert "AND FALSE" in conn.sql[-1]                      # 多租户认不出企业 → 一行都不读


async def test_通知动作_冷却期内同一个只处理一次(monkeypatch, _env) -> None:
    _db(monkeypatch, [{"customer_id": "C1", "customer_name": "华康连锁",
                       "last_at": datetime.now(UTC) - timedelta(days=40)}])
    r = await at.create(BOSS, {"name": "老客户回访", "condition": "customer_no_order_days", "days": 30})
    doc = await biz_store.store().get(at.KIND, 7, r["id"])
    res = await at.run_rule(doc)
    assert res["fresh"] == 1 and any("华康连锁（40 天没下单）" in t and uid == 1 for t, uid in _env)
    _env.clear()
    res2 = await at.run_rule(await biz_store.store().get(at.KIND, 7, r["id"]))
    assert res2["fresh"] == 0 and not _env
    doc = await biz_store.store().get(at.KIND, 7, r["id"])
    assert doc["due_at"] > datetime.now(UTC) + timedelta(hours=5)


async def test_交给同事_以设规则的人身份_显示不了确认卡_积分不够不派(monkeypatch, _env) -> None:
    _db(monkeypatch, [{"product_id": "P2", "product_name": "维C泡腾片", "stock": 2}])
    from poc_pharma import dashboard_api as d
    from poc_pharma import sys_actions_api as sa
    seen: dict = {}

    async def _cards(chat_id, ok):
        seen["cards"] = (chat_id, ok)
    monkeypatch.setattr(sa, "note_client_cards", _cards)

    async def _run(url, text, operator, chat_id, content=None, web_uid="", plan_only=False):
        seen.update(url=url, text=text, chat=chat_id, uid=web_uid)
        return {"ok": True, "reply": "已建补货提醒"}
    monkeypatch.setattr(d, "_run_task", _run)

    async def _ok(user):
        return True
    monkeypatch.setattr(d, "_points_ok", _ok)
    from poc_pharma.shared import bg_quota

    async def _bg(task=""):
        return True
    monkeypatch.setattr(bg_quota, "background_allowed", _bg)
    r = await at.create(MGR, {"name": "缺货", "condition": "inventory_below", "threshold": 10, "action": "ask_agent",
                              "agent": "cockpit", "instruction": "看看要不要补货"})
    res = await at.run_rule(await biz_store.store().get(at.KIND, 7, r["id"]))
    assert seen["chat"] == f"dash:7:2:sys:trg{r['id']}" and seen["uid"] == "2" and seen["cards"] == (seen["chat"], False)
    assert "维C泡腾片（库存 2）" in seen["text"] and "看看要不要补货" in seen["text"]
    assert "已交给 Atlas" in res["result"] and any("已建补货提醒" in t for t, _ in _env)

    async def _no(user):
        return False
    monkeypatch.setattr(d, "_points_ok", _no)
    seen.clear()
    _db(monkeypatch, [{"product_id": "P3", "product_name": "另一款", "stock": 1}])
    res = await at.run_rule(await biz_store.store().get(at.KIND, 7, r["id"]))
    assert "积分不足" in res["result"] and "text" not in seen


async def test_设规则的人停用_规则暂停_开关关了不跑(monkeypatch, _env) -> None:
    _db(monkeypatch, [])
    r = await at.create(BOSS, {"name": "x", "condition": "inventory_below"})
    did = await biz_store.store().insert(at.KIND, 7, {**(await biz_store.store().get(at.KIND, 7, r["id"]))["data"]},
                                         status="active", owner_uid=99, due_at=datetime.now(UTC))
    await at.run_rule(await biz_store.store().get(at.KIND, 7, did))
    assert (await biz_store.store().get(at.KIND, 7, did))["status"] == "paused"
    monkeypatch.setenv("FF_AUTO_TRIGGERS", "0")
    assert (await at.run_rule(await biz_store.store().get(at.KIND, 7, r["id"])))["skipped"] == "off"


async def test_到点才跑_run_due(monkeypatch) -> None:
    _db(monkeypatch, [])
    r = await at.create(BOSS, {"name": "x", "condition": "inventory_below"})
    assert await at.run_due() == 1 and await at.run_due() == 0
    await at.set_status(BOSS, r["id"], "paused")
    assert (await biz_store.store().get(at.KIND, 7, r["id"]))["due_at"] is None
