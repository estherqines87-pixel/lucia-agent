# ruff: noqa: N802
"""销售通话质检——出厂关、每通要勾客户同意、违规承诺 / 返点 / 受管制品报价 / 绝对化 / 漏说，价格数字抹掉（价格红线）。"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from poc_pharma.shared import call_qa as cq


@pytest.fixture
def rx(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _names() -> set[str]:
        return {"管制品A"}
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)


def test_出厂关() -> None:
    from poc_pharma.shared import runtime_flags
    assert "FF_CALL_QA" in runtime_flags.TOGGLEABLE and "FF_CALL_QA" not in runtime_flags._DEFAULT_ON
    assert cq.flag_on(1) is False


def test_规则命中_受管制品报价抹价_漏说(rx: None) -> None:
    text = "销售：这个管制品A给你算 88 元一盒，全网最低价。\n客户：有发票吗？\n销售：私下给你返点，保证有效。"
    res = asyncio.run(cq.analyze(cq.segments_from_text(text)))
    kinds = {f["kind"] for f in res["findings"]}
    assert {"受管制品报价", "违规承诺", "返点 / 回扣"} <= kinds
    assert all("88" not in f["quote"] for f in res["findings"]), "受管制品价格数字一律抹掉"
    assert res["missing"] == ["有效期", "退换货"] and res["counts"]["high"] >= 3
    assert all(f["speaker"] == "销售" for f in res["findings"])


def test_名单读不到_报价从严抹掉(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool

    async def _boom() -> set[str]:
        raise RuntimeError("x")
    monkeypatch.setattr(kb_tool, "_rx_product_names", _boom)
    res = asyncio.run(cq.analyze([{"speaker": "A", "text": "维C 12 元"}]))
    assert res["findings"] and "12" not in res["findings"][0]["quote"]


def test_接口_没开403_没勾同意400(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import recognition_api as api
    boss = {"user_id": 7, "enterprise_id": 1, "role": "boss"}
    with pytest.raises(HTTPException) as e:
        asyncio.run(api.callqa_analyze(api.CallQaBody(text="x", consent_confirmed=True), boss))
    assert e.value.status_code == 403
    monkeypatch.setattr(cq, "flag_on", lambda eid: True)
    with pytest.raises(HTTPException) as e:
        asyncio.run(api.callqa_analyze(api.CallQaBody(text="x"), boss))
    assert e.value.status_code == 400 and "同意录音" in str(e.value.detail)

    async def _an(segs: list[dict[str, Any]], *, checklist: Any = None) -> dict[str, Any]:
        return {"findings": [], "missing": [], "counts": {"high": 0, "medium": 0, "missing": 0}}
    monkeypatch.setattr(cq, "analyze", _an)
    out = asyncio.run(api.callqa_analyze(api.CallQaBody(text="你好", consent_confirmed=True), boss))
    assert out["ok"] and out["consent_by"] == 7
