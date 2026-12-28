# ruff: noqa: N802
"""C12-3 跨系统报表：按主体 / 币种的应收账龄、跨渠道客户活跃度、商机到回款的转化、各来源数据新鲜度；导出复用受信表格重建与导出打码。
业务视图一律替身；受管制品：发票不计金额只算张数、名单读不到金额报表整张不出。"""
from __future__ import annotations

import asyncio
import inspect
import io
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import biz_store, bizreports, bizscan
from poc_pharma.shared import compute_guard as g
from poc_pharma.tests.unit._stable import stable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from c12_fakes import FakeBizview, install  # noqa: E402

EID = 7
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss"}
MGR = {"user_id": 2, "enterprise_id": EID, "role": "manager"}
DAY = 86400.0


@pytest.fixture
def bv(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    fake = install(monkeypatch, FakeBizview())

    async def _names() -> set[str]:
        return {"管制品A", "受管制品类"}
    monkeypatch.setattr(g, "restricted_names", _names)
    bizscan._RUNNING.clear()
    yield fake
    biz_store.use_postgres()


def _iso(days_from_now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + days_from_now * DAY))


def _invoices(fake: FakeBizview) -> None:
    fake.add("invoice", 1, "INV-1", {"outstanding": 100, "currency": "CNY", "due_date": _iso(5)}, legal_entity="中国公司")
    fake.add("invoice", 2, "INV-2", {"outstanding": 200, "currency": "CNY", "due_date": _iso(-45)}, legal_entity="中国公司")
    fake.add("invoice", 3, "INV-3", {"amount": 300, "currency": "MYR", "invoice_date": _iso(-100)}, legal_entity="马来西亚公司")
    fake.add("invoice", 4, "INV-4", {"amount": 999, "currency": "CNY", "status": "已结清", "due_date": _iso(-10)},
             legal_entity="中国公司")
    fake.add("invoice", 5, "INV-5", {"outstanding": 128, "currency": "CNY", "product": "管制品A", "due_date": _iso(-3)},
             legal_entity="中国公司")


# ═══════════════ 应收账龄 ═══════════════
async def test_账龄_按主体币种分档_已结清不算_没未收金额按全额并说明_受管制只算张数(bv: FakeBizview) -> None:
    _invoices(bv)
    rep = await bizreports.ar_aging(EID, BOSS)
    cols = rep["columns"]
    rows = {(r[0], r[1]): dict(zip(cols, r, strict=False)) for r in rep["rows"]}
    cn = rows[("中国公司", "CNY")]
    assert cn["未到期金额"] == 100 and cn["31–60 天金额"] == 200 and cn["合计金额"] == 300 and cn["张数"] == 2
    assert cn["依规不计金额的张数"] == 1 and "128" not in stable(rep["rows"])
    my = rows[("马来西亚公司", "MYR")]
    assert my["90 天以上金额"] == 300
    assert any("按发票全额算" in n for n in rep["notes"]) and any("不做换算" in n for n in rep["notes"])
    assert not any(r[1].startswith("折合") for r in rep["rows"])


async def test_账龄_名单读不到整张不出_设了汇率才有折合行(bv: FakeBizview, monkeypatch: pytest.MonkeyPatch) -> None:
    _invoices(bv)

    async def _fx(eid: int) -> dict[str, Any]:
        return {"base": "CNY", "rates": {"MYR": 1.5}, "as_of": "2026-11-01"}
    bv.fx_rates = _fx
    rep = await bizreports.ar_aging(EID, BOSS)
    conv = {r[0]: r for r in rep["rows"] if str(r[1]).startswith("折合")}
    assert conv["马来西亚公司"][1] == "折合 CNY" and conv["马来西亚公司"][2 + 4] == 450.0
    assert any("按企业汇率表换算" in n for n in rep["notes"])

    async def _none() -> None:
        return None
    monkeypatch.setattr(g, "restricted_names", _none)
    rep2 = await bizreports.ar_aging(EID, BOSS)
    assert rep2.get("withheld") is True and rep2["rows"] == []
    with pytest.raises(ValueError):
        await bizreports.export("ar_aging", EID, BOSS)


async def test_账龄_看的人交给业务视图过滤_可按主体筛(bv: FakeBizview) -> None:
    _invoices(bv)
    rep = await bizreports.build("ar_aging", EID, MGR, legal_entity="马来西亚公司")
    assert rep is not None and {r[0] for r in rep["rows"]} == {"马来西亚公司"}
    assert bv.viewers[-1] == {"user_id": 2, "role": "manager", "enterprise_id": EID}


# ═══════════════ 转化漏斗 ═══════════════
def test_阶段识别_完成算交付_待开票算停在验收_未回款算开票_认不出None() -> None:
    s = bizreports.stage_of
    assert s({"status": "已交付"}) == 2 and s({"status": "完成"}) == 2
    assert s({"status": "待开票"}) == 3 and s({"payment_status": "未回款"}) == 4 and s({"status": "待验收"}) == 2
    assert s({"step": 3}) == 3 and s({"step": {"value": "验收", "source": "doc"}}) == 3
    assert s({"status": "Paid"}) == 5 and s({"status": "pending payment"}) == 4
    assert s({"status": "报价中"}) == 0 and s({"status": "啥也不是"}) is None and s({}) is None


async def test_漏斗_到达数量与转化率(bv: FakeBizview) -> None:
    for i, st in enumerate(["报价中", "已签约", "已交付", "已交付", "已验收", "已开票", "已回款", "奇怪"]):
        bv.add("project", i + 1, f"P{i}", {"status": st})
    rep = await bizreports.funnel(EID, BOSS)
    rows = [r for r in rep["rows"] if r[0] == "项目"]
    reached = [r[2] for r in rows]
    assert reached == [7, 6, 5, 3, 2, 1]
    assert rows[1][3] == "86%" and rows[0][3] == "" and rows[2][4] == 2
    assert any("认不出所处阶段" in n for n in rep["notes"])


# ═══════════════ 扫描 + 活跃度 / 新鲜度 ═══════════════
async def test_扫描_各来源最近更新_客户各渠道近30天往来_存下来给报表(bv: FakeBizview) -> None:
    now = time.time()
    bv.add("customer", 1, "华康", {"name": "华康"}, updated_at=now)
    bv.add("customer", 2, "Lim Trading", {"name": "Lim"}, updated_at=now - 50 * DAY)
    bv.fact(1, "name", "华康", "lucia", now - 1 * DAY)
    bv.fact(1, "status", "活跃", "chat:whatsapp", now - 2 * DAY, tainted=True)
    bv.fact(1, "tier", "A", "crm:hubspot", now - 40 * DAY)
    bv.fact(2, "credit", 5, "erp:autocount", now - 60 * DAY)
    seen: list[str] = []

    class V:
        def entities(self, kind: str, items: list[dict[str, Any]]) -> None:
            seen.append(f"e:{kind}:{len(items)}")

        def facts(self, kind: str, item: dict[str, Any], facts: list[dict[str, Any]]) -> None:
            seen.append(f"f:{item['entity_id']}")
    st = await bizscan.scan(EID, visitors=(V(),))
    assert st is not None and "e:customer:2" in seen and "f:1" in seen
    src = {s["source"]: s for s in st["sources"]}
    assert set(src) == {"lucia", "chat:whatsapp", "crm:hubspot", "erp:autocount"}
    assert src["erp:autocount"]["entities"] == 1
    act = {a["name"]: a for a in st["activity"]}
    assert act["华康"]["d30"] == {"lucia": 1, "chat": 1} and act["华康"]["d90"]["crm"] == 1
    assert (await bizscan.latest(EID))["ran_at"] == st["ran_at"]
    fr = await bizreports.freshness(EID, BOSS)
    state = {r[0]: r[4] for r in fr["rows"]}
    assert state["Lucia"] == "新鲜" and state["进销存 / 财务（AutoCount）"] == "过期" and state["CRM（HubSpot）"] == "过期"
    ca = await bizreports.channel_activity(EID, BOSS)
    assert ca["columns"][:3] == ["客户", "最近一次往来", "活跃渠道数"] and ca["rows"][-1][0] == "合计"
    hk = next(r for r in ca["rows"] if r[0] == "华康")
    assert hk[2] == 2


async def test_没统计过_活跃度与新鲜度如实说还没统计(bv: FakeBizview) -> None:
    for rid in ("channel_activity", "freshness"):
        rep = await bizreports.build(rid, EID, BOSS)
        assert rep is not None and rep.get("pending") is True and "还没统计过" in rep["notes"][0]


async def test_扫描抽样_一半最近更新一半最久没更新() -> None:
    items = [{"entity_id": i, "updated_at": 1000.0 + i} for i in range(20)]
    got = {x["entity_id"] for x in bizscan._sample(items, 6)}
    assert got == {19, 18, 17, 0, 1, 2}


# ═══════════════ 导出 ═══════════════
async def test_导出_xlsx与csv_可要求打码_未知报表None(bv: FakeBizview) -> None:
    now = time.time()
    bv.add("customer", 1, "张三 13812345678", {"name": "x"}, updated_at=now)
    bv.fact(1, "name", "x", "lucia", now - DAY)
    await bizscan.scan(EID)
    name, data, mime = await bizreports.export("channel_activity", EID, BOSS, fmt="xlsx")   # type: ignore[misc]
    assert name.endswith(".xlsx") and data[:2] == b"PK" and "spreadsheet" in mime
    name2, data2, _m = await bizreports.export("channel_activity", EID, BOSS, fmt="csv", mask=["phone"])   # type: ignore[misc]
    txt = data2.decode("utf-8-sig")
    assert "138****5678" in txt and "13812345678" not in txt
    assert await bizreports.export("nope", EID, BOSS) is None
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert wb.active.cell(1, 1).value == "客户"


# ═══════════════ 接口 ═══════════════
def test_接口都只给老板经理_导出过受信闸() -> None:
    from poc_pharma import datahub_api as api
    for fn in (api.datahub_reports, api.datahub_report, api.datahub_report_export, api.datahub_scan_now,
               api.datahub_custom_attrs, api.datahub_custom_attr_values):
        assert "Depends(_biz_viewer)" in inspect.getsource(fn), fn.__name__


async def test_现在统计_后台跑_同一时间只跑一趟(bv: FakeBizview, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import datahub_api as api
    gate = asyncio.Event()
    ran: list[int] = []

    async def _slow(eid: int) -> None:
        ran.append(eid)
        await gate.wait()
    monkeypatch.setattr(api, "_run_scan", _slow)
    a = await api.datahub_scan_now(user=BOSS)
    await asyncio.sleep(0)
    b = await api.datahub_scan_now(user=BOSS)
    assert a["started"] is True and b["started"] is False and b["running"] is True
    gate.set()
    await asyncio.sleep(0.01)
    assert ran == [EID] and EID not in bizscan._RUNNING
