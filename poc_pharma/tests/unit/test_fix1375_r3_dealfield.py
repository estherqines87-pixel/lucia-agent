# ruff: noqa: N802, N806
"""CRM 商机挂在所属客户上的字段名（deal:<商机那一段>:<字段>）——商机编号带大写字母 / 横杠 / 超过 24 位时不再被业务全景静默拒收。

业务全景不单独认「商机」这一类，所有商机的字段都挂在所属客户上。原来字段名是把 CRM 的商机编号原样拼进去；业务全景的字段名只许小写字母数字
下划线冒号（`bizview._FIELD_RE`），Salesforce 的 18 位大小写混合编号、Dynamics 的 GUID、纷享销客的长串都不合规——`record_assertion` 直接返回空，
商机根本没进业务全景，没有任何动静。现在：
  - `crm_model.deal_seg / deal_field / custom_field` 是唯一的取名函数，同步（crm_sync）与回写（crm_writeback）共用；
  - 字段名里的那一段**不是** CRM 的真实编号（不合规的编号换成了 `h_` + 摘要）；真实编号在断言的出处与凭证的 `id` 里；
  - `record_assertion` 因参数不合规拒收时留痕（`bizview_assertion_rejected`·按 1 / 10 / 100 / 每 1000 条节流）。
"""
from __future__ import annotations

import inspect
import re
from typing import Any

import pytest

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import bizview_policy as pol
from poc_pharma.shared import bizview_store as bs
from poc_pharma.shared import crm_model as cm
from poc_pharma.shared import crm_sync, crm_writeback
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_c3_crm_sync import w as w  # noqa: F401 (夹具)
from poc_pharma.tests.unit.test_c3_crm_writeback import wb as wb  # noqa: F401 (夹具)
from poc_pharma.tests.unit.test_fix1375_f2_crm_deal import real as real  # noqa: F401 (夹具)
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import EID
from poc_pharma.tests.unit.test_fix1375_f2_owner_forge import mem as mem  # noqa: F401 (夹具)

# 七家 CRM 各一种典型的编号形态：(公司编号, 商机编号, 商机那一段是不是原样)
IDS: dict[str, tuple[Any, Any, bool]] = {
    "hubspot": ("9001001", "18273645501", True),                                    # 纯数字
    "zoho": ("5725767000000398001", "5725767000000411001", True),                    # 19 位数字
    "pipedrive": (77, 4821, True),                                                   # 整数
    "xiaoshouyi": ("2893345672110001", "2893345672110080", True),                    # 16 位数字
    "salesforce": ("001Dn00000B7c8DIAR", "006Dn00000A1b2CIAR", False),               # 18 位大小写混合
    "dynamics": ("7c9e6679-7425-40de-944b-e07fc1f90ae7", "3f2504e0-4f89-11d3-9a0c-0305e82c3301", False),   # GUID（带横杠·36 位）
    "fxiaoke": ("5f8d0d55b54764421b7156c3a1b2c3d4e5f60718", "64a7b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8", False),   # 长串
}
DEAL_DATA = {"stage": "Proposal", "stage_state": "open", "amount": "1000.00", "currency": "CNY", "close_date": "2026-12-01"}


def _rows(p: str, *, deal_name: str = "年度续约", custom: dict[str, str] | None = None) -> list[dict[str, Any]]:
    co, dl, _plain = IDS[p]
    return [{"kind": "company", "external_id": co, "name": f"安和科技（{p}）有限公司", "data": {"owner": "赵敏"}, "refs": {},
             "tainted": True, "rx_hit": False, "updated_at": None},
            {"kind": "deal", "external_id": dl, "name": deal_name, "data": {**DEAL_DATA, "custom": custom or {}},
             "refs": {"company": co}, "tainted": True, "rx_hit": False, "updated_at": None}]


async def _sync(monkeypatch: pytest.MonkeyPatch, p: str, rows: list[dict[str, Any]], eid: int = EID) -> int:
    monkeypatch.setattr(crm_sync, "_bizview", lambda: bv)
    n = await crm_sync.record_bizview(eid, p, rows)
    bo.reset_cache()
    return int(n)


def _on(field: str, eid: int = EID) -> list[dict[str, Any]]:
    return [a for a in bv._store.state.assertions.values() if a["field"] == field and a["enterprise_id"] == eid]


# ── 取名函数（纯函数）───────────────────────────────────────────────────────────────────
def test_商机那一段_合规的原样_不合规的换成确定的短记号_不会撞() -> None:
    for p, (_co, dl, plain) in IDS.items():
        seg = cm.deal_seg(dl)
        assert re.fullmatch(r"[a-z0-9_]{1,24}", seg), p
        assert (seg == str(dl)) is plain, p
        assert cm.deal_seg(dl) == seg, "同一个编号永远得到同一段"
        if not plain:
            assert re.fullmatch(r"h_[0-9a-f]{22}", seg) and len(seg) == cm.DEAL_SEG_MAX
    # 只差大小写的两个编号不撞；大写的那个换记号，全小写合规的那个原样
    up, low = "006Dn00000A1b2CIAR", "006dn00000a1b2ciar"
    assert cm.deal_seg(low) == low and cm.deal_seg(up) != low and cm.deal_seg(up) != cm.deal_seg(up.upper())
    # 原样形态的编号恰好长得像短记号 → 也换成摘要（两种形态不会撞）
    token = cm.deal_seg("ABC")
    assert cm.deal_seg(token) != token and re.fullmatch(r"h_[0-9a-f]{22}", cm.deal_seg(token))
    seen = {cm.deal_seg(x) for x in ("ABC", token, "abc", "Abc", "a-b", "a_b", "a b", "ａｂｃ", "x" * 25, "x" * 24, 77, "77", "077")}
    assert len(seen) == 12, "77 与 '77' 是同一个编号，其余两两不同"
    assert cm.deal_seg("") == "" and cm.deal_seg(None) == "" and cm.deal_field("", "amount") == "" and cm.deal_field(None, "x") == ""


def test_每个商机字段的字段名都合规_与读出口和钱的判定对得上() -> None:
    longest = "h_" + "f" * 22                                       # 最长的那一段（24 位）
    for p, (_co, dl, _plain) in IDS.items():
        for seg_src in (dl, longest):
            for fld in crm_sync.BIZ_FIELDS["deal"]:
                name = cm.deal_field(seg_src, fld)
                assert len(name) <= 48 and bv._FIELD_RE.match(name), (p, fld, name)
                m = bv._SUB_FIELD.match(name)
                assert m and m.group(1) == f"deal:{cm.deal_seg(seg_src)}", "读出口「同一个商机的字段一起判」认得出是同一个商机"
        amt = cm.deal_field(dl, "amount")
        assert pol.is_money_field(amt) and pol.staff_money_ok(amt), "商机金额仍按钱管、负责人仍可见（D2）"
        assert not pol.is_money_field(cm.deal_field(dl, "stage"))
        assert bs.crm_echo("lucia", amt) and not bs.crm_echo("crm:hubspot", amt)
    for fld in ("stage", "close_date", "amount"):                   # 回写写的三个字段
        assert fld in crm_sync.BIZ_FIELDS["deal"]


def test_自定义字段的字段名_商机上的归到自定义字段一类_超长截短不撞() -> None:
    sf = "006Dn00000A1b2CIAR"
    name = cm.custom_field("Contract_Amount__c", deal=sf)
    assert name == f"custom:deal:{cm.deal_seg(sf)}:Contract_Amount__c" and bv._CUSTOM_RE.match(name)
    assert pol.is_money_field(name), "名字带钱字眼的商机自定义字段按钱管（原来拼成 deal:<编号>:custom:… 时不按）"
    assert cm.custom_field("合同金额") == "custom:合同金额" and cm.custom_field("a\x01b\x7f") == "custom:ab"
    long_a, long_b = "很长的字段名" * 20 + "甲", "很长的字段名" * 20 + "乙"
    for dl in (None, sf):
        a, b = cm.custom_field(long_a, deal=dl), cm.custom_field(long_b, deal=dl)
        assert a != b and bv._CUSTOM_RE.match(a) and bv._CUSTOM_RE.match(b), "超长的截短 + 摘要尾巴：不同的长名字不撞、仍合规"
        assert len(a) <= len("custom:") + cm.CUSTOM_NAME_MAX
    assert cm.custom_field("") == "" and cm.custom_field("   ") == "" and cm.custom_field("x", deal="") == ""


def test_同步与回写用同一个取名函数_没有人再把编号原样拼进字段名() -> None:
    for mod in (crm_sync, crm_writeback):
        src = inspect.getsource(mod)
        assert 'f"deal:{' not in src and "cm.deal_field(" in src, mod.__name__
    assert 'cm.deal_field(payload.get("deal_id"), fld)' in inspect.getsource(crm_writeback)
    assert 'f"custom:{' not in inspect.getsource(crm_sync) and "cm.custom_field(" in inspect.getsource(crm_sync)
    assert "hashlib" in inspect.getsource(cm) and not re.search(r"^from poc_pharma|^import poc_pharma", inspect.getsource(cm), re.M), \
        "取名函数放在纯模型模块里（不依赖别的模块）"


# ── 七家 CRM：商机的每个字段都真的记进业务全景 ───────────────────────────────────────────────
@pytest.mark.parametrize("p", list(IDS))
async def test_七家CRM的典型编号_商机每个字段都记进业务全景_真实编号在出处和凭证里(mem: Any, monkeypatch: pytest.MonkeyPatch, p: str) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(bv, "_audit", lambda event, **kw: seen.append((event, kw)))
    monkeypatch.setattr(bv, "_REJECTED", {})
    co, dl, _plain = IDS[p]
    rows = _rows(p, custom={"Contract_Amount__c": "88", "合同类型": "年框"})
    n = await _sync(monkeypatch, p, rows)
    ent = {int(a["entity_id"]) for a in _on("name") if a["source_ref"] == f"{p}:company:{co}"}
    assert len(ent) == 1
    (cust,) = ent
    deal_fields = {fld: cm.deal_field(dl, fld) for fld in crm_sync.BIZ_FIELDS["deal"]}
    facts = {f["field"]: f for f in await bv.facts(EID, cust)}
    for fld, name in deal_fields.items():
        got = _on(name)
        assert len(got) == 1 and int(got[0]["entity_id"]) == cust, f"{p}：商机的 {fld} 记在所属客户上"
        assert got[0]["source"] == f"crm:{p}" and got[0]["source_ref"] == f"{p}:deal:{dl}", "出处里是 CRM 的真实编号"
        assert facts[name]["evidence"]["id"] == dl and facts[name]["evidence"]["kind"] == "deal", "凭证里也有真实编号"
    for api in ("Contract_Amount__c", "合同类型"):
        assert len(_on(cm.custom_field(api, deal=dl))) == 1, f"{p}：商机上的自定义字段也记上了"
    assert n == 2 + len(deal_fields) + 2, "公司的名称 + 负责人、商机的每个字段、两条自定义字段——一条没丢"
    assert [ev for ev, _kw in seen if ev == "bizview_assertion_rejected"] == [], "没有一条被业务全景拒收"
    st = (await bv.current_state(EID, cust))["fields"]
    assert st[deal_fields["amount"]]["value"] == "1000.00" and st[deal_fields["name"]]["value"] == "年度续约"
    # 界面上的叫法用商机名称，不显示字段名里的那一段
    assert st[deal_fields["amount"]]["field_label"] == "商机「年度续约」的金额"
    assert st[deal_fields["close_date"]]["field_label"] == "商机「年度续约」的预计成交日"
    assert st[cm.custom_field("合同类型", deal=dl)]["field_label"] == "商机「年度续约」的合同类型"
    assert st["owner"]["field_label"] == pol.field_label("owner"), "不是商机字段的照旧"
    # 再同步一遍（值没变）：不重复记、也不另起一条字段
    await _sync(monkeypatch, p, rows)
    assert all(len(_on(name)) == 1 for name in deal_fields.values())
    # 查 CRM / 改商机认「这条商机记在哪位客户上」用的是出处（真实编号），不是字段名
    assert (await bv.designated_owner(EID, f"crm:{p}", f"{p}:deal:{dl}"))[0] == cust
    assert 'refs = [f"{provider}:deal:{deal.get(\'external_id\')}"]' in inspect.getsource(bo._crm_deal_rel)


@pytest.mark.parametrize("p", ["salesforce", "dynamics", "hubspot"])
async def test_商机名称里有受管制品名_这个商机的金额一起按命中处理_别的商机不受牵连(mem: Any, monkeypatch: pytest.MonkeyPatch, p: str) -> None:
    """R1 的读出口「同一个商机的字段一起判」：名单后来才变（同步那一刻这个品名还不在名单上）也补得上——编号换成短记号之后照样认得出是同一个商机。"""
    from poc_pharma.shared import compute_guard
    box: dict[str, set[str]] = {"names": set()}

    async def _names() -> set[str] | None:
        return set(box["names"])
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    co, dl, _plain = IDS[p]
    other = "006Dn00000Zz9y8XIAQ" if p == "salesforce" else "9d5ed678-fe57-bcca-6101-40a84e9a1f33" if p == "dynamics" else "18273645999"
    rows = _rows(p, deal_name="某某胶囊 采购 100 盒")
    rows.append({"kind": "deal", "external_id": other, "name": "普通敷料 采购", "data": {**DEAL_DATA, "amount": "3456.00"},
                 "refs": {"company": co}, "tainted": True, "rx_hit": False, "updated_at": None})
    await _sync(monkeypatch, p, rows)
    (cust,) = {int(a["entity_id"]) for a in _on(cm.deal_field(dl, "amount"))}
    st = (await bv.current_state(EID, cust))["fields"]
    assert st[cm.deal_field(dl, "amount")]["value"] == "1000.00", "对照：名单变之前照常给"
    box["names"] = {"管制品类", "某某胶囊"}
    st = (await bv.current_state(EID, cust))["fields"]
    assert st[cm.deal_field(dl, "amount")]["value"] == bv.PH, "名称里有受管制品名 → 这个商机的金额不出"
    assert st[cm.deal_field(dl, "stage")]["value"] == "Proposal"
    assert st[cm.deal_field(other, "amount")]["value"] == "3456.00", "同一位客户的另一个商机（普通品）照常"
    assert bv.PH in st[cm.deal_field(dl, "name")]["value"] and st[cm.deal_field(dl, "amount")]["field_label"] == "商机的金额", \
        "名称里的数字被抹了 → 叫法里不带这条名称（不从叫法里漏出数字）"
    assert st[cm.deal_field(other, "amount")]["field_label"] == "商机「普通敷料 采购」的金额"
    blob = stable([await bv.facts(EID, cust), await bv.timeline(EID, cust)])
    assert "1000.00" not in blob and "3456.00" in blob


# ── 先同步再回写：落在同一条字段上 ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("deal_id", ["006Dn00000A1b2CIAR", "3f2504e0-4f89-11d3-9a0c-0305e82c3301", "18273645501"],
                         ids=["大小写混合编号", "带横杠的长编号", "纯数字编号"])
async def test_先同步再回写_回写留的那一笔与同步来的是同一个字段(real: Any, monkeypatch: pytest.MonkeyPatch, deal_id: str) -> None:
    from poc_pharma.shared import crm_store as store
    from poc_pharma.tests.unit.test_c3_crm_sync import _connect
    from poc_pharma.tests.unit.test_fix1375_f2_crm_deal import ZHAO
    await _connect()
    rows = []
    for r in (cm.company("1", "安和科技有限公司", owner="赵敏"),
              cm.deal(deal_id, "年度续约", stage="Proposal", amount="1000", close_date="2026-12-01", company_id="1", owner="赵敏")):
        assert r
        rows.append({**await store.prepare(r, 7), "rx_hit": False, "tainted": False})
    await real.mem.upsert_records(7, "hubspot", rows)
    assert await _sync(monkeypatch, "hubspot", rows, eid=7) > 0
    amount, stage = cm.deal_field(deal_id, "amount"), cm.deal_field(deal_id, "stage")
    assert [a["source"] for a in _on(amount, 7)] == ["crm:hubspot"]
    res = await crm_writeback.draft(ZHAO, "dash:7:21:abc", {"action": "update_deal", "target": "年度续约", "deal_amount": "1200"})
    assert res.get("ok"), res
    assert await crm_writeback.execute(ZHAO, {"write_id": real.cards[-1]["params"]["write_id"]})
    got = _on(amount, 7)
    assert sorted(a["source"] for a in got) == ["crm:hubspot", "lucia"], "回写留的那一笔记在同一个字段名下"
    assert len({int(a["entity_id"]) for a in got}) == 1, "也在同一位客户上"
    cust = int(got[0]["entity_id"])
    st = (await bv.current_state(7, cust))["fields"]
    deal_keys = sorted(k for k in st if k.startswith("deal:"))
    assert [k for k in deal_keys if k.endswith(":amount")] == [amount], "这个商机的金额只有一条字段（不是同步一条、回写另一条）"
    assert st[amount]["value"] == "1200.00" and st[stage]["value"] == "Proposal"
    echo = next(f for f in await bv.facts(7, cust, amount) if f["source"] == "lucia")
    assert echo["evidence"]["id"] == deal_id and echo["evidence"]["kind"] == "deal", "回写那一笔的凭证里带商机的真实编号"
    assert await bv.owner_roots(7, ZHAO) == {cust}, "回写留的那一笔不算别的来源（负责人不因此被搁置）"


# ── 防再犯：拒收不能没有动静 ───────────────────────────────────────────────────────────────
async def test_字段名不合规被拒收时留痕_并且节流(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(bv, "_audit", lambda event, **kw: seen.append((event, kw)))
    monkeypatch.setattr(bv, "_REJECTED", {})
    key = {"crm": "salesforce:001Dn00000B7c8DIAR", "name": "安和科技有限公司"}

    async def _bad(field: str = "deal:006Dn00000A1b2CIAR:amount", source: str = "crm:salesforce", kind: str = "customer") -> Any:
        return await bv.record_assertion(EID, source=source, source_ref="salesforce:deal:006Dn00000A1b2CIAR", entity_kind=kind,
                                         entity_key=key, field=field, value="1000")
    assert await _bad() is None
    assert seen == [("bizview_assertion_rejected", {"eid": EID, "source": "crm:salesforce", "why": "field", "n": 1,
                                                    "field_len": 30, "field_head": "deal:006Dn00000A1b2CIAR:amount"})]
    for _ in range(8):
        assert await _bad() is None
    assert len(seen) == 1, "第 2～9 条不重复记"
    assert await _bad() is None
    assert len(seen) == 2 and seen[-1][1]["n"] == 10
    for _ in range(90):
        await _bad()
    assert [kw["n"] for _ev, kw in seen] == [1, 10, 100]
    # 来源 / 类型不合规同样留痕，各算各的
    assert await _bad(field="name", source="nonsense!!") is None and await _bad(field="name", kind="deal") is None
    assert [(kw["why"], kw["n"]) for _ev, kw in seen[3:]] == [("source", 1), ("kind", 1)]
    assert _on("deal:006Dn00000A1b2CIAR:amount") == []
    # 合规的照常记、不留这种痕
    n = len(seen)
    assert await _bad(field=cm.deal_field("006Dn00000A1b2CIAR", "amount")) is not None and len(seen) == n
    src = inspect.getsource(bv.record_assertion)
    assert "_rejected(e, src, bad, fld)" in src and "_audit(" in inspect.getsource(bv._rejected)
