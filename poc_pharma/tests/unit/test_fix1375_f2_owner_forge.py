# ruff: noqa: N802, N806
"""「谁算负责人」不能被员工或外部人造出来（attack / attack）。

真 `bizview` + 真 `omni_link` + 真 `inquiry_router`（都用内存库·不连任何服务）。口径：
  - 询盘进来时按规则 / 轮流**自动分到**的人只算「接待过」（看得到、不放开金额）；老板 / 经理**手动改派**才算分配；
    员工自己手动录的询盘连「接待过」也不记。
  - **自报线索**（聊天 / 外部 AI 买家来源，或线索里标了 claimed：询盘预约里对方填的称呼与联系方式、渠道昵称）：
    名称再像也只出「待确认」候选（把握封顶 0.85 < 自动线 0.9）——不自动认成现有客户，带来的手机 / 邮箱 / 渠道身份指纹不登记到那位客户名下；
    自报的联系方式同时对上两位不同客户 → 不认、不记、不提合并；只凭自报线索建起来的记录，我方系统后来出现同名客户也不自动并过去。
  - 我方系统里的名称（Lucia 客户名册 / ERP / CRM）照旧：全名相同且够长 = 0.92 自动连（没变）。
"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma import bizview_api as api
from poc_pharma.shared import agent_storefront as sf
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_match as m
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import inquiry_router as ir
from poc_pharma.shared import omni_events, omni_link
from poc_pharma.tests.unit._stable import stable

EID = 9
REAL = "华康贸易有限公司"
REAL_PHONE = "13800001111"
ATTACKER_PHONE = "13999999999"
MEMBERS = [
    {"user_id": 1, "account": "boss@x.test", "name": "王总", "display_name": "", "role": "boss", "status": "active"},
    {"user_id": 2, "account": "mgr@x.test", "name": "周经理", "display_name": "", "role": "manager", "status": "active"},
    {"user_id": 5, "account": "li@x.test", "name": "小李", "display_name": "", "role": "sales", "status": "active"},
    {"user_id": 6, "account": "zhao@x.test", "name": "赵敏", "display_name": "", "role": "sales", "status": "active"},
]
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
MGR = {"user_id": 2, "enterprise_id": EID, "role": "manager", "name": "周经理"}
LI = {"user_id": 5, "enterprise_id": EID, "role": "sales", "name": "小李"}
ZHAO = {"user_id": 6, "enterprise_id": EID, "role": "sales", "name": "赵敏"}


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import biz_store, compute_guard, field_crypto, runtime_flags
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    for k in ("FF_BIZVIEW", "FF_BIZVIEW_STAFF_MONEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OMNI_STORE", "memory")
    monkeypatch.setenv("OMNI_CHANNEL", "1")
    omni_link._MEM.__init__()
    store = bv.use_memory()
    docs = biz_store.use_memory()

    async def _names() -> set[str] | None:
        return {"管制品A"}
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)

    async def _members(eid: int) -> list[dict[str, Any]]:
        return [dict(x) for x in MEMBERS]
    monkeypatch.setattr(bo, "load_members", _members)

    async def _ir_members(eid: Any) -> dict[int, dict[str, Any]]:
        return {int(x["user_id"]): dict(x) for x in MEMBERS}
    monkeypatch.setattr(ir, "_members", _ir_members)

    async def _notify(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(ir, "_notify", _notify)
    real = runtime_flags.is_on_for
    monkeypatch.setattr(runtime_flags, "is_on_for",
                        lambda eid, flag, **kw: True if flag == ir.FLAG else real(eid, flag, **kw))
    bo.reset_cache()
    yield {"bv": store, "docs": docs}
    bv.use_postgres()
    biz_store.use_postgres()
    omni_link._MEM.__init__()
    bo.reset_cache()
    field_crypto._reset_for_test()


async def _real_customer(**extra: Any) -> int:
    """别人的客户：我方系统（进销存）同步来的，带应收；没人工指定负责人。"""
    key = {"lucia_id": "C2", "name": REAL, "phone": REAL_PHONE, **extra}
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref="k2", entity_kind="customer", entity_key=key,
                                  field="receivable", value="4321")
    assert a is not None
    return int(bv._store.state.assertions[a]["entity_id"])


def _pending(store: Any) -> list[dict[str, Any]]:
    return list(store.state.pending.values())


async def _owners(ent: int) -> dict[int, str]:
    return {k[2]: v["via"] for k, v in omni_link._MEM.owners.items() if k[0] == EID and k[1] == ent}


# ── 自己录询盘、填别人客户的手机号 ────────────────────────────────────────────
async def test_员工自己录询盘填别人客户手机号_轮到谁都不成负责人_也不因此看到这位客户(mem: Any) -> None:
    c2 = await _real_customer()
    await mem["docs"].insert(ir.CFG, EID, {"pool": [5, 6], "rr": 0}, status="active", ref="cfg")
    for i in range(4):          # 销售池轮流：录几条必有轮到自己的
        await ir.manual(LI, {"text": f"想了解一下产品 {i}", "contact": REAL_PHONE, "name": "张先生"})
    await omni_link.drain()
    docs = await mem["docs"].list(ir.KIND, EID, limit=10)
    assert {d.get("owner_uid") for d in docs} == {5, 6}, "询盘本身照旧轮流分配（这条没改）"
    bo.reset_cache()
    assert await _owners(c2) == {}, "员工手动录的询盘不给任何人记关系"
    for who in (LI, ZHAO):
        assert await bv.money_can_see(EID, who, c2) is False
        assert await bv.can_see(EID, who, c2) is False
    with pytest.raises(Exception) as ei:
        await api.bizview_entity(c2, legal_entity="", user=LI)
    assert getattr(ei.value, "status_code", None) == 404


async def test_自动分到的询盘只算接待过_看得到客户但金额不放开(mem: Any) -> None:
    c2 = await _real_customer()
    await mem["docs"].insert(ir.CFG, EID, {"pool": [5], "rr": 0}, status="active", ref="cfg")
    did = await ir.ingest(EID, text="想订一批货，尽快联系", contact=REAL_PHONE, name="张先生", source="web")
    assert did is not None
    await omni_link.drain()
    bo.reset_cache()
    assert await _owners(c2) == {5: omni_link.INQUIRY_AUTO_VIA}
    assert omni_link.INQUIRY_AUTO_VIA not in omni_link.ASSIGN_VIAS
    assert await bv.can_see(EID, LI, c2) is True
    assert await bv.money_can_see(EID, LI, c2) is False
    r = await api.bizview_entity(c2, legal_entity="", user=LI)
    assert r["money_scope"] == "none" and r["state"]["fields"]["receivable"]["value"] == bv.BIZ_ONLY
    assert "4321" not in stable(r)


async def test_老板经理手动改派才算分配_金额放开(mem: Any) -> None:
    """（「收紧」）按新契约改：改派算分配只限**这条询盘新建的客户**。原来这里用的是「对方填的手机号对上了一位老客户」的询盘——
    那种现在改派只算接待过（锁在 test_fix1375_r5_inquiry_assign.py）。"""
    c2 = await _real_customer()
    await mem["docs"].insert(ir.CFG, EID, {"pool": [6], "rr": 0}, status="active", ref="cfg")
    did = await ir.ingest(EID, text="想订一批货，尽快联系", contact="13712345678", company="新开的一家公司", source="web")
    await omni_link.drain()
    lead = int(await omni_events._inquiry_entity(EID, int(did or 0)) or 0)
    assert lead and lead != c2
    assert await bv.record_assertion(EID, source="human", source_ref="h-lead", entity_kind="customer",
                                     entity_key={"entity_id": lead}, field="receivable", value="2468", by_uid=1) is not None
    with pytest.raises(ir.InquiryError):
        await ir.assign(LI, int(did or 0), 5)            # 员工自己改派不了
    await ir.assign(MGR, int(did or 0), 5)
    await omni_link.drain()
    bo.reset_cache()
    assert (await _owners(lead))[5] == "inquiry"
    assert await bv.money_can_see(EID, LI, lead) is True
    assert await bv.money_can_see(EID, ZHAO, lead) is False   # 自动分到的那位仍只是接待过
    r = await api.bizview_entity(lead, legal_entity="", user=LI)
    assert r["money_scope"] == "own" and r["state"]["fields"]["receivable"]["value"] == "2468"
    assert await _owners(c2) == {} and await bv.money_can_see(EID, LI, c2) is False


async def test_老板指定了别人_改派来的候选也不算(mem: Any) -> None:
    c2 = await _real_customer()
    await bv.set_owner(EID, c2, 6, by_uid=1)
    await omni_link.store().add_owner(EID, c2, 5, "inquiry")
    bo.reset_cache()
    assert await bv.money_can_see(EID, LI, c2) is False
    assert await bv.money_can_see(EID, ZHAO, c2) is True


# ── attack ：公司名一栏写现有客户全名 ──────────────────────────────────────────────
async def test_询盘自报现有客户全名_不认成该客户_被分到的人看不到也没有金额(mem: Any) -> None:
    c2 = await _real_customer()
    for who, via in ((LI, None), (ZHAO, "inquiry")):       # 自动分到 / 经理改派两种都试
        if via is None:
            await omni_events.inquiry(EID, 501, contact=ATTACKER_PHONE, name="路人", company=REAL, grade="B", score=60,
                                      source="web", assignee=who["user_id"])
        else:
            await omni_events.inquiry_change(EID, 502, assignee=who["user_id"], by_uid=2, contact="13777777777", name=REAL)
        await omni_link.drain()
        bo.reset_cache()
        assert c2 not in (await bv.visible_roots(EID, who) or set())
        assert await bv.money_can_see(EID, who, c2) is False
    assert await _owners(c2) == {}
    # 攻击者的号码没有成为真实客户的编号；真实客户还是原来那一个
    got = await bv.resolve_entity(EID, "customer", {"phone": ATTACKER_PHONE})
    assert got["entity_id"] is not None and got["entity_id"] != c2
    # 降到「待确认」：新建的那条挂成真实客户的候选（把握 < 自动线·理由写明是自报）
    pend = [p for p in _pending(mem["bv"]) if c2 in (p["entity_a"], p["entity_b"])]
    assert pend and all(p["score"] <= m.CLAIMED_NAME_CAP < m.AUTO and m.CLAIMED_NOTE in p["reasons"] for p in pend)


# ── attack 表现一：AI 买家前台匿名自报公司名 + 自己的电话 ─────────────────────────────
async def test_买家前台匿名自报现有客户名_自己的号码不会绑到真实客户(mem: Any) -> None:
    c2 = await _real_customer()
    assert (await bv.resolve_entity(EID, "customer", {"phone": ATTACKER_PHONE}))["entity_id"] is None
    await sf.record_bizview(EID, kind="inquiry", ref=sf.bizview_ref("inquiry", 1), contact=ATTACKER_PHONE,
                            company=REAL, name="", value={"items": []}, tags=[])
    after = await bv.resolve_entity(EID, "customer", {"phone": ATTACKER_PHONE})
    assert after["entity_id"] is not None and after["entity_id"] != c2, "攻击者的号码只在它自己新建的那条记录上"
    assert (await bv.resolve_entity(EID, "customer", {"phone": REAL_PHONE}))["entity_id"] == c2
    # 真实客户的时间线里没有这条外部询盘
    assert all(f["source"] != sf.SOURCE for f in await bv.facts(EID, c2))
    # 新建那条的编号标成「自报」
    links = [lk for lk in mem["bv"].state.links if lk["entity_id"] == after["entity_id"]]
    assert links and all(lk["linked_by"] == bv.CLAIMED_BY for lk in links)
    pend = _pending(mem["bv"])
    assert len(pend) == 1 and {pend[0]["entity_a"], pend[0]["entity_b"]} == {c2, after["entity_id"]}
    assert pend[0]["score"] < m.AUTO and m.CLAIMED_NOTE in pend[0]["reasons"]


# ── attack 表现二：渠道昵称 / 资料名与现有客户同名 ───────────────────────────────────
async def test_渠道昵称与现有客户同名_只进待确认_往来也不记到真实客户(mem: Any) -> None:
    c2 = await _real_customer()
    lk = await omni_link.observe(EID, channel="telegram", uid="tg-attacker-1", name=REAL)
    assert lk and lk["status"] == "pending" and lk["entity_id"] is None
    assert lk["confidence"] < omni_link.thresholds()[0]
    # 紧接着记往来（router 的真实顺序：observe → interaction）：不能借写入那一步又连上去
    await omni_link.interaction(EID, channel="telegram", uid="tg-attacker-1", text="你们上次那批货到了吗", link=lk,
                                name=REAL)
    assert all(not str(f["source"]).startswith("chat:") for f in await bv.facts(EID, c2))
    cu = (await omni_link.hints_for(EID, channel="telegram", uid="tg-attacker-1"))["channel_uid"]
    assert (await bv.resolve_entity(EID, "customer", {"channel_fp": cu}))["entity_id"] != c2
    # 再来一次仍是待确认（没有被写入那一步悄悄升成已连）
    lk2 = await omni_link.observe(EID, channel="telegram", uid="tg-attacker-1", name=REAL)
    assert lk2 and lk2["status"] != "auto" and lk2["entity_id"] != c2


async def test_员工在侧边栏亲手关联_名称取自我方客户档案_照旧认(mem: Any) -> None:
    c2 = await _real_customer()
    lk = await omni_link.observe(EID, channel="wecom_external", uid="wm_ext_1", name=REAL, strong="human", by_uid=5)
    assert lk and lk["status"] == "confirmed" and lk["entity_id"] == c2


# ── attack 表现三：两位客户各自公开的联系方式 ─────────────────────────────────────────
async def test_自报联系方式同时对上两位客户_不认不记不提合并(mem: Any) -> None:
    # 按新契约改：两位客户的联系方式原来是用 CRM 来源登记的——CRM 里填的联系方式现在只当对方自报、不算硬编号（那种情形锁在
    # test_fix1375_r5_crm_contact.py）；这条锁的是「已登记成硬编号的联系方式」，改用进销存来源登记。
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref="a", entity_kind="customer",
                                  entity_key={"name": "甲方贸易有限公司", "phone": "13800000001"}, field="tier", value="A")
    b = await bv.record_assertion(EID, source="erp:kingdee", source_ref="b", entity_kind="customer",
                                  entity_key={"name": "乙方实业有限公司", "email": "sales@yifang.example"}, field="tier",
                                  value="B")
    ea = (await bv.resolve_entity(EID, "customer", {"phone": "13800000001"}))["entity_id"]
    eb = (await bv.resolve_entity(EID, "customer", {"email": "sales@yifang.example"}))["entity_id"]
    assert a and b and ea != eb
    n_before = len(mem["bv"].state.assertions)
    await sf.record_bizview(EID, kind="inquiry", ref=sf.bizview_ref("inquiry", 2),
                            contact="13800000001 sales@yifang.example", company="", name="路人", value={}, tags=[])
    await omni_events.inquiry(EID, 503, contact="13800000001 sales@yifang.example", name="路人", assignee=5)
    await omni_link.drain()
    assert _pending(mem["bv"]) == [], "自报线索不产生「这两条已有记录可能是同一个」"
    assert len(mem["bv"].state.assertions) == n_before, "自相矛盾的自报线索这条不记"
    assert await _owners(ea) == {} and await _owners(eb) == {}
    got = await bv.resolve_entity(EID, "customer", {"phone": "13800000001", "email": "sales@yifang.example",
                                                    "claimed": True})
    assert got["entity_id"] is None
    # 同样两条线索来自我方系统（进销存）时照旧提「可能是同一个」——没改
    await bv.record_assertion(EID, source="erp:kingdee", source_ref="x", entity_kind="customer",
                              entity_key={"phone": "13800000001", "email": "sales@yifang.example"}, field="tier", value="A")
    pend = _pending(mem["bv"])
    assert len(pend) == 1 and {pend[0]["entity_a"], pend[0]["entity_b"]} == {ea, eb} and pend[0]["score"] == 0.95


# ── 反方向：先留一条同名询盘，等真客户进系统 ─────────────────────────────────────────────
async def test_先有自报的同名记录_我方系统后来的同名客户不并过去(mem: Any) -> None:
    await sf.record_bizview(EID, kind="inquiry", ref=sf.bizview_ref("inquiry", 3), contact=ATTACKER_PHONE,
                            company=REAL, name="", value={"items": []}, tags=[])
    lead = (await bv.resolve_entity(EID, "customer", {"phone": ATTACKER_PHONE}))["entity_id"]
    assert lead is not None
    c2 = await _real_customer()
    assert c2 != lead, "真客户另建，不落到攻击者先占的那条记录上"
    assert (await bv.resolve_entity(EID, "customer", {"phone": ATTACKER_PHONE}))["entity_id"] == lead
    pend = _pending(mem["bv"])
    assert len(pend) == 1 and {pend[0]["entity_a"], pend[0]["entity_b"]} == {c2, lead} and pend[0]["score"] < m.AUTO
    # 自报的那条不挡别的我方来源按名称自动连到真客户
    crm = await bv.record_assertion(EID, source="crm:hubspot", source_ref="h1", entity_kind="customer",
                                    entity_key={"name": REAL, "code": "H-1"}, field="tier", value="VIP")
    assert int(mem["bv"].state.assertions[crm]["entity_id"]) == c2


# ── 没变的 ───────────────────────────────────────────────────────────────────────
async def test_我方系统里的名称照旧全名相同自动连(mem: Any) -> None:
    c2 = await _real_customer()
    for src, key in (("crm:zoho", {"name": REAL, "code": "Z9"}), ("lucia", {"name": REAL})):
        a = await bv.record_assertion(EID, source=src, source_ref=f"r:{src}", entity_kind="customer", entity_key=key,
                                      field="tier", value="A")
        assert int(mem["bv"].state.assertions[a]["entity_id"]) == c2
    got = await bv.resolve_entity(EID, "customer", {"name": REAL})
    assert got["entity_id"] == c2 and got["confidence"] == 0.92
    assert _pending(mem["bv"]) == []


async def test_自报线索按已登记的手机号照旧认到那位客户(mem: Any) -> None:
    """原有口径没动：访客报的电话对得上 = 认成那位客户（往来记在他名下·恒标外部信息）。"""
    c2 = await _real_customer()
    got = await bv.resolve_entity(EID, "customer", {"phone": REAL_PHONE, "name": "随便写的名字", "claimed": True})
    assert got["entity_id"] == c2 and got["confidence"] == 1.0


def test_分数口径_自报名称封顶在自动线以下() -> None:
    assert m.REVIEW <= m.CLAIMED_NAME_CAP < m.AUTO
    assert m.cap_claimed(0.92, ["名称完全一样"]) == (m.CLAIMED_NAME_CAP, ["名称完全一样", m.CLAIMED_NOTE])
    assert m.cap_claimed(0.8, ["x"])[0] == 0.8 and m.cap_claimed(0.0, ["x"]) == (0.0, ["x"])
    assert m.decide([(1, m.cap_claimed(0.92, [])[0], [])])[0] is None, "封顶后不会被判成自动连"
    assert bv._claimed("chat:whatsapp", {}) and bv._claimed("agent:storefront", {}) and bv._claimed("lucia", {"claimed": True})
    assert not bv._claimed("erp:kingdee", {"name": "x"}) and not bv._claimed("lucia", {})


async def test_只留称呼的询盘_状态变化与改派接着记在同一条上_不各建一条(mem: Any) -> None:
    """自报的称呼不参与自动认之后，没留电话邮箱的询盘靠「出处」找回它自己那条记录。"""
    c2 = await _real_customer()
    await mem["docs"].insert(ir.CFG, EID, {"pool": [6], "rr": 0}, status="active", ref="cfg")
    did = await ir.ingest(EID, text="想了解一下代理政策", contact="微信 abc_123", company="新开的一家公司", source="web")
    await omni_link.drain()
    lead = await omni_events._inquiry_entity(EID, int(did or 0))
    assert lead is not None and lead != c2
    n_ent = len(mem["bv"].state.entities)
    await ir.set_status(BOSS, int(did or 0), "contacted")
    await ir.assign(MGR, int(did or 0), 5)
    await omni_link.drain()
    assert len(mem["bv"].state.entities) == n_ent, "没有因为状态变化 / 改派再建新记录"
    inq = [f for f in await bv.facts(EID, lead) if f["field"] == "inquiry"]
    assert len(inq) == 3 and {f["source"] for f in inq} == {"lucia", "human"}
    assert (await _owners(lead)) == {6: omni_link.INQUIRY_AUTO_VIA, 5: "inquiry"}
    assert await _owners(c2) == {}
