# ruff: noqa: N802, N806
"""老板决定落地 R5（二）：询盘凭对方自报的联系方式 / 名称对上老客户的，改派只算「接待过」。

真 `bizview` + 真 `omni_link` + 真 `inquiry_router`（都用内存库·不连任何服务）。口径（选「收紧」）：
  - 询盘对上的是一位**已经存在**的客户（凭对方填的手机 / 邮箱对上，或名称对上还挂着待确认）→ 经理 / 老板改派只记「接待过」
    （`INQUIRY_AUTO_VIA`·看得到这位客户、金额不放开）；要让他看金额，老板 / 经理到业务全景另行指定负责人。
  - 这位客户是**因这条询盘才有的**（它是这位客户身上最早的一条记录、名下的编号全是对方自报登记的、没有挂着「可能是另一位」的待确认）
    → 改派照旧算负责人。
  - 拿不准（没记上 / 查不出 / 出错）→ 按对上老客户处理。
  - 经理得到一句明白的回执。
原来的漏洞：有人在公开询盘表单里填别人客户的手机号，系统凭号码认成那位老客户，经理不知情地把这条派给某员工，他就成了那位客户的负责人、看到金额。
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import bizview_api as api
from poc_pharma import dashboard_api, inquiry_api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import inquiry_router as ir
from poc_pharma.shared import omni_events, omni_link
from poc_pharma.tests.unit._stable import stable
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

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
NEW_PHONE = "13712345678"


async def _cfg(mem: Any, pool: list[int]) -> None:
    await mem["docs"].insert(ir.CFG, EID, {"pool": pool, "rr": 0}, status="active", ref="cfg")


async def _assign(user: dict[str, Any], did: int, uid: int) -> dict[str, Any]:
    out = await ir.assign(user, did, uid)
    await omni_link.drain()
    bo.reset_cache()
    return out


# ── 漏洞本身：公开表单里填别人客户的手机号 ───────────────────────────────────────────────
async def test_公开表单按手机号对上老客户_改派后只算接待过_看不到金额(mem: Any) -> None:
    c2 = await _real_customer()                                   # 别人的客户（进销存来的·手机号已登记·应收 4321）
    await _cfg(mem, [6])
    did = await ir.ingest(EID, text="想订一批货，尽快联系", contact=REAL_PHONE, name="张先生", source="web")
    await omni_link.drain()
    assert await omni_events._inquiry_entity(EID, int(did or 0)) == c2, "系统凭号码把这条询盘认到了那位老客户上（这条没改）"
    out = await _assign(MGR, int(did or 0), 5)                    # 经理不知情地把这条派给小李
    assert (await _owners(c2))[5] == omni_link.INQUIRY_AUTO_VIA, "只记接待过"
    assert await bv.money_can_see(EID, LI, c2) is False
    assert await bv.can_see(EID, LI, c2) is True, "看得到这位客户（不含金额）"
    r = await api.bizview_entity(c2, legal_entity="", user=LI)
    assert r["money_scope"] == "none" and "4321" not in stable(r)
    assert out == {"owner": "handled", "note": ir.MSG["assign_existing"]}
    doc = await mem["docs"].get(ir.KIND, EID, int(did or 0))
    assert doc["owner_uid"] == 5 and doc["status"] == "assigned", "询盘本身照常派给了他（这条没改）"
    # 要让他看金额：老板 / 经理另行指定负责人
    await bv.set_owner(EID, c2, 5, by_uid=1)
    bo.reset_cache()
    assert await bv.money_can_see(EID, LI, c2) is True


async def test_渠道进来的_别人手录的_经理自己录的_只要对上的是老客户_改派都只算接待过(mem: Any) -> None:
    c2 = await _real_customer()
    await _cfg(mem, [6])
    d1 = await ir.manual(LI, {"text": "老客户想加单", "contact": REAL_PHONE, "name": "张先生"})      # 小李录的 → 派给赵敏
    d2 = await ir.manual(MGR, {"text": "客户来电要报价", "contact": REAL_PHONE, "name": "张先生"})   # 经理自己录的 → 派给小李
    d3 = await ir.ingest(EID, text="WhatsApp 上问价", contact=REAL_PHONE, source="whatsapp")          # 渠道进来的 → 派给小李
    await omni_link.drain()
    assert (await _assign(MGR, d1, 6))["owner"] == "handled"
    assert (await _assign(BOSS, d2, 5))["owner"] == "handled"
    assert (await _assign(MGR, int(d3 or 0), 5))["note"] == ir.MSG["assign_existing"]
    assert set((await _owners(c2)).values()) == {omni_link.INQUIRY_AUTO_VIA}
    for who in (LI, ZHAO):
        assert await bv.money_can_see(EID, who, c2) is False


# ── 正向：询盘新建的客户，改派照旧算负责人 ──────────────────────────────────────────────
async def test_询盘新建的客户_改派后算负责人_看得到金额(mem: Any) -> None:
    c2 = await _real_customer()
    await _cfg(mem, [6])
    did = await ir.ingest(EID, text="想了解代理政策，量比较大", contact=NEW_PHONE, company="新开的一家公司", source="web")
    await omni_link.drain()
    lead = await omni_events._inquiry_entity(EID, int(did or 0))
    assert lead is not None and lead != c2
    assert await bv.born_from(EID, "lucia", f"inquiry:{int(did or 0)}:new") == "new"
    out = await _assign(MGR, int(did or 0), 5)
    assert out == {"owner": "assigned", "note": ""}, "新客户：没有那句提醒"
    assert await _owners(lead) == {6: omni_link.INQUIRY_AUTO_VIA, 5: "inquiry"}
    assert await _owners(c2) == {}
    # 之后这位新客户有了订单 / 应收：被派的负责人看得到，自动分到的那位（只是接待过）看不到
    assert await bv.record_assertion(EID, source="human", source_ref="h1", entity_kind="customer", entity_key={"entity_id": lead},
                                     field="receivable", value="2468", by_uid=1) is not None
    bo.reset_cache()
    assert await bv.money_can_see(EID, LI, lead) is True and await bv.money_can_see(EID, ZHAO, lead) is False
    r = await api.bizview_entity(lead, legal_entity="", user=LI)
    assert r["money_scope"] == "own" and "2468" in stable(r)
    # 同一个号码的第二条询盘：这位客户已经在了（是第一条询盘建的）→ 第二条的改派只算接待过
    did2 = await ir.ingest(EID, text="再问一下交期", contact=NEW_PHONE, source="web")
    await omni_link.drain()
    assert await omni_events._inquiry_entity(EID, int(did2 or 0)) == lead
    assert await bv.born_from(EID, "lucia", f"inquiry:{int(did2 or 0)}:new") == "existing"
    assert (await _assign(MGR, int(did2 or 0), 6))["owner"] == "handled"
    assert (await _owners(lead))[6] == omni_link.INQUIRY_AUTO_VIA


async def test_只留了称呼的新询盘_改派照旧算负责人(mem: Any) -> None:
    await _real_customer()
    await _cfg(mem, [6])
    did = await ir.ingest(EID, text="想了解一下代理政策", contact="微信 abc_123", company="晨光文具批发部", source="web")
    await omni_link.drain()
    lead = await omni_events._inquiry_entity(EID, int(did or 0))
    assert (await _assign(MGR, int(did or 0), 5))["owner"] == "assigned"
    assert (await _owners(int(lead or 0)))[5] == "inquiry"


# ── 名称对上的（待确认）、拿不准的：从严 ─────────────────────────────────────────────────
async def test_自报公司名和老客户同名_挂着待确认_改派只算接待过_之后合并了也看不到金额(mem: Any) -> None:
    c2 = await _real_customer()
    await _cfg(mem, [6])
    did = await ir.ingest(EID, text="我们想加一批货", contact=NEW_PHONE, company=REAL, source="web")   # 自报的公司名 = 老客户全名
    await omni_link.drain()
    lead = int(await omni_events._inquiry_entity(EID, int(did or 0)) or 0)
    assert lead and lead != c2, "自报名称不自动认成老客户（F2 的口径·没变）：另起一条 + 一条待确认"
    pend = [p for p in mem["bv"].state.pending.values() if {p["entity_a"], p["entity_b"]} == {lead, c2}]
    assert len(pend) == 1 and pend[0]["status"] == "pending"
    assert await bv.born_from(EID, "lucia", f"inquiry:{int(did or 0)}:new") == "maybe"
    out = await _assign(MGR, int(did or 0), 5)
    assert out == {"owner": "handled", "note": ir.MSG["assign_maybe"]}
    assert (await _owners(lead))[5] == omni_link.INQUIRY_AUTO_VIA
    await bv.decide_pending(EID, int(pend[0]["id"]), "merge", by_uid=1)        # 老板确认：就是那位老客户
    bo.reset_cache()
    assert await bv.can_see(EID, LI, c2) is True and await bv.money_can_see(EID, LI, c2) is False
    r = await api.bizview_entity(c2, legal_entity="", user=LI)
    assert r["money_scope"] == "none" and "4321" not in stable(r)
    # 合并之后再派一次：这位客户身上最早的记录不是这条询盘 → 仍只算接待过
    assert await bv.born_from(EID, "lucia", f"inquiry:{int(did or 0)}:new") == "existing"
    assert (await _assign(BOSS, int(did or 0), 6))["note"] == ir.MSG["assign_existing"]
    assert await bv.money_can_see(EID, ZHAO, c2) is False


async def test_老板说不是同一个之后_这条询盘的客户算新客户(mem: Any) -> None:
    c2 = await _real_customer()
    await _cfg(mem, [6])
    did = await ir.ingest(EID, text="我们想加一批货", contact=NEW_PHONE, company=REAL, source="web")
    await omni_link.drain()
    lead = int(await omni_events._inquiry_entity(EID, int(did or 0)) or 0)
    pend = [p for p in mem["bv"].state.pending.values() if {p["entity_a"], p["entity_b"]} == {lead, c2}]
    await bv.decide_pending(EID, int(pend[0]["id"]), "split", by_uid=1)
    assert await bv.born_from(EID, "lucia", f"inquiry:{int(did or 0)}:new") == "new"
    assert (await _assign(MGR, int(did or 0), 5))["owner"] == "assigned"
    assert (await _owners(lead))[5] == "inquiry" and await _owners(c2) == {}


async def test_这位客户名下有了系统登记的编号_就不算这条询盘新建的(mem: Any) -> None:
    await _cfg(mem, [6])
    did = await ir.ingest(EID, text="想订货", contact=NEW_PHONE, company="新开的一家公司", source="web")
    await omni_link.drain()
    lead = int(await omni_events._inquiry_entity(EID, int(did or 0)) or 0)
    # 进销存后来按同一个手机号把一位带编号的客户记到了这条上（它其实是进销存里的老客户）
    assert await bv.record_assertion(EID, source="erp:kingdee", source_ref="k9", entity_kind="customer",
                                     entity_key={"customer_code": "K009", "phone": NEW_PHONE}, field="receivable",
                                     value="1357") is not None
    assert int(max(bv._store.state.assertions.values(), key=lambda a: a["id"])["entity_id"]) == lead
    assert await bv.born_from(EID, "lucia", f"inquiry:{int(did or 0)}:new") == "existing"
    assert (await _assign(MGR, int(did or 0), 5))["owner"] == "handled"
    assert await bv.money_can_see(EID, LI, lead) is False


async def test_拿不准一律按对上老客户处理(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = await _real_customer()
    await _cfg(mem, [6])
    assert await bv.born_from(EID, "lucia", "inquiry:999:new") == "unknown", "没记过这条"
    did = await ir.ingest(EID, text="想订货", contact=NEW_PHONE, company="新开的一家公司", source="web")
    await omni_link.drain()
    lead = int(await omni_events._inquiry_entity(EID, int(did or 0)) or 0)

    def _boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("db down")
    with monkeypatch.context() as mp:
        mp.setattr(bv._store, "session", _boom)
        assert await bv.born_from(EID, "lucia", f"inquiry:{int(did or 0)}:new") == "unknown", "读不出 → 不当成新客户"
        assert await ir._lead_state(EID, int(did or 0)) == "maybe"
    assert await ir._lead_state(EID, int(did or 0)) == "new"           # 对照：正常时这条是新客户
    for fake in ("unknown", "maybe", "existing", "weird", None):       # 地基答不上来 / 答了别的：都不算新客户
        async def _b(eid: int, source: str, ref: str, _v: Any = fake, **kw: Any) -> Any:
            return _v
        with monkeypatch.context() as mp:
            mp.setattr(bv, "born_from", _b)
            assert await ir._lead_state(EID, int(did or 0)) in ("existing", "maybe")

    async def _raise(eid: int, source: str, ref: str, **kw: Any) -> Any:
        raise RuntimeError("x")
    with monkeypatch.context() as mp:
        mp.setattr(bv, "born_from", _raise)
        assert await ir._lead_state(EID, int(did or 0)) == "maybe"
    monkeypatch.delattr(bv, "born_from")                               # 旧版地基没有这个函数
    assert await ir._lead_state(EID, int(did or 0)) == "maybe"
    out = await _assign(MGR, int(did or 0), 5)
    assert out["owner"] == "handled" and out["note"] == ir.MSG["assign_maybe"]
    assert (await _owners(lead)).get(5) == omni_link.INQUIRY_AUTO_VIA and await _owners(c2) == {}


async def test_AI买家前台进来的询盘_前台自己先记的那一条不算别的记录(mem: Any) -> None:
    """AI 买家前台的询盘：前台自己也往业务全景记一条（来源 agent:storefront·先后不定）。它排在最前面时，这位客户仍算这条询盘新建的；
    对方填的是老客户的手机号时照样只算接待过。"""
    from poc_pharma.shared import agent_storefront as sf
    c2 = await _real_customer()
    await _cfg(mem, [6])
    dids: list[int] = []
    for phone, want in ((NEW_PHONE, "assigned"), (REAL_PHONE, "handled")):
        did = await ir.ingest(EID, text="想订 200 箱，尽快报价", contact=phone, company="", name="买家助手", source="agent")
        assert did is not None
        dids.append(int(did))
        await sf.record_bizview(EID, kind="inquiry", ref=sf.bizview_ref("inquiry", did), contact=phone, company="", name="买家助手",
                                value={"items": []}, tags=[])                      # 前台这一条先记上（询盘那条在后台任务里）
        await omni_link.drain()
        lead = int(await omni_events._inquiry_entity(EID, int(did)) or 0)
        first = min((a for a in bv._store.state.assertions.values() if a["entity_id"] == lead), key=lambda a: a["id"])
        if phone == NEW_PHONE:
            assert lead != c2 and (first["source"], first["source_ref"]) == (sf.SOURCE, sf.bizview_ref("inquiry", did))
        out = await _assign(MGR, int(did), 5)
        assert out["owner"] == want, phone
    assert (await _owners(c2)) == {6: omni_link.INQUIRY_AUTO_VIA, 5: omni_link.INQUIRY_AUTO_VIA}
    assert await bv.money_can_see(EID, LI, c2) is False
    assert await bv.born_from(EID, "lucia", f"inquiry:{dids[0]}:new") == "existing", "不说明是同一件事时，前台那一条算别的记录（从严）"
    assert await bv.born_from(EID, "lucia", f"inquiry:{dids[0]}:new",
                              same=[(sf.SOURCE, sf.bizview_ref("inquiry", dids[0]))]) == "new"


async def test_业务全景没在记的时候_不出那句回执(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await _cfg(mem, [6])
    did = await ir.ingest(EID, text="想订货", contact=REAL_PHONE, source="web")
    await omni_link.drain()
    monkeypatch.setenv("OMNI_CHANNEL", "0")                            # 全渠道总闸关着：本来就不会给任何人记客户关系
    out = await ir.assign(MGR, int(did or 0), 5)
    assert out == {"owner": "", "note": ""}


# ── 已定口径没动的 ─────────────────────────────────────────────────────────────────
async def test_自己手录的询盘改派给自己_照旧只算接待过_新客户也一样(mem: Any) -> None:
    await _cfg(mem, [6])
    did = await ir.manual(LI, {"text": "新客户想订货", "contact": NEW_PHONE, "company": "新开的一家公司"})
    await omni_link.drain()
    out = await _assign(MGR, did, 5)
    assert out["owner"] == "handled"
    lead = int(await omni_events._inquiry_entity(EID, did) or 0)
    assert (await _owners(lead)) == {5: omni_link.INQUIRY_AUTO_VIA}


def test_判定只在改派这一处_回执有锁_译文齐() -> None:
    src = inspect.getsource(ir.assign)
    assert src.count("_omni_change(") == 1 and "owner_via" in src and "_lead_state(" in src
    assert "omni_link.INQUIRY_AUTO_VIA" in src
    st = inspect.getsource(ir._lead_state)
    assert 'return "new" if got == "new" else "existing" if got == "existing" else "maybe"' in st, "只有明确答「新客户」才算新客户"
    assert ir.MSG["assign_existing"] == ("已改派。这条询盘是按对方填的联系方式对到一位老客户的，TA 暂时看不到这位客户的金额；"
                                         "需要的话到「业务全景」给这位客户指定负责人。")
    assert ir.MSG["assign_maybe"] == ("已改派。这条询盘可能对应一位老客户（对方填的名称或联系方式和已有客户对得上，还没确认），"
                                      "TA 暂时看不到这位客户的金额；需要的话到「业务全景」给这位客户指定负责人。")
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        d = (SRC / name).read_text(encoding="utf-8")
        for k in ("assign_existing", "assign_maybe"):
            assert f'  "{ir.MSG[k]}": "' in d, (name, k)
    ui = (SRC / "InquiryPanel.tsx").read_text(encoding="utf-8")
    assert "const r: any = await fn(); if (r?.note) notify(td(String(r.note))); else if (ok) notify(t(ok));" in ui, \
        "改派成功时后端给了提醒就显示那一句（不是只说「已改派」）"
    b = inspect.getsource(bv.born_from)
    assert "CLAIMED_BY" in b and "pending_of" in b and "entity_by_ref" in b and "record_assertion" not in b and "set_owner" not in b


def test_接口把回执带给界面_角色门没动(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fake(user: dict[str, Any], did: int, uid: int) -> dict[str, Any]:
        return {"owner": "handled", "note": ir.MSG["assign_existing"]} if did == 1 else {"owner": "assigned", "note": ""}
    monkeypatch.setattr(ir, "assign", _fake)
    who: dict[str, Any] = {"u": MGR}

    async def _cur() -> dict[str, Any]:
        return who["u"]
    app = FastAPI()
    app.include_router(inquiry_api.router)
    app.dependency_overrides[dashboard_api.current_user] = _cur
    c = TestClient(app)
    assert c.post("/api/dashboard/inquiries/1/assign", json={"user_id": 5}).json() == {"ok": True, "note": ir.MSG["assign_existing"]}
    assert c.post("/api/dashboard/inquiries/2/assign", json={"user_id": 5}).json() == {"ok": True}
    who["u"] = LI
    assert c.post("/api/dashboard/inquiries/1/assign", json={"user_id": 5}).status_code == 403
