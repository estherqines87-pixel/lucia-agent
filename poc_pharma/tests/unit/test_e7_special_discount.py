# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""（中央英文实测审批单 #55）行为锁。

E7-1 报价单「本单特批折扣」：generate_quotation 多一个可选参数 special_discount_pct（只作用于这一张单·不改价格表）。
  - 放行只认：本轮已核销的审批单写着同一个折扣（approval_turn_note）/ 本工具自己建的那张单（同一句）/ 批过还没出成单 /
    老板本人（不经开放接口）/ 让价额度（discount_pct）内；其余不出单、建审批单、回「已提交审批单 #N」（三语）；
  - 折后行价照样过毛利闸（margin_gate 一字不改·只喂折后价）、折后合计过单笔成交额度闸；受管制品照旧 null、进 rx_excluded；
  - PDF 合计处「原价合计 / 特批折扣 N% / 折后合计」（中英马）；没折扣 = 生成器拿到的数据与改前一样、合计处逐字不变；
  - 台账多写「特批折扣」「审批单号」两列（老表先补列·补不上就不写这一栏）；没折扣 = 记录与改前逐字段一样。
（E7-2 派工的锁在 test_e7_route.py）
数据库 / 缓存库 / 模型一律替身。
"""
from __future__ import annotations

import inspect
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from poc_pharma.agents.sales.capabilities import quotation_gen
from poc_pharma.agents.sales.capabilities import special_discount as sd
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import approval_turn_note as atn
from poc_pharma.shared import doc_lang, rbac, turn_lang
from poc_pharma.shared import operator_context as oc
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.shared.order_discount import covers, discount_pcts
from poc_pharma.tests.unit import _quota_fakedb as qfk
from poc_pharma.tests.unit._stable import stable

PKG = Path(__file__).resolve().parents[2]
CHAT = "dash:1:3:c55"
ROLE_OF = {"web:1": "boss", "web:2": "manager", "web:3": "sales"}
_CJK = re.compile(r"[㐀-鿿]")


class _Redis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def set(self, k: str, v: Any, ex: Any = None, nx: bool = False) -> bool:
        self.kv[k] = v
        return True

    async def delete(self, *ks: str) -> int:
        return sum(1 for k in ks if self.kv.pop(k, None) is not None)


@pytest.fixture(autouse=True)
def _clean_turn():
    """本轮的几个上下文变量从空开始、用完复位（同步夹具里设的值会漏到后面的用例）。"""
    toks = (atn._NOTE.set(None), atn._TURN_TEXT.set(""), doc_lang._TURN.set(("", "")),
            turn_lang._LANG.set(None), turn_lang._SURE.set(False))
    used_tok = sd._USED.set(frozenset()) if hasattr(sd, "_USED") else None   # 本轮「已出过折扣单」的进程内记录
    doc_lang._RECENT.clear()
    yield
    if used_tok is not None:
        sd._USED.reset(used_tok)
    atn._NOTE.reset(toks[0])
    atn._TURN_TEXT.reset(toks[1])
    doc_lang._TURN.reset(toks[2])
    turn_lang._LANG.reset(toks[3])
    turn_lang._SURE.reset(toks[4])
    doc_lang._RECENT.clear()


@pytest.fixture
def world(monkeypatch, tmp_path):
    """老王(1·老板)、陈立(2·经理)、李伟(3·销售)；报价能力的查库 / 出 PDF / 台账换替身，审批与额度用内存库真跑。"""
    db, _sink, _r = qfk.install(monkeypatch)
    db.add_user(1, 1, "13900000001", "老王", role="boss", open_id="ou_boss")
    db.add_user(2, 1, "chen@corp.com", "陈立", role="manager", open_id="ou_chen")
    db.add_user(3, 1, "13800000003", "李伟", open_id="ou_li")
    monkeypatch.setattr(rbac, "role_of", lambda k: ROLE_OF.get(k, "default"))
    monkeypatch.setattr(rbac, "name_of", lambda k: "")
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    monkeypatch.delenv("PRICE_TAX_RATE", raising=False)
    redis = _Redis()

    async def _r() -> _Redis:
        return redis
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _r)

    async def _ticket_text(tid: int) -> str | None:   # 内存库替身不认这句查询 → 放行窗按真实语义能用
        r0 = db.tickets.get(int(tid))
        return str(r0["task_text"] or "") if r0 else None
    monkeypatch.setattr(ag, "_ticket_text", _ticket_text)
    monkeypatch.setattr(quotation_gen, "fetch_customer_by_id",
                        AsyncMock(return_value={"customer_id": "C1", "customer_name": "示例贸易", "tier": "A"}))
    prods = {"P1": ("纸巾", 100.0, 60.0), "P2": ("矿泉水", 50.0, 40.0), "P3": ("果汁", 50.0, 49.0),
             "P9": ("镇静剂X", None, None)}

    async def _prod(pid: str, *a: Any, **k: Any) -> dict | None:
        p = prods.get(pid)
        return {"product_id": pid, "product_name": p[0], "spec": "箱"} if p else None

    async def _price(pid: str, cid: Any = None) -> dict:
        name, price, fac = prods[pid]
        if price is None:                                       # 受管制品：价格红线在查价那一层就是 None 价
            return {"product_id": pid, "is_prescription": True, "applicable_price": None}
        return {"product_id": pid, "applicable_price": price, "factory_price": fac}

    async def _line(product: dict, info: dict, qty: int, cid: Any) -> dict:
        return {"unit_price": info["applicable_price"], "unit": "", "tier_note": "", "notes": []}
    monkeypatch.setattr(quotation_gen, "fetch_product_by_id", _prod)
    monkeypatch.setattr(quotation_gen, "lookup_price", _price)
    monkeypatch.setattr(quotation_gen, "resolve_line", _line)
    monkeypatch.setattr(quotation_gen, "company_display_name", AsyncMock(return_value="X公司"))
    pdfs: list[dict[str, Any]] = []

    def _pdf(data: dict[str, Any], path: Path) -> None:
        pdfs.append(json.loads(json.dumps(data, ensure_ascii=False)))
        path.write_bytes(b"%PDF fake")
    monkeypatch.setattr(quotation_gen, "generate_quotation_pdf", _pdf)
    from poc_pharma.agents.sales.capabilities import quotation_to_bitable
    ledger = AsyncMock()
    monkeypatch.setattr(quotation_to_bitable, "record_quotation_to_bitable", ledger)
    tok = current_chat_id.set(CHAT)
    _as(3)
    yield {"db": db, "pdfs": pdfs, "ledger": ledger, "out": tmp_path, "redis": redis}
    current_chat_id.reset(tok)
    for c in (qp._CACHE, qp._USERS, qp._IDS):
        c.clear()
    qp._VER.update(ver=None, checked=0.0, loaded=0.0)


def _as(uid: int | None) -> None:
    oc.current_operator.set("")
    oc.current_web_uid.set("" if uid is None else str(uid))


async def _quote(w: dict[str, Any], *pids: str, qty: tuple[int, ...] = (200, 100), pct: Any = None) -> dict[str, Any]:
    kw: dict[str, Any] = {"output_dir": w["out"]}
    if pct is not None:
        kw["special_discount_pct"] = pct
    return await quotation_gen.generate_quotation("C1", list(pids or ("P1", "P2")), list(qty), **kw)


def _approve(db: Any, t: int, by: str = "老王") -> dict[str, Any]:
    db.tickets[t].update(status="APPROVED", decided_by=by, decided_at=datetime.now(UTC))
    return dict(db.tickets[t])


# ══════════════ 文字判定：折扣数 / 「这一单」 ══════════════
@pytest.mark.parametrize("text, want", [
    ("Sample Trading wants another 5% off this order. Please approve it as a special case", {5.0}),
    ("这单再让 5 个点", {5.0}), ("示例贸易这单再让五个点，特批一下", {5.0}), ("再打95折", {5.0}), ("打九五折", {5.0}),
    ("九折", {10.0}), ("3折", {70.0}), ("十五个点", {15.0}), ("让利 5%", {5.0}), ("5 percent off", {5.0}),
    ("diskaun tambahan 5 peratus", {5.0}), ("让 2.5％", {2.5}),
    ("下午 3 点前发，这单再让 2 个点", {2.0}),          # 光秃秃的「3 点」（几点钟）不算
    ("以后给示例贸易都按 80 块", set()), ("approve it", set()), ("", set()), (None, set()),
])
def test_折扣数_只认带单位的写法(text, want):
    assert discount_pcts(text) == want


def test_covers_恰好一个且相同才算():
    assert covers("这单再让 5 个点，特批一下", 5) and covers("another 5% off", "5")
    assert not covers("这单再让 5 个点，特批一下", 15), "批的是 5，要 15 不算"
    assert not covers("让 5 个点、税 6%", 5), "写了好几个数：说不清批的是哪个 → 不算"
    assert not covers("老板批了，你看着办", 5) and not covers("x", "abc")


@pytest.mark.parametrize("text, want", [
    ("Sample Trading wants another 5% off this order", [(5.0, "discount")]),
    ("示例贸易这单再让 5 个点，特批一下", [(5.0, "discount")]), ("再打 95 折", [(5.0, "discount")]),
    ("diskaun tambahan 5 peratus", [(5.0, "discount")]), ("优惠 5%", [(5.0, "discount")]),
    ("返 3 个点", [(3.0, "rebate")]), ("给华康返点 3 个点，特批", [(3.0, "rebate")]),
    ("approve a 3% rebate for ABC", [(3.0, "rebate")]), ("rebate of 3% please", [(3.0, "rebate")]),
    ("rebat 3 peratus", [(3.0, "rebate")]), ("5 个点的返点", [(5.0, "rebate")]), ("give 5% cashback", [(5.0, "rebate")]),
    ("让 5 个点、返 3 个点", [(5.0, "discount"), (3.0, "rebate")]),
    ("5% off and 3% rebate", [(5.0, "discount"), (3.0, "rebate")]),
    ("让 5 个点、税 6%", [(5.0, "discount"), (6.0, "unknown")]),        # 前面那个词只认同一小句里的
    ("给 5 个点", [(5.0, "unknown")]), ("至少 5%", [(5.0, "unknown")]),
])
def test_这个数是让价还是返点(text, want):
    from poc_pharma.shared.order_discount import figures
    assert figures(text) == want


def test_返点批过的不放行让价_只有明说折扣的才算():
    assert not covers("返 3 个点", 3) and not covers("approve a 3% rebate for ABC", 3) and not covers("rebat 3 peratus", 3)
    assert covers("让 5 个点、返 3 个点", 5) and not covers("让 5 个点、返 3 个点", 3), "返点那个数不能拿来当让价"
    assert not covers("给 5 个点", 5), "说不清是让价还是返点 → 不算批过让价"
    assert covers("5% off and 3% rebate", 5)


def test_parse_pct():
    assert sd.parse_pct(None) is None and sd.parse_pct("") is None and sd.parse_pct(0) is None
    assert sd.parse_pct(5) == 5.0 and sd.parse_pct("5%") == 5.0 and sd.parse_pct(" 2.555 ") == 2.56
    for bad in (100, -1, "abc", True, float("nan"), float("inf"), 120):
        with pytest.raises(ValueError):
            sd.parse_pct(bad)


# ══════════════ E7-1 报价单能力 ══════════════
async def test_没给折扣_生成器数据与台账调用与改前一样(world):
    r = await _quote(world)
    data = world["pdfs"][-1]
    assert "special_discount" not in data and "special_discount" not in r and "special_discount_note" not in r
    assert data["total_amount"] == r["total_amount"] == 25000.0
    world["ledger"].assert_awaited_once()
    assert set(world["ledger"].await_args.kwargs) == {"customer_name", "total_amount", "items_count", "pdf_path"}
    assert world["db"].tickets == {}


async def test_坏折扣_说清楚_什么都不出(world):
    r = await _quote(world, pct=150)
    assert r == {"error": "本单特批折扣要写成 0 到 100 之间的百分比（比如再让 5% 就写 5），这次给的是「150」"}
    doc_lang.note_turn("Give another 150% off this order", None, CHAT)
    r2 = await _quote(world, pct="abc")
    assert r2["error"].startswith("The special discount for this quotation must be a percentage") and not world["pdfs"]


async def test_员工没批过_不出单_建审批单_任务句不带价格_批了照办_一张单只出一次(world):
    db = world["db"]
    r = await _quote(world, "P1", "P2", "P9", qty=(200, 100, 5), pct=5)
    assert r["status"] == "needs_approval" and "pdf_path" not in r and not world["pdfs"]
    t = r["ticket"]
    row = db.tickets[t]
    assert row["task_text"] == ("【报价单特批折扣】给客户 C1（示例贸易）出报价单：纸巾（P1）×200、矿泉水（P2）×100，"
                                "这一单特批再让 5%（只作用于这一张报价单，不改价格表）")
    assert "镇静剂X" not in row["task_text"], "受管制品在价格红线那一层已 None 价·进不到折扣"
    assert not re.search(r"\d+\.\d{2}|¥|25,?000", row["task_text"]), "任务句不带任何价格"
    assert row["reason"] == "报价单特批折扣须经老板审批" and row["agent"] == "sales" and not row.get("measure")
    assert r["reply"] == f"这一单特批再让 5%，须经老板审批后才能出；已提交审批单 #{t}，老板批准后我会自动继续办，不用再发一遍。"
    # 同一句再要一次：复用待批单（不刷第二张）
    r_again = await _quote(world, "P1", "P2", "P9", qty=(200, 100, 5), pct=5)
    assert r_again["ticket"] == t and len(db.tickets) == 1
    # 老板批了（库里硬状态）→ 续办那一轮：工具自己核销同一句、出单
    _approve(db, t)
    r2 = await _quote(world, "P1", "P2", "P9", qty=(200, 100, 5), pct=5)
    assert db.tickets[t]["status"] == "CONSUMED" and r2["pdf_path"]
    sdx = world["pdfs"][-1]["special_discount"]
    assert sdx == {"pct": 5.0, "original_total": 25000.0, "discount_amount": 1250.0, "total": 23750.0}
    assert world["pdfs"][-1]["total_amount"] == r2["total_amount"] == 23750.0
    assert [i["unit_price"] for i in world["pdfs"][-1]["items"]] == [100.0, 50.0], "每一行照旧印原单价"
    assert r2["special_discount"] == {**sdx, "ticket": t}
    assert r2["special_discount_note"] == (f"本单特批折扣 5%（审批单 #{t} 已批准）：原价合计 ¥25,000.00，特批折扣 -¥1,250.00，"
                                           "折后合计 ¥23,750.00。只作用于这一张报价单，价格表没有改动。")
    assert r2["rx_excluded"] == ["镇静剂X"] and r2["is_prescription"] is True
    assert world["ledger"].await_args.kwargs == {"customer_name": "示例贸易", "total_amount": 23750.0, "items_count": 2,
                                                 "pdf_path": r2["pdf_path"], "discount_pct": 5.0, "approval_ticket": t}
    # 一张审批单只出一张折扣单：同一轮、核销后 10 分钟放行窗里同一句再要 → 不再放行，重新审批
    assert world["redis"].kv.get(f"quote:disc_used:{t}") == "1" and ("approval:grace:" + CHAT) not in world["redis"].kv
    r3 = await _quote(world, "P1", "P2", "P9", qty=(200, 100, 5), pct=5)
    assert r3["status"] == "needs_approval" and r3["ticket"] != t and len(world["pdfs"]) == 1
    # 老板批了新的那张 → 下一轮照常出（新单号）
    atn.begin("示例贸易这单再让 5 个点")
    _approve(db, r3["ticket"])
    r4 = await _quote(world, "P1", "P2", "P9", qty=(200, 100, 5), pct=5)
    assert r4["special_discount"]["ticket"] == r3["ticket"] and len(world["pdfs"]) == 2


async def test_本轮已核销的审批单写着同一个折扣_照用_写的是别的数_重新建单(world):
    db = world["db"]
    t = db.new_ticket(chat_id=CHAT, agent="sales", task_text="示例贸易这单再让 5 个点，特批一下", reason="涉及大额/特殊条款",
                      status="CONSUMED", decided_by="老王", decided_at=datetime.now(UTC), enterprise_id=1)
    atn.mark(dict(db.tickets[t]))                             # 同事入口风控拦下 → 核销成功那一刻记的
    assert atn.current()["consumed"] is True
    r = await _quote(world, pct=5)
    assert r["special_discount"]["ticket"] == t and r["special_discount"]["total"] == 23750.0
    assert len(db.tickets) == 1, "不另起第二张"
    assert f"（审批单 #{t} 已批准）" in r["special_discount_note"]
    r_same = await _quote(world, pct=5)                       # 同一轮、同一张单再出一张 → 不放行（一张单只出一张）
    assert r_same["status"] == "needs_approval" and r_same["ticket"] != t and len(world["pdfs"]) == 1
    r2 = await _quote(world, pct=15)                          # 批的是 5，要 15 → 不算批过 → 建新单
    assert r2["status"] == "needs_approval" and r2["ticket"] != t
    assert "再让 15%" in db.tickets[r2["ticket"]]["task_text"]


@pytest.mark.parametrize("approved", ["给示例贸易这单返 5 个点，特批一下", "Approve a 5% rebate for Sample Trading on this order",
                                      "Kelulusan khas: rebat 5 peratus untuk Sample Trading"])
async def test_批过的是返点_不能当本单特批折扣用_要另批(world, approved):
    db = world["db"]
    t = db.new_ticket(chat_id=CHAT, agent="sales", task_text=approved, reason="涉及大额/特殊条款", status="CONSUMED",
                      decided_by="老王", decided_at=datetime.now(UTC), enterprise_id=1)
    atn.mark(dict(db.tickets[t]))
    r = await _quote(world, pct=5)
    assert r["status"] == "needs_approval" and r["ticket"] != t and not world["pdfs"], "返点批过 ≠ 让价批过（老板要另批）"
    assert "再让 5%" in db.tickets[r["ticket"]]["task_text"]


async def test_续办轮入口只读认出的_这里先核销_只此一次(world):
    db = world["db"]
    t = db.new_ticket(chat_id=CHAT, agent="sales", task_text="Sample Trading wants another 5% off this order",
                      reason="涉及大额/特殊条款", status="APPROVED", decided_by="老王", decided_at=datetime.now(UTC),
                      enterprise_id=1)
    atn.mark({"ticket_id": t, "task_text": db.tickets[t]["task_text"], "decided_by": "老王"})   # prime 读到的样子（没有 status）
    assert atn.current()["consumed"] is False
    r = await _quote(world, pct=5)
    assert db.tickets[t]["status"] == "CONSUMED" and r["special_discount"]["ticket"] == t


async def test_放行窗指着已出过折扣单的那张_关窗再找老板后来批的新单(world):
    db = world["db"]
    task = sd.task_text(customer_id="C1", customer_name="示例贸易", lines=[("P1", "纸巾", 200), ("P2", "矿泉水", 100)], pct=5,
                        lang="zh")
    t1 = db.new_ticket(chat_id=CHAT, agent="sales", task_text=task, reason="x", status="CONSUMED", decided_by="老王",
                       decided_at=datetime.now(UTC), enterprise_id=1)
    t2 = db.new_ticket(chat_id=CHAT, agent="sales", task_text=task, reason="x", status="APPROVED", decided_by="老王",
                       decided_at=datetime.now(UTC), enterprise_id=1)
    world["redis"].kv.update({"approval:grace:" + CHAT: str(t1), f"quote:disc_used:{t1}": "1"})
    r = await _quote(world, pct=5)
    assert r["special_discount"]["ticket"] == t2 and db.tickets[t2]["status"] == "CONSUMED"
    world["redis"].kv.update({"approval:grace:" + CHAT: str(t2)})     # 窗指着 t2（已出过）、库里没有新批的 → 不放行
    atn.begin("示例贸易这单再让 5 个点")
    r2 = await _quote(world, pct=5)
    assert r2["status"] == "needs_approval" and r2["ticket"] not in (t1, t2)


async def test_缓存库不通_同一轮也只出一张(world, monkeypatch):
    db = world["db"]
    t = db.new_ticket(chat_id=CHAT, agent="sales", task_text="这单再让 5 个点，特批", reason="x", status="CONSUMED",
                      decided_by="老王", decided_at=datetime.now(UTC), enterprise_id=1)
    atn.mark(dict(db.tickets[t]))

    async def _down() -> Any:
        raise ConnectionError("redis down")
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _down)
    r = await _quote(world, pct=5)
    assert r["special_discount"]["ticket"] == t
    r2 = await _quote(world, pct=5)
    assert r2["status"] == "needs_approval", "本轮进程内记着这张单已出过（缓存库不通也挡得住）"


async def test_老板本人直办_开放接口进来的不直办(world):
    _as(1)
    r = await _quote(world, pct=5)
    assert r["special_discount"]["ticket"] is None and world["db"].tickets == {}
    assert "（老板本人直接办）" in r["special_discount_note"]
    # 经开放接口 / AI 工具接入的会话（同改价工具：长期钥匙不能代替界面上的再验身）→ 照样建单
    current_chat_id.set("dash:1:1:sys:apiabcdef123456xmain")
    r2 = await _quote(world, pct=5)
    assert r2["status"] == "needs_approval" and world["db"].tickets


async def test_让价额度内直办_超了带额度建单(world, monkeypatch):
    seen: list[dict[str, Any]] = []
    real_submit = ag.submit

    async def _spy(*a: Any, **k: Any) -> int:
        seen.append(dict(k))
        return await real_submit(*a, **k)
    monkeypatch.setattr(ag, "submit", _spy)
    await qp.set_limit(1, "user:3", "discount_pct", 10, by_uid=1)
    r = await _quote(world, pct=5)
    assert r["special_discount"]["ticket"] is None and "（在你的让价额度内）" in r["special_discount_note"]
    r2 = await _quote(world, pct=15)
    assert r2["status"] == "needs_approval" and r2["quota"] == {"item": "discount_pct", "value": 15.0, "limit": 10.0}
    assert seen == [{"measure": {"item": "discount_pct", "value": 15.0}}], "超额度的单带 measure（逐级审批里额度够的那一级能终审）"
    assert "超出你的额度（10%）" in r2["reply"]


async def test_折后低于出厂价_照样过毛利闸_毛利单批完回来不再要第三张(world):
    db = world["db"]
    # 果汁 50 元、出厂 49 元：再让 5% → 47.5 < 49 → 毛利闸（红线·只老板批）
    t1 = db.new_ticket(chat_id=CHAT, agent="sales", task_text="这单再让 5 个点，特批", reason="x", status="CONSUMED",
                       decided_by="老王", decided_at=datetime.now(UTC), enterprise_id=1)
    atn.mark(dict(db.tickets[t1]))
    r = await _quote(world, "P1", "P3", pct=5)
    assert r["status"] == "needs_approval" and r["margin_issues"] == [{"name": "果汁", "label": "成交价低于出厂价"}]
    t2 = r["ticket"]
    assert db.tickets[t2]["task_text"].startswith("【报价单审批】给客户 C1（示例贸易）出报价单：果汁")
    assert not world["pdfs"]
    # 老板批了毛利单 → 下一轮（新请求·本轮说明清空）续办：折扣认上次批过的（还没出成单），毛利闸核销毛利单 → 出单
    atn.begin("【报价单审批】给客户 C1（示例贸易）出报价单：果汁（成交价低于出厂价）")
    _approve(db, t2)
    world["redis"].kv.pop("approval:grace:" + CHAT, None)
    r2 = await _quote(world, "P1", "P3", pct=5)
    assert r2["pdf_path"] and db.tickets[t2]["status"] == "CONSUMED" and len(db.tickets) == 2, "两张就够，不出第三张"
    assert r2["special_discount"]["ticket"] == t1
    assert ("quote:disc_grant:" + CHAT) not in world["redis"].kv, "出成单 = 这次批准用掉"


async def test_老板本人_折后低于出厂价_照出单带底价警告(world):
    _as(1)
    r = await _quote(world, "P1", "P3", pct=5)
    assert r["pdf_path"] and r["margin_warnings"] and "果汁" in r["margin_warnings"][0]


async def test_只有受管制品_不打折不建单(world):
    r = await _quote(world, "P9", qty=(5,), pct=5)
    assert r["rx_excluded"] == ["镇静剂X"] and r["items_count"] == 0 and "special_discount" not in r
    assert world["db"].tickets == {}
    blob = stable(r)
    assert "镇静剂X" in blob and not re.search(r"镇静剂X[^\"]*\d+\.\d{2}", blob)


async def test_英文_任务句与回复与说明都是英文(world):
    doc_lang.note_turn("Sample Trading wants another 5% off this order. Please approve it as a special case", None, CHAT)
    atn.begin("Sample Trading wants another 5% off this order. Please approve it as a special case")
    r = await _quote(world, pct=5)
    t = r["ticket"]
    task = world["db"].tickets[t]["task_text"]
    assert task == ("[Quotation special discount] Special approval: quotation for customer 示例贸易 (C1): 纸巾 (P1)×200, "
                    "矿泉水 (P2)×100; extra 5% off this quotation only (no price list change)")
    from poc_pharma.shared.risk_control import risk_check
    assert risk_check(task)[0], "续办重发时同事入口风控照样拦下、先核销这张单"
    assert r["reply"].startswith("An extra 5% off this quotation needs the owner's approval") and not _CJK.search(r["reply"])
    _approve(world["db"], t)
    r2 = await _quote(world, pct=5)
    assert world["pdfs"][-1]["lang"] == "en" and r2["special_discount_note"].startswith(
        f"Special discount of 5% on this quotation (approval #{t} granted): original total ¥25,000.00")


async def test_马来语与审批门关_没会话(world, monkeypatch):
    doc_lang.note_turn("Pelanggan minta diskaun tambahan 5% untuk sebut harga ini", None, CHAT)
    r = await _quote(world, pct=5)
    assert world["db"].tickets[r["ticket"]]["task_text"].startswith("[Diskaun khas sebut harga] Kelulusan khas:")
    assert r["reply"].startswith("Diskaun tambahan 5% untuk sebut harga ini perlu kelulusan pemilik")
    monkeypatch.setenv("APPROVAL_GATE", "0")
    doc_lang.note_turn("出个报价单", None, CHAT)
    r2 = await _quote(world, pct=8)
    assert r2["reply"] == "这一单特批再让 8%，须经老板审批；当前审批门已关闭，请老板本人来出单。" and "ticket" not in r2
    monkeypatch.setenv("APPROVAL_GATE", "1")
    current_chat_id.set("")
    r3 = await _quote(world, pct=8)
    assert "认不出来源会话" in r3["reply"] and not world["pdfs"]


def test_价格红线与毛利闸文件一个字没碰_额度登记了新落点():
    from poc_pharma.shared import quota_items as qi
    assert ("agents/sales/capabilities/special_discount.py", '"item": "discount_pct"') in qi.SITES["discount_pct"]
    src = inspect.getsource(quotation_gen.generate_quotation)
    assert "_sd.discounted(ln[\"unit_price\"], disc_pct)" in src, "毛利闸喂的是折后单价"
    i_gate, i_margin, i_quota = src.index("_sd.gate("), src.index("await margin_gate("), src.index('doc_gate("deal_amount"')
    assert i_gate < i_margin < i_quota, "先特批闸、再毛利闸、再单笔成交额度闸"
    for rel in ("shared/margin_gate.py", "agents/sales/capabilities/price_lookup.py", "shared/rx_filter.py",
                "shared/rx_scrub.py", "shared/rx_categories.py", "shared/risk_control.py"):
        assert "special_discount" not in (PKG / rel).read_text(encoding="utf-8"), rel


# ══════════════ PDF ══════════════
def _capture(monkeypatch, mod: Any) -> list[Any]:
    got: list[Any] = []
    real = mod.SimpleDocTemplate

    class _Cap(real):  # type: ignore[misc,valid-type]
        def build(self, flowables: list[Any], *a: Any, **k: Any) -> Any:
            got.extend(flowables)
            return super().build(flowables, *a, **k)
    monkeypatch.setattr(mod, "SimpleDocTemplate", _Cap)
    return got


def _texts(flowables: list[Any]) -> list[str]:
    from reportlab.platypus import Paragraph, Table
    out: list[str] = []
    for f in flowables:
        if isinstance(f, Paragraph):
            out.append(f.text)
        elif isinstance(f, Table):
            for row in f._cellvalues:
                for c in row:
                    out.extend(_texts([c]) if isinstance(c, (Paragraph, Table)) else [str(c)])
    return out


def _qd(**kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"company_name": "X公司", "customer_name": "示例贸易", "customer_tier": "A", "valid_until": "2026-12-24",
                         "sales_person": "Aria", "items": [{"product_name": "纸巾", "spec": "箱", "qty": 200, "unit_price": 100.0,
                                                            "total": 20000.0}], "total_amount": 20000.0}
    d.update(kw)
    return d


def test_PDF_中文没折扣逐字不变_有折扣三行(monkeypatch, tmp_path):
    from poc_pharma.generators import pdf_quotation as pq
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    got = _capture(monkeypatch, pq)
    pq.generate_quotation_pdf(_qd(), tmp_path / "a.pdf")
    plain = _texts(got)
    styles = [getattr(f, "style", None) and f.style.name for f in got]
    got.clear()
    pq.generate_quotation_pdf(_qd(special_discount={"pct": 0}), tmp_path / "b.pdf")     # 坏的 / 0 折扣 = 没折扣
    assert _texts(got) == plain and [getattr(f, "style", None) and f.style.name for f in got] == styles
    assert "<b>合计金额: ¥20,000.00</b>" in plain and not any("折后" in x or "原价合计" in x for x in plain)
    got.clear()
    sdx = {"pct": 5.0, "original_total": 20000.0, "discount_amount": 1000.0, "total": 19000.0}
    pq.generate_quotation_pdf(_qd(total_amount=19000.0, special_discount=sdx), tmp_path / "c.pdf")
    t = _texts(got)
    i = t.index("原价合计: ¥20,000.00")
    assert t[i + 1] == "本单特批折扣 5%: -¥1,000.00" and t[i + 2] == "<b>折后合计: ¥19,000.00</b>"
    assert t[: i] == plain[: plain.index("<b>合计金额: ¥20,000.00</b>")], "合计之前的部分与没折扣时一字不差"
    assert (tmp_path / "c.pdf").read_bytes()[:4] == b"%PDF"


@pytest.mark.parametrize("lang, lines", [
    ("en", ("Original total: RM 20,000.00", "Special discount (5%): -RM 1,000.00", "Total after discount: RM 19,000.00")),
    ("ms", ("Jumlah asal: RM 20,000.00", "Diskaun khas (5%): -RM 1,000.00", "Jumlah selepas diskaun: RM 19,000.00")),
])
def test_PDF_英马_折扣三行_没有一个汉字(monkeypatch, tmp_path, lang, lines):
    from poc_pharma.generators import pdf_quotation as pq
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")
    got = _capture(monkeypatch, pq)
    sdx = {"pct": 5, "original_total": 20000.0, "discount_amount": 1000.0, "total": 19000.0}
    pq.generate_quotation_pdf(_qd(lang=lang, customer_name="Sample Trading", company_name="Model Mart",
                                  items=[{"product_name": "Tissue", "spec": "carton", "qty": 200, "unit_price": 100.0,
                                          "total": 20000.0}], total_amount=19000.0, special_discount=sdx), tmp_path / "q.pdf")
    blob = "\n".join(re.sub(r"<[^>]+>", "", x) for x in _texts(got))
    for ln in lines:
        assert ln in blob, (ln, blob)
    assert not _CJK.search(blob)


# ══════════════ 台账 ══════════════
async def test_台账_折扣两列_老表补列_补不上不写这一栏_没折扣原样(monkeypatch):
    from poc_pharma.agents.sales.capabilities import quotation_to_bitable as qtb
    from poc_pharma.feishu import ledger_tables as lt
    wrote: list[dict[str, Any]] = []

    async def _write(fc: Any, slug: str, recs: list[dict[str, Any]]) -> bool:
        wrote.extend(recs)
        return True
    monkeypatch.setattr(qtb, "write_allowed", lambda: True)
    monkeypatch.setattr(qtb, "write_ledger", _write)
    monkeypatch.setattr(qtb, "operator_field_value", lambda: None)
    cols = AsyncMock(return_value={"特批折扣", "审批单号"})
    monkeypatch.setattr(lt, "ensure_columns", cols)
    await qtb.record_quotation_to_bitable("示例贸易", 23750.0, 2)
    assert set(wrote[-1]) == {"客户", "金额", "产品款数", "报价时间"} and cols.await_count == 0, "没折扣：不多调一次"
    await qtb.record_quotation_to_bitable("示例贸易", 23750.0, 2, discount_pct=5.0, approval_ticket=55)
    assert wrote[-1]["特批折扣"] == "5%" and wrote[-1]["审批单号"] == "#55" and wrote[-1]["金额"] == 23750.0
    cols.return_value = {"特批折扣"}
    await qtb.record_quotation_to_bitable("示例贸易", 23750.0, 2, discount_pct=5.0, approval_ticket=55)
    assert "审批单号" not in wrote[-1] and wrote[-1]["特批折扣"] == "5%"
    await qtb.record_quotation_to_bitable("示例贸易", 23750.0, 2, discount_pct=5.0)     # 老板直办：没有单号
    assert "审批单号" not in wrote[-1] and cols.await_args.args[2] == {"特批折扣": "示例"}
    assert {"特批折扣", "审批单号"} <= set(lt._SEED_SAMPLES["quotation"]), "预建样本是写入器列的超集"


async def test_ensure_columns_缺列补建_读不到列一律不写(monkeypatch):
    from poc_pharma.feishu import ledger_tables as lt

    class _FC:
        mock_mode = False
    monkeypatch.setattr(lt._ws, "ledger_app_token", lambda: "app")
    monkeypatch.setattr(lt, "ensure_table", AsyncMock(return_value="tbl"))
    monkeypatch.setattr(lt, "_list_fields", AsyncMock(return_value={"客户": {}, "特批折扣": {}}))
    made = AsyncMock(return_value=True)
    monkeypatch.setattr(lt, "_create_field", made)
    got = await lt.ensure_columns(_FC(), "quotation", {"特批折扣": "示例", "审批单号": "示例"})
    assert got == {"特批折扣", "审批单号"} and made.await_args.args[3] == {"field_name": "审批单号", "type": 1}
    made.return_value = False
    assert await lt.ensure_columns(_FC(), "quotation", {"特批折扣": "示例", "审批单号": "示例"}) == {"特批折扣"}
    monkeypatch.setattr(lt, "_list_fields", AsyncMock(side_effect=RuntimeError("读列失败")))
    assert await lt.ensure_columns(_FC(), "quotation", {"审批单号": "示例"}) == set()
    monkeypatch.setattr(lt, "ensure_table", AsyncMock(return_value=""))        # 表还没建：写入时按记录建、自然带上
    assert await lt.ensure_columns(_FC(), "quotation", {"审批单号": "示例"}) == {"审批单号"}


# ══════════════ 工具描述 ══════════════
def test_工具_可选参数_必填不变_描述讲清楚():
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS, TOOL_DISPATCH
    t = next(x for x in SALES_TOOLS if x["name"] == "generate_quotation")
    assert t["input_schema"]["required"] == ["customer_id", "product_ids", "quantities"]
    assert t["input_schema"]["properties"]["special_discount_pct"]["type"] == "number"
    d = t["description"]
    assert "special_discount_pct" in d and "绝不自己心算折后价" in d and "长期协议价" in d and '\\"' not in json.dumps(t)
    assert "special_discount_pct" in inspect.signature(TOOL_DISPATCH["generate_quotation"]).parameters
