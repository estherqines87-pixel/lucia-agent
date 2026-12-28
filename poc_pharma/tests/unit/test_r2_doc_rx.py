"""（价格红线）：单据识别——识别时整页认字也算；确认入台账前按此刻宽名单再跑一遍价格红线。

复现场景：
- 模型没把受管制品拆进明细（只在整页认字里），金额照样进待确认记录 → 再进全公司可见的飞书台账；
- 识别之后这个品才登记成受管制 / 人在确认时把明细改成受管制品 → confirm 合并改动后直接写台账，金额原样进去。
"""
from __future__ import annotations

import io
from datetime import UTC, datetime
from typing import Any

import pytest

from poc_pharma.shared import doc_fields as df
from poc_pharma.shared import doc_records as dr
from poc_pharma.shared import doc_vision as dv

RX = "管制甲片"
EMP = {"user_id": 11, "enterprise_id": 2, "role": "sales", "name": "小王"}


def _raw(item: str = "办公纸", **over: Any) -> dict[str, Any]:
    f = {"invoice_no": "12345678", "issue_date": "2026年11月15日", "buyer_name": "甲公司", "seller_name": "乙公司",
         "amount": "100.00", "tax": "13.00", "total": "113.00", "total_upper": "壹佰壹拾叁元整"}
    f.update(over)
    return {"fields": f, "unsure": [], "handwritten": False,
            "items": [{"name": item, "spec": "A4", "unit": "箱", "qty": "2", "price": "50.00", "amount": "100.00",
                       "tax_rate": "13%", "tax": "13.00"}]}


OCR = "发票号码 12345678 开票日期 2026年11月15日 购买方 甲公司 销售方 乙公司 金额 100.00 税额 13.00 价税合计 113.00 壹佰壹拾叁元整"


class _Mem:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}

    async def insert(self, row: dict[str, Any]) -> int:
        n = len(self.rows) + 1
        self.rows[n] = {**row, "id": n, "status": "pending", "ledger": "", "created_at": datetime.now(UTC),
                        "decided_at": None}
        return n

    async def get(self, rid: int) -> dict[str, Any] | None:
        r = self.rows.get(rid)
        return dict(r) if r else None

    async def decide(self, rid: int, status: str, *, payload_enc: str, by: int, n_check: int) -> bool:
        r = self.rows[rid]
        if r["status"] != "pending":
            return False
        r.update(status=status, payload_enc=payload_enc)
        return True

    async def set_ledger(self, rid: int, ledger: str) -> None:
        self.rows[rid]["ledger"] = ledger


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"names": set(), "written": []}
    monkeypatch.setattr(dr, "_backend", _Mem())

    async def _names() -> Any:
        return st["names"]

    async def _wl(user: Any, doc_type: str, p: dict[str, Any]) -> str:
        st["written"].append(dr.ledger_record(doc_type, p))
        return "written"

    monkeypatch.setattr(df, "restricted_names", _names)
    monkeypatch.setattr(dr, "write_ledger", _wl)
    monkeypatch.setattr(dr, "ledger_allowed", lambda _u: True, raising=False)   # 写台账权限另有专测
    return st


def _amounts_gone(rec: dict[str, Any]) -> bool:
    blob = str(rec)
    return all(x not in blob for x in ("113.00", "100.00", "50.00", "13.00", "壹佰"))


# ── 识别：整页认字也算 ─────────────────────────────────────────────────────────
def test_guard_counts_ocr_text_and_source() -> None:
    res = df.assess("invoice", _raw(), OCR + f" 明细：{RX}")
    assert df.guard(res, {RX}, ocr_text=OCR + f" {RX}") >= 5 and res["rx_hit"] is True
    assert {f["key"]: f["value"] for f in res["fields"]}["total"] == df.PLACEHOLDER
    res2 = df.assess("invoice", _raw(), OCR)
    assert df.guard(res2, {RX}, extra=(f"{RX}发票.jpg",)) > 0
    res3 = df.assess("invoice", _raw(), OCR)
    assert df.guard(res3, {RX}, ocr_text=OCR) == 0 and "rx_hit" not in res3


async def test_extract_masks_when_only_ocr_has_rx_name(monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(buf, format="PNG")

    async def _true(_e: Any) -> bool:
        return True

    async def _false(*_a: Any, **_k: Any) -> bool:
        return False

    async def _task(_img: Any, task: str) -> str:
        return OCR + f" {RX} 2 盒"

    async def _post(path: str, body: dict[str, Any], **kw: Any) -> dict[str, Any]:
        return {"ok": True, **_raw()}          # 模型没把受管制品拆进明细

    async def _names() -> Any:
        return {RX}

    monkeypatch.setattr(dv, "local_ready", _true)
    monkeypatch.setattr(dv, "cloud_allowed", _false)
    monkeypatch.setattr(dv, "local_task", _task)
    monkeypatch.setattr(dv, "kbv_post", _post)
    monkeypatch.setattr(dv, "billing_ok", _true)
    monkeypatch.setattr(df, "restricted_names", _names)
    r = await df.extract("票.png", buf.getvalue(), "invoice", eid=1)
    assert r["ok"]
    vals = {f["key"]: f["value"] for f in r["result"]["fields"]}
    assert vals["total"] == vals["amount"] == df.PLACEHOLDER
    assert "单据里有受管制品类，金额依规不显示、不进台账。" in r["notes"]


# ── 确认：按此刻名单再跑一遍 ────────────────────────────────────────────────────
async def test_confirm_reguards_with_current_list(env: dict[str, Any]) -> None:
    """识别时还不是受管制品，确认前老板把它登记成受管制 → 台账里不能有金额。"""
    res = df.assess("invoice", _raw("普通乙"), OCR + " 普通乙")
    df.guard(res, set())
    rid = await dr.create(EMP, "invoice", source="a.jpg", result=res, engine="local", notes=[])
    env["names"] = {"普通乙"}
    out = await dr.confirm(EMP, rid)
    assert out["ok"] and _amounts_gone(env["written"][0]) and "普通乙" in env["written"][0]["明细"]
    got = await dr.get({**EMP, "role": "boss"}, rid)
    assert "单据里有受管制品类，金额依规不显示、不进台账。" in got["notes"]


async def test_confirm_edited_items_with_rx_name(env: dict[str, Any]) -> None:
    """人在确认时把明细改成受管制品 + 金额 → 金额不进台账。"""
    env["names"] = {RX}
    res = df.assess("invoice", _raw(), OCR)
    df.guard(res, {RX})
    rid = await dr.create(EMP, "invoice", source="a.jpg", result=res, engine="local", notes=[])
    await dr.confirm(EMP, rid, items=[[RX, "A4", "盒", "2", "50.00", "100.00", "13%", "13.00"]])
    rec = env["written"][0]
    assert _amounts_gone(rec) and RX in rec["明细"] and "数量:2" in rec["明细"]


async def test_confirm_text_field_price_scrubbed(env: dict[str, Any]) -> None:
    env["names"] = {RX}
    res = df.assess("invoice", _raw(), OCR)
    rid = await dr.create(EMP, "invoice", source="a.jpg", result=res, engine="local", notes=[])
    await dr.confirm(EMP, rid, edits={"buyer_name": f"{RX}采购部 ¥88"}, confirmed=["buyer_name"])
    rec = env["written"][0]
    assert "88" not in rec["购买方名称"] and "价税合计" not in rec


async def test_confirm_names_unavailable_refuses(env: dict[str, Any]) -> None:
    env["names"] = None
    res = df.assess("invoice", _raw(), OCR)
    rid = await dr.create(EMP, "invoice", source="a.jpg", result=res, engine="local", notes=[])
    with pytest.raises(dr.RecordError) as e:
        await dr.confirm(EMP, rid)
    assert e.value.status == 503 and not env["written"]
    assert (await dr.get(EMP, rid))["status"] == "pending", "名单读不到：记录保持待确认，稍后再点"
    # 没有金额可隐藏的单据（名片）照常确认
    card = df.assess("business_card", {"fields": {"name": "张三", "company": "甲公司"}, "unsure": []}, "")
    rid2 = await dr.create(EMP, "business_card", source="名片.jpg", result=card, engine="local", notes=[])
    assert (await dr.confirm(EMP, rid2))["ok"]


async def test_confirm_plain_doc_unchanged(env: dict[str, Any]) -> None:
    """没有受管制品：确认后台账与原来一样带金额（没配置 = 行为不变）。"""
    res = df.assess("invoice", _raw(), OCR)
    rid = await dr.create(EMP, "invoice", source="a.jpg", result=res, engine="local", notes=[])
    await dr.confirm(EMP, rid)
    assert env["written"][0]["价税合计"] == "113.00"
