# ruff: noqa: N802, N806
"""复查后的补修 R3：「信息不一致」单据（复查报告 authz_ops / / ⚪3，redline 与「79a04601 漏一处」）。

真 `bizview`（内存库）+ 真 `bizview_conflicts` / `bizview_actions`，问人那几步换成记账替身（复用 F2 的夹具）。口径：
  - 单据的负责人以**此刻**为准：客户换了负责人，旧负责人对已有的单据看不到、提议不了、确认不了、也不再收到提醒；新负责人看得到能确认；
    重新扫描时单据上的负责人跟着写回。负责人没变的照常（正向）。
  - 差额小的价格 / 成本不一致恢复成只记「一般」、不去问老板；「牵涉钱的不给员工看、不让员工确认」由 money_only 单独挡，与分级无关。
  - 对象沾受管制品时：金额 / 价格 / 成本 / 文字 / 条款类的说法数字全抹（没变）；交货日期 / 数量 / 状态这类**肯定不是钱**的只抹价格写法，
    日期和数量留着——否则老板没法判断以哪个为准。拿不准的字段按钱类。
  - 负责人回复后推给老板的那一句也按「对象此刻沾不沾受管制品」抹。
  - 问负责人：先找到人、再占当天名额；一个人都找不到 → 不占名额、不记「已问」，隔一会儿再试。
"""
from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_actions as bva
from poc_pharma.shared import bizview_compare as bc
from poc_pharma.shared import bizview_conflicts as bvc
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_fix1375_f2_conflict_real import (
    BOSS,
    EID,
    K1,
    LI,
    MGR,
    ZHAO,
    _docs,
    _pair,
    _rec,
)
from poc_pharma.tests.unit.test_fix1375_f2_conflict_real import mem as mem  # noqa: F401 (夹具)

NAMES = {"管制品A", "管制品类", "RX001"}
PH = "【依规不显示】"


async def _due_now(mem: Any, doc_id: int) -> None:
    await mem["docs"].update(bvc.KIND, EID, doc_id, {"due_at": datetime.now(UTC) - timedelta(minutes=1)})


# ── 客户换了负责人 ─────────────────────────────────────────────────────────────────
async def test_换了负责人_旧负责人看不到也确认不了_新负责人接手(mem: Any) -> None:
    c1 = await _rec(source="lucia", source_ref="c1", entity_kind="customer", entity_key=K1, field="tier", value="A")
    await bv.set_owner(EID, c1, 5, by_uid=1)                      # 老板指定小李
    await _pair("customer", K1, "delivery_date", "2026-11-01", "2026-12-20")
    await bvc.scan_entity(EID, c1)
    doc = (await _docs(mem))[0]
    assert doc["owner_uid"] == 5 and doc["status"] == "asked" and [u for u, _t in mem["pushed"]] == [5]
    # 正向：负责人没变 → 小李照常看得到、能提议、能确认
    mine = await bvc.list_for(LI)
    assert [(x["field"], x["can_confirm"], x["read_only"]) for x in mine] == [("delivery_date", True, False)]
    assert (await bvc.get_for(LI, doc["id"]))["claims"][0]["value"] in ("2026-11-01", "2026-12-20")
    it = await bva.propose(LI, doc["id"], choice="value", value="2026-11-15")
    await bva.cancel(LI, doc["id"])
    assert it["card"] is not None
    # 老板把这位客户改给赵敏（没重新扫描·单据上记的还是小李）
    await bv.set_owner(EID, c1, 6, by_uid=1)
    bo.reset_cache()
    assert (await _docs(mem))[0]["owner_uid"] == 5
    assert await bvc.list_for(LI) == [], "旧负责人：列表里没有了"
    for fn in (lambda: bvc.get_for(LI, doc["id"]),
               lambda: bva.propose(LI, doc["id"], choice="value", value="2026-11-15"),
               lambda: bva.dismiss(LI, doc["id"], note="x"),
               lambda: bva.cancel(LI, doc["id"])):
        with pytest.raises(bvc.ConflictError) as ei:
            await fn()
        assert ei.value.code == "not_found", "对他是「没有这条」"
    seen = await bvc.list_for(ZHAO)
    assert [(x["field"], x["can_confirm"], x["owner_uid"]) for x in seen] == [("delivery_date", True, 6)], "新负责人：看得到、能确认"
    assert len(await bvc.list_for(BOSS)) == 1 and len(await bvc.list_for(MGR)) == 1, "老板 / 经理不受影响"
    # 到点提醒：不再发给旧负责人（提醒里带各方说法）
    mem["pushed"].clear()
    await _due_now(mem, doc["id"])
    await bva.remind_due()
    assert 5 not in [u for u, _t in mem["pushed"]]
    # 重新扫描：单据上的负责人写回成现在的；旧负责人从「问过的人」里拿掉
    stat = await bvc.scan_entity(EID, c1)
    doc2 = (await _docs(mem))[0]
    assert stat["same"] == 1 and doc2["owner_uid"] == 6 and 5 not in (doc2["data"].get("asked_uids") or [])
    # 新负责人确认 → 记进业务全景
    it = await bva.propose(ZHAO, doc["id"], choice="value", value="2026-11-15")
    done = await bva.confirm(ZHAO, doc["id"], it["card"]["id"])
    assert done["status"] == "resolved"
    assert [(f["source"], f["value"]) for f in await bv.facts(EID, c1, "delivery_date") if f["source"] == "human"] == \
        [("human", "2026-11-15")]


async def test_换了负责人_说法又变了也跟着写回_数据对上了不通知旧负责人(mem: Any) -> None:
    c1 = await _rec(source="lucia", source_ref="c1", entity_kind="customer", entity_key=K1, field="tier", value="A")
    await bv.set_owner(EID, c1, 5, by_uid=1)
    await _pair("customer", K1, "delivery_date", "2026-11-01", "2026-12-20")
    await bvc.scan_entity(EID, c1)
    await bv.set_owner(EID, c1, None, by_uid=1)                   # 取消指定：这位客户此刻没人负责
    bo.reset_cache()
    assert await bvc.list_for(LI) == [] and await bvc.list_for(ZHAO) == [], "没人负责 → 员工都看不到（老板 / 经理看）"
    await _rec(source="erp:kingdee", source_ref="e:delivery_date", entity_kind="customer", entity_key=K1,
               field="delivery_date", value="2026-12-25")         # 说法变了
    stat = await bvc.scan_entity(EID, c1)
    doc = (await _docs(mem))[0]
    assert stat["changed"] == 1 and doc["owner_uid"] is None and 5 not in (doc["data"].get("asked_uids") or [])
    # 数据自己对上了：「不用再处理」不发给已经不负责的人
    await bv.set_owner(EID, c1, 6, by_uid=1)
    bo.reset_cache()
    await mem["docs"].update(bvc.KIND, EID, doc["id"], {"data": {**doc["data"], "asked_uids": [5, 1]}})
    mem["pushed"].clear()
    await bva.on_gone(EID, (await _docs(mem))[0])
    assert [u for u, _t in mem["pushed"]] == [1]


async def test_补问时按此刻的负责人问(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """被熔断 / 锁定拦下、之后补问的那一次：原来用的是落库那一刻的负责人。"""
    c1 = await _rec(source="lucia", source_ref="c1", entity_kind="customer", entity_key=K1, field="tier", value="A")
    await bv.set_owner(EID, c1, 5, by_uid=1)
    await _pair("customer", K1, "delivery_date", "2026-11-01", "2026-12-20")

    async def _locked(*a: Any, **k: Any) -> bool:
        return True
    monkeypatch.setattr(bva, "_locked", _locked)
    await bvc.scan_entity(EID, c1)                                # 紧急锁定中：没问成，排了下一次
    doc = (await _docs(mem))[0]
    assert doc["status"] == "open" and mem["pushed"] == [] and doc["due_at"] is not None
    await bv.set_owner(EID, c1, 6, by_uid=1)                      # 期间换了负责人
    bo.reset_cache()

    async def _unlocked(*a: Any, **k: Any) -> bool:
        return False
    monkeypatch.setattr(bva, "_locked", _unlocked)
    await _due_now(mem, doc["id"])
    await bva.remind_due()
    doc = (await _docs(mem))[0]
    assert [u for u, _t in mem["pushed"]] == [6] and doc["owner_uid"] == 6 and doc["data"]["asked_uids"] == [6]


def test_员工的三个入口都按此刻的负责人过一道() -> None:
    assert "as_of_now(user" in inspect.getsource(bvc.list_for) and "as_of_now(user" in inspect.getsource(bvc.get_for)
    assert "bvc.as_of_now(user" in inspect.getsource(bva._live_doc)
    src = inspect.getsource(bvc.as_of_now)
    assert 'user.get("role") in ("boss", "manager")' in src and "money_only(doc)" in src


# ── 小差额的价格不一致不再条条问老板 ───────────────────────────────────────────────
async def test_四十个产品单价各差两块_不问人_只记一般_员工照样看不到(mem: Any) -> None:
    ents = []
    for i in range(40):
        key = {"lucia_id": f"P{i}", "name": f"通用耗材甲型{i:03d}号"}
        ents.append(await _pair("product", key, "unit_price", f"{50 + i}.00", f"{52 + i}.00"))
    for e in ents:
        await bvc.scan_entity(EID, e)
    docs = await _docs(mem)
    assert len(docs) == 40 and mem["pushed"] == [], "差额小的价格不一致不主动问人（原来每天 30 条、连问好几天）"
    assert {(d["data"]["level"], d["data"]["risk"], d["status"]) for d in docs} == {("normal", "low", "open")}
    assert all(d["due_at"] is None for d in docs), "也不排着以后再问"
    # 「牵涉钱的不给员工看、不让员工确认」不靠分级标签：这些只记成「一般」的价格单，对员工照样没有
    for d in docs[:5]:
        mine = {**d, "owner_uid": 5, "data": {**d["data"], "asked_uids": [5]}}      # 就算单据上写着他是负责人、问过他
        assert bvc.money_only(mine) and bvc.can_see(LI, mine) is False and bvc.can_confirm(LI, mine) is False
        assert bvc.staff_money_readable(mine) is False, "价格类连只读也不给"
    assert await bvc.list_for(LI) == []
    blob = stable(await bvc.list_for(LI))
    assert "50.00" not in blob and "52.00" not in blob
    assert len(await bvc.list_for(BOSS)) == 40, "老板 / 经理在列表里照常看得到（周报里也有）"
    # 差额够大的照旧去问老板
    await _pair("product", {"lucia_id": "P900", "name": "通用耗材乙型900号"}, "unit_price", "50.00", "150.00")
    big = bv._store.state.assertions[max(bv._store.state.assertions)]["entity_id"]
    await bvc.scan_entity(EID, int(big))
    assert [u for u, _t in mem["pushed"]] == [1]


def test_牵涉钱的判定不看分级() -> None:
    src = inspect.getsource(bvc.money_only)
    assert "level" not in src and "risk" not in src and "money_field(" in src
    src = inspect.getsource(bvc.can_confirm)
    assert "money_only(doc)" in src
    for f, kind in (("unit_price", bc.PRICE), ("agreed_price", bc.PRICE), ("cost", bc.TEXT), ("receivable", bc.MONEY),
                    ("custom:出厂价", bc.TEXT), ("deal:D1:amount", bc.TEXT)):
        d = {"id": 1, "owner_uid": 5, "data": {"field": f, "kind": kind, "tags": [], "level": "normal", "risk": "low"}}
        assert bvc.money_only(d) and not bvc.can_see(LI, d) and not bvc.can_confirm(LI, d), f


# ── 对象沾受管制品时，不是钱的不一致不全抹 ───────────────────────────────────
def _doc(kind: str, field: str, label: str, a: str, b: str, *, tags: list[str] | None = None) -> dict[str, Any]:
    return {"id": 1, "status": "open", "owner_uid": 5, "created_at": None,
            "data": {"kind": kind, "entity_label": "订单 1001", "field": field, "field_label": label, "entity_kind": "order",
                     "entity_id": 3, "verdict": "conflict", "level": "important", "risk": "low", "tags": tags or [],
                     "reason": "两边不一样", "pairs": [],
                     "claims": [{"source": s, "value": v, "as_of": 1.7e9, "ref": "r", "aid": i, "tainted": False,
                                 "confidence": None, "evidence": {}}
                                for i, (s, v) in enumerate((("lucia", a), ("erp:kingdee", b)))]}}


def test_对象沾受管制品_日期数量不抹_状态的字照常显示_价格写法照抹() -> None:
    for kind, field, label, a, b in ((bc.DATE, "delivery_date", "交货日期", "2026-11-03", "2026-11-09"),
                                     (bc.QTY, "quantity", "数量", "20", "25"),
                                     (bc.QTY, "quantity", "数量", "20 箱", "25 箱"),
                                     (bc.STATUS, "status", "状态", "已验收", "还没验收")):
        d = _doc(kind, field, label, a, b)
        v = bvc.view(d, NAMES, BOSS, {3})                          # {3} = 这张订单此刻沾受管制品
        assert [c["value"] for c in v["claims"]] == [a, b], f"{label}：老板要看得到两边各说了什么"
        q = bva.question_text(d, NAMES, True)
        assert a in q and b in q and PH not in q
        assert PH not in bva.todo_text(d, NAMES, True)
    # 日期 / 数量类的说法里夹了价格写法 → 价格照抹，其余留着
    d = _doc(bc.QTY, "quantity", "数量", "20 箱，单价 128 元", "25 箱（¥129/箱）")
    v = bvc.view(d, NAMES, BOSS, {3})
    got = [c["value"] for c in v["claims"]]
    assert "128" not in stable(got) and "129" not in stable(got) and "20 箱" in got[0] and "25 箱" in got[1]
    q = bva.question_text(d, NAMES, True)
    assert "128" not in stable(q) and "129" not in stable(q) and "20 箱" in q
    # 状态是自由文字：字照常显示，夹在里面的数字拿不准是不是金额 → 照抹（从严）
    d = _doc(bc.STATUS, "status", "状态", "已发货，已回款 7128", "已发货，未回款")
    got = [c["value"] for c in bvc.view(d, NAMES, BOSS, {3})["claims"]]
    assert "7128" not in stable(got) and "已发货，已回款" in got[0] and got[1] == "已发货，未回款"
    # 确认卡 / 处理结论同口径
    d = _doc(bc.DATE, "delivery_date", "交货日期", "2026-11-03", "2026-11-09")
    d["data"]["card"] = {"id": "c", "by_uid": 1, "lines": ["实际情况：2026-11-05"], "title": "t", "expires": 9e12}
    d["data"]["resolution"] = {"by_uid": 1, "value_shown": "2026-11-05", "note": "客户改期", "choice": "value"}
    v = bvc.view(d, NAMES, BOSS, {3})
    assert v["card"]["lines"] == ["实际情况：2026-11-05"] and v["resolution"]["value"] == "2026-11-05"
    d = _doc(bc.MONEY, "total_amount", "订单金额", "7128", "7130")
    d["data"]["card"] = {"id": "c", "by_uid": 1, "lines": ["实际情况：7129"], "title": "t", "expires": 9e12}
    d["data"]["resolution"] = {"by_uid": 1, "value_shown": "7129", "note": "", "choice": "value"}
    v = bvc.view(d, NAMES, BOSS, {3})
    assert "7129" not in stable([v["card"], v["resolution"]]), "钱类的确认卡 / 结论照旧全抹"


def test_对象沾受管制品_钱类与拿不准的照旧全抹() -> None:
    cases = [(bc.MONEY, "total_amount", "订单金额", "7128", "7130", None),
             (bc.PRICE, "unit_price", "单价", "128", "129", None),
             (bc.TEXT, "remark", "备注", "按 128 每箱结", "按 129 每箱结", None),          # 文字类：拿不准里面是不是钱 → 全抹
             (bc.COMMIT, "payment_terms", "付款条款", "预付 30 余款 7128", "预付 50 余款 7128", None),
             (bc.TEXT, "cost", "成本", "640", "660", None),
             (bc.DATE, "cost", "成本", "640", "660", None),                               # 类型说是日期、字段本身是钱 → 按钱
             (bc.QTY, "custom:出厂价", "出厂价", "640", "660", None),
             (bc.STATUS, "status", "状态", "已回款 7128", "已回款 7130", ["money"]),      # 打了「钱」标签的状态单 → 按钱
             ("", "whatever", "别的", "128", "129", None),                               # 没记类型 → 按钱
             ("weird", "whatever", "别的", "128", "129", None)]
    for kind, field, label, a, b, tags in cases:
        d = _doc(kind, field, label, a, b, tags=tags)
        assert bvc.numbers_plain(d["data"]) is False, (kind, field)
        v = bvc.view(d, NAMES, BOSS, {3})
        blob = stable([c["value"] for c in v["claims"]]) + stable(bva.question_text(d, NAMES, True))
        for n in ("7128", "7130", "128", "129", "640", "660"):
            assert n not in blob.replace("1001", ""), (kind, field, n)
        assert PH in blob
    assert bvc.numbers_plain(_doc(bc.DATE, "delivery_date", "交货日期", "x", "y")["data"]) is True
    assert bvc.numbers_plain(_doc(bc.QTY, "quantity", "数量", "x", "y")["data"]) is True
    assert bvc.numbers_plain(_doc(bc.STATUS, "status", "状态", "x", "y")["data"]) is False


def test_名单读不到时_日期数量也照旧全抹(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _doc(bc.QTY, "quantity", "数量", "20", "25")
    v = bvc.view(d, None, BOSS, {3})
    assert [c["value"] for c in v["claims"]] == [PH, PH]
    assert "20" not in stable(bva.question_text(d, None, True)).replace("2026", "")

    def _boom(field: Any) -> bool:
        raise RuntimeError("x")
    monkeypatch.setattr(bvc, "money_field", _boom)                 # 字段分类读不出 → 当是钱
    assert bvc.numbers_plain(d["data"]) is False


def test_不沾受管制品的对象_一个字不变() -> None:
    d = _doc(bc.MONEY, "total_amount", "订单金额", "7128", "7130")
    v = bvc.view(d, NAMES, BOSS, set())
    assert [c["value"] for c in v["claims"]] == ["7128", "7130"]


# ── redline「79a04601 漏一处」：负责人回复后推给老板的那一句 ─────────────────────────────────
async def test_负责人回复后推给老板的那句_对象沾受管制品时也抹(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c1 = await _rec(source="lucia", source_ref="c1", entity_kind="customer", entity_key=K1, field="tier", value="A")
    await bv.set_owner(EID, c1, 5, by_uid=1)
    did = await mem["docs"].insert(bvc.KIND, EID, {
        "kind": bc.COMMIT, "entity_label": "华康贸易有限公司", "field": "custom:交付承诺", "field_label": "交付承诺",
        "entity_kind": "customer", "entity_id": c1, "verdict": "conflict", "level": "important", "risk": "high",
        "tags": ["commitment"], "reason": "两边不一样", "pairs": [], "fp": "x", "history": [], "card": None,
        "claims": [{"source": s, "value": v, "as_of": 1.7e9, "ref": "r", "aid": i, "tainted": False, "confidence": None,
                    "evidence": {}} for i, (s, v) in enumerate((("lucia", "月底前补齐"), ("erp:kingdee", "下月补齐")))]},
        status="open", owner_uid=5, ref=f"e{c1}:custom:交付承诺")
    hit: set[int] = set()

    async def _restricted(eid: int, ids: Any) -> set[int]:
        return {int(i) for i in ids} & hit
    monkeypatch.setattr(bv, "restricted_entities", _restricted)
    # 对照：对象不沾受管制品 → 这句话照常带回复原文
    await bva.propose(LI, did, choice="value", value="按 128 元每箱补 3 箱")
    assert [u for u, _t in mem["pushed"]] == [1] and "128" in mem["pushed"][0][1]
    # 对象此刻沾受管制品（单子里没存商品·光看这句话判不出）→ 回复里的价格与数字直接抹
    hit.add(c1)
    mem["pushed"].clear()
    it = await bva.propose(LI, did, choice="value", value="按 128 元每箱补 3 箱")
    txt = mem["pushed"][0][1]
    assert [u for u, _t in mem["pushed"]] == [1] and "128" not in stable(txt) and PH in txt
    assert "华康贸易有限公司" in txt and "小李" in txt, "对象名与谁回复的不抹"
    assert "128" not in stable(it["card"]), "确认卡同口径（原来就有）"

    async def _boom(eid: int, ids: Any) -> set[int]:
        raise RuntimeError("x")
    monkeypatch.setattr(bv, "restricted_entities", _boom)          # 判不了 → 从严
    hit.clear()
    mem["pushed"].clear()
    await bva.propose(LI, did, choice="value", value="按 128 元每箱补 3 箱")
    assert "128" not in stable(mem["pushed"][0][1])


# ── ⚪：问负责人——先找到人、再占名额 ───────────────────────────────────────────────────
async def test_一个人都找不到_不占名额_不记已问_过会儿再试_找到了照常问(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    quota = {"n": 0}
    who: list[int] = []

    async def _quota(eid: Any) -> bool:
        quota["n"] += 1
        return True

    async def _bosses(eid: Any) -> list[int]:
        return list(who)
    monkeypatch.setattr(bva, "_quota_ok", _quota)
    monkeypatch.setattr(bva, "_bosses", _bosses)
    k = {"lucia_id": "C5", "name": "健安商贸有限公司"}
    c5 = await _pair("customer", k, "delivery_date", "2026-11-01", "2026-12-20")      # 没人负责 → 该问老板；此刻查不到老板
    await bvc.scan_entity(EID, c5)
    doc = (await _docs(mem))[0]
    assert quota["n"] == 0 and mem["pushed"] == [], "没找到人：当天名额不占"
    assert doc["status"] == "open" and not doc["data"].get("asked_at") and doc["due_at"] is not None, "不记「已问」、排了下一次"
    assert doc["data"]["no_target_tries"] == 1 and doc["data"]["history"][-1]["what"] == "没找到可以问的人，稍后再试"
    await _due_now(mem, doc["id"])
    await bva.remind_due()                                        # 还是找不到：接着排，不重复记同一句
    doc = (await _docs(mem))[0]
    assert quota["n"] == 0 and doc["data"]["no_target_tries"] == 2 and doc["due_at"] is not None
    assert [h["what"] for h in doc["data"]["history"]].count("没找到可以问的人，稍后再试") == 1
    who.append(1)                                                 # 查得到老板了
    await _due_now(mem, doc["id"])
    await bva.remind_due()
    doc = (await _docs(mem))[0]
    assert quota["n"] == 1 and [u for u, _t in mem["pushed"]] == [1]
    assert doc["status"] == "asked" and doc["data"]["asked_at"] and "no_target_tries" not in doc["data"]


async def test_一直找不到人_试到上限就停_不无限空转(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _nobody(eid: Any) -> list[int]:
        return []
    monkeypatch.setattr(bva, "_bosses", _nobody)
    monkeypatch.setattr(bva, "NO_TARGET_TRIES", 3)
    c5 = await _pair("customer", {"lucia_id": "C5", "name": "健安商贸有限公司"}, "delivery_date", "2026-11-01", "2026-12-20")
    await bvc.scan_entity(EID, c5)
    for _ in range(5):
        doc = (await _docs(mem))[0]
        if doc["due_at"] is None:
            break
        await _due_now(mem, doc["id"])
        await bva.remind_due()
    doc = (await _docs(mem))[0]
    assert doc["due_at"] is None and doc["data"]["no_target_tries"] == 3 and doc["status"] == "open"
    assert doc["data"]["history"][-1]["what"] == "没找到负责人，先记下"
    assert len(await bvc.list_for(BOSS)) == 1, "单据还在，老板 / 经理在列表里看得到"


async def test_换了负责人_再验身那一步也按此刻判_旧负责人探不出这条是不是高风险(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import bizview_conflicts_api as capi
    from poc_pharma.shared import stepup
    c1 = await _rec(source="lucia", source_ref="c1", entity_kind="customer", entity_key=K1, field="tier", value="A")
    await bv.set_owner(EID, c1, 5, by_uid=1)
    did = await mem["docs"].insert(bvc.KIND, EID, {
        "kind": bc.COMMIT, "entity_label": "华康贸易有限公司", "field": "custom:交付承诺", "field_label": "交付承诺",
        "entity_kind": "customer", "entity_id": c1, "verdict": "conflict", "level": "important", "risk": "high",
        "tags": ["commitment"], "reason": "两边不一样", "pairs": [], "fp": "x", "history": [], "card": None, "claims": []},
        status="open", owner_uid=5, ref=f"e{c1}:custom:交付承诺")
    asked: list[int] = []

    async def _recent(user: dict[str, Any]) -> None:
        asked.append(int(user["user_id"]))
        raise HTTPException(status_code=428, detail="reauth")
    monkeypatch.setattr(stepup, "require_recent", _recent)
    with pytest.raises(HTTPException) as ei:
        await capi._stepup_if_high(LI, did)                       # 此刻的负责人：看得到 → 高风险照旧要再验身
    assert ei.value.status_code == 428 and asked == [5]
    await bv.set_owner(EID, c1, 6, by_uid=1)
    bo.reset_cache()
    with pytest.raises(HTTPException) as ei:
        await capi._stepup_if_high(LI, did)                       # 旧负责人：没有这条（不是 428）
    assert ei.value.status_code == 404 and asked == [5]
    with pytest.raises(HTTPException) as ei:
        await capi._stepup_if_high(ZHAO, did)                     # 新负责人：看得到
    assert ei.value.status_code == 428 and asked == [5, 6]


# ── 与 R1 合并后：回款记到真订单实体上 ───────────────────────────────────────────────────
async def test_同一张订单两份流水各配上一笔回款_不算信息不一致(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """R1 之后回款事件（订单上的 payment·每配上一笔流水一条）落在真正的订单实体上：定金走一个账户、尾款走另一个，是两笔钱，
    不是两个来源对同一件事的不同说法——原来会出一条「金额对不上」（重要 + 高风险）去问老板。自动对账 + 人工改配、同一份流水两笔同理不出单。
    订单金额这类真的「同一件事两种说法」照旧出单（对照）。"""
    from poc_pharma.shared import omni_events, omni_link
    monkeypatch.setenv("OMNI_CHANNEL", "1")
    a = await bv.record_assertion(EID, source="lucia", source_ref="lucia:order:1001", entity_kind="order",
                                  entity_key={"lucia_id": "1001", "customer": K1}, field="total_amount", value="1000")
    o = int(bv._store.state.assertions[a]["entity_id"])
    key = omni_events._order_key("orders:1001")
    for src, ref, val in (("bank:cmb", "recon:11:auto", {"status": "partial", "rule": "partial", "amount": "400.00"}),
                          ("bank:icbc", "recon:21:auto", {"status": "matched", "rule": "exact", "amount": "600.00"}),
                          ("bank:cmb", "recon:12:auto", {"status": "partial", "rule": "partial", "amount": "100.00"}),
                          ("human", "recon:31:manual:1", {"status": "matched", "rule": "manual"})):
        rid = await omni_link.event(EID, entity_kind="order", entity_key=key, field="payment", value=val, source=src,
                                    source_ref=ref, as_of=1.79e9, currency="CNY")
        assert rid is not None and int(bv._store.state.assertions[rid]["entity_id"]) == o, "回款记在真正的订单实体上（R1）"
    await bvc.scan_entity(EID, o)
    assert await _docs(mem) == [] and mem["pushed"] == []
    assert "payment" in bvc.EVENT_LOG_FIELDS
    await bv.record_assertion(EID, source="erp:kingdee", source_ref="k:1001", entity_kind="order",
                              entity_key={"lucia_id": "1001"}, field="total_amount", value="1900")
    await bvc.scan_entity(EID, o)
    docs = await _docs(mem)
    assert [(d["data"]["field"], d["data"]["level"]) for d in docs] == [("total_amount", "important")]
    assert [u for u, _t in mem["pushed"]] == [1]


# ── CRM 商机字段：回写留的那一笔不拿来比 + 给人看的叫法 ─────────────────────────────────────
async def test_在Lucia里改了商机金额_回写留的那一笔不和同步来的旧值比(mem: Any) -> None:
    """负责人在 Lucia 里把商机金额从 1000 改成 1200：下一轮同步把新值带回来之前，CRM 同步来的还是 1000、Lucia 照记的是 1200——
    原来会出「金额对不上」「阶段可能对不上」两条去问老板。回写留的那一笔不是另一个来源的说法，不比。两个 CRM 真的说法不一样照旧出单（对照）。"""
    from poc_pharma.shared import crm_model as cm
    sf = "006Dn00000A1b2CIAR"                                      # 大小写混合的编号 → 字段名里是短记号
    a = await bv.record_assertion(EID, source="crm:salesforce", source_ref="salesforce:company:001A", entity_kind="customer",
                                  entity_key={"crm": "salesforce:001A", "name": "安和科技有限公司"}, field="name", value="安和科技有限公司")
    e = int(bv._store.state.assertions[a]["entity_id"])
    key = {"crm": "salesforce:001A"}
    for f, v in (("name", "年度续约"), ("amount", "1000.00"), ("stage", "Proposal")):
        assert await bv.record_assertion(EID, source="crm:salesforce", source_ref=f"salesforce:deal:{sf}", entity_kind="customer",
                                         entity_key=key, field=cm.deal_field(sf, f), value=v)
    for f, v in (("amount", "1200.00"), ("stage", "赢单")):
        assert await bv.record_assertion(EID, source="lucia", source_ref="salesforce:write:w1", entity_kind="customer",
                                         entity_key=key, field=cm.deal_field(sf, f), value=v,
                                         evidence={"system": "Salesforce", "confirmed_by_uid": 6, "kind": "deal", "id": sf})
    await bvc.scan_entity(EID, e)
    assert await _docs(mem) == [] and mem["pushed"] == []
    assert bvc.crm_echo("lucia", cm.deal_field(sf, "amount")) and not bvc.crm_echo("crm:salesforce", cm.deal_field(sf, "amount"))
    assert not bvc.crm_echo("lucia", "receivable")
    # 对照：另一个系统对同一个商机金额的说法不一样 → 照旧出单；叫法用商机名称，不是字段名里的那一段
    assert await bv.record_assertion(EID, source="erp:kingdee", source_ref="k:1", entity_kind="customer", entity_key=key,
                                     field=cm.deal_field(sf, "amount"), value="1900.00")
    await bvc.scan_entity(EID, e)
    (doc,) = await _docs(mem)
    assert doc["data"]["field"] == cm.deal_field(sf, "amount") and doc["data"]["field_label"] == "商机「年度续约」的金额"
    assert [c.source for c in bvc.claims_of(doc)] == ["crm:salesforce", "erp:kingdee"], "单子里也没有回写留的那一笔"
    (pushed,) = mem["pushed"]
    assert "商机「年度续约」的金额" in pushed[1] and cm.deal_seg(sf) not in pushed[1] and "deal:" not in pushed[1]


def test_商机字段给人看的叫法() -> None:
    facts = [{"field": "deal:h_ab12:name", "value": "年度续约"}, {"field": "deal:h_ab12:name", "value": "旧名字"},
             {"field": "deal:77:name", "value": "【依规不显示】 采购"}, {"field": "name", "value": "安和"}]
    groups = dict.fromkeys(["deal:h_ab12:amount", "deal:h_ab12:close_date", "deal:h_ab12:stage_state", "deal:77:amount",
                            "deal:9:stage", "custom:deal:h_ab12:Contract_Amount__c", "receivable", "custom:合同金额"])
    assert bvc.sub_labels(facts, groups) == {
        "deal:h_ab12:amount": "商机「年度续约」的金额", "deal:h_ab12:close_date": "商机「年度续约」的预计成交日",
        "deal:h_ab12:stage_state": "商机「年度续约」的阶段状态", "deal:77:amount": "商机的金额", "deal:9:stage": "商机的阶段",
        "custom:deal:h_ab12:Contract_Amount__c": "商机「年度续约」的Contract_Amount__c"}
    long = bvc.sub_labels([{"field": "deal:1:name", "value": "很长的商机名称" * 10}], {"deal:1:amount": 1})
    assert len(long["deal:1:amount"]) <= 40
