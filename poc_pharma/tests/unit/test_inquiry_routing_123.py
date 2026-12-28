# ruff: noqa: N802
"""询盘自动评级和分配：打分有原因 / 按规则派 / 轮流派 / 提醒一次再报老板 / 联系方式只给该看的人。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import inquiry_router as ir

BOSS = {"user_id": 1, "enterprise_id": 7, "role": "boss"}
LI = {"user_id": 5, "enterprise_id": 7, "role": "sales"}
WANG = {"user_id": 6, "enterprise_id": 7, "role": "sales"}
MEMBERS = {1: {"user_id": 1, "name": "王总", "role": "boss", "status": "active"},
           5: {"user_id": 5, "name": "小李", "role": "sales", "status": "active"},
           6: {"user_id": 6, "name": "小王", "role": "sales", "status": "active"}}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    biz_store.use_memory()
    sent: list[tuple] = []

    async def _notify(text, from_agent="team", eid=None, **kw):
        sent.append((text, kw.get("to_uid"), kw.get("audience")))
        return True
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)

    async def _members(eid):
        return dict(MEMBERS)
    monkeypatch.setattr(ir, "_members", _members)
    monkeypatch.delenv("FF_INQUIRY_ROUTING", raising=False)
    yield sent
    biz_store.use_postgres()


def test_打分_每一分都有原因_广告扣分() -> None:
    pts, why = ir.score("我们连锁门店想长期采购 500 箱，麻烦尽快报价", contact="13812345678")
    assert pts >= 70 and any("批量" in w for w in why) and any("电话" in w for w in why)
    low, why2 = ir.score("测试一下", contact="")
    assert low < 40 and any("测试" in w for w in why2)
    assert ir.grade_of(pts, ir.DEFAULT_CFG) == "A" and ir.grade_of(low, ir.DEFAULT_CFG) == "C"
    assert ir.mask("13812345678") == "138****78" and "***@" in ir.mask("li@example.com")


async def test_按规则派_轮流派_都没配不派_A级提醒老板(_env) -> None:
    await ir.save_cfg(BOSS, {"rules": [{"keywords": ["吉隆坡"], "assignee_uid": 6}], "pool": [5, 6]})
    a = await ir.ingest(7, text="吉隆坡的门店想采购一批", contact="0123456789")
    doc = await biz_store.store().get(ir.KIND, 7, a)
    assert doc["owner_uid"] == 6 and doc["status"] == "assigned" and doc["due_at"] is not None
    assert any(uid == 6 and "新询盘" in t for t, uid, _ in _env)
    b = await ir.ingest(7, text="想了解一下产品", contact="")
    c = await ir.ingest(7, text="还想了解别的", contact="")
    owners = [(await biz_store.store().get(ir.KIND, 7, x))["owner_uid"] for x in (b, c)]
    assert owners == [5, 6]                                    # 轮流名单按顺序轮
    await ir.save_cfg(BOSS, {"rules": [], "pool": []})
    _env.clear()
    d = await ir.ingest(7, text="公司要长期大量采购，尽快报价 100 箱", contact="13812345678")
    doc = await biz_store.store().get(ir.KIND, 7, d)
    assert doc["owner_uid"] is None and doc["status"] == "new"
    assert any(aud == "boss" and "A 级询盘还没分配" in t for t, _u, aud in _env)


async def test_规则里的人必须是本公司在岗账号_只老板能改() -> None:
    with pytest.raises(ir.InquiryError):
        await ir.save_cfg(BOSS, {"rules": [{"keywords": ["x"], "assignee_uid": 99}]})


async def test_联系方式只给被派的人和老板经理看(_env) -> None:
    await ir.save_cfg(BOSS, {"pool": [5]})
    did = await ir.ingest(7, text="想采购", contact="13812345678")
    mine = await ir.list_for(LI)
    assert mine[0]["contact"] == "13812345678" and mine[0]["mine"]
    assert await ir.list_for(WANG) == []                      # 没派给他：看不到这条
    boss = await ir.list_for(BOSS)
    assert boss[0]["contact"] == "13812345678" and boss[0]["assignee"] == "小李"
    with pytest.raises(ir.InquiryError):
        await ir.set_status(WANG, did, "contacted")
    await ir.set_status(LI, did, "contacted")
    assert (await biz_store.store().get(ir.KIND, 7, did))["due_at"] is None
    with pytest.raises(ir.InquiryError):
        await ir.assign(LI, did, 6)                           # 员工不能改派
    await ir.assign(BOSS, did, 6)
    assert any(uid == 6 and "派给你一条询盘" in t for t, uid, _ in _env)


async def test_到点没跟进_提醒一次再报老板_之后不催(_env) -> None:
    await ir.save_cfg(BOSS, {"pool": [5]})
    did = await ir.ingest(7, text="想采购", contact="x")
    biz_store.store().rows[did]["due_at"] = datetime.now(UTC) - timedelta(minutes=1)
    _env.clear()
    assert await ir.remind_due() == 1 and _env[-1][1] == 5
    biz_store.store().rows[did]["due_at"] = datetime.now(UTC) - timedelta(minutes=1)
    assert await ir.remind_due() == 1 and _env[-1][2] == "boss"
    assert await ir.remind_due() == 0


async def test_开关关了不记_多租户认不出企业不记(monkeypatch) -> None:
    monkeypatch.setenv("FF_INQUIRY_ROUTING", "0")
    assert await ir.ingest(7, text="想采购", contact="x") is None
    monkeypatch.delenv("FF_INQUIRY_ROUTING")
    from poc_pharma.shared import tenant

    async def _multi():
        return True
    monkeypatch.setattr(tenant, "is_multi_tenant", _multi)
    assert await ir.ingest(None, text="想采购", contact="x") is None


async def test_对外线索落地时顺手交给询盘分配_不拖慢(monkeypatch) -> None:
    from poc_pharma.agents.concierge import lead_bridge
    seen = {}
    monkeypatch.setattr(ir, "ingest_nowait", lambda **kw: seen.update(kw))

    async def _no():
        return False
    monkeypatch.setattr(lead_bridge, "feishu_ready", _no)

    async def _dur(*a, **k):
        return True
    import poc_pharma.shared.observability as ob
    monkeypatch.setattr(ob, "log_decision_durable", _dur)

    async def _push(*a, **k):
        return True
    monkeypatch.setattr(lead_bridge, "_push_center", _push)
    assert await lead_bridge.record_external_lead("bulk", "想采购 500 箱", "s1", contact="13812345678") is True
    assert seen == {"text": "想采购 500 箱", "contact": "13812345678", "source": "bulk", "category": "bulk", "notify": True}


async def test_手动录入_同样打分分配() -> None:
    await ir.save_cfg(BOSS, {"pool": [6]})
    did = await ir.manual(LI, {"text": "客户电话里说要报价", "contact": "13812345678", "company": "华康连锁"})
    doc = await biz_store.store().get(ir.KIND, 7, did)
    assert doc["data"]["source"] == "manual" and doc["owner_uid"] == 6 and doc["data"]["created_by"] == 5
    assert doc["data"]["contact_enc"] != "13812345678" or doc["data"]["contact_enc"].startswith("plain:")
    with pytest.raises(ir.InquiryError):
        await ir.manual(LI, {"text": " "})
