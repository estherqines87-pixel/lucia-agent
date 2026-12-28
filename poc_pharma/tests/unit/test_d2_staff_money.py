# ruff: noqa: N802
"""销售能看自己负责客户的金额（只看不改）——行为锁 + 每个新出口的价格红线测试。

放开的只有：员工对**自己负责的客户**看订单额 / 应收 / 回款 / 商机金额，与牵涉这些钱的不一致（只看，不能提议 / 确认 / 结案）。
照旧不给：别人的客户、价格类（单价 / 协议价…）、成本、名字带成本 / 毛利 / 出厂价字眼的任何字段、受管制品类的金额与价格、
跨主体合并合计。企业开关 FF_BIZVIEW_STAFF_MONEY 出厂开；关着 / 读不出 = 原来的行为。
三个业务全景出口（界面接口 / 同事工具 / 批量取）+ 信息不一致列表与详情 + 查 CRM 的同事工具，各自有价格红线测试。
"""
from __future__ import annotations

import inspect
import pathlib
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import bizview_api as api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import bizview_policy as pol
from poc_pharma.shared import bizview_store as bs
from poc_pharma.shared import compute_guard
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_d2_owner_auto import BOSS, EID, LI, MEMBERS, MGR, ZHAO

FLAG = "FF_BIZVIEW_STAFF_MONEY"
NAMES: dict[str, Any] = {"v": {"管制品A"}}


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch) -> bs.MemStore:
    from cryptography.fernet import Fernet

    from poc_pharma.shared import biz_store, field_crypto, omni_link
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    for k in ("FF_BIZVIEW", FLAG):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OMNI_STORE", "memory")
    omni_link._MEM.owners.clear()
    store = bv.use_memory()
    biz_store.use_memory()
    NAMES["v"] = {"管制品A"}

    async def _names() -> set[str] | None:
        return NAMES["v"]
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)

    async def _members(eid: int) -> list[dict[str, Any]]:
        return [dict(m) for m in MEMBERS]
    monkeypatch.setattr(bo, "load_members", _members)

    async def _mark(chat_id: str, source: str) -> None:
        return None
    monkeypatch.setattr("poc_pharma.shared.taint.mark_tainted", _mark)
    bo.reset_cache()
    yield store
    bv.use_postgres()
    biz_store.use_postgres()
    omni_link._MEM.owners.clear()
    bo.reset_cache()
    field_crypto._reset_for_test()


async def _rec(**kw: Any) -> int:
    a = await bv.record_assertion(EID, **kw)
    assert a is not None
    return int(bv._store.state.assertions[a]["entity_id"])


async def _seed(mem: bs.MemStore) -> dict[str, int]:
    """小李负责华康（Lucia 订单上的销售是他）；健安不是他的。华康名下：普通订单 O1、含受管制品的订单 O9。"""
    k1 = {"lucia_id": "C1", "name": "华康贸易有限公司"}
    c1 = await _rec(source="erp:kingdee", source_ref="k1", entity_kind="customer", entity_key=k1, field="balance", value="1200")
    for f, v in (("receivable", "880"), ("cost", "640"), ("agreed_price", "56"), ("custom:毛利率", "23%"), ("tier", "A")):
        await _rec(source="erp:kingdee", source_ref=f"k1:{f}", entity_kind="customer", entity_key=k1, field=f, value=v)
    await _rec(source="crm:zoho", source_ref="zoho:deal:D7", entity_kind="customer", entity_key=k1, field="deal:d7:amount",
               value="52000", tainted=True)
    o1 = await _rec(source="lucia", source_ref="o1", entity_kind="order", entity_key={"lucia_id": "O1", "customer": k1},
                    field="total_amount", value="300")
    await _rec(source="erp:kingdee", source_ref="o1e", entity_kind="order", entity_key={"lucia_id": "O1", "customer": k1},
               field="total_amount", value="330")
    o9 = await _rec(source="lucia", source_ref="o9", entity_kind="order",
                    entity_key={"lucia_id": "O9", "customer": k1, "items": [{"name": "管制品A", "qty": 2}]},
                    field="total_amount", value="7766")
    c2 = await _rec(source="erp:kingdee", source_ref="k2", entity_kind="customer",
                    entity_key={"lucia_id": "C2", "name": "健安商贸有限公司"}, field="balance", value="4321")
    mem.state.sales_person_customers["小李"] = {"C1"}
    return {"c1": c1, "o1": o1, "o9": o9, "c2": c2}


# ── 白名单（纯函数）──────────────────────────────────────────────────────────────
def test_白名单_订单额应收回款商机金额给_价格成本毛利出厂价不给() -> None:
    for f in ("amount", "total_amount", "paid_amount", "receivable", "balance", "invoice_amount", "payment_amount",
              "deal_amount", "refund_amount", "statement_closing", "order_amount", "deal:d7:amount"):
        assert pol.staff_money_ok(f), f
    for f in ("cost", "tax", "price", "unit_price", "retail_price", "wholesale_price", "vip_price", "agreed_price",
              "factory_price", "cost_amount", "margin_amount", "profit_amount", "name", "status", "custom:毛利率",
              "custom:出厂价", "custom:成本", "custom:底价", "custom:Cost Price", "deal:d7:cost", "deal:d7:stage"):
        assert not pol.staff_money_ok(f), f
    for f in ("cost", "custom:毛利率", "custom:出厂价", "custom:进货价", "custom:利润", "factory_price", "gross_margin",
              "custom:Harga Kilang", "custom:kos"):
        assert pol.staff_never(f), f
    assert not pol.staff_never("total_amount") and not pol.staff_never("custom:备注")


# ── 出口 ①：界面接口 ─────────────────────────────────────────────────────────────
async def test_界面_自己负责的客户看得到金额_只看_价格成本毛利照旧占位(mem: bs.MemStore) -> None:
    ids = await _seed(mem)
    assert (await api.bizview_meta(user=LI))["money_scope"] == "own" and (await api.bizview_meta(user=BOSS))["money_scope"] == "all"
    r = await api.bizview_entity(ids["c1"], "", user=LI)
    f = r["state"]["fields"]
    assert f["balance"]["value"] == "1200" and f["receivable"]["value"] == "880" and f["deal:d7:amount"]["value"] == "52000"
    assert r["can_see_money"] is True and r["money_scope"] == "own"
    for hidden in ("cost", "agreed_price", "custom:毛利率"):
        assert f[hidden]["value"] == bv.BIZ_ONLY and f[hidden]["masked"] is True, hidden
    blob = stable(r)
    assert "640" not in blob and "23%" not in blob and '"56"' not in blob, "成本 / 毛利率 / 协议价一个都不出"
    tl = {(e["field"], e["value"]) for e in r["timeline"]}
    assert ("total_amount", "300") in tl and ("total_amount", "330") in tl, "名下订单的金额与各来源的说法（牵涉钱的不一致）看得到"
    assert ("cost", bv.BIZ_ONLY) in tl and ("agreed_price", bv.BIZ_ONLY) in tl and ("custom:毛利率", bv.BIZ_ONLY) in tl
    o = await api.bizview_entity(ids["o1"], "", user=LI)
    assert o["state"]["fields"]["total_amount"]["value"] in ("300", "330")
    assert [x for x in o["state"]["fields"]["total_amount"]["others"]], "没采用的那一个来源的金额也看得到"
    # 只看：写接口一个都没对员工放开
    for fn in (api.bizview_owner, api.bizview_evidence, api.bizview_pending_decide, api.bizview_owner_map_set):
        assert "_biz_viewer" in inspect.getsource(fn)
    for fn in (api.bizview_rules_write, api.bizview_settings_write):
        assert "_boss_only_stepup" in inspect.getsource(fn)


async def test_界面_别人的客户照旧看不到_只是接待过的看得到但没金额_指定了别人也没金额(mem: bs.MemStore) -> None:
    from poc_pharma.shared import omni_link
    ids = await _seed(mem)
    with pytest.raises(HTTPException) as e:
        await api.bizview_entity(ids["c2"], "", user=LI)
    assert e.value.status_code == 404
    await omni_link.store().add_owner(EID, ids["c2"], 5, "interaction")      # 只是在渠道里接待过健安
    r = await api.bizview_entity(ids["c2"], "", user=LI)
    assert r["state"]["fields"]["balance"]["value"] == bv.BIZ_ONLY and r["can_see_money"] is False and r["money_scope"] == "none"
    assert "4321" not in stable(r)
    await bv.set_owner(EID, ids["c1"], 6, by_uid=1)                           # 老板把华康指定给赵敏
    r = await api.bizview_entity(ids["c1"], "", user=LI)
    assert r["state"]["fields"]["balance"]["value"] == bv.BIZ_ONLY and "1200" not in stable(r), "指定的优先：小李不再算负责人"
    assert r["state"]["fields"]["deal:d7:amount"]["value"] == bv.BIZ_ONLY and "52000" not in stable(r), \
        "挂在客户上的 CRM 商机金额同一口径（原来归文字类·漏在外面）"
    assert (await api.bizview_entity(ids["c1"], "", user=ZHAO))["state"]["fields"]["balance"]["value"] == "1200"


async def test_开关关着或读不出_等于原来的行为(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = await _seed(mem)
    monkeypatch.setenv(FLAG, "0")
    r = await api.bizview_entity(ids["c1"], "", user=LI)
    assert r["state"]["fields"]["balance"]["value"] == bv.BIZ_ONLY and r["can_see_money"] is False
    assert all(e["value"] == bv.BIZ_ONLY for e in r["timeline"] if e["class"] in ("money", "price"))
    assert "1200" not in stable(r) and "300" not in stable(r) and "52000" not in stable(r)
    assert (await api.bizview_meta(user=LI))["money_scope"] == "none"
    assert await bv.money_roots(EID, LI) == set()
    assert (await api.bizview_entity(ids["c1"], "", user=MGR))["state"]["fields"]["balance"]["value"] == "1200", "老板经理不受开关影响"
    monkeypatch.delenv(FLAG)
    from poc_pharma.shared import runtime_flags

    def _boom(*a: Any, **k: Any) -> bool:
        raise RuntimeError("flags down")
    monkeypatch.setattr(runtime_flags, "is_on_for", _boom)
    assert bv.staff_money_on(EID) is False, "开关读不出 → 当关（金额从严）"


async def test_价格红线_界面_受管制品的金额不出_名单读不到全不出_后来才列进名单的也不出(mem: bs.MemStore) -> None:
    ids = await _seed(mem)
    o9 = await api.bizview_entity(ids["o9"], "", user=LI)
    assert o9["state"]["fields"]["total_amount"]["value"] == compute_guard.PLACEHOLDER and o9["state"]["fields"]["total_amount"]["masked"]
    c1 = await api.bizview_entity(ids["c1"], "", user=LI)
    assert "7766" not in stable(c1) and "7766" not in stable(o9), "含受管制品的订单金额：存的时候就抹了，负责人也看不到"
    assert "7766" not in stable(await api.bizview_entity(ids["c1"], "", user=BOSS)), "老板也看不到（价格红线不分角色）"
    # 后来才列进名单：维C片的订单金额原来是照实存的
    o5 = await _rec(source="lucia", source_ref="o5", entity_kind="order",
                    entity_key={"lucia_id": "O5", "customer": {"lucia_id": "C1"}, "items": [{"name": "维C片", "qty": 1}]},
                    field="total_amount", value="9955")
    await _rec(source="lucia", source_ref="o5i", entity_kind="order", entity_key={"lucia_id": "O5"}, field="items",
               value=[{"name": "维C片", "qty": 1}])
    assert (await api.bizview_entity(o5, "", user=LI))["state"]["fields"]["total_amount"]["value"] == "9955"
    NAMES["v"] = {"管制品A", "维C片"}
    r5 = await api.bizview_entity(o5, "", user=LI)
    assert r5["state"]["fields"]["total_amount"]["value"] == compute_guard.PLACEHOLDER and "9955" not in stable(r5)
    rc = await api.bizview_entity(ids["c1"], "", user=LI)
    assert "9955" not in stable(rc), "客户页时间线里这张订单的金额也不出"
    assert rc["state"]["fields"]["balance"]["value"] == "1200", "不相干的金额不受牵连"
    # 名单读不到 → 员工这个出口金额全部不出（从严）
    NAMES["v"] = None
    rn = await api.bizview_entity(ids["c1"], "", user=LI)
    assert rn["state"]["fields"]["balance"]["value"] == compute_guard.PLACEHOLDER
    blob = stable(rn)
    assert all(x not in blob for x in ("1200", "880", "52000", "300", "330", "9955")), blob[:300]


async def test_跨主体_分主体的金额给_合并合计不给(mem: bs.MemStore) -> None:
    ids = await _seed(mem)
    k1 = {"lucia_id": "C1"}
    await _rec(source="erp:kingdee", source_ref="le1", entity_kind="customer", entity_key=k1, field="payment_amount",
               value="100", legal_entity="cn", currency="CNY")
    await _rec(source="erp:autocount", source_ref="le2", entity_kind="customer", entity_key=k1, field="payment_amount",
               value="60", legal_entity="my", currency="MYR")
    boss = (await api.bizview_entity(ids["c1"], "", user=BOSS))["state"]["fields"]["payment_amount"]
    assert set(boss["by_legal_entity"]) == {"cn", "my"} and boss.get("consolidated")
    mine = (await api.bizview_entity(ids["c1"], "", user=LI))["state"]["fields"]["payment_amount"]
    assert {le: v["value"] for le, v in mine["by_legal_entity"].items()} == {"cn": "100", "my": "60"}
    assert not mine.get("consolidated"), "合并合计属汇总口径·不给员工"


# ── 出口 ②：同事工具 bizview_lookup ───────────────────────────────────────────────
async def test_价格红线_同事工具_负责人看得到金额_受管制品不出_开关关着不出(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    await _seed(mem)
    r = await api.lookup_for(LI, "华康", "", 90, "dash:9:5:abc")
    blob = stable(r)
    assert "1200" in blob and "880" in blob and r["money_note"] == api.MSG["money_own"]
    assert "只能看" in r["money_note"] and "640" not in blob and "23%" not in blob and "7766" not in blob
    assert any(e["field"] == "订单金额" and e["value"] == "300" for e in r["recent"])
    NAMES["v"] = None
    blob = stable(await api.lookup_for(LI, "华康", "", 90))
    assert all(x not in blob for x in ("1200", "880", "52000", "300", "330")), "名单读不到：金额全部不给"
    NAMES["v"] = {"管制品A"}
    monkeypatch.setenv(FLAG, "0")
    r = await api.lookup_for(LI, "华康", "", 90)
    assert "1200" not in stable(r) and r["money_note"] == api.MSG["money_none"]
    assert (await api.lookup_for(LI, "健安", "", 90))["found"] == 0, "别人的客户照旧查不到"


# ── 出口 ③：批量取 entities(viewer=) ─────────────────────────────────────────────
async def test_价格红线_批量取_负责人的客户出金额_成本占位_名单读不到占位(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    await _seed(mem)
    got = await bv.entities(EID, "customer", viewer=LI)
    assert [x["names"][0] for x in got["items"]] == ["华康贸易有限公司"]
    cur = got["items"][0]["current"]
    assert cur["balance"]["value"] == "1200" and cur["cost"]["value"] == bv.BIZ_ONLY and cur["agreed_price"]["value"] == bv.BIZ_ONLY
    orders = await bv.entities(EID, "order", viewer=LI)
    by = {x["names"][0]: x["current"]["total_amount"] for x in orders["items"]}
    assert by["订单 O9"]["value"] == compute_guard.PLACEHOLDER and by["订单 O9"]["masked"], "受管制品订单金额不出"
    assert "7766" not in stable(orders)
    NAMES["v"] = None
    assert (await bv.entities(EID, "customer", viewer=LI))["items"][0]["current"]["balance"]["value"] == compute_guard.PLACEHOLDER
    NAMES["v"] = {"管制品A"}
    monkeypatch.setenv(FLAG, "0")
    assert (await bv.entities(EID, "customer", viewer=LI))["items"][0]["current"]["balance"]["value"] == bv.BIZ_ONLY


# ── 出口 ④：信息不一致（只读）────────────────────────────────────────────────────
async def _conflict(ent: int, field: str, tags: list[str], *, owner: int | None = None, values: tuple[str, str] = ("300", "330"),
                    label: str = "订单 O1") -> int:
    from poc_pharma.shared import biz_store
    from poc_pharma.shared import bizview_conflicts as bvc
    data = {"entity_id": ent, "entity_kind": "order", "entity_label": label, "field": field, "field_label": "订单金额",
            "kind": "money", "verdict": "conflict", "level": "important", "risk": "high", "tags": tags,
            "reason": "两个来源金额不同",
            "claims": biz_store.seal([{"source": "lucia", "value": values[0], "as_of": 1.0},
                                      {"source": "erp:kingdee", "value": values[1], "as_of": 2.0}])}
    return int(await biz_store.store().insert(bvc.KIND, EID, data, status="open", owner_uid=owner, ref=f"e{ent}:{field}"))


async def test_价格红线_信息不一致_负责人只读地看牵涉钱的_不能提议确认结案(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import bizview_actions as bva
    from poc_pharma.shared import bizview_conflicts as bvc
    ids = await _seed(mem)
    mine = await _conflict(ids["o1"], "total_amount", ["money"])
    theirs = await _conflict(ids["c2"], "balance", ["money"])
    rx = await _conflict(ids["o9"], "total_amount", ["money", "regulated"], values=("7766", "7000"), label="管制品A 采购单")
    price = await _conflict(ids["o1"], "unit_price", ["money"])
    cost = await _conflict(ids["o1"], "cost", ["money"])
    got = await bvc.list_for(LI)
    assert [x["id"] for x in got] == [mine], "只出自己负责客户的、白名单金额的那一条"
    it = got[0]
    assert it["read_only"] is True and it["can_confirm"] is False and it["card"] is None and "customer_draft" not in it
    assert {c["value"] for c in it["claims"]} == {"300", "330"}
    assert (await bvc.get_for(LI, mine))["read_only"] is True
    for other in (theirs, rx, price, cost):
        with pytest.raises(bvc.ConflictError):
            await bvc.get_for(LI, other)
    # 只看：提议 / 撤回 / 确认 / 结案对他都是「没有这条」
    for call in (bva.propose(LI, mine, choice="source", source="lucia"), bva.cancel(LI, mine),
                 bva.confirm(LI, mine, "x"), bva.dismiss(LI, mine, "")):
        with pytest.raises(bvc.ConflictError) as e:
            await call
        assert e.value.code == "not_found"
    assert (await bv.facts(EID, ids["o1"], "total_amount"))[0]["source"] != "human", "员工看一眼不会写下任何人工确认"
    assert bvc.can_see(LI, {"id": mine, "data": {"tags": ["money"]}, "owner_uid": 5}) is False, "处理权限的口径一字没动"
    # 老板照旧全看全办
    assert {x["id"] for x in await bvc.list_for(BOSS)} == {mine, theirs, rx, price, cost}
    assert (await bvc.get_for(BOSS, mine))["read_only"] is False
    # 受管制品那条给老板看也是抹过的（原有价格红线）
    assert "7766" not in stable(await bvc.get_for(BOSS, rx))
    # 名单读不到：员工这条里的数字全抹
    NAMES["v"] = None
    assert "300" not in stable(await bvc.get_for(LI, mine)) and "330" not in stable(await bvc.get_for(LI, mine))
    NAMES["v"] = {"管制品A"}
    # 开关关着 = 原来：牵涉钱的员工一条都看不到
    monkeypatch.setenv(FLAG, "0")
    assert await bvc.list_for(LI) == []
    with pytest.raises(bvc.ConflictError):
        await bvc.get_for(LI, mine)


async def test_信息不一致_业务全景不在或出错_等于原来(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import bizview_conflicts as bvc
    ids = await _seed(mem)
    mine = await _conflict(ids["o1"], "total_amount", ["money"])
    monkeypatch.setattr(bvc, "bv", lambda: None)
    assert await bvc.list_for(LI) == []

    class _Old:      # 旧版业务全景：没有 money_filter
        pass
    monkeypatch.setattr(bvc, "bv", lambda: _Old())
    assert await bvc.list_for(LI) == []

    class _Boom:
        async def money_filter(self, *a: Any, **k: Any) -> set[int]:
            raise RuntimeError("x")
    monkeypatch.setattr(bvc, "bv", lambda: _Boom())
    assert await bvc.list_for(LI) == [] and mine


# ── 出口 ⑤：查 CRM 的同事工具 ─────────────────────────────────────────────────────
@pytest.fixture
def crm(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from poc_pharma.shared import crm_store, crm_sync, rbac, tenant
    rows = [
        {"provider": "zoho", "kind": "company", "external_id": "A1", "name": "华康贸易有限公司", "refs": {}, "data": {"owner": "小李"}},
        {"provider": "zoho", "kind": "company", "external_id": "A2", "name": "健安商贸有限公司", "refs": {}, "data": {"owner": "赵敏"}},
        {"provider": "zoho", "kind": "deal", "external_id": "D7", "name": "华康续约", "refs": {"company": "A1"},
         "data": {"stage": "谈判", "stage_state": "open", "amount": "52000", "currency": "CNY", "owner": "小李",
                  "custom": {"Cost__c": "31000", "Remark__c": "加急", "Amount_Net__c": "48000"}}},
        {"provider": "zoho", "kind": "deal", "external_id": "D8", "name": "健安新单", "refs": {"company": "A2"},
         "data": {"stage": "报价", "stage_state": "open", "amount": "91000", "currency": "CNY", "owner": "赵敏"}},
        {"provider": "zoho", "kind": "deal", "external_id": "D9", "name": "华康 管制品A 采购", "refs": {"company": "A1"},
         "data": {"stage": "报价", "stage_state": "open", "amount": "66000", "currency": "CNY", "owner": "小李"}},
    ]

    async def _search(eid: int, q: str = "", *, kind: str = "", provider: str = "", limit: int = 10, refs: Any = None) -> list[dict[str, Any]]:
        return [dict(r) for r in rows if (not kind or r["kind"] == kind)][:limit]

    async def _get(eid: int, provider: str, kind: str, ext: str) -> dict[str, Any] | None:
        return next((dict(r) for r in rows if r["kind"] == kind and r["external_id"] == ext), None)

    async def _conns(eid: int) -> dict[str, Any]:
        return {"zoho": {"data_as_of": 1794000000.0}}

    async def _own() -> int:
        return EID
    monkeypatch.setattr(crm_store, "search", _search)
    monkeypatch.setattr(crm_store, "get", _get)
    monkeypatch.setattr(crm_store, "load_all_public", _conns)
    monkeypatch.setattr(crm_sync, "enabled", lambda: True)
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)
    monkeypatch.setattr(tenant, "own_eid", _own)
    who = {"key": "", "role": "default"}
    monkeypatch.setattr(rbac, "subject_key", lambda: who["key"])
    monkeypatch.setattr(rbac, "role_of", lambda k: who["role"])
    return who


async def _deals() -> dict[str, dict[str, Any]]:
    from poc_pharma.shared import crm_tool
    res = await crm_tool.lookup_crm(query="华康", kind="deal")
    return {"_res": res, **{r["名称"]: r for r in res["results"]}}


async def test_价格红线_查CRM_员工只看自己负责客户的商机金额_受管制品照旧不出(crm: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    crm.update(key="", role="default")
    d = await _deals()
    assert d["华康续约"]["金额"] == "52000 CNY" and d["健安新单"]["金额"] == "91000 CNY", "系统调用（没有发起人）照旧"
    crm.update(key="web:1", role="boss")
    assert (await _deals())["健安新单"]["金额"] == "91000 CNY"
    crm.update(key="web:5", role="sales")                     # 小李
    d = await _deals()
    assert d["华康续约"]["金额"] == "52000 CNY", "CRM 负责人是他（姓名对上）"
    assert d["健安新单"]["金额"] == bo.MONEY_OWNER_ONLY and d["健安新单"]["阶段"] == "报价", "别人的商机：阶段照给、金额不给"
    assert "金额说明" in d["_res"] and "不要猜" in d["_res"]["金额说明"]
    assert "91000" not in stable(d["_res"])
    assert d["华康 管制品A 采购"]["金额"] == "（受管制品类相关·不显示金额）" and "66000" not in stable(d["_res"]), "价格红线先于负责人"
    assert d["_res"].get("is_prescription") is True
    # （修复 F1）：成本 / 毛利 / 出厂价字眼的自定义字段对员工恒不给——自己负责的客户也一样（与业务全景 staff_never 同口径；
    # 原来这里「自己负责的照原样」= Cost__c 照出）。金额字眼的照旧给负责人。
    assert d["华康续约"]["自定义字段"] == {"Remark__c": "加急", "Amount_Net__c": "48000"}, \
        "自己负责的：金额字眼的自定义字段给、成本字眼的不给"
    assert "31000" not in stable(d["_res"])
    crm.update(key="web:6", role="sales")                     # 赵敏：看华康的商机
    d = await _deals()
    assert d["华康续约"]["金额"] == bo.MONEY_OWNER_ONLY and d["健安新单"]["金额"] == "91000 CNY"
    assert d["华康续约"]["自定义字段"] == {"Remark__c": "加急"}, "看不了金额的人：成本 / 金额字眼的自定义字段一起不给"
    assert "31000" not in stable(d["_res"]) and "48000" not in stable(d["_res"]) and "52000" not in stable(d["_res"])
    crm.update(key="telegram:999", role="default")            # 认不出是哪个账号 → 从严
    d = await _deals()
    assert d["华康续约"]["金额"] == bo.MONEY_OWNER_ONLY and d["健安新单"]["金额"] == bo.MONEY_OWNER_ONLY
    crm.update(key="web:5", role="sales")
    monkeypatch.setenv(FLAG, "0")                             # 开关关着：金额只给老板和经理
    d = await _deals()
    assert d["华康续约"]["金额"] == bo.MONEY_OWNER_ONLY and "52000" not in stable(d["_res"])
    crm.update(key="web:2", role="manager")
    assert (await _deals())["华康续约"]["金额"] == "52000 CNY"


async def test_查CRM_业务全景里指定了负责人_以指定的为准(crm: dict[str, Any], mem: bs.MemStore) -> None:
    k1 = {"lucia_id": "C1", "name": "华康贸易有限公司"}
    c1 = await _rec(source="crm:zoho", source_ref="zoho:company:A1", entity_kind="customer", entity_key=k1, field="owner",
                    value="小李", tainted=True)
    bo.reset_cache()
    crm.update(key="web:5", role="sales")
    assert (await _deals())["华康续约"]["金额"] == "52000 CNY"
    await bv.set_owner(EID, c1, 6, by_uid=1)                  # 老板在业务全景里把华康指定给赵敏
    assert (await _deals())["华康续约"]["金额"] == bo.MONEY_OWNER_ONLY, "CRM 里负责人还是小李，但指定的优先"
    crm.update(key="web:6", role="sales")
    assert (await _deals())["华康续约"]["金额"] == "52000 CNY"


# ── 永不下放的没动 ───────────────────────────────────────────────────────────────
# ── 登记 ────────────────────────────────────────────────────────────────────────
def test_开关登记_出厂开_升级提醒_两页界面_三语() -> None:
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import runtime_flags as rf
    from poc_pharma.shared import upgrade_notices as un
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _keys
    assert FLAG in rf.TOGGLEABLE and FLAG in rf._DEFAULT_ON and bv.STAFF_MONEY_FLAG == FLAG
    name = "员工看自己负责客户的金额"
    assert sa.FLAG_NAMES[name] == FLAG
    row = next(r for r in un.NEW_DEFAULTS_1375 if r[0] == FLAG)
    assert row[1] == name and "不花积分" in row[2] and "只能看" in row[2] and "权限开关" in row[3]
    src = pathlib.Path(__file__).resolve().parents[3] / "frontend" / "src"
    app = (src / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert f'["{FLAG}", "{name}"' in app
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert f'toggleFlag("{FLAG}")' in (src / f).read_text(encoding="utf-8"), f
    assert f'{FLAG}: "{name}"' in (src / "GoalsPanel.tsx").read_text(encoding="utf-8")
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    need = [name, api.MSG["money_own"], api.MSG["money_none"], bo.MONEY_OWNER_ONLY, *bo.MSG.values()]
    assert not [s for s in need if s not in en or s not in ms]
    view = (src / "BizView.tsx").read_text(encoding="utf-8")
    assert 'money_scope === "own"' in view and "OwnerMapCard" in view
    assert "it.read_only" in (src / "BizConflicts.tsx").read_text(encoding="utf-8")
