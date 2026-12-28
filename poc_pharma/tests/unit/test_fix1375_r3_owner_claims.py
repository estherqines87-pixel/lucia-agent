# ruff: noqa: N802, N806
"""复查后的补修 R3：「谁算客户的负责人」还能被员工自己造出来的几条路（复查报告 authz_ops / / + 两条 ⚪）。

真 `bizview` + 真 `bizview_owners` + 真 `crm_sync.record_bizview` + 真 `inquiry_router`（都用内存库·不连任何服务）。口径：
  - CRM 的负责人说法按「客户 × 来源 × 来源里的那条记录」各取最新一条（原来每个客户每个来源只留最新一条 → 后建的同名公司盖掉真负责人）；
  - **CRM 同步来的公司是凭名称挂到客户上的**（线索里没有业务全景认的硬编号）：这位客户（整个合并族）名下只要有别的来源登记的编号
    （进销存 / 客户名册…）→ 这条负责人说法先不算（`name_only`），等老板 / 经理指定负责人；只在 CRM 里有的客户照旧自动认；
    按编号对上的说法（记的时候没标「只凭名称」）照旧自动认，也不会被后来的同名公司挤掉；
  - 同一位客户同一来源里两条记录的负责人不一样 → 这个来源的说法都不算（`disputed`）；
  - 被派的人自己手动录的询盘，经理改派给他只算「接待过」；别人录的 / 渠道进来的改派照旧算负责人；
  - 改商机确认卡看旧金额先过企业开关（回落到「CRM 自己的负责人」那一支也看）；
  - 指定负责人 / 绑定 CRM 负责人的留痕记上给了哪个账号（账号号·不是姓名）。
"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma import bizview_api as api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_match as m
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import bizview_store as bs
from poc_pharma.shared import crm_sync, omni_link
from poc_pharma.shared import inquiry_router as ir
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_c3_crm_sync import w as w  # noqa: F401 (夹具)
from poc_pharma.tests.unit.test_c3_crm_writeback import wb as wb  # noqa: F401 (夹具)
from poc_pharma.tests.unit.test_fix1375_f2_crm_deal import real as real  # noqa: F401 (夹具)
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import (
    BOSS,
    EID,
    LI,
    MGR,
    REAL,
    REAL_PHONE,
    ZHAO,
    _owners,
    _real_customer,
)
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import mem as mem  # noqa: F401 (夹具)

ONLY_CRM = "安和科技有限公司"       # 只在 CRM 里有的客户


def _crm_row(ext: str, name: str, owner: str) -> dict[str, Any]:
    return {"kind": "company", "external_id": ext, "name": name, "data": {"owner": owner}, "refs": {},
            "tainted": True, "rx_hit": False, "updated_at": None}


async def _sync(monkeypatch: pytest.MonkeyPatch, *rows: dict[str, Any], provider: str = "hubspot") -> None:
    monkeypatch.setattr(crm_sync, "_bizview", lambda: bv)
    assert await crm_sync.record_bizview(EID, provider, list(rows))
    bo.reset_cache()


def _owner_rows() -> list[dict[str, Any]]:
    return [a for a in bv._store.state.assertions.values() if a["field"] == "owner"]


async def _404(ent: int, user: dict[str, Any]) -> None:
    with pytest.raises(Exception) as ei:
        await api.bizview_entity(ent, legal_entity="", user=user)
    assert getattr(ei.value, "status_code", None) == 404


# ── 在 CRM 里自己建一条同名公司、负责人填自己 ───────────────────────────────────────────
# 与 R1 合并后的语义（R1 让业务全景认 CRM 的客户编号·`crm` 键 → 客户编码 `crm:<厂商>|<编号>`）：
#   · 同一个 CRM 里两条同名公司编号不同 = 一定不是同一个 → 不再并到同一位客户上，后建的那条另起一个只有 CRM 资料的实体（空壳）；
#   · 一条 CRM 公司第一次进来时仍可能**按名称**并到一位还没有这家 CRM 编号的客户上，之后每轮同步按 CRM 编号硬对上——
#     但 CRM 的编号只在这家 CRM 里有意义，它与别的系统的数之间始终只靠名称（或 CRM 里填的联系方式）对上：负责人说法照旧一律标「只凭名称」，
#     这位客户身上有别的来源的东西（编号 / 钱类字段 / 名下单据）就先不算——不因为后来有了硬编号而自动生效。
def _shell_of(ext: str) -> int:
    """CRM 里编号 ext 的那条公司此刻记在哪个实体上。"""
    ref = f"hubspot:company:{ext}"
    return int(max((a for a in _owner_rows() if a["source_ref"] == ref), key=lambda a: a["id"])["entity_id"])


def _codes(ent: int) -> set[tuple[str, str, str]]:
    return {(lk["key_type"], lk["key_value"], lk["source"]) for lk in bv._store.state.links
            if lk["entity_id"] == ent and lk["key_type"] not in ("phone_fp", "email_fp", "channel_fp")}


async def _no_money(user: dict[str, Any], *ents: int) -> None:
    """这个人对这些实体：看不到金额、业务全景里打不开。"""
    for e in ents:
        assert await bv.money_can_see(EID, user, e) is False
        await _404(e, user)


async def test_顺序一_真实客户已在_CRM真记录按名称并上来_小李再建同名公司(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _real_customer()                                   # 进销存来的真实客户（带系统编号）·应收 4321
    await _sync(monkeypatch, _crm_row("1", REAL, "赵敏"))          # CRM 里这位客户的负责人是赵敏：第一次按名称并到这位客户上
    rows = _owner_rows()
    assert [int(a["entity_id"]) for a in rows] == [c2], "CRM 的资料照旧按名称并到这位客户上（这条没改）"
    assert rows[0]["confidence"] == pytest.approx(bo.NAME_ONLY_CONF), "负责人说法照实标成「只凭名称」"
    assert ("customer_code", "crm:hubspot|1", "crm:hubspot") in _codes(c2), "并上去之后这位客户名下登记了这家 CRM 的编号"
    await _sync(monkeypatch, _crm_row("99", REAL, "小李"))         # 小李在 CRM 里新建一条同名公司、负责人填自己
    shell = _shell_of("99")
    assert shell != c2 and _shell_of("1") == c2, "同一个 CRM 里编号不同 = 不是同一个：小李那条另起一个实体，没并到真实客户上"
    assert {k for k, _v, _s in _codes(shell)} == {"customer_code"} and all(s == "crm:hubspot" for _k, _v, s in _codes(shell))
    await _no_money(LI, c2)
    assert await bv.owner_roots(EID, LI) == {shell}, "他只是自己那条空壳的负责人"
    r = await api.bizview_entity(shell, legal_entity="", user=LI)
    assert "4321" not in stable(r), "空壳上没有真实客户的任何数"
    # 真负责人赵敏：不被小李挤掉——她的状态与小李建不建那条公司无关（按名称挂在带进销存编号的客户上 → 先搁置，等指定）
    assert [(h["entity_id"], h["why"], h["uid"]) for h in (await bo.overview(EID))["held_items"]] == [(c2, "name_only", 6)]
    assert await bv.responsible_uid(EID, c2) is None, "「信息不一致」也不据此去问她（去问老板）"
    # 之后每一轮同步都是按 CRM 编号硬对上的（不再是按名称）——负责人说法仍然算「只凭名称」、仍然搁置
    await _sync(monkeypatch, _crm_row("1", REAL, "赵 敏"))         # 换个写法 = 一条新的负责人断言（这次是按编号对上的）
    last = max(_owner_rows(), key=lambda a: a["id"])
    assert int(last["entity_id"]) == c2 and last["confidence"] == pytest.approx(bo.NAME_ONLY_CONF)
    assert await bv.money_can_see(EID, ZHAO, c2) is False and (await bo.overview(EID))["held"] == 1
    # 就算 CRM 里把真记录的负责人改成小李，也一样搁置
    await _sync(monkeypatch, _crm_row("1", REAL, "小李"))
    await _no_money(LI, c2)
    await _sync(monkeypatch, _crm_row("1", REAL, "赵敏"))
    # 老板 / 经理确认 = 指定负责人：指定的那位看得到金额，另一位仍看不到
    await bv.set_owner(EID, c2, 6, by_uid=1)
    r = await api.bizview_entity(c2, legal_entity="", user=ZHAO)
    assert r["money_scope"] == "own" and "4321" in stable(r)
    await _no_money(LI, c2)


async def test_顺序二_真实客户已在_CRM里原本没有_小李建同名公司(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _real_customer()
    await _sync(monkeypatch, _crm_row("99", REAL, "小李"))
    assert _shell_of("99") == c2, "这位客户还没有这家 CRM 的编号 → 小李那条按名称并上去了"
    assert ("customer_code", "crm:hubspot|99", "crm:hubspot") in _codes(c2)
    await _no_money(LI, c2)
    assert await bv.owner_roots(EID, LI) == set() and await bv.can_see(EID, LI, c2) is False
    assert [(h["entity_id"], h["why"], h["uid"]) for h in (await bo.overview(EID))["held_items"]] == [(c2, "name_only", 5)]
    # 下一轮同步按 CRM 编号硬对上：搁置不因为「后来有了硬编号」而解除
    await _sync(monkeypatch, _crm_row("99", REAL, " 小李"), _crm_row("99", REAL, "小 李"))
    assert all(int(a["entity_id"]) == c2 and a["confidence"] == pytest.approx(bo.NAME_ONLY_CONF) for a in _owner_rows())
    await _no_money(LI, c2)
    # 真负责人后来在 CRM 里建的真记录（编号不同）落在另一个只有 CRM 资料的实体上：谁也没因此看到进销存的应收
    await _sync(monkeypatch, _crm_row("1", REAL, "赵敏"))
    assert _shell_of("1") != c2
    await _no_money(LI, c2)
    assert await bv.money_can_see(EID, ZHAO, c2) is False
    await bv.set_owner(EID, c2, 6, by_uid=1)                      # 老板指定真负责人
    assert await bv.money_can_see(EID, ZHAO, c2) is True
    await _no_money(LI, c2)


async def test_顺序三_小李先建同名公司_真实客户后进系统(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """判定看的是「这位客户此刻身上有没有别的来源的东西」，不看谁先谁后。"""
    await _sync(monkeypatch, _crm_row("99", REAL, "小李"))
    x = _shell_of("99")
    assert await bv.owner_roots(EID, LI) == {x}, "此刻只是他自己在 CRM 里建的一条记录（没有别的系统的数）"
    c2 = await _real_customer()                                   # 进销存的真实客户后进来：按名称并到同一位上
    bo.reset_cache()
    assert c2 == x
    await _no_money(LI, c2)
    assert await bv.owner_roots(EID, LI) == set()
    await _sync(monkeypatch, _crm_row("99", REAL, "小 李"))        # 再同步（按编号硬对上）仍搁置
    await _no_money(LI, c2)


async def _later_statement() -> int:
    """对账单（单据识别·只有客户名）：余额直接记在客户身上。"""
    a = await bv.record_assertion(EID, source="doc", source_ref="doc:statement:1", entity_kind="customer",
                                  entity_key={"name": REAL}, field="statement_closing", value="7777")
    return int(bv._store.state.assertions[a]["entity_id"])


async def _later_import() -> int:
    """进销存导出文件里的应收（这一行没有客户编码·只有客户名）。"""
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref="imp:9:3", entity_kind="customer",
                                  entity_key={"name": REAL}, field="receivable_balance", value="7777")
    return int(bv._store.state.assertions[a]["entity_id"])


async def _later_invoice() -> int:
    """发票（单据识别·买方只有名称没有税号）：金额在发票上、发票归到这位客户名下。"""
    a = await bv.record_assertion(EID, source="doc", source_ref="doc:invoice:1", entity_kind="invoice",
                                  entity_key={"invoice_no": "INV1", "customer": {"name": REAL, "tax_id": ""}},
                                  field="invoice_amount", value="7777")
    return int(bv._store.state.assertions[a]["entity_id"])


async def _later_delivery() -> int:
    """送货单（收货方只有名称）：金额在订单上、订单归到这位客户名下。"""
    a = await bv.record_assertion(EID, source="doc", source_ref="doc:delivery_note:1", entity_kind="order",
                                  entity_key={"code": "DN1", "customer": {"name": REAL}}, field="total_amount", value="7777")
    return int(bv._store.state.assertions[a]["entity_id"])


async def _later_ecom() -> int:
    """电商订单（只凭买家手机号认客户）。"""
    a = await bv.record_assertion(EID, source="ecom:shopee", source_ref="ecom:shopee:SO1", entity_kind="order",
                                  entity_key={"order_no": "SO1", "customer": {"phone": REAL_PHONE}}, field="total_amount",
                                  value="7777")
    return int(bv._store.state.assertions[a]["entity_id"])


async def _later_chat() -> int:
    """客户在渠道里对价格有异议（聊天提炼·钱类字段·只凭手机号认客户）。"""
    a = await bv.record_assertion(EID, source="chat:whatsapp", source_ref="omni:fact:1", entity_kind="customer",
                                  entity_key={"phone": REAL_PHONE}, field="price_objection",
                                  value={"summary": "嫌 7777 贵", "type_name": "价格异议"}, tainted=True)
    return int(bv._store.state.assertions[a]["entity_id"])


@pytest.mark.parametrize("later", [_later_ecom, _later_chat], ids=["电商订单只凭手机号", "聊天里的价格异议只凭手机号"])
async def test_只凭填在CRM联系人里的手机号来的金额_不再落到空壳上_老板点成同一位之后照样搁置(mem: Any, monkeypatch: pytest.MonkeyPatch,
                                                              later: Any) -> None:
    """按新契约改（原来这两种是下面那条的两个参数）：CRM 里填的联系方式只当对方自报——凭这个号码来的订单 /聊天提炼不再认到小李
    那条公司上，另记一条 + 待确认；老板 / 经理把它们点成同一位之后，这一族身上有了别的来源的金额 → 照样搁置。"""
    fp = bv.fingerprint("phone", REAL_PHONE, eid=EID)
    await _sync(monkeypatch, _crm_row("99", REAL, "小李"),
                {"kind": "contact", "external_id": "c1", "name": "张先生", "data": {}, "refs": {"company": "99"}, "phone_fp": fp,
                 "tainted": True, "rx_hit": False, "updated_at": None})
    x = _shell_of("99")
    target = await later()
    bo.reset_cache()
    kids = {c for (_e, c, pa, _r) in bv._store.state.relations if pa == x}
    assert target != x and target not in kids, "金额没有落在这条实体上，也没有挂到它名下"
    assert await bv.owner_roots(EID, LI) == {x} and (await bo.overview(EID))["held"] == 0, "空壳上仍然只有他自己在 CRM 里填的东西"
    await _no_money(LI, target)
    parents = {pa for (_e, c, pa, _r) in bv._store.state.relations if c == target} or {target}
    (other,) = parents                                            # 订单归到的那位买家 / 聊天提炼记在的那条线索
    (p,) = [q for q in bv._store.state.pending.values() if {q["entity_a"], q["entity_b"]} == {x, other}]
    assert p["reasons"] == bv.CRM_CONTACT_NOTE
    await bv.decide_pending(EID, int(p["id"]), "merge", by_uid=1)   # 老板被同一个号码骗了，点成同一位
    bo.reset_cache()
    assert await bv.owner_roots(EID, LI) == set(), "身上有了别的来源的金额 → 负责人说法先不算"
    await _no_money(LI, x, target)
    assert [(i["why"], i["uid"]) for i in (await bo.overview(EID))["held_items"]] == [("name_only", 5)]


@pytest.mark.parametrize("later", [_later_statement, _later_import, _later_invoice, _later_delivery],
                         ids=["对账单只有客户名", "导入的应收没有编码", "发票买方只有名称", "送货单只有收货方名称"])
async def test_空壳实体后来被别的来源并上金额_不带任何编号也搁置(mem: Any, monkeypatch: pytest.MonkeyPatch, later: Any) -> None:
    """最要紧的一条：小李先建同名空壳（还把真实客户的手机号填成自己那条公司的联系人），之后别的来源**只凭名称 / 手机号**把金额带到
    这条实体上或它名下的单据上——没有带来任何编号。负责人说法照样先不算。"""
    fp = bv.fingerprint("phone", REAL_PHONE, eid=EID)
    await _sync(monkeypatch, _crm_row("99", REAL, "小李"),
                {"kind": "contact", "external_id": "c1", "name": "张先生", "data": {}, "refs": {"company": "99"}, "phone_fp": fp,
                 "tainted": True, "rx_hit": False, "updated_at": None})
    x = _shell_of("99")
    assert await bv.owner_roots(EID, LI) == {x} and await bv.money_can_see(EID, LI, x) is True, "空壳上只有他自己在 CRM 里填的东西"
    target = await later()
    bo.reset_cache()
    related = {x, target}
    kids = {c for (_e, c, pa, _r) in bv._store.state.relations if pa == x}
    assert target == x or target in kids, "金额确实落在了这条实体上 / 它名下的单据上"
    assert {k for k, _v, _s in _codes(x)} == {"customer_code"}, "这条实体名下仍然只有这家 CRM 的编号（没有带来别的编号）"
    assert await bv.owner_roots(EID, LI) == set(), "身上有了别的来源的金额 → 负责人说法先不算"
    await _no_money(LI, *related)
    h = (await bo.overview(EID))["held_items"]
    assert [(i["entity_id"], i["why"], i["uid"]) for i in h] == [(x, "name_only", 5)]
    await bv.set_owner(EID, x, 6, by_uid=1)                       # 老板指定真负责人 → 看得到；小李仍看不到
    assert await bv.money_can_see(EID, ZHAO, target) is True
    await _no_money(LI, *related)


async def test_不是钱的资料并到空壳上_不因此搁置(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """对照（防修过头）：别的来源按名称记上来的不是钱（名片上的联系人）、名下也没有单据 → 这条实体上仍然没有别人的金额，
    负责人说法照常算（他看到的还是只有自己在 CRM 里填的东西）。"""
    await _sync(monkeypatch, _crm_row("99", REAL, "小李"))
    x = _shell_of("99")
    a = await bv.record_assertion(EID, source="doc", source_ref="doc:business_card:1", entity_kind="customer",
                                  entity_key={"name": REAL}, field="contact_person", value="张先生")
    bo.reset_cache()
    assert int(bv._store.state.assertions[a]["entity_id"]) == x
    assert await bv.owner_roots(EID, LI) == {x} and (await bo.overview(EID))["held"] == 0


async def test_负责人在Lucia里改自己商机的金额_回写留的那一笔不算别的来源(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """对照（防修过头）：CRM 回写成功后 Lucia 以自己的名义照记一条 deal:<商机号>:amount（钱类字段·来源 lucia）——那是这家 CRM 自己的数。"""
    from poc_pharma.shared import crm_writeback
    await _sync(monkeypatch, _crm_row("1", ONLY_CRM, "赵敏"))
    y = _shell_of("1")
    a = await bv.record_assertion(EID, source="lucia", source_ref="hubspot:write:w1", entity_kind="customer",
                                  entity_key={"crm": "hubspot:1"}, field="deal:77:amount", value="1200",
                                  evidence={"system": "HubSpot", "confirmed_by_uid": 6}, by_uid=6)
    bo.reset_cache()
    assert int(bv._store.state.assertions[a]["entity_id"]) == y
    assert await bv.owner_roots(EID, ZHAO) == {y} and (await bo.overview(EID))["held"] == 0
    assert bs.crm_echo("lucia", "deal:77:amount") and not bs.crm_echo("lucia", "receivable") and not bs.crm_echo("doc", "deal:77:amount")
    src = inspect.getsource(crm_writeback)
    assert 'source="lucia", source_ref=f"{p}:write:{ext}"' in src and 'cm.deal_field(payload.get("deal_id"), fld)' in src
    # Lucia 记的别的钱类字段（不是回写）照样算别的来源
    await bv.record_assertion(EID, source="lucia", source_ref="lucia:x", entity_kind="customer", entity_key={"crm": "hubspot:1"},
                              field="receivable", value="900")
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == set()


async def test_顺序四_真实客户只在CRM里_小李建同名公司_真负责人不被挤掉(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _sync(monkeypatch, _crm_row("1", ONLY_CRM, "赵敏"))
    y = _shell_of("1")
    assert await bv.owner_roots(EID, ZHAO) == {y} and await bv.money_can_see(EID, ZHAO, y) is True, "正向：只在 CRM 里的客户照旧自动认"
    assert await bv.responsible_uid(EID, y) == 6 and (await bo.overview(EID))["held"] == 0
    # CRM 里这条记录换了负责人（同一条记录·下一轮同步）→ 跟着变（原口径）
    await _sync(monkeypatch, _crm_row("1", ONLY_CRM, "小李"))
    assert await bv.owner_roots(EID, LI) == {y} and await bv.owner_roots(EID, ZHAO) == set()
    await _sync(monkeypatch, _crm_row("1", ONLY_CRM, "赵敏"))
    assert await bv.owner_roots(EID, ZHAO) == {y}
    # 小李另建一条同名公司、负责人填自己 → 另起一个空壳；真负责人原样（不再被挤成「有争议」）
    await _sync(monkeypatch, _crm_row("99", ONLY_CRM, "小李"))
    x = _shell_of("99")
    assert x != y and _shell_of("1") == y
    assert await bv.owner_roots(EID, ZHAO) == {y} and await bv.money_can_see(EID, ZHAO, y) is True, "真负责人不被挤掉"
    assert await bv.owner_roots(EID, LI) == {x} and await bv.responsible_uid(EID, y) == 6
    await _no_money(LI, y)
    assert (await bo.overview(EID))["held"] == 0
    # 之后进销存同步到这位客户（带编码·按名称）：真记录与空壳同名并列 → 不自动并到任何一个，另起一条 + 两条待确认
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref="k9", entity_kind="customer",
                                  entity_key={"code": "K9", "name": ONLY_CRM}, field="receivable", value="5555")
    bo.reset_cache()
    z = int(bv._store.state.assertions[a]["entity_id"])
    assert z not in (x, y) and len(mem["bv"].state.pending) == 2
    await _no_money(LI, z)
    assert await bv.money_can_see(EID, ZHAO, z) is False
    # 老板 / 经理在「待确认」里把进销存那条与**空壳**点成同一个（点错了 / 被名称骗了）→ 空壳身上有了进销存的编号 → 小李的说法搁置
    pid = next(p["id"] for p in mem["bv"].state.pending.values() if {p["entity_a"], p["entity_b"]} == {x, z})
    await bv.decide_pending(EID, int(pid), "merge", by_uid=1)
    bo.reset_cache()
    assert await bv.owner_roots(EID, LI) == set()
    await _no_money(LI, x, z)
    assert [(h["why"], h["uid"]) for h in (await bo.overview(EID))["held_items"]] == [("name_only", 5)]


async def test_真实客户与空壳同名并列时_只凭名称来的金额不落到空壳上(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _real_customer()
    await _sync(monkeypatch, _crm_row("1", REAL, "赵敏"), _crm_row("99", REAL, "小李"))
    x = _shell_of("99")
    target = await _later_statement()
    bo.reset_cache()
    assert target not in (c2, x), "两条同名 → 不替人选，另起一条等老板 / 经理在待确认里点"
    await _no_money(LI, c2, target)
    assert await bv.owner_roots(EID, LI) == {x}
    assert "7777" not in stable(await api.bizview_entity(x, legal_entity="", user=LI))


async def test_按编号对上的负责人说法照常认_后来的同名公司挤不掉他(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """正向：这条 CRM 负责人说法是带着能对上的编号记进来的（没标「只凭名称」）——客户名下有别的系统的编号也照常认（D2 的口径）。"""
    key = {"lucia_id": "C7", "name": "健安商贸有限公司"}
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref="k7", entity_kind="customer", entity_key=key,
                                  field="receivable", value="8765")
    c7 = int(bv._store.state.assertions[a]["entity_id"])
    await bv.record_assertion(EID, source="crm:hubspot", source_ref="hubspot:company:7", entity_kind="customer",
                              entity_key=key, field="owner", value="赵敏", tainted=True)
    bo.reset_cache()
    r = await api.bizview_entity(c7, legal_entity="", user=ZHAO)
    assert r["money_scope"] == "own" and "8765" in stable(r)
    await _sync(monkeypatch, _crm_row("99", "健安商贸有限公司", "小李"))      # 小李建同名公司（这位客户还没有这家 CRM 的编号 → 按名称并上来）
    assert _shell_of("99") == c7
    assert await bv.money_can_see(EID, ZHAO, c7) is True, "真负责人不被挤掉（只凭名称的那条不参与「有没有争议」）"
    await _no_money(LI, c7)
    assert [(h["why"], h["uid"]) for h in (await bo.overview(EID))["held_items"]] == [("name_only", 5)]


async def test_同一位客户同一来源两条记录负责人不一样_都不认(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """合并后同一个 CRM 的两条公司不会再自动并到一位客户上、界面上也合并不了（编号冲突）；这条判定留作兜底
    （存量 / 直接改库 / 以后别的写入方）。这里直接把两条并成一族来验。"""
    await _sync(monkeypatch, _crm_row("1", ONLY_CRM, "赵敏"), _crm_row("99", ONLY_CRM, "小李"))
    y, x = _shell_of("1"), _shell_of("99")
    pid = [p for p in mem["bv"].state.pending.values() if {p["entity_a"], p["entity_b"]} == {x, y}]
    assert pid == [], "两条编号不同的 CRM 公司连待确认都不提"
    mem["bv"].state.entities[x]["merged_into"] = y
    bo.reset_cache()
    assert await bv.owner_roots(EID, LI) == set() and await bv.owner_roots(EID, ZHAO) == set()
    assert {(h["why"], h["uid"]) for h in (await bo.overview(EID))["held_items"]} == {("disputed", 5), ("disputed", 6)}
    await bv.set_owner(EID, y, 6, by_uid=1)
    assert await bv.owner_roots(EID, ZHAO) == {y} and await bv.owner_roots(EID, LI) == set()


def test_存储层_合并族与别的来源的东西_纯函数() -> None:
    merged = {12: 10}                                              # 12 并进了 10
    claims = [{"id": 1, "entity_id": 10, "source": "crm:hubspot", "source_ref": "hubspot:company:1", "value_json": '"赵敏"',
               "confidence": 0.85},
              {"id": 5, "entity_id": 12, "source": "crm:hubspot", "source_ref": "hubspot:company:1", "value_json": '"小李"',
               "confidence": 0.85},                                # 同一条记录先后记在合并前后两个实体上 → 取断言号大的
              {"id": 3, "entity_id": 20, "source": "crm:zoho", "source_ref": "zoho:company:9", "value_json": '"陈晨"',
               "confidence": None}]
    assert bs.owner_claim_families(claims, merged) == {10, 12, 20}

    def _mixed(links: list[dict[str, Any]]) -> dict[int, bool]:
        return {r["root"]: r["mixed"] for r in bs.join_owner_claims(claims, merged, links)}
    out = bs.join_owner_claims(claims, merged, [])
    assert {(r["root"], r["id"]) for r in out} == {(10, 5), (20, 3)}
    assert _mixed([]) == {10: False, 20: False}
    assert all(r["foreign_fields"] == [] and r["foreign_kids"] is False for r in out)
    lk = {"entity_id": 12, "key_type": "customer_code", "key_value": "erp:kingdee|C2", "source": "erp:kingdee", "linked_by": "auto"}
    assert _mixed([lk]) == {10: True, 20: False}, "并进来的那条名下的编号也算这位客户的"
    assert _mixed([{**lk, "source": "crm:hubspot"}]) == {10: False, 20: False}, "这个 CRM 自己登记的编号不算「别的来源」"
    assert _mixed([{**lk, "linked_by": "claimed"}]) == {10: False, 20: False}, "对方自报登记的不算"
    for fp in ("phone_fp", "email_fp", "channel_fp"):
        assert _mixed([{**lk, "key_type": fp}]) == {10: False, 20: False}, "手机 / 邮箱 / 渠道身份指纹不算（接待、询盘都会登记）"
    assert _mixed([{**lk, "entity_id": 20, "key_type": "lucia_id", "source": "lucia"}]) == {10: False, 20: True}
    # 别的来源直接记在客户身上的字段 / 名下的单据（都按合并族算·不含这条说法自己的来源与人工确认）
    facts = [{"entity_id": 12, "source": "doc", "field": "statement_closing"}, {"entity_id": 10, "source": "crm:hubspot", "field": "city"},
             {"entity_id": 10, "source": "human", "field": "receivable"}, {"entity_id": 10, "source": "chat:whatsapp", "field": "price_objection"},
             {"entity_id": 20, "source": "crm:hubspot", "field": "deal:1:amount"}]
    kids = [{"entity_id": 12, "source": "ecom:shopee"}, {"entity_id": 10, "source": "human"}, {"entity_id": 20, "source": "crm:zoho"}]
    got = {r["root"]: r for r in bs.join_owner_claims(claims, merged, [], facts, kids)}
    assert got[10]["foreign_fields"] == ["price_objection", "statement_closing"] and got[10]["foreign_kids"] is True
    assert got[20]["foreign_fields"] == ["deal:1:amount"] and got[20]["foreign_kids"] is False, "另一个 CRM 记的算别的来源；自己记的单据不算"
    assert all(r["foreign_kids"] for r in bs.join_owner_claims(claims, merged, [], [], [], overflow=True)), "没取全 → 一律按有"
    assert bs.other_source("erp:kingdee") and bs.other_source("lucia") and bs.other_source("chat:wecom") and bs.other_source("doc")
    assert not bs.other_source("human") and not bs.other_source("")


def test_真库读别的来源的两句_排掉人工确认_取满按没取全() -> None:
    src = inspect.getsource(bs.PgSession.owner_claims)
    assert src.count("source <> 'human'") == 2 and "voided_at IS NULL" in src
    assert "bizview_relations r JOIN bizview_assertions a" in src and "r.parent_id = ANY($2::bigint[])" in src
    assert "overflow=max(len(facts), len(kids)) >= OWNER_FOREIGN_LIMIT" in src
    assert "skip = srcs if len(srcs) == 1 else []" in src, "不止一个 CRM 时不在库里排掉任何来源（另一个 CRM 记的金额也算别的来源）"


def test_搁置规则_纯函数() -> None:
    def row(root: int, src: str, owner: str, *, conf: Any = None, mixed: bool = False, fields: Any = (), kids: bool = False
            ) -> dict[str, Any]:
        return {"root": root, "source": src, "value_json": f'"{owner}"', "confidence": conf, "mixed": mixed,
                "foreign_fields": list(fields), "foreign_kids": kids}
    live, held = bo.split_claims([row(1, "crm:a", "赵敏"), row(1, "crm:a", "小李", conf=0.85, mixed=True),
                                  row(2, "crm:a", "赵敏", conf=0.85), row(2, "crm:a", " 赵敏 ", conf=0.85),
                                  row(3, "crm:a", "赵敏", conf=0.85), row(3, "crm:a", "小李", conf=0.85),
                                  row(3, "crm:b", "陈晨", conf=0.85), row(4, "crm:a", "赵敏", mixed=True),
                                  row(5, "crm:a", "", conf=0.85, mixed=True),
                                  row(6, "crm:a", "小李", conf=0.85, fields=["statement_closing"]),      # 别的来源记的钱类字段
                                  row(7, "crm:a", "小李", conf=0.85, fields=["contact_person", "city"]),  # 不是钱
                                  row(8, "crm:a", "小李", conf=0.85, kids=True),                          # 名下有别的来源的单据
                                  row(9, "crm:a", "赵敏", fields=["receivable"], kids=True)])             # 按编号对上的：照常
    assert sorted(live) == [(1, "crm:a", "赵敏"), (2, "crm:a", "赵敏"), (2, "crm:a", "赵敏"), (3, "crm:b", "陈晨"),
                            (4, "crm:a", "赵敏"), (7, "crm:a", "小李"), (9, "crm:a", "赵敏")], "同一个人的两种写法（多了空白）不算两个说法"
    assert sorted(held) == [(1, "crm:a", "小李", "name_only"), (3, "crm:a", "小李", "disputed"), (3, "crm:a", "赵敏", "disputed"),
                            (6, "crm:a", "小李", "name_only"), (8, "crm:a", "小李", "name_only")]
    assert bo._by_name(0.85) and not bo._by_name(None) and not bo._by_name(1.0) and not bo._by_name("x") and not bo._by_name(True)


def test_字段分类读不出时按钱算(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import bizview_policy as pol

    def _boom(field: Any, cls: Any = None) -> bool:
        raise RuntimeError("x")
    monkeypatch.setattr(pol, "is_money_field", _boom)
    assert bo._money_field("city") is True
    assert bo._other_systems({"mixed": False, "foreign_kids": False, "foreign_fields": ["city"]}) is True


def test_CRM公司线索里只有这家CRM自己的编号_负责人说法一律标只凭名称() -> None:
    """CRM 公司的线索 = 这家 CRM 自己的客户编号 + 名称。这个编号对不上任何别的系统的记录——它与别的系统的数之间只可能靠名称对上，
    所以负责人说法一律标「只凭名称」。哪天 crm_sync 给公司线索带上了能和别的系统对上的硬编号（税号 / 进销存客户编码…），这把锁会红——
    那时要改成「按实际怎么对上的来标」。"""
    probe, _display = bv._probe(EID, "customer", "crm:hubspot", {"crm": "hubspot:1", "name": REAL, "domain": "huakang.test"})
    assert probe.keys == {("customer_code", "crm:hubspot|1")}, "只有这家 CRM 自己的编号（按 crm:<厂商> 归户）"
    src = inspect.getsource(crm_sync.record_bizview)
    assert 'key = {"crm": f"{provider}:{r[\'external_id\']}", "name": r.get("name") or ""}' in src
    assert 'kw["confidence"] = NAME_ONLY_CONF' in src and 'if field_ == "owner":' in src
    assert bo._AUTO_LINE == m.AUTO and bo.NAME_ONLY_CONF < m.AUTO


# ── 自己手录的询盘，请经理改派给自己 ───────────────────────────────────────────────
async def test_自己手录的询盘改派给自己_只算接待过_金额不放开(mem: Any) -> None:
    c2 = await _real_customer()
    await mem["docs"].insert(ir.CFG, EID, {"pool": [6], "rr": 0}, status="active", ref="cfg")
    did = await ir.manual(LI, {"text": "老客户想加单", "contact": REAL_PHONE, "name": "张先生"})   # 小李自己录、填的是别人客户的手机号
    await omni_link.drain()
    assert await _owners(c2) == {}
    await ir.assign(MGR, did, 5)                                  # 经理：「这条是小李录的，派给小李」
    await omni_link.drain()
    bo.reset_cache()
    assert await _owners(c2) == {5: omni_link.INQUIRY_AUTO_VIA}
    assert await bv.money_can_see(EID, LI, c2) is False
    assert await bv.can_see(EID, LI, c2) is True, "只算接待过：看得到这位客户"
    r = await api.bizview_entity(c2, legal_entity="", user=LI)
    assert r["money_scope"] == "none" and "4321" not in stable(r)
    doc = await mem["docs"].get(ir.KIND, EID, did)
    assert doc["owner_uid"] == 5 and doc["status"] == "assigned", "询盘本身照常派给了他（这条没改）"


async def test_别人录的询盘改派给他_照旧算负责人(mem: Any) -> None:
    """正向：经理把别人手录的 / 自己录的询盘改派给某人，他就是负责人、金额放开——**限这条询盘新建的客户**。
    （「收紧」）按新契约改：原来这里录的是别人客户的手机号（对上了一位老客户），那种现在改派只算接待过（锁在
    test_fix1375_r5_inquiry_assign.py）；这里换成两位新客户，「不是录的人被派到 = 负责人」这一半照旧成立。"""
    from poc_pharma.shared import omni_events
    c2 = await _real_customer()
    await mem["docs"].insert(ir.CFG, EID, {"pool": [6], "rr": 0}, status="active", ref="cfg")

    async def _lead(did: int, amount: str) -> int:
        lead = int(await omni_events._inquiry_entity(EID, did) or 0)
        assert lead and lead != c2
        assert await bv.record_assertion(EID, source="human", source_ref=f"h-{did}", entity_kind="customer",
                                         entity_key={"entity_id": lead}, field="receivable", value=amount, by_uid=1) is not None
        return lead
    did = await ir.manual(LI, {"text": "新客户想订货", "contact": "13712345678", "company": "新开的一家公司"})   # 小李录的
    await omni_link.drain()
    n1 = await _lead(did, "2468")
    await ir.assign(MGR, did, 6)                                  # 派给赵敏（不是录的人）
    await omni_link.drain()
    bo.reset_cache()
    assert (await _owners(n1))[6] == "inquiry" and await bv.money_can_see(EID, ZHAO, n1) is True
    assert await bv.money_can_see(EID, LI, n1) is False
    did2 = await ir.manual(MGR, {"text": "客户来电要报价", "contact": "13787654321", "company": "另一家新公司"})   # 经理自己录的
    await omni_link.drain()
    n2 = await _lead(did2, "1357")
    await ir.assign(BOSS, did2, 5)
    await omni_link.drain()
    bo.reset_cache()
    assert (await _owners(n2))[5] == "inquiry" and await bv.money_can_see(EID, LI, n2) is True
    assert await _owners(c2) == {}


# ── 改商机确认卡看旧金额先过企业开关 ───────────────────────────────────────────────
async def test_关了员工看金额_业务全景里没记这位客户_确认卡也不显示旧金额(real: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import crm_store as store
    from poc_pharma.shared import crm_writeback as cw
    from poc_pharma.tests.unit.test_fix1375_f2_crm_deal import ZHAO as Z21
    from poc_pharma.tests.unit.test_fix1375_f2_crm_deal import _seed
    await _seed(real)                                             # CRM 负责人是赵敏；业务全景里没记这位客户 → 走「CRM 自己的负责人」那一支
    monkeypatch.setattr(bv, "staff_money_on", lambda eid: False)
    bo.reset_cache()
    res = await cw.draft(Z21, "dash:7:21:abc", {"action": "update_deal", "target": "华康续约", "deal_amount": "1200"})
    assert res.get("ok"), "负责人照常能改自己客户的商机（开关管的是看不看得到数）"
    lines = real.cards[-1]["lines"]
    assert f"金额：{cw.AMOUNT_HIDDEN} → 1200.00" in lines and "1000" not in stable(lines)
    deal, company = await store.get(7, "hubspot", "deal", "D1"), await store.get(7, "hubspot", "company", "1")
    assert deal and company
    assert await bo.crm_deal_owner_ok(7, Z21, "hubspot", deal, company) is True
    assert await bo.crm_deal_money_ok(7, Z21, "hubspot", deal, company) is False
    # 开关开着：照常显示（正向）
    monkeypatch.setattr(bv, "staff_money_on", lambda eid: True)
    res = await cw.draft(Z21, "dash:7:21:abc", {"action": "update_deal", "target": "华康续约", "deal_amount": "1300"})
    assert res.get("ok") and "金额：1000.00 → 1300.00" in real.cards[-1]["lines"]


def test_看金额先过开关_两处都在() -> None:
    from poc_pharma.shared import crm_writeback as cw
    rel = inspect.getsource(bo._crm_deal_rel)
    assert rel.index("if money and not bv.staff_money_on(int(eid)):") < rel.index("designated_owner")
    assert "staff_money_on" in inspect.getsource(cw._deal_access)


async def test_负责人说法被搁置时_CRM自己的商机仍按CRM里的负责人认(real: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """搁置的是「凭 CRM 负责人看这位客户在别的系统里的金额」；CRM 自己这条商机归谁，仍按 CRM 里这条商机 / 它的公司写的负责人认——
    真负责人照常能改自己的商机，建同名公司的人对别人的商机什么也得不到。"""
    from poc_pharma.shared import crm_model as cm
    from poc_pharma.shared import crm_store as store
    from poc_pharma.tests.unit.test_c3_crm_sync import USER, _connect
    from poc_pharma.tests.unit.test_fix1375_f2_crm_deal import ZHAO as Z21
    name = "华康医疗器械有限公司"
    await _connect()
    a = await bv.record_assertion(7, source="erp:kingdee", source_ref="k1", entity_kind="customer",
                                  entity_key={"lucia_id": "C1", "name": name}, field="receivable", value="4321")
    e = int(bv._store.state.assertions[a]["entity_id"])
    rows = []
    for r in (cm.company("1", name, owner="赵敏"), cm.company("99", name, owner="小李"),
              cm.deal("D1", "华康续约", stage="Proposal", amount="1000", close_date="2026-12-01", company_id="1", owner="赵敏")):
        assert r
        row = {**await store.prepare(r, 7), "rx_hit": False, "tainted": False}
        rows.append(row)
    await real.mem.upsert_records(7, "hubspot", rows)
    monkeypatch.setattr(crm_sync, "_bizview", lambda: bv)
    assert await crm_sync.record_bizview(7, "hubspot", [r for r in rows if r["kind"] == "company"])
    bo.reset_cache()
    li = {**USER, "enterprise_id": 7}
    # 与 R1 合并后：赵敏那条（编号 1）按名称并到进销存客户上 → 搁置；小李那条（编号 99·同一个 CRM 里编号不同）另起一个空壳，不在这位客户身上
    assert await bo.held_uids(7, e) == {21}
    shell = next(int(a["entity_id"]) for a in bv._store.state.assertions.values()
                 if a["field"] == "owner" and a["source_ref"] == "hubspot:company:99")
    assert shell != e and await bv.owner_roots(7, li) == {shell}
    for who in (li, Z21):
        assert await bv.money_can_see(7, who, e) is False, "进销存的应收：两个人都不凭 CRM 负责人说法看"
    deal = next(r for r in rows if r["kind"] == "deal")
    co1 = next(r for r in rows if r["kind"] == "company" and r["external_id"] == "1")
    co99 = next(r for r in rows if r["kind"] == "company" and r["external_id"] == "99")
    assert await bo.crm_deal_owner_ok(7, Z21, "hubspot", deal, co1) is True
    assert await bo.crm_deal_money_ok(7, Z21, "hubspot", deal, co1) is True
    assert await bo.crm_deal_owner_ok(7, li, "hubspot", deal, co1) is False
    assert await bo.crm_deal_money_ok(7, li, "hubspot", deal, co1) is False
    # 小李自己那条空壳公司下、他自己建的商机：是他的（CRM 自己的数）
    own = {**deal, "external_id": "D99", "data": {**(deal.get("data") or {}), "owner": "小李"}, "refs": {"company": "99"}}
    assert await bo.crm_deal_owner_ok(7, li, "hubspot", own, co99) is True
    assert await bo.crm_deal_owner_ok(7, Z21, "hubspot", own, co99) is False
    # 老板指定了负责人 → 以指定的为准（指定了小李：赵敏不再能改；这是老板的决定）
    await bv.set_owner(7, e, 20, by_uid=1)
    assert await bo.crm_deal_owner_ok(7, li, "hubspot", deal, co1) is True
    assert await bo.crm_deal_owner_ok(7, Z21, "hubspot", deal, co1) is False


# ── ⚪：留痕记上给了谁 ─────────────────────────────────────────────────────────────────
async def test_指定负责人与绑定CRM负责人的留痕_记给了哪个账号_不记姓名(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import observability
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(bv, "_audit", lambda event, **kw: seen.append((event, kw)))
    monkeypatch.setattr(observability, "log_decision", lambda event, **kw: seen.append((event, kw)))
    c2 = await _real_customer()
    await bv.set_owner(EID, c2, 5, by_uid=2)
    await bv.set_owner(EID, c2, None, by_uid=2)
    await bo.bind(EID, "crm:hubspot", "7788123", 6, by_uid=1)
    await bo.bind(EID, "crm:hubspot", "zhao@x.test", None, by_uid=1)
    got = [(ev, kw) for ev, kw in seen if ev in ("bizview_owner_set", "bizview_owner_map")]
    assert got == [("bizview_owner_set", {"eid": EID, "id": c2, "uid": 2, "to_uid": 5}),
                   ("bizview_owner_set", {"eid": EID, "id": c2, "uid": 2, "to_uid": None}),
                   ("bizview_owner_map", {"eid": EID, "source": "crm:hubspot", "bound": True, "by": 1, "to_uid": 6}),
                   ("bizview_owner_map", {"eid": EID, "source": "crm:hubspot", "bound": False, "by": 1, "to_uid": None})]
    blob = stable(got)
    for bad in ("7788123", "zhao@x.test", "赵敏", "小李"):
        assert bad not in blob, "不记 CRM 里的负责人写法、不记姓名邮箱"
