"""C11-5 隐私与保留（shared/omni_link）。

锁住：
- 删客户（个人信息删除请求·只老板 + 再验身）→ 业务视图里这位客户的断言（经地基的 forget）+ 本模块的渠道身份 / 负责人关系一起删；
- 删账号 → 他作为客户负责人的关系删掉、他点过的身份确认去掉署名（删除执行当场 + 每天补删循环）；
- 企业保留期（convo_retention_days）/ Argus 一键删除超保存期聊天 → 往来与对话抽出的事实按天删到截止日（出处 omni:chat:<日> /
  omni:fact:<日>）、渠道身份表里早于截止的删；地基不在时只清本模块自己的表、不碰缓存库；
- 单条业务记录删掉（询盘 / 预约 / 面谈 / 订单 / 流水）→ 以它为出处的断言一起删（带冒号结尾的前缀）；
- 电商买家的渠道身份按电商个人信息保存期清；
- 员工在业务全景里只看自己负责的客户（老板 / 经理看全部·读不到 = 空集从严）。
"""
from __future__ import annotations

import inspect
import time
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.tests.unit.test_c11_identity import FakeBV, bv  # noqa: F401 - 同一套地基替身

ROOT = Path(__file__).resolve().parents[3]


async def test_删客户_地基断言与本地身份负责人一起删(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma import omni_api
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 21, "confidence": 0.99}
    await m.observe(7, channel="whatsapp", uid="whatsapp:a", phone="60123456789")
    await m.add_owner(7, {"entity_id": 21}, 5, via="test")
    bv.answer = {"entity_id": 22, "confidence": 0.99}
    await m.observe(7, channel="line", uid="line:b")
    res = await omni_api.omni_forget_customer(21, {"enterprise_id": 7, "user_id": 1, "role": "boss", "account": "b@x"})
    assert res["ok"] is True and res["bizview"] == 1 and res["local"] == 2
    assert bv.forgets[-1] == (7, {"entity_id": 21, "source_ref_prefix": None, "by": "b@x"})
    left = await m.store().list_rows(7, m.STATUSES, 10)
    assert [r["entity_id"] for r in left] == [22] and await m.store().owners_of(7, 21) == set()
    route = next(r for r in omni_api.router.routes
                 if getattr(r, "path", "") == "/api/dashboard/omni/customers/{entity_id}/forget")
    from poc_pharma.dashboard_api import _boss_only_stepup
    assert route.dependant.dependencies[-1].call is _boss_only_stepup          # type: ignore[attr-defined]


async def test_删账号_负责人关系删掉_确认署名去掉_补删循环也会来(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.shared import account_lifecycle as al
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 5, "confidence": 0.7, "candidates": [{"entity_id": 5, "confidence": 0.7}]}
    await m.observe(7, channel="zalo", uid="zalo:u1", name="Nguyen")
    lid = (await m.pending_view(7))[0]["id"]
    await m.decide_link(7, lid, approve=True, entity_id=5, by_uid=41)
    await m.add_owner(7, {"entity_id": 5}, 41, via="test")
    await m.add_owner(7, {"entity_id": 5}, 42, via="test")
    assert await m.forget_user(41) == 2
    assert await m.store().owners_of(7, 5) == {42}
    assert (await m.store().get_id(7, lid))["decided_by"] is None
    assert "omni_link.forget_user(uid)" in inspect.getsource(al.execute_deletion)
    assert ("omni", "omni_link", "forget_user") in al._COMPENSATE_STEPS


async def test_企业保留期_按天删往来与事实_身份表早于截止的删(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 9, "confidence": 0.99}
    await m.observe(7, channel="telegram", uid="telegram:old")
    await m.observe(7, channel="telegram", uid="telegram:new")
    old = (await m.store().list_rows(7, m.STATUSES, 10))
    for r in old:
        if r["hints"]["channel_uid"] == (await m.hints_for(7, channel="telegram", uid="telegram:old"))["channel_uid"]:
            m._MEM.links[r["id"]]["last_seen"] = time.time() - 200 * 86400
    now = time.time()
    res = await m.purge_expired_for(7, 90, now=now)
    prefixes = [f[1]["source_ref_prefix"] for f in bv.forgets]
    cutoff_day = time.strftime("%Y%m%d", time.localtime(now - 91 * 86400))
    assert f"omni:chat:{cutoff_day}:" in prefixes and f"omni:fact:{cutoff_day}:" in prefixes
    today = time.strftime("%Y%m%d", time.localtime(now))
    assert not any(p.endswith(f"{today}:") for p in prefixes)                     # 截止日之后的不删
    assert all(p.startswith(("omni:chat:", "omni:fact:")) for p in prefixes)       # 业务事件（询盘 / 订单…）不按聊天保留期删
    assert res["links"] == 1 and len(await m.store().list_rows(7, m.STATUSES, 10)) == 1
    assert (await m.purge_expired_for(7, 0)) == {"days": 0, "bizview": 0, "links": 0}


async def test_地基不在_保留期只清本地表_不碰缓存库(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    import sys

    from poc_pharma import shared
    from poc_pharma.shared import omni_link as m
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", None)   # None＝导入直接报找不到（delitem 会把已合进来的真 bizview 重新导入）
    monkeypatch.delattr(shared, "bizview", raising=False)
    touched: list[str] = []

    async def _r() -> Any:
        touched.append("redis")
        raise RuntimeError("x")
    monkeypatch.setattr(m, "_redis", _r)
    res = await m.purge_expired_for(7, 30)
    assert res["bizview"] == 0 and touched == []


def test_保留期接线_对话保留期与Argus一键删除() -> None:
    from poc_pharma.db import conversation_store
    from poc_pharma.shared import argus_retention
    assert "omni_link.purge_expired_for(int(e[\"enterprise_id\"]), int(e[\"convo_retention_days\"]))" in \
        inspect.getsource(conversation_store.purge_expired)
    src = inspect.getsource(argus_retention._purge_chat_related)
    assert "omni_link.purge_expired_for(int(ent), days)" in src and "tenant.own_eid()" in src


def test_单条记录删掉_以它为出处的断言一起删() -> None:
    from poc_pharma.channels import ecom_api, recon_api
    from poc_pharma.shared import booking, face_meeting, inquiry_router
    checks = [(inquiry_router.remove, 'f"inquiry:{int(doc[\'id\'])}:"'),
              (booking.remove, 'f"booking:{int(doc[\'id\'])}:"'),
              (face_meeting.remove, 'f"meeting:{int(doc[\'id\'])}:"'),
              (ecom_api.ecom_delete, 'f"ecom:{int(oid)}:"'),
              (recon_api.recon_delete, 'f"recon:{int(txn_id)}:"')]
    for fn, needle in checks:
        assert needle in inspect.getsource(fn), fn.__name__


async def test_电商买家渠道身份按电商保存期清(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.shared import ecom_orders
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": None, "confidence": 0.0}
    await m.observe(7, channel="ecom", uid="taobao:小王", name="小王")
    await m.observe(7, channel="sms", uid="13812345678", phone="13812345678")
    for r in m._MEM.links.values():
        r["last_seen"] = time.time() - 120 * 86400
    assert await m.purge_channel_before("ecom", 90) == 1
    assert [r["channel"] for r in m._MEM.links.values()] == ["sms"]
    assert await m.purge_channel_before("ecom", 0) == 0
    assert 'omni_link.purge_channel_before("ecom", pii_keep_days())' in inspect.getsource(ecom_orders.pii_prune_loop)


async def test_员工只看自己负责的客户_老板经理看全部(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.shared import omni_link as m
    await m.add_owner(7, {"entity_id": 31}, 5, via="test")
    await m.add_owner(7, {"entity_id": 32}, 6, via="test")
    staff = {"user_id": 5, "role": "sales"}
    assert await m.visible_entities(7, {"user_id": 1, "role": "boss"}) is None
    assert await m.visible_entities(7, {"user_id": 2, "role": "manager"}) is None
    assert await m.visible_entities(7, staff) == {31}
    assert await m.visible_entities(7, {"role": "sales"}) == set()
    assert await m.can_see_entity(7, staff, 31) and not await m.can_see_entity(7, staff, 32)
    items = [{"entity_id": 31, "n": "a"}, {"entity_id": 32, "n": "b"}, {"entity_id": None}]
    assert await m.filter_visible(7, staff, items) == [{"entity_id": 31, "n": "a"}]
    assert len(await m.filter_visible(7, {"role": "boss"}, items)) == 3


async def test_一对一回信的同事记为负责人_群发短信不算(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.channels import email_api, sms_api
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 44, "confidence": 0.95}
    email_api._omni_sent(7, "me@co.com", "buyer@client.com", "您好", 5)
    sms_api._omni_sms(7, ["13812345678"], direction="out", template="通知", uid=6)
    await m.drain()
    assert await m.store().owners_of(7, 44) == {5}


async def test_员工看不到别人的聊天原文_时间线里根本没有原文(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.shared import omni_link as m
    said = "这是客户的原话，不能进时间线"
    await m.interaction(7, channel="telegram", uid="telegram:z", text=said, chars=len(said))
    await m.customer_interaction(7, customer_id="C1", channel="wecom_external", text=said)
    assert bv.records and said not in repr(bv.records)
