# ruff: noqa: N802, N806
"""老板决定落地 R5（三）：CRM 里填的联系方式只当「对方自报」。

真 `bizview` + 真 `bizview_owners` + 真 `crm_sync.record_bizview` + 真 `omni_link` + 真 `inquiry_router`（都用内存库·不连任何服务）。
原来：`crm_sync` 把 CRM 联系人的手机 / 邮箱指纹挂到所属的 CRM 公司上之后，这个号码就成了那条公司的硬编号——员工把别人客户的手机号
填成自己 CRM 公司的联系人，之后这个号码的聊天往来、询盘、电商订单都认到他那条公司上；钱一来 R3 的搁置会生效，但不是钱的往来内容
（聊天、询盘、联系记录）不触发搁置，他作为那条公司在 CRM 里的负责人看得到。
现在的口径：
  - **只来自 CRM 联系人资料的手机 / 邮箱指纹不算硬编号**（`bizview_links.linked_by='crm_contact'`）：别的来源凭这个号码进来，
    不自动认到那条 CRM 公司上——照常另记一条（号码登记到新的那条名下），并提一条「待确认」（原因写明是 CRM 里填的联系方式）；
    老板 / 经理确认是同一位客户之后才连上，之后同一个号码自动认。
  - 这个号码**同时**有可信来源（进销存 / 客户名册 / Lucia 自己的订单与客户资料）登记在同一位客户名下 → 照旧自动认。
  - CRM 联系人的号码对上了别的客户名下**已登记**的号码：不抢、不把 CRM 资料记到那位客户上，只提一条待确认（把握 0.85·不是 0.95）。
  - 兜底（与 R3 的搁置同一处判定 `bizview_owners.split_claims`）：别的来源的**往来**（聊天 / 询盘 / 预约）直接落在 CRM 记录所在的
    那一条上、又没有人确认过这层关系 → CRM 负责人说法先不算。
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import bizview_api as api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_match as m
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import bizview_store as bs
from poc_pharma.shared import crm_sync, omni_events, omni_link
from poc_pharma.shared import inquiry_router as ir
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import (
    EID,
    LI,
    MGR,
    REAL_PHONE,
    ZHAO,
    _owners,
    _real_customer,
)
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import mem as mem  # noqa: F401 (夹具)

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
VICTIM_PHONE = "13566667777"        # 别人客户的手机号（还没登记在任何客户名下）
VICTIM_MAIL = "wang@victim.test"
SHELL = "李氏商贸有限公司"            # 小李在 CRM 里自己建的公司
ONLY_CRM = "安和科技有限公司"         # 只在 CRM 里有的正常客户（负责人赵敏）
ANHE_PHONE = "13612340000"


def _fp(phone: str = "", email: str = "") -> dict[str, str]:
    out = {}
    if phone:
        out["phone_fp"] = str(bv.fingerprint("phone", phone, eid=EID))
    if email:
        out["email_fp"] = str(bv.fingerprint("email", email, eid=EID))
    return out


def _company(ext: str, name: str, owner: str) -> dict[str, Any]:
    return {"kind": "company", "external_id": ext, "name": name, "data": {"owner": owner}, "refs": {},
            "tainted": True, "rx_hit": False, "updated_at": None}


def _contact(ext: str, company: str, phone: str = "", email: str = "") -> dict[str, Any]:
    return {"kind": "contact", "external_id": ext, "name": "张先生", "data": {}, "refs": {"company": company},
            "tainted": True, "rx_hit": False, "updated_at": None, **_fp(phone, email)}


async def _sync(monkeypatch: pytest.MonkeyPatch, *rows: dict[str, Any], provider: str = "hubspot") -> None:
    monkeypatch.setattr(crm_sync, "_bizview", lambda: bv)
    assert await crm_sync.record_bizview(EID, provider, list(rows))
    bo.reset_cache()


def _ent_of(ext: str, provider: str = "hubspot") -> int:
    ref = f"{provider}:company:{ext}"
    return int(max((a for a in bv._store.state.assertions.values() if a["source_ref"] == ref), key=lambda a: a["id"])["entity_id"])


def _link(phone: str = "", email: str = "") -> dict[str, Any]:
    (kt, kv), = _fp(phone, email).items()
    return next(lk for lk in bv._store.state.links if lk["key_type"] == kt and lk["key_value"] == kv)


def _pend(a: int, b: int) -> list[dict[str, Any]]:
    return [p for p in bv._store.state.pending.values() if {p["entity_a"], p["entity_b"]} == {a, b}]


def _fields(ent: int) -> set[tuple[str, str]]:
    return {(a["source"], a["field"]) for a in bv._store.state.assertions.values() if a["entity_id"] == ent}


async def _root(ent: int) -> int:
    async with bv._store.session() as s:
        return int(await s.root(EID, ent))


async def _shell(monkeypatch: pytest.MonkeyPatch, name: str = SHELL) -> int:
    """小李在 CRM 里自己建一条公司、负责人填自己，再把别人客户的手机号 / 邮箱填成这条公司的联系人。"""
    await _sync(monkeypatch, _company("99", name, "小李"), _contact("c1", "99", phone=VICTIM_PHONE),
                _contact("c2", "99", email=VICTIM_MAIL))
    return _ent_of("99")


async def _whatsapp(phone: str, uid: str, text: str = "上次那批货什么时候到") -> tuple[dict[str, Any], int]:
    """这个号码从 WhatsApp 发来一条消息（与 channels/router 同一个调法：号码是平台给的·strong=verified）。→ (渠道身份, 往来记在哪条上)"""
    lk = await omni_link.observe(EID, channel="whatsapp", uid=uid, phone=phone, name="王姐", strong="verified")
    rid = await omni_link.interaction(EID, channel="whatsapp", uid=uid, direction="in", text=text, link=lk, force=True)
    assert lk is not None and rid is not None
    return lk, int(bv._store.state.assertions[rid]["entity_id"])


async def _ecom(phone: str, no: str = "SO1") -> int:
    """电商订单（只凭买家手机号认客户）→ 订单归到了哪位客户名下。"""
    a = await bv.record_assertion(EID, source="ecom:shopee", source_ref=f"ecom:shopee:{no}", entity_kind="order",
                                  entity_key={"order_no": no, "customer": {"phone": phone}}, field="total_amount", value="7777")
    order = int(bv._store.state.assertions[a]["entity_id"])
    (parent,) = [pa for (_e, c, pa, _r) in bv._store.state.relations if c == order]
    return int(parent)


async def _cant_see(user: dict[str, Any], *ents: int) -> None:
    for e in ents:
        assert await bv.can_see(EID, user, e) is False and await bv.money_can_see(EID, user, e) is False
        with pytest.raises(Exception) as ei:
            await api.bizview_entity(e, legal_entity="", user=user)
        assert getattr(ei.value, "status_code", None) == 404


# ── ① 员工自建 CRM 公司 + 填别人客户的手机号 ────────────────────────────────────────────
async def test_自建CRM公司填别人客户的手机号_之后这个号码的聊天不认到他那条上_他看不到(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    x = await _shell(monkeypatch)
    assert await bv.owner_roots(EID, LI) == {x}, "这条公司是他在 CRM 里的（只有 CRM 的数）：照常是负责人"
    before = _fields(x)
    lk, n = await _whatsapp(VICTIM_PHONE, "wa-victim-1")
    assert lk["entity_id"] is None and lk["status"] == "pending", "渠道身份没有自动连到他那条公司上（进「客户身份 · 待确认」）"
    assert n != x and await _root(n) != x, "往来另记一条，没落在他那条公司上"
    assert _fields(x) == before, "他那条公司上一个字没多"
    bo.reset_cache()
    await _cant_see(LI, n)
    r = await api.bizview_entity(x, legal_entity="", user=LI)
    assert "interaction" not in stable(r) and not [e for e in r["timeline"] if e["field"] in ("interaction", "channel_identity")]
    assert await bv.owner_roots(EID, LI) == {x} and (await bo.overview(EID))["held"] == 0
    # 老板 / 经理在业务全景「待确认」里看得到这一对，原因写明是 CRM 里填的联系方式
    (p,) = _pend(x, n)
    assert p["status"] == "pending" and p["score"] == pytest.approx(bv.CRM_CONTACT_SCORE) and p["reasons"] == bv.CRM_CONTACT_NOTE
    assert bv.CRM_CONTACT_SCORE < m.AUTO and "CRM 里填的联系方式" in bv.CRM_CONTACT_NOTE
    shown = [q for q in await bv.list_pending(EID) if q["id"] == p["id"]]
    assert len(shown) == 1 and shown[0]["reasons"] == bv.CRM_CONTACT_NOTE
    # 同一个号码再来：认到新的那条上（不再各建一条），仍然不是他那条公司
    _lk2, n2 = await _whatsapp(VICTIM_PHONE, "wa-victim-1", "还有一件事")
    assert await _root(n2) == await _root(n) != x


async def test_自建CRM公司填别人客户的手机号_电商订单与询盘也不认到他那条上(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    x = await _shell(monkeypatch)
    before = _fields(x)
    buyer = await _ecom(VICTIM_PHONE)                              # 电商订单：只凭买家手机号
    assert buyer != x and not [1 for (_e, _c, pa, _r) in bv._store.state.relations if pa == x], "订单没挂到他那条公司名下"
    assert len(_pend(x, buyer)) == 1
    assert await _ecom(VICTIM_PHONE, "SO2") == buyer, "同一个号码的第二单认到同一位买家上"
    await mem["docs"].insert(ir.CFG, EID, {"pool": [5], "rr": 0}, status="active", ref="cfg")
    did = await ir.ingest(EID, text="想订一批货", contact=VICTIM_MAIL, name="王姐", source="web")   # 询盘：对方留的邮箱
    await omni_link.drain()
    lead = int(await omni_events._inquiry_entity(EID, int(did or 0)) or 0)
    assert lead and lead != x and await _root(lead) != x
    assert await _owners(x) == {}, "自动分到询盘的小李没有因此和他那条公司多一层关系"
    assert _fields(x) == before
    bo.reset_cache()
    assert await bv.owner_roots(EID, LI) == {x}
    await _cant_see(LI, buyer)
    assert await bv.money_can_see(EID, LI, lead) is False, "询盘自动分到他：只算接待过（原口径）"
    r = await api.bizview_entity(x, legal_entity="", user=LI)
    assert "7777" not in stable(r) and not [e for e in r["timeline"] if e["field"] == "inquiry"]


async def test_只读认人_只凭CRM里填的联系方式_认不出只给候选(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    x = await _shell(monkeypatch)
    for hints in ({**_fp(VICTIM_PHONE), "claimed": True}, _fp(VICTIM_PHONE), {**_fp(email=VICTIM_MAIL), "source": "ecom:shopee"}):
        got = await bv.resolve_entity(EID, "customer", hints)
        assert got["entity_id"] is None and got["confidence"] == pytest.approx(bv.CRM_CONTACT_SCORE)
        assert [(c["entity_id"], c["score"], c["reasons"]) for c in got["candidates"]] == [(x, bv.CRM_CONTACT_SCORE, [bv.CRM_CONTACT_NOTE])]
    ent, conf, _c = await omni_link.resolve(EID, "customer", {**_fp(VICTIM_PHONE), "claimed": True})
    assert ent is None and conf < omni_link.thresholds()[0], "低于自动线 → omni_link.add_owner 不会据此给人记客户关系"
    assert await omni_link.add_owner(EID, {**_fp(VICTIM_PHONE), "claimed": True}, 5, via="interaction") is False


async def test_CRM联系人的指纹记成crm_contact_公司自己的编号照旧是硬编号(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    x = await _shell(monkeypatch)
    for lk in (_link(phone=VICTIM_PHONE), _link(email=VICTIM_MAIL)):
        assert (lk["entity_id"], lk["linked_by"], lk["source"]) == (x, bv.CRM_CONTACT_BY, "crm:hubspot")
    code = next(lk for lk in bv._store.state.links if lk["key_type"] == "customer_code" and lk["entity_id"] == x)
    assert code["linked_by"] == "auto" and code["key_value"] == "crm:hubspot|99"
    assert len(bv.CRM_CONTACT_BY) <= 16, "bizview_links.linked_by 是 VARCHAR(16)"
    # 同一条公司再同步一遍（按 CRM 编号硬对上）：不重复记、不改记法
    n_links = len(bv._store.state.links)
    await _sync(monkeypatch, _company("99", SHELL, "小李"), _contact("c1", "99", phone=VICTIM_PHONE))
    assert len(bv._store.state.links) == n_links and _link(phone=VICTIM_PHONE)["linked_by"] == bv.CRM_CONTACT_BY


# ── ② 真实客户的号码已由可信来源登记：照旧自动认 ─────────────────────────────────────────
async def test_号码已由进销存登记在真实客户名下_往来照旧自动认到真实客户_CRM联系人抢不走(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _real_customer()                                   # 进销存来的真实客户：手机号已登记（可信来源）
    assert _link(phone=REAL_PHONE)["linked_by"] == "auto"
    await _sync(monkeypatch, _company("99", SHELL, "小李"), _contact("c1", "99", phone=REAL_PHONE))   # 小李把这个号填成自己公司的联系人
    x = _ent_of("99")
    assert x != c2
    lk0 = _link(phone=REAL_PHONE)
    assert (lk0["entity_id"], lk0["linked_by"]) == (c2, "auto"), "号码还在真实客户名下"
    assert ("crm:hubspot", "contact_fp") in _fields(x) and ("crm:hubspot", "contact_fp") not in _fields(c2), \
        "CRM 联系人这条资料记在它自己的公司上，不记到真实客户身上"
    (p,) = _pend(x, c2)
    assert p["score"] == pytest.approx(bv.CRM_CONTACT_SCORE) and p["reasons"] == bv.CRM_CONTACT_NOTE, "只提一条待确认（不是 0.95 的「不同编号」）"
    lk, n = await _whatsapp(REAL_PHONE, "wa-real-1")
    assert lk["entity_id"] == c2 and lk["status"] == "auto" and n == c2, "这个号码的往来照旧自动认到真实客户"
    assert await _ecom(REAL_PHONE) == c2
    bo.reset_cache()
    await _cant_see(LI, c2)


async def test_先被填进CRM联系人_可信来源后登记_号码归到真实客户_之后自动认(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _sync(monkeypatch, _company("99", SHELL, "小李"), _contact("c1", "99", phone=REAL_PHONE))   # 先：CRM 联系人里填了这个号
    x = _ent_of("99")
    assert _link(phone=REAL_PHONE)["linked_by"] == bv.CRM_CONTACT_BY
    c2 = await _real_customer()                                   # 后：进销存的真实客户带着编号 + 这个手机号进来
    assert c2 != x, "不因为 CRM 里填的号码把进销存的客户并到他那条公司上"
    lk0 = _link(phone=REAL_PHONE)
    assert (lk0["entity_id"], lk0["linked_by"], lk0["source"]) == (c2, "auto", "erp:kingdee"), "可信来源登记 → 号码归到真实客户名下"
    assert len(_pend(x, c2)) == 1 and _pend(x, c2)[0]["reasons"] == bv.CRM_CONTACT_NOTE
    lk, n = await _whatsapp(REAL_PHONE, "wa-real-2")
    assert lk["entity_id"] == c2 and n == c2
    bo.reset_cache()
    assert await bv.owner_roots(EID, LI) == {x}, "他那条公司上仍然只有他自己在 CRM 里填的东西"
    await _cant_see(LI, c2)
    r = await api.bizview_entity(x, legal_entity="", user=LI)
    assert "4321" not in stable(r)


async def test_客户名册把同一个号码登记在同一位CRM客户名下_这个号码转正_之后自动认(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _sync(monkeypatch, _company("7", ONLY_CRM, "赵敏"), _contact("c7", "7", phone=ANHE_PHONE))
    r7 = _ent_of("7")
    assert _link(phone=ANHE_PHONE)["linked_by"] == bv.CRM_CONTACT_BY
    # Lucia 客户名册里同名的这位客户（系统编号 C7·登记的电话就是这个号）→ 按名称并上来、号码由可信来源确认
    a = await bv.record_assertion(EID, source="lucia", source_ref="lucia:customer:C7", entity_kind="customer",
                                  entity_key={"lucia_id": "C7", "name": ONLY_CRM, "phone": ANHE_PHONE}, field="tier", value="A")
    assert int(bv._store.state.assertions[a]["entity_id"]) == r7
    lk0 = _link(phone=ANHE_PHONE)
    assert (lk0["entity_id"], lk0["linked_by"], lk0["source"]) == (r7, "auto", "lucia")
    lk, n = await _whatsapp(ANHE_PHONE, "wa-anhe-9")
    assert lk["entity_id"] == r7 and lk["status"] == "auto" and n == r7, "CRM 里有电话的老客户发 WhatsApp 来照旧认得出"
    # 对方自报的（聊天 / 询盘）与单据识别来的同一个号码不算「可信来源登记」：不转正
    await _sync(monkeypatch, _company("8", "另一家只在CRM里的公司", "赵敏"), _contact("c8", "8", phone="13600001111"))
    r8 = _ent_of("8")
    a = await bv.record_assertion(EID, source="doc", source_ref="doc:business_card:1", entity_kind="customer",
                                  entity_key={"name": "另一家只在CRM里的公司", "phone": "13600001111"}, field="contact_person",
                                  value="张先生")
    assert int(bv._store.state.assertions[a]["entity_id"]) == r8, "名片按名称并到这条公司上（没变）"
    assert _link(phone="13600001111")["linked_by"] == bv.CRM_CONTACT_BY, "名片是员工传的：不把 CRM 里填的号码转正"


# ── ③ 只在 CRM 里有的正常客户：第一条消息进待确认，确认后连上，之后自动认 ───────────────────
async def test_只在CRM里的正常客户第一条消息_进待确认_确认后连上_之后同号码自动认_负责人看得到(mem: Any, monkeypatch: pytest.MonkeyPatch
                                                                    ) -> None:
    await _sync(monkeypatch, _company("7", ONLY_CRM, "赵敏"), _contact("c7", "7", phone=ANHE_PHONE))
    r7 = _ent_of("7")
    assert await bv.owner_roots(EID, ZHAO) == {r7}, "只在 CRM 里有的客户：负责人照旧自动认"
    lk, n = await _whatsapp(ANHE_PHONE, "wa-anhe-1")
    assert lk["entity_id"] is None and lk["status"] == "pending" and n != r7, "第一条消息：不自动认，进待确认"
    assert [c["entity_id"] for c in (await omni_link.pending_view(EID))[0]["candidates"]] == [r7], "「客户身份」待确认里候选就是这位 CRM 客户"
    (p,) = _pend(r7, n)
    bo.reset_cache()
    await _cant_see(ZHAO, n)                                      # 确认之前：CRM 负责人看不到这条往来
    res = await api.bizview_pending_decide(api.BizviewPendingBody(id=int(p["id"]), action="merge"), user=MGR)   # 经理确认：是同一位
    assert res["ok"] is True and await _root(n) == await _root(r7)
    root = await _root(r7)
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == {root} and (await bo.overview(EID))["held"] == 0, "确认过的往来不让负责人说法被搁置"
    assert await bv.can_see(EID, ZHAO, root) is True
    r = await api.bizview_entity(root, legal_entity="", user=ZHAO)
    assert [e for e in r["timeline"] if e["field"] == "interaction"], "负责人现在看得到这位客户的往来"
    # 之后同一个号码：自动认
    got = await bv.resolve_entity(EID, "customer", {**_fp(ANHE_PHONE), "claimed": True})
    assert got["entity_id"] == root and got["confidence"] == 1.0
    _lk3, n3 = await _whatsapp(ANHE_PHONE, "wa-anhe-1", "再问一下")
    assert await _root(n3) == root
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == {root}, "合并之后新来的往来（记在根上）也不让负责人说法被搁置"
    assert await _root(await _ecom(ANHE_PHONE)) == root
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == set() and (await bo.overview(EID))["held"] == 1, \
        "名下来了别的来源的订单（有金额）→ R3 的搁置照旧生效，等指定"
    await _cant_see(LI, root)
    # CRM 再同步这位联系人：不重复提待确认、号码不挪回去
    n_pend = len(bv._store.state.pending)
    await _sync(monkeypatch, _contact("c7", "7", phone=ANHE_PHONE))
    assert len(bv._store.state.pending) == n_pend and await _root(int(_link(phone=ANHE_PHONE)["entity_id"])) == root


async def test_老板说不是同一位_之后这个号码认到新的那条上_CRM负责人看不到(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _sync(monkeypatch, _company("7", ONLY_CRM, "赵敏"), _contact("c7", "7", phone=ANHE_PHONE))
    r7 = _ent_of("7")
    _lk, n = await _whatsapp(ANHE_PHONE, "wa-anhe-1")
    (p,) = _pend(r7, n)
    await bv.decide_pending(EID, int(p["id"]), "split", by_uid=1)
    _lk2, n2 = await _whatsapp(ANHE_PHONE, "wa-anhe-1", "再问一下")
    assert await _root(n2) == n != r7
    await _sync(monkeypatch, _contact("c7", "7", phone=ANHE_PHONE))        # CRM 再同步：不把这一对重新提出来
    assert [q["status"] for q in _pend(r7, n)] == ["split"]
    bo.reset_cache()
    await _cant_see(ZHAO, n)
    assert await bv.owner_roots(EID, ZHAO) == {r7}


# ── 自报线索的原有口径没被放松 ──────────────────────────────────────────────────────────
async def test_对方自报的号码不动已有记录名下的CRM登记_也不据此提两条已有记录是同一个(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    x = await _shell(monkeypatch)
    c2 = await _real_customer()
    n_pend = len(bv._store.state.pending)
    # 聊天里（自报）一条线索：渠道身份没见过、手机号是真实客户的（硬对上）、邮箱是小李填在 CRM 联系人里的那个
    a = await bv.record_assertion(EID, source="chat:telegram", source_ref="omni:chat:1", entity_kind="customer",
                                  entity_key={"phone": REAL_PHONE, "email": VICTIM_MAIL}, field="interaction",
                                  value={"summary": "x"}, tainted=True)
    assert int(bv._store.state.assertions[a]["entity_id"]) == c2, "CRM 里填的邮箱不算「同时对上两位客户」：这条照常记到手机号对上的那位"
    lk = _link(email=VICTIM_MAIL)
    assert (lk["entity_id"], lk["linked_by"]) == (x, bv.CRM_CONTACT_BY), "自报线索不动别人名下的登记"
    assert len(bv._store.state.pending) == n_pend, "也不据自报线索提「这两条已有记录可能是同一个」（F2 的口径）"


async def test_另一条CRM公司的联系人填了同一个号码_不抢不提(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    x = await _shell(monkeypatch)
    await _sync(monkeypatch, _company("7", ONLY_CRM, "赵敏"), _contact("c7", "7", phone=VICTIM_PHONE))
    r7 = _ent_of("7")
    assert r7 != x and _link(phone=VICTIM_PHONE)["entity_id"] == x and _pend(x, r7) == []
    assert ("crm:hubspot", "contact_fp") in _fields(r7)


# ── 存量：改之前由 CRM 联系人登记成硬编号的那些，同样不算数 ──────────────────────────────
async def test_存量_改之前CRM联系人登记的指纹_同样只当自报(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _sync(monkeypatch, _company("99", SHELL, "小李"))
    x = _ent_of("99")
    fp = _fp(VICTIM_PHONE)["phone_fp"]
    async with bv._store.session() as s:                           # 旧逻辑记下的样子：linked_by='auto'·来源是这家 CRM
        assert await s.add_key(EID, x, "customer", "phone_fp", fp, "crm:hubspot", "auto")
    lk, n = await _whatsapp(VICTIM_PHONE, "wa-victim-1")
    assert lk["entity_id"] is None and n != x and len(_pend(x, n)) == 1
    assert _link(phone=VICTIM_PHONE)["entity_id"] == n


async def test_改登记只挪得动CRM联系人登记的手机邮箱指纹_别的登记与别的编号都挪不动(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    x = await _shell(monkeypatch)
    c2 = await _real_customer()
    fp_v, fp_r = _fp(VICTIM_PHONE)["phone_fp"], _fp(REAL_PHONE)["phone_fp"]
    async with bv._store.session() as s:
        assert await s.rebind_key(EID, "customer", "phone_fp", fp_r, x, "lucia", "auto") is False, "可信来源登记的挪不动"
        assert await s.rebind_key(EID, "customer", "customer_code", "crm:hubspot|99", c2, "lucia", "auto") is False, "CRM 自己的编号挪不动"
        assert await s.rebind_key(EID, "customer", "phone_fp", "0" * 64, c2, "lucia", "auto") is False, "没登记过的不凭空造"
        assert _link(phone=REAL_PHONE)["entity_id"] == c2
        assert await s.rebind_key(EID, "customer", "phone_fp", fp_v, c2, "erp:kingdee", "auto") is True
        assert (_link(phone=VICTIM_PHONE)["entity_id"], _link(phone=VICTIM_PHONE)["linked_by"]) == (c2, "auto")
        assert await s.rebind_key(EID, "customer", "phone_fp", fp_v, x, "lucia", "auto") is False, "转正之后就是硬编号，再也挪不动"


# ── 兜底：往来直接落在 CRM 记录所在的那一条上、又没人确认过 → 负责人说法先不算 ─────────────────
async def test_兜底_往来直接落在CRM那一条上又没人确认过_负责人说法先不算(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟旧逻辑留下的状态（或以后哪条路径又把号码当成了硬编号）：聊天往来直接记在了小李那条公司上。"""
    await _sync(monkeypatch, _company("99", SHELL, "小李"))
    x = _ent_of("99")
    assert await bv.owner_roots(EID, LI) == {x}
    assert await bv.record_assertion(EID, source="chat:whatsapp", source_ref="omni:chat:20261120:whatsapp:ab:1",
                                     entity_kind="customer", entity_key={"entity_id": x}, field="interaction",
                                     value={"summary": "客户问：上次那批货什么时候到"}, tainted=True) is not None
    bo.reset_cache()
    assert await bv.owner_roots(EID, LI) == set(), "不是钱的往来也算：负责人说法先不算"
    await _cant_see(LI, x)
    h = (await bo.overview(EID))["held_items"]
    assert [(i["entity_id"], i["why"], i["uid"]) for i in h] == [(x, "name_only", 5)]
    await bv.set_owner(EID, x, 5, by_uid=1)                       # 老板确认由他负责 → 看得到
    bo.reset_cache()
    assert await bv.can_see(EID, LI, x) is True


async def test_兜底_询盘直接落在CRM那一条上_同样先不算_名片与面谈不算往来(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _sync(monkeypatch, _company("99", SHELL, "小李"), _company("7", ONLY_CRM, "赵敏"))
    x, r7 = _ent_of("99"), _ent_of("7")
    for ent, src, fld, val in ((r7, "doc", "contact_person", "张先生"), (r7, "lucia", "meeting", {"title": "拜访"}),
                               (x, "lucia", "inquiry", {"inquiry_id": 1})):
        assert await bv.record_assertion(EID, source=src, source_ref=f"t:{fld}", entity_kind="customer",
                                         entity_key={"entity_id": ent}, field=fld, value=val) is not None
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == {r7}, "名片上的联系人、员工记的面谈不算往来：不搁置（防修过头）"
    assert await bv.owner_roots(EID, LI) == set()


async def test_兜底_人确认过的不搁置_侧边栏亲手关联与待确认里点了同一位(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _sync(monkeypatch, _company("7", ONLY_CRM, "赵敏"))
    r7 = _ent_of("7")
    # 员工在企业微信侧边栏亲手把这个外部联系人关联到这位客户（human）→ 之后的往来直接记在这位客户上
    lk = await omni_link.observe(EID, channel="wecom_external", uid="wm_ext_7", name=ONLY_CRM, strong="human", by_uid=2)
    assert lk and lk["entity_id"] == r7 and lk["status"] == "confirmed"
    rid = await omni_link.interaction(EID, channel="wecom_external", uid="wm_ext_7", text="在吗", link=lk, force=True)
    assert int(bv._store.state.assertions[int(rid or 0)]["entity_id"]) == r7
    bo.reset_cache()
    assert await bv.owner_roots(EID, ZHAO) == {r7} and (await bo.overview(EID))["held"] == 0


def test_兜底_搁置规则_纯函数() -> None:
    def row(root: int, owner: str, *, conf: Any = 0.85, here: Any = (), elsewhere: Any = (), human_id: bool = False) -> dict[str, Any]:
        return {"root": root, "source": "crm:a", "value_json": f'"{owner}"', "confidence": conf, "mixed": False,
                "foreign_fields": sorted({f for _s, f in [*here, *elsewhere]}), "foreign_kids": False,
                "here": [list(x) for x in here], "elsewhere": [list(x) for x in elsewhere], "human_id": human_id}
    talk = ("chat:whatsapp", "interaction")
    live, held = bo.split_claims([
        row(1, "小李", here=[talk]),                                           # 往来直接落在 CRM 那一条上、没人确认过
        row(2, "小李", here=[("lucia", "inquiry")]),                           # 询盘
        row(3, "小李", here=[("agent:storefront", "custom:x")]),               # 外部 AI 买家来源的任何字段
        row(4, "赵敏", here=[talk], elsewhere=[talk]),                         # 人把一条带往来的线索并进来过 → 确认过
        row(5, "赵敏", here=[talk], human_id=True),                            # 人确认过渠道身份
        row(6, "赵敏", here=[("doc", "contact_person"), ("lucia", "meeting")]),   # 名片 / 面谈：不算往来
        row(7, "赵敏", elsewhere=[talk]),                                      # 往来在并进来的那一条上（人点的合并）
        row(8, "赵敏", conf=None, here=[talk]),                                # 按编号对上的说法（没标只凭名称）：不受这条影响
        row(9, "小李", here=[("lucia", "booking")]),
    ])
    assert sorted(live) == [(4, "crm:a", "赵敏"), (5, "crm:a", "赵敏"), (6, "crm:a", "赵敏"), (7, "crm:a", "赵敏"), (8, "crm:a", "赵敏")]
    assert sorted(held) == [(1, "crm:a", "小李", "name_only"), (2, "crm:a", "小李", "name_only"), (3, "crm:a", "小李", "name_only"),
                            (9, "crm:a", "小李", "name_only")]
    # 旧替身 / 旧存储层没给这三样 → 与原来一样（不因为缺字段而搁置或放行）
    old = {"root": 1, "source": "crm:a", "value_json": '"赵敏"', "confidence": 0.85, "mixed": False, "foreign_fields": ["city"],
           "foreign_kids": False}
    assert bo.split_claims([old]) == ([(1, "crm:a", "赵敏")], [])


def test_兜底_存储层给的三样_纯函数() -> None:
    merged = {12: 10}
    claims = [{"id": 1, "entity_id": 10, "source": "crm:hubspot", "source_ref": "hubspot:company:1", "value_json": '"赵敏"',
               "confidence": 0.85}]
    facts = [{"entity_id": 10, "source": "chat:whatsapp", "field": "interaction"}, {"entity_id": 10, "source": "crm:hubspot", "field": "city"},
             {"entity_id": 10, "source": "human", "field": "inquiry"}, {"entity_id": 12, "source": "lucia", "field": "inquiry"},
             {"entity_id": 10, "source": "lucia", "field": "deal:1:amount"}, {"entity_id": 99, "source": "chat:sms", "field": "interaction"}]
    (r,) = bs.join_owner_claims(claims, merged, [], facts, [])
    assert r["here"] == [["chat:whatsapp", "interaction"]], "这条 CRM 记录所在的那一条上：不含它自己的来源、人工确认、CRM 回写留的那一笔"
    assert r["elsewhere"] == [["lucia", "inquiry"]] and r["human_id"] is False
    (r,) = bs.join_owner_claims(claims, merged, [], [*facts, {"entity_id": 12, "source": "human", "field": "channel_identity"}], [])
    assert r["human_id"] is True, "人确认过的渠道身份（整个合并族里有就算）"
    src = inspect.getsource(bs.PgSession.owner_claims)
    assert "AND (source <> 'human' OR field = 'channel_identity')" in src, "真库那一句：人工确认的行只取渠道身份"


def test_实现落点_判定都在地基与搁置规则里() -> None:
    res = inspect.getsource(bv._resolve)
    assert "_soft_fp(" in res and "_settle_soft(" in res and "soft.append(" in res
    st = inspect.getsource(bv._settle_soft)
    assert "rebind_key(" in st and "CRM_CONTACT_NOTE" in st and "_FP_CONFIRM" in st
    assert bv._FP_CONFIRM == frozenset({"erp", "lucia", "human"}), "能把 CRM 里填的号码转正的只有这几族来源（聊天 / 外部 AI / 单据识别 / 别的 CRM 都不行）"
    add = inspect.getsource(bv._add_keys)
    assert "CRM_CONTACT_BY" in add
    sp = inspect.getsource(bo.split_claims)
    assert "_loose_talk(" in sp and "_other_systems(" in sp
    for name in ("PgSession", "MemSession"):
        assert "rebind_key" in inspect.getsource(getattr(bs, name))
    pg = inspect.getsource(bs.PgSession.rebind_key)
    assert "linked_by = 'crm_contact' OR (linked_by = 'auto' AND source LIKE 'crm:%')" in pg, "只挪得动 CRM 联系人登记的那一种"
    assert "key_type IN ('phone_fp', 'email_fp')" in pg, "而且只对手机 / 邮箱指纹"
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        assert f'  "{bv.CRM_CONTACT_NOTE}": "' in (SRC / name).read_text(encoding="utf-8"), name
