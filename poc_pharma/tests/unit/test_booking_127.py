# ruff: noqa: N802
"""客服帮客户预约：没设好 Ann 拿不到工具（逐字节同原来）/ 营业时间与名额 / 防刷 / 通知与日历（替身）/不出价格 / 工具白名
单。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import booking as bk

REAL_RATE = bk._rate_ok
BOSS = {"user_id": 1, "enterprise_id": 7, "role": "boss"}
LI = {"user_id": 5, "enterprise_id": 7, "role": "sales"}
OPS = {"user_id": 6, "enterprise_id": 7, "role": "ops"}
MEMBERS = [{"user_id": 1, "role": "boss", "status": "active", "feishu_open_id": "ou_boss"},
           {"user_id": 5, "role": "sales", "status": "active", "feishu_open_id": ""}]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    biz_store.use_memory()
    bk._CACHE.clear()
    sent: list[tuple] = []

    async def _notify(text, from_agent="team", eid=None, **kw):
        sent.append((text, kw.get("to_uid"), kw.get("audience")))
        return True
    import poc_pharma.shared.secretary_outbox as so
    monkeypatch.setattr(so, "notify_secretary", _notify)
    from poc_pharma.shared import webauth

    async def _members(eid):
        return list(MEMBERS)
    monkeypatch.setattr(webauth, "list_enterprise_members", _members)

    async def _rate(session_id):
        return True
    monkeypatch.setattr(bk, "_rate_ok", _rate)
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Kuala_Lumpur")
    monkeypatch.delenv("FF_BOOKING", raising=False)
    yield sent
    biz_store.use_postgres()


def _next_weekday_local(hour: int, days: int = 2) -> str:
    from poc_pharma.shared import clock
    d = datetime.now(clock.tz()) + timedelta(days=days)
    while d.isoweekday() > 5:
        d += timedelta(days=1)
    return d.strftime(f"%Y-%m-%d {hour:02d}:00")


async def _setup(**kw) -> None:
    await bk.save_cfg(BOSS, {"enabled": True, "kinds": [{"key": "visit", "label": "上门拜访", "minutes": 60, "capacity": 1}],
                             "weekdays": [1, 2, 3, 4, 5], "start": "09:00", "end": "18:00", "days_ahead": 14,
                             "notify": [5], **kw})


async def test_没设好_Ann拿到的工具清单与原来同一个对象() -> None:
    from poc_pharma.agents.concierge import agent as ca

    async def _eid():
        return 7
    import poc_pharma.agents.concierge.agent as mod
    mod_eid = mod._booking_eid
    mod._booking_eid = _eid
    try:
        assert await ca.external_tools() is ca.CONCIERGE_TOOLS
        await _setup()
        tools = await ca.external_tools()
        assert [t["name"] for t in tools[-2:]] == ["list_booking_slots", "book_appointment"]
        await bk.save_cfg(BOSS, {"enabled": False})
        assert await ca.external_tools() is ca.CONCIERGE_TOOLS
    finally:
        mod._booking_eid = mod_eid


async def test_约下来_名额满了_营业时间外_太远_没联系方式(_env) -> None:
    await _setup()
    when = _next_weekday_local(15)
    r = await bk.book(7, kind_key="上门拜访", when=when, name="王经理", contact="13812345678", note="想看样品")
    assert r["ok"] and r["when"] == when
    assert any(uid == 5 and "新预约" in t and "138****78" in t for t, uid, _a in _env)
    r2 = await bk.book(7, kind_key="visit", when=when, name="李", contact="13900001111")
    assert not r2["ok"] and "约满" in r2["note"]
    assert "营业时间" in (await bk.book(7, kind_key="visit", when=_next_weekday_local(20), contact="13900001111"))["note"]
    far = (datetime.now(UTC) + timedelta(days=40)).astimezone(bk._tz()).strftime("%Y-%m-%d 10:00")
    assert not (await bk.book(7, kind_key="visit", when=far, contact="13900001111"))["ok"]
    assert "电话或邮箱" in (await bk.book(7, kind_key="visit", when=_next_weekday_local(11), contact="微信"))["note"]
    assert "格式" in (await bk.book(7, kind_key="visit", when="明天下午", contact="13900001111"))["note"]
    free = await bk.free_slots(7, "visit", when[:10])
    assert "15:00" not in free["free"] and "14:00" in free["free"]


async def test_防刷_同一会话每天两次(monkeypatch) -> None:
    await _setup()

    class _R:
        def __init__(self):
            self.n = {}

        async def incr(self, k):
            self.n[k] = self.n.get(k, 0) + 1
            return self.n[k]

        async def expire(self, k, t):
            return True
    r = _R()
    from poc_pharma.shared import webauth

    async def _gr():
        return r
    monkeypatch.setattr(webauth, "_get_redis", _gr)
    monkeypatch.setattr(bk, "_rate_ok", REAL_RATE)
    for h, ok in ((10, True), (11, True), (13, False)):
        res = await bk.book(7, kind_key="visit", when=_next_weekday_local(h), contact="13812345678", session_id="s1")
        assert res["ok"] is ok, (h, res)


async def test_飞书日程_只调日历基础接口_失败不影响预约(monkeypatch) -> None:
    await _setup(calendar=True, notify=[1])
    monkeypatch.setenv("FEISHU_APP_ID", "cli_x")
    seen = {}
    from poc_pharma.feishu import calendar as cal

    async def _create(self, title, start_time, end_time, attendees=None, location=""):
        seen.update(title=title, attendees=attendees)
        return {"event_id": "evt_1"}
    monkeypatch.setattr(cal.FeishuCalendar, "create_event", _create)
    r = await bk.book(7, kind_key="visit", when=_next_weekday_local(10), name="王经理", contact="13812345678")
    assert r["ok"] and seen["attendees"] == ["ou_boss"] and "上门拜访" in seen["title"]

    async def _boom(self, *a, **k):
        raise RuntimeError("日历权限未开通")
    monkeypatch.setattr(cal.FeishuCalendar, "create_event", _boom)
    r2 = await bk.book(7, kind_key="visit", when=_next_weekday_local(11), name="李", contact="13900001111")
    assert r2["ok"]


async def test_员工侧_谁能看_改状态_开始前提醒(_env) -> None:
    await _setup()
    await bk.book(7, kind_key="visit", when=_next_weekday_local(10), contact="13812345678")
    assert len(await bk.list_for(LI)) == 1 and (await bk.list_for(LI))[0]["contact"] == "13812345678"
    assert await bk.list_for(OPS) == []                      # 不在通知名单、不是老板经理
    rid = (await bk.list_for(BOSS))[0]["id"]
    with pytest.raises(bk.BookingError):
        await bk.set_status(OPS, rid, "cancelled")
    biz_store.store().rows[rid]["due_at"] = datetime.now(UTC) - timedelta(minutes=1)
    _env.clear()
    assert await bk.remind_due() == 1 and any("一小时后有预约" in t for t, _u, _a in _env)
    await bk.set_status(LI, rid, "done")
    with pytest.raises(bk.BookingError):
        await bk.save_cfg(LI, {"enabled": True})              # 设置只老板经理


async def test_价格红线_预约结果不带价格_需求里受管制品价格被抹(monkeypatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _rx():
        return {"某处方药"}
    monkeypatch.setattr(kb_tool, "_rx_product_names", _rx)
    await _setup()
    r = await bk.book(7, kind_key="visit", when=_next_weekday_local(16), contact="13812345678", note="某处方药 38 元能便宜吗")
    assert r["ok"] and not any(k in r for k in ("price", "amount"))
    note = (await bk.list_for(BOSS))[0]["note"]
    assert "38" not in note


async def test_开关关了_约不了() -> None:
    await _setup()
    import os
    os.environ["FF_BOOKING"] = "0"
    try:
        r = await bk.book(7, kind_key="visit", when=_next_weekday_local(10), contact="13812345678")
        assert not r["ok"] and "留下联系方式" in r["note"]
    finally:
        del os.environ["FF_BOOKING"]
