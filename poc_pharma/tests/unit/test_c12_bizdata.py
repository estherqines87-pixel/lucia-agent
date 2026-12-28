# ruff: noqa: N802, F811
"""C12-2 在统一视图上问数据：业务视图做成计算沙箱的系统数据集（live:biz…）。
只老板 / 经理；不带联系方式；受管制品金额置空并打标（名单读不到全部置空）；多币种分列、没汇率绝不换算；
走 Atlas 现有计算沙箱链路（compute_api.run_compute → 计算容器 → 价格红线闸），本轮有数据才把 live:biz… 加进工具入参写法。"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import compute_api as ca
from poc_pharma.shared import biz_store, bizdata
from poc_pharma.shared import compute_datasets as cds
from poc_pharma.shared import compute_guard as g
from poc_pharma.shared import field_mapping as fm
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.compute_fakes_b3 import (  # noqa: F401
    cenv,
    cpipe,
    go,
    real_agent,
    res,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from c12_fakes import FakeBizview, install  # noqa: E402

BOSS = {"user_id": 7, "enterprise_id": 1, "role": "boss"}
MGR = {"user_id": 8, "enterprise_id": 1, "role": "manager"}
STAFF = {"user_id": 9, "enterprise_id": 1, "role": "sales"}


@pytest.fixture
def bv(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    fm.invalidate()
    bizdata._AVAIL.clear()
    fake = install(monkeypatch, FakeBizview())

    async def _names() -> set[str]:
        return {"管制品A", "受管制品类"}
    monkeypatch.setattr(g, "restricted_names", _names)
    yield fake
    biz_store.use_postgres()


def _orders(fake: FakeBizview) -> None:
    fake.add("order", 1, "SO-1", {"order_no": "SO-1", "amount": 1000, "currency": "CNY", "status": "已交付",
                                   "customer": "华康", "phone": "13812345678", "customer_phone_fp": "ab12",
                                   "note": "客户电话 13812345678 要回访"}, legal_entity="中国公司")
    fake.add("order", 2, "SO-2", {"order_no": "SO-2", "amount": 500, "currency": "MYR", "status": "已开票",
                                   "customer": "Lim Trading"}, legal_entity="马来西亚公司")
    fake.add("order", 3, "SO-3", {"order_no": "SO-3", "amount": 128, "currency": "CNY", "product": "管制品A",
                                   "note": "管制品A 单价 128 元"}, legal_entity="中国公司")


# ═══════════════ 数据集本身 ═══════════════
async def test_只给老板经理_业务视图不在或没开就暂不可用(bv: FakeBizview, monkeypatch: pytest.MonkeyPatch) -> None:
    _orders(bv)
    with pytest.raises(bizdata.BizDataError) as e1:
        await bizdata.build("bizorders", STAFF)
    assert e1.value.code == "forbidden"
    bv.on = False
    with pytest.raises(bizdata.BizDataError) as e2:
        await bizdata.build("bizorders", MGR)
    assert e2.value.code == "unavailable"
    from poc_pharma.shared import datahub_common as dc
    monkeypatch.setattr(dc, "bizview", lambda: None)
    with pytest.raises(bizdata.BizDataError):
        await bizdata.build("bizorders", BOSS)


async def test_不带联系方式与指纹_文字里手机号打码_看的人交给业务视图过滤(bv: FakeBizview) -> None:
    _orders(bv)
    out = await bizdata.build("bizorders", MGR)
    row = next(r for r in out["rows"] if r["entity_id"] == 1)
    assert "phone" not in row and "customer_phone_fp" not in row
    assert "13812345678" not in json.dumps(out, ensure_ascii=False)
    assert row["legal_entity"] == "中国公司"
    assert bv.viewers[0] == {"user_id": 8, "role": "manager", "enterprise_id": 1}


async def test_价格红线_受管制实体金额置空打标_名单读不到全部置空(bv: FakeBizview, monkeypatch: pytest.MonkeyPatch) -> None:
    _orders(bv)
    out = await bizdata.build("bizorders", BOSS)
    r3 = next(r for r in out["rows"] if r["entity_id"] == 3)
    assert r3["is_prescription"] is True and r3["compliance_note"]
    assert all(v is None for k, v in r3.items() if k.startswith("amount"))
    assert "128" not in stable(r3, ensure_ascii=False)
    r1 = next(r for r in out["rows"] if r["entity_id"] == 1)
    assert "is_prescription" not in r1 and out["rx_hidden"] == 1

    async def _none() -> None:
        return None
    monkeypatch.setattr(g, "restricted_names", _none)
    out2 = await bizdata.build("bizorders", BOSS)
    assert all(r.get("is_prescription") for r in out2["rows"])
    assert all(v is None for r in out2["rows"] for k, v in r.items() if k.startswith("amount"))
    assert any("读不到受管制品名单" in n for n in out2["notes"])


async def test_多币种按币种分列_没设汇率绝不换算(bv: FakeBizview) -> None:
    _orders(bv)
    out = await bizdata.build("bizorders", BOSS)
    assert out["currency_mode"] == "split" and out["currencies"] == ["CNY", "MYR"] and out["fx"] is None
    r1 = next(r for r in out["rows"] if r["entity_id"] == 1)
    r2 = next(r for r in out["rows"] if r["entity_id"] == 2)
    assert "amount" not in r1 and r1["amount_CNY"] == 1000 and r2["amount_MYR"] == 500
    assert not any(k.startswith("amount_in_") for k in r1)
    assert any("不要换算" in n for n in out["notes"])


async def test_设了汇率才折合_没汇率的币种空着_没标币种单列(bv: FakeBizview) -> None:
    _orders(bv)
    bv.add("order", 4, "SO-4", {"order_no": "SO-4", "amount": 70, "currency": "USD"})
    bv.add("order", 5, "SO-5", {"order_no": "SO-5", "amount": 9})

    async def _fx(eid: int) -> dict[str, Any]:
        return {"base": "CNY", "rates": {"MYR": 1.5}, "as_of": "2026-11-01"}
    bv.fx_rates = _fx
    out = await bizdata.build("bizorders", BOSS)
    rows = {r["entity_id"]: r for r in out["rows"]}
    assert rows[2]["amount_in_CNY"] == 750.0 and rows[1]["amount_in_CNY"] == 1000
    assert rows[4]["amount_USD"] == 70 and rows[4]["amount_in_CNY"] is None
    assert rows[5]["amount_UNSPECIFIED"] == 9 and rows[5]["amount_in_CNY"] is None
    assert any("没有 USD 的汇率" in n for n in out["notes"])


async def test_单一币种照原样(bv: FakeBizview) -> None:
    bv.add("invoice", 1, "INV-1", {"amount": 10, "currency": "MYR"})
    bv.add("invoice", 2, "INV-2", {"amount": 20, "currency": "MYR"})
    out = await bizdata.build("bizinvoices", BOSS)
    assert out["currency_mode"] == "single" and [r["amount"] for r in out["rows"]] == [10, 20]


async def test_确认过的自定义字段映射同时给统一字段名_聊天来源列进未核实(bv: FakeBizview) -> None:
    bv.add("customer", 1, "华康", {"custom:客户星级": {"value": "重点", "source": "crm:hubspot"},
                                  "status": {"value": "活跃", "source": "chat:whatsapp", "tainted": True}})
    await fm.map_field(1, "crm:hubspot", "客户星级", kind="customer")
    doc = (await biz_store.store().list(fm.KIND, 1, limit=5))[0]
    await fm.decide(1, doc["id"], action="map", target="tier", by_uid=7)
    out = await bizdata.build("bizcustomers", BOSS)
    r = out["rows"][0]
    assert r["custom:客户星级"] == "重点" and r["tier"] == "重点"
    assert r["_unverified"] == ["status"] and any("_unverified" in n for n in out["notes"])


# ═══════════════ 走现有计算沙箱链路 ═══════════════
def test_对话里用业务全景数据集_经理能用_员工拒_文件名固定_受管制带标记(cpipe: dict[str, Any], bv: FakeBizview) -> None:
    _orders(bv)
    cpipe["result"] = res("ok")
    out = go("dash:1:8:main", code="import lucia\nprint(len(lucia.dataset('bizorders')['rows']))", inputs=["live:bizorders"])
    assert out["ok"], out
    names = [n for n, _b in cpipe["jobs"][-1]["inputs"]]
    assert names == ["dataset_bizorders.json"]
    sent = json.loads(cpipe["jobs"][-1]["inputs"][0][1])
    assert sent["dataset"] == "bizorders" and len(sent["rows"]) == 3
    assert out["is_prescription"] is True, "数据里有受管制记录 → 整次按涉及受管制品处理"
    cpipe["env"]["caps"][(1, "user:9")] = True
    bad = go("dash:1:9:main", code="import lucia\nprint(1)", inputs=["live:bizorders"])
    assert bad["ok"] is False and bad["code"] == "dataset_forbidden"
    assert go(code="import lucia\nprint(1)", inputs=["live:bizsalaries"])["code"] == "bad_input"
    assert go(code="import lucia\nprint(1)", inputs=["snapshot:latest:bizorders"])["code"] == "bad_input"


def test_业务视图关着_报暂不可用(cpipe: dict[str, Any], bv: FakeBizview) -> None:
    bv.on = False
    cpipe["result"] = res("ok")
    out = go(code="import lucia\nprint(1)", inputs=["live:bizorders"])
    assert out["ok"] is False and out["code"] == "bizview_unavailable" and "业务全景" in out["message"]


def test_预检_有数据才带数据集与说明_没有逐字节同原来(cenv: dict[str, Any], bv: FakeBizview, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _internal(request: Any) -> None:
        return None
    monkeypatch.setattr(ca, "_internal_ok", _internal)
    cenv["r"].kv["compute:live:dash:1:7:main"] = "t1"
    body = ca._PreBody(chat_id="dash:1:7:main", agent="cockpit")
    before = asyncio.run(ca.internal_precheck(body, None))   # type: ignore[arg-type]
    assert before == {"available": True}
    _orders(bv)
    bizdata._AVAIL.clear()
    after = asyncio.run(ca.internal_precheck(body, None))   # type: ignore[arg-type]
    assert after["datasets"] == ["bizorders"] and "【业务全景数据集】" in after["brief"] and "live:bizorders" in after["brief"]
    assert "不能相加或自己换算" in after["brief"]


def test_同事侧_本轮有数据集才多认live写法_没有原对象原样() -> None:
    from poc_pharma.shared import compute_tool as ct
    tools = [ct.COMPUTE_SCHEMA, {"name": "other"}]
    same = ct._with_datasets(ct.COMPUTE_SCHEMA, [])
    assert same is ct.COMPUTE_SCHEMA
    t = ct._with_datasets(ct.COMPUTE_SCHEMA, ["bizorders", "bizinvoices", "../etc"])
    pat = t["input_schema"]["properties"]["inputs"]["items"]["pattern"]
    assert re.match(pat, "live:bizorders") and re.match(pat, "live:bizinvoices") and re.match(pat, "upload:all")
    assert re.match(pat, "live:orders") and not re.match(pat, "live:../etc")   # D3：四个系统数据集本来就在写法里
    assert "live:(?:biz" not in ct.COMPUTE_SCHEMA["input_schema"]["properties"]["inputs"]["items"]["pattern"], "原对象没被改"
    assert tools[0] is ct.COMPUTE_SCHEMA


def test_数据集名_计算容器认得_不进快照() -> None:
    lucia = (Path(ca.__file__).resolve().parent / "compute_sandbox" / "lucia.py").read_text(encoding="utf-8")
    m = re.search(r'_DATASET_RE = re.compile\(r"([^"]+)"\)', lucia)
    assert m
    for n in cds.BIZ_DATASETS:
        assert re.match(m.group(1), cds.file_name(n)), n
        assert ca.INPUT_RE.match(f"live:{n}") and cds.parse_ref(f"live:{n}") == ("live", "", n)
        assert n not in cds.DATASETS
    from poc_pharma.shared import data_snapshots
    assert not set(data_snapshots.datasets()) & set(cds.BIZ_DATASETS)


def test_真作业代理_lucia读业务全景数据集_不混进上传清单(real_agent: Any) -> None:
    payload = json.dumps({"dataset": "bizorders", "rows": [{"amount_CNY": 1}, {"amount_MYR": 2}]}).encode()
    r = real_agent.run("import lucia\nd = lucia.dataset('bizorders')\nprint(len(d['rows']), lucia.uploads())",
                       inputs=[("dataset_bizorders.json", payload)])
    assert r.header.get("rc") == 0, r.header
    assert "2 []" in str(r.header.get("stdout") or "")
