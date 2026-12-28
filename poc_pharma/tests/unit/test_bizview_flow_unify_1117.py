# ruff: noqa: N802
"""两套流程地图合成一套。

C1 `bizview_flows.FLOWS`（按凭证算当前到哪一步）与 C2 `bizview_flow.GENERIC_FLOW`（冲突识别 / 到期追凭证）原来各抄一份：
步骤名、要的凭证、预期天数、「做完了 / 没做完」的说法各写一遍，改一边另一边不跟；行业包也是两套入口。
现在流程只在 C1 一处定义，C2 由它生成（逐字段与原来一样）；C1 给某行业登记了流程，C2 也跟着用。
"""
from __future__ import annotations

import copy
import pathlib

import pytest

from poc_pharma.shared import bizview_flow as bf
from poc_pharma.shared import bizview_flows as bvf


def test_C2的流程由C1生成_步骤与凭证预期天数一致() -> None:
    c1 = {s["key"]: s for s in bvf.FLOWS["b2b"]["steps"]}
    for st in bf.GENERIC_FLOW["steps"]:
        src = c1[st["key"]]
        assert st["name"] == src["label"] and st["voucher"] == src["voucher"] and st["expect_days"] == src["expect_days"]
        assert st["done"] == bvf.STATUS_PHRASES[st["key"]]["done"] and st["not"] == bvf.STATUS_PHRASES[st["key"]]["not"]
    assert [s["key"] for s in bf.GENERIC_FLOW["steps"]] == [s["key"] for s in bvf.FLOWS["b2b"]["steps"]]
    assert bf._valid(bf.GENERIC_FLOW)


def test_C1给行业登记了流程_C2跟着用(monkeypatch: pytest.MonkeyPatch) -> None:
    flow = copy.deepcopy(bvf.FLOWS["b2b"])
    for st in flow["steps"]:
        if st["key"] == "accepted":
            st["expect_days"] = 3
            st["voucher"] = "监理签字的竣工验收单"
    monkeypatch.setattr(bvf, "INDUSTRY_FLOWS", {"construction": {"b2b": flow}})
    monkeypatch.setenv("JINNANG_INDUSTRY", "construction")
    monkeypatch.setattr(bf, "_industry_flow", lambda: None)
    try:
        fm = bf.flow_map(refresh=True)
        acc = next(s for s in fm["steps"] if s["key"] == "accepted")
        assert acc["expect_days"] == 3 and acc["voucher"] == "监理签字的竣工验收单"
    finally:
        bf.set_flow_for_tests(None)
    monkeypatch.delenv("JINNANG_INDUSTRY")
    assert bf.flow_map(refresh=True) is bf.GENERIC_FLOW
    bf.set_flow_for_tests(None)


def test_C2源码里不再手写流程步骤() -> None:
    src = (pathlib.Path(bf.__file__)).read_text(encoding="utf-8")
    assert '"voucher": "验收单或客户书面确认"' not in src and "bvf.status_flow(" in src
