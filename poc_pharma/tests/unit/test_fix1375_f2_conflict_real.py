# ruff: noqa: N802, N806
"""「信息不一致」接到**真的**业务全景上。

C2 的测试全跑在手写的替身 `_c2_fakes.FakeBizview` 上（形状与真的不一样）→ 接到真 `bizview` 时负责人永远认不出、对象名是「对象 #N」、
对客户 / 订单确认「以某来源为准」报「这次没记上」。这里用真 `bizview`（内存库）跑通「写入 → 扫描 → 问人 → 提议 → 确认 → 自动消除」。
同时锁分级：价格类（单价 / 协议价…）与成本类字段不看差额，一律只老板 / 经理；金额类差额小的照旧记「一般」，但对员工按「钱」管
（自己负责客户的白名单金额只读·D2 的选择；别的看不到）。
"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_actions as bva
from poc_pharma.shared import bizview_compare as bc
from poc_pharma.shared import bizview_conflicts as bvc
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.tests.unit._stable import stable

EID = 9
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
MGR = {"user_id": 2, "enterprise_id": EID, "role": "manager", "name": "周经理"}
LI = {"user_id": 5, "enterprise_id": EID, "role": "sales", "name": "小李"}
ZHAO = {"user_id": 6, "enterprise_id": EID, "role": "sales", "name": "赵敏"}
MEMBERS = [
    {"user_id": 1, "account": "boss@x.test", "name": "王总", "display_name": "", "role": "boss"},
    {"user_id": 2, "account": "mgr@x.test", "name": "周经理", "display_name": "", "role": "manager"},
    {"user_id": 5, "account": "li@x.test", "name": "小李", "display_name": "", "role": "sales"},
    {"user_id": 6, "account": "zhao@x.test", "name": "赵敏", "display_name": "", "role": "sales"},
]
K1 = {"lucia_id": "C1", "name": "华康贸易有限公司"}


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import biz_store, compute_guard, field_crypto, omni_link
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    for k in ("FF_BIZVIEW", "FF_BIZVIEW_STAFF_MONEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OMNI_STORE", "memory")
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

    # 问人 / 治理 / 额度这几步不连库：记下问了谁
    pushed: list[tuple[int, str]] = []

    async def _push(eid: Any, uid: int, text: str) -> bool:
        pushed.append((int(uid), text))
        return True

    async def _active(eid: Any, uids: set[int]) -> set[int]:
        return {u for u in uids if u in {int(x["user_id"]) for x in MEMBERS}}

    async def _bosses(eid: Any) -> list[int]:
        return [1]

    async def _biz(eid: Any, uids: set[int]) -> set[int]:
        return {u for u in uids if u in (1, 2)}

    async def _yes(*a: Any, **k: Any) -> bool:
        return True

    async def _no(*a: Any, **k: Any) -> bool:
        return False

    async def _gov(eid: Any, key: str) -> tuple[bool, str]:
        return True, ""

    async def _none(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(bva, "_push", _push)
    monkeypatch.setattr(bva, "_active", _active)
    monkeypatch.setattr(bva, "_bosses", _bosses)
    monkeypatch.setattr(bva, "_biz_people", _biz)
    monkeypatch.setattr(bva, "_quota_ok", _yes)
    monkeypatch.setattr(bva, "_locked", _no)
    monkeypatch.setattr(bva, "gov_begin", _gov)
    monkeypatch.setattr(bva, "gov_log", _none)

    async def _noop_change(eid: int, entity_id: int, field: str) -> None:      # 写入后的自动巡看这里手动触发（scan_entity）
        return None
    monkeypatch.setattr(bvc, "note_change", _noop_change)
    bo.reset_cache()
    yield {"bv": store, "docs": docs, "pushed": pushed}
    bv.use_postgres()
    biz_store.use_postgres()
    omni_link._MEM.__init__()
    bo.reset_cache()
    field_crypto._reset_for_test()


async def _rec(**kw: Any) -> int:
    a = await bv.record_assertion(EID, **kw)
    assert a is not None
    return int(bv._store.state.assertions[a]["entity_id"])


async def _docs(mem: Any) -> list[dict[str, Any]]:
    return await mem["docs"].list(bvc.KIND, EID, limit=50)


async def _pair(kind: str, key: dict[str, Any], field: str, a: Any, b: Any) -> int:
    ent = await _rec(source="lucia", source_ref=f"l:{field}", entity_kind=kind, entity_key=key, field=field, value=a)
    await _rec(source="erp:kingdee", source_ref=f"e:{field}", entity_kind=kind, entity_key=key, field=field, value=b)
    return ent


# ── 形状：对象名 / 类型 / 负责人 ────────────────────────────────────────────────────────
async def test_真业务全景上_对象名类型负责人都认得出(mem: Any) -> None:
    c1 = await _pair("customer", K1, "quantity", "10", "30")
    await bv.set_owner(EID, c1, 5, by_uid=1)
    st = await bv.current_state(EID, c1)
    assert "entity" in st and "owner_uid" not in st and "kind" not in st, "真的形状：三样都在 entity 下面"
    info = bvc.entity_info(c1, st, await bv.facts(EID, c1))
    assert info == {"entity_id": c1, "kind": "customer", "label": "华康贸易有限公司", "owner_uid": 5}
    await bvc.scan_entity(EID, c1)
    doc = (await _docs(mem))[0]
    assert doc["owner_uid"] == 5 and doc["data"]["entity_kind"] == "customer"
    assert doc["data"]["entity_label"] == "华康贸易有限公司" and "对象 #" not in doc["data"]["entity_label"]


async def test_订单的负责人是它所属客户的负责人_没人负责去问老板(mem: Any) -> None:
    c1 = await _rec(source="lucia", source_ref="c1", entity_kind="customer", entity_key=K1, field="tier", value="A")
    o1 = await _pair("order", {"lucia_id": "O1", "customer": K1}, "delivery_date", "2026-11-01", "2026-12-20")
    assert await bv.responsible_uid(EID, o1) is None and await bv.responsible_uid(EID, c1) is None
    await bv.set_owner(EID, c1, 5, by_uid=1)
    assert await bv.responsible_uid(EID, o1) == 5 and await bv.responsible_uid(EID, c1) == 5
    await bvc.scan_entity(EID, o1)
    doc = (await _docs(mem))[0]
    assert doc["owner_uid"] == 5 and doc["data"]["entity_kind"] == "order" and doc["status"] == "asked"
    assert [u for u, _t in mem["pushed"]] == [5], "交期对不上（低风险）先问负责人"
    assert [x["id"] for x in await bvc.list_for(LI)] == [doc["id"]] and await bvc.list_for(ZHAO) == []
    # 另一位客户的订单没人负责 → 问老板
    k2 = {"lucia_id": "C2", "name": "健安商贸有限公司"}
    o2 = await _pair("order", {"lucia_id": "O2", "customer": k2}, "delivery_date", "2026-11-01", "2026-12-20")
    mem["pushed"].clear()
    await bvc.scan_entity(EID, o2)
    assert [u for u, _t in mem["pushed"]] == [1]


async def test_没指定时按CRM负责人对到的账号_对不上或不止一个就不认(mem: Any) -> None:
    c1 = await _rec(source="lucia", source_ref="c1", entity_kind="customer", entity_key=K1, field="tier", value="A")
    await _rec(source="crm:zoho", source_ref="zoho:company:1", entity_kind="customer", entity_key=K1, field="owner",
               value="赵敏", tainted=True)
    bo.reset_cache()
    assert await bv.responsible_uid(EID, c1) == 6
    await _rec(source="crm:hubspot", source_ref="hubspot:company:1", entity_kind="customer", entity_key=K1,
               field="owner", value="小李", tainted=True)
    bo.reset_cache()
    assert await bv.responsible_uid(EID, c1) is None, "两个 CRM 说的不是同一个人 → 不替人选"
    await bv.set_owner(EID, c1, 5, by_uid=1)
    assert await bv.responsible_uid(EID, c1) == 5, "老板 / 经理指定的优先"


async def test_CRM的负责人编号不是本系统账号号(mem: Any) -> None:
    """对方给的是数字编号「5」——与本系统 5 号账号（小李）毫无关系：冲突单不能因此归到小李名下。"""
    c1 = await _pair("customer", K1, "delivery_date", "2026-11-01", "2026-12-20")
    await _rec(source="crm:pipedrive", source_ref="pipedrive:company:C1", entity_kind="customer", entity_key=K1,
               field="owner", value="5", tainted=True)
    bo.reset_cache()
    assert "owner" not in bvc._OWNER_KEYS
    assert await bv.can_see(EID, LI, c1) is False
    await bvc.scan_entity(EID, c1)
    docs = [d for d in await _docs(mem) if d["data"]["field"] == "delivery_date"]
    assert docs and docs[0]["owner_uid"] is None
    assert await bvc.list_for(LI) == []
    assert [u for u, _t in mem["pushed"]] == [1]


# ── 端到端：提议 → 确认 ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("kind", ["customer", "order", "project"])
async def test_老板在真业务全景上确认以某来源为准_记得上(mem: Any, kind: str) -> None:
    key = {"customer": K1, "order": {"lucia_id": "O1", "customer": K1},
           "project": {"project_code": "P1", "name": "一号项目", "customer": K1}}[kind]
    a = await bv.record_assertion(EID, source="lucia", source_ref="a", entity_kind=kind, entity_key=key, field="quantity",
                                  value="10")
    ent = int(bv._store.state.assertions[a]["entity_id"])
    b = await bv.record_assertion(EID, source="erp:kingdee", source_ref="b", entity_kind=kind,
                                  entity_key={"entity_id": ent}, field="quantity", value="30")
    assert b is not None
    stat = await bvc.scan_entity(EID, ent)
    assert stat["new"] == 1
    doc = (await _docs(mem))[0]
    assert doc["data"]["entity_kind"] == kind
    it = await bva.propose(BOSS, doc["id"], choice="source", source="erp:kingdee")
    done = await bva.confirm(BOSS, doc["id"], it["card"]["id"])
    assert done["status"] == "resolved"
    human = [f for f in await bv.facts(EID, ent, "quantity") if f["source"] == "human"]
    assert len(human) == 1 and str(human[0]["value"]) == "30" and human[0]["by_uid"] == 1
    assert human[0]["source_ref"] == f"bvc:{doc['id']}" and human[0]["tainted"] is False
    # 人定过的同一组说法不再翻出来
    again = await bvc.scan_entity(EID, ent)
    assert again["new"] == 0 and len(await _docs(mem)) == 1


async def test_旧单据没记对象类型_确认时现查_不再按项目硬记(mem: Any) -> None:
    c1 = await _pair("customer", K1, "quantity", "10", "30")
    await bvc.scan_entity(EID, c1)
    doc = (await _docs(mem))[0]
    await mem["docs"].update(bvc.KIND, EID, doc["id"], {"data": {**doc["data"], "entity_kind": ""}})   # 修之前建的单据
    it = await bva.propose(BOSS, doc["id"], choice="value", value="25")
    done = await bva.confirm(BOSS, doc["id"], it["card"]["id"])
    assert done["status"] == "resolved"
    assert [str(f["value"]) for f in await bv.facts(EID, c1, "quantity") if f["source"] == "human"] == ["25"]


async def test_负责人能处理自己客户的低风险不一致_别人不行(mem: Any) -> None:
    c1 = await _pair("customer", K1, "delivery_date", "2026-11-01", "2026-12-20")
    await bv.set_owner(EID, c1, 5, by_uid=1)
    await bvc.scan_entity(EID, c1)
    doc = (await _docs(mem))[0]
    assert doc["data"]["risk"] == "low" and "money" not in doc["data"]["tags"]
    with pytest.raises(bvc.ConflictError):
        await bva.propose(ZHAO, doc["id"], choice="source", source="lucia")
    it = await bva.propose(LI, doc["id"], choice="source", source="lucia")
    assert it["can_confirm"] is True and it["read_only"] is False
    done = await bva.confirm(LI, doc["id"], it["card"]["id"])
    assert done["status"] == "resolved"
    assert [f["by_uid"] for f in await bv.facts(EID, c1, "delivery_date") if f["source"] == "human"] == [5]


# ── 分级：价格 / 成本一律只老板经理 ─────────────────────────────────────────────────────
async def test_小差额的协议价和成本不一致_负责人员工看不到也确认不了(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c1 = await _rec(source="lucia", source_ref="c1", entity_kind="customer", entity_key=K1, field="tier", value="A")
    await bv.set_owner(EID, c1, 5, by_uid=1)                       # 小李是老板指定的负责人
    for f, a, b in (("agreed_price", "5601", "5631"), ("unit_price", "7151", "7181"), ("cost", "6401", "6421"),
                    ("custom:毛利", "2301", "2303"), ("receivable", "880", "900")):
        await _pair("customer", K1, f, a, b)
    for money_on in (True, False):                                  # 「员工看自己负责客户的金额」开着 / 关着都一样
        monkeypatch.setattr(bv, "staff_money_on", lambda eid, _v=money_on: _v)
        await bvc.scan_entity(EID, c1)
        by = {d["data"]["field"]: d for d in await _docs(mem)}
        for f in ("agreed_price", "unit_price", "cost", "custom:毛利"):
            d = by[f]
            # 按新契约改：差额小的价格 / 成本不一致恢复成只记「一般」（不去问老板）——原来这里锁的是「不看差额一律重要 + 高风险」，
            # 结果刚导入进销存的企业每天被问 30 条。对员工的那一半（下面几行）一个字没变：靠 money_only（字段本身是钱）挡，不靠这个
            # 标签。
            assert d["data"]["level"] == "normal" and "money" not in d["data"]["tags"], f
            assert bvc.money_only(d), f
            assert bvc.can_see(LI, d) is False and bvc.can_confirm(LI, d) is False and bvc.staff_money_readable(d) is False
            with pytest.raises(bvc.ConflictError) as ei:
                await bva.propose(LI, d["id"], choice="value", value="1")
            assert ei.value.code == "not_found"
            with pytest.raises(bvc.ConflictError):
                await bvc.get_for(LI, d["id"])
        seen = await bvc.list_for(LI)
        blob = stable(seen)
        for v in ("5601", "5631", "7151", "7181", "6401", "6421", "2301", "2303"):
            assert v not in blob, f"价格 / 成本原值漏给了员工：{v}"
        # 差额小的应收：照旧只记「一般」（不主动问人），对员工按「钱」管——自己负责的客户只读（D2 的选择·开关开着才有）
        r = by["receivable"]
        assert r["data"]["level"] == "normal" and bvc.money_only(r) and bvc.can_see(LI, r) is False
        assert bvc.can_confirm(LI, r) is False
        mine = [x for x in seen if x["field"] == "receivable"]
        assert (len(mine) == 1 and mine[0]["read_only"] and not mine[0]["can_confirm"]) if money_on else mine == []
        assert await bvc.list_for(ZHAO) == []
    # 老板 / 经理照旧看得到全部、能处理
    assert {x["field"] for x in await bvc.list_for(MGR)} >= {"agreed_price", "cost", "receivable"}
    it = await bva.propose(BOSS, by["agreed_price"]["id"], choice="source", source="lucia")
    assert it["can_confirm"] is True
    assert mem["pushed"] == [], "差额小的价格 / 成本不一致不主动问人（R3·🟡5）"
    # 差额够大的价格不一致才问人：只问老板经理，不问负责人员工
    await _pair("customer", K1, "retail_price", "5000", "5900")
    await bvc.scan_entity(EID, c1)
    big = next(d for d in await _docs(mem) if d["data"]["field"] == "retail_price")
    assert "money" in big["data"]["tags"] and big["data"]["risk"] == "high" and big["data"]["level"] == "important"
    assert bvc.can_see(LI, big) is False and bvc.can_confirm(LI, big) is False
    assert {u for u, _t in mem["pushed"]} == {1}


def test_分级口径_价格与成本_差额够大才算重要_字段是钱就按钱管() -> None:
    assert bvc.price_or_cost("agreed_price") and bvc.price_or_cost("unit_price") and bvc.price_or_cost("cost")
    assert bvc.price_or_cost("custom:出厂价") and bvc.price_or_cost("custom:gross_margin")
    assert not bvc.price_or_cost("receivable") and not bvc.price_or_cost("delivery_date")
    assert bvc.money_field("total_amount") and bvc.money_field("deal:88:amount") and bvc.money_field("cost")
    assert not bvc.money_field("status") and not bvc.money_field("quantity")
    fv = bc.FieldVerdict(verdict="conflict", used=[bc.Claim(source="lucia", value="56", as_of=1.0),
                                                   bc.Claim(source="erp:kingdee", value="58", as_of=2.0)])
    cfg = dict(bvc.PLATFORM)
    big = bc.FieldVerdict(verdict="conflict", used=[bc.Claim(source="lucia", value="56", as_of=1.0),
                                                    bc.Claim(source="erp:kingdee", value="580", as_of=2.0)])
    unsure = bc.FieldVerdict(verdict="pending", used=fv.used)
    words = bc.FieldVerdict(verdict="conflict", used=[bc.Claim(source="lucia", value="按合同", as_of=1.0),
                                                      bc.Claim(source="erp:kingdee", value="面议", as_of=2.0)])
    for fname, kind in (("agreed_price", bc.PRICE), ("cost", bc.TEXT), ("custom:毛利", bc.TEXT)):
        # 按新契约改：价格 / 成本类也看差额（原来这里锁的是不看差额一律重要）
        sev = bvc.classify(fname, kind, fv, cfg, set())
        assert sev.tags == [] and sev.level == "normal" and sev.risk == "low", fname
        for hard in (big, words):       # 差额够大 / 算不出差额 → 重要 + 高风险
            sev = bvc.classify(fname, kind, hard, cfg, set())
            assert sev.tags == ["money"] and sev.risk == "high" and sev.level == "important", fname
        # 系统拿不准（待确认）·差额小·币种一样：价格类与按文字比的成本类只看差额
        assert bvc.classify(fname, kind, unsure, cfg, set()).level == "normal", fname
        assert bvc.money_only({"data": {"field": fname, "kind": kind, "tags": [], "level": "normal"}}), fname
    assert bvc.classify("receivable", bc.MONEY, unsure, cfg, set()).tags == ["money"], "金额类「待确认」照原口径算重要"
    usd = bc.FieldVerdict(verdict="pending", used=[bc.Claim(source="lucia", value="USD 10", as_of=1.0),
                                                   bc.Claim(source="erp:kingdee", value="12 元", as_of=2.0)])
    assert bvc.classify("agreed_price", bc.PRICE, usd, cfg, set()).tags == ["money"], "币种不一样 = 比不出差额 → 重要"
    small = bvc.classify("receivable", bc.MONEY, fv, cfg, set())
    assert small.tags == [] and small.level == "normal", "金额类差额小的照旧记一般（没改）"


async def test_看不到的单_高低风险都是没有这条_探不出风险级别(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import bizview_conflicts_api as capi
    from poc_pharma.shared import stepup
    c1 = await _pair("customer", K1, "agreed_price", "56", "580")         # 高风险（价格·差额够大；R3 起差额小的只记一般）
    await _pair("customer", K1, "delivery_date", "2026-11-01", "2026-12-20")   # 低风险
    await bvc.scan_entity(EID, c1)
    asked: list[int] = []

    async def _recent(user: dict[str, Any]) -> None:
        asked.append(int(user["user_id"]))
        raise HTTPException(status_code=428, detail="reauth")
    monkeypatch.setattr(stepup, "require_recent", _recent)
    for d in await _docs(mem):
        with pytest.raises(HTTPException) as ei:
            await capi._stepup_if_high(ZHAO, int(d["id"]))
        assert ei.value.status_code == 404, d["data"]["field"]
    assert asked == []
    high = next(d for d in await _docs(mem) if d["data"]["risk"] == "high")
    with pytest.raises(HTTPException) as ei:
        await capi._stepup_if_high(BOSS, int(high["id"]))                 # 看得到的人照旧要再验身
    assert ei.value.status_code == 428 and asked == [1]
