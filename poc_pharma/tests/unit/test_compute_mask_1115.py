# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""导出时打码（手机号、身份证号可选）。

- 认：大陆手机号、马来西亚手机号、18 位身份证号（校验位对得上才算·18 位订单号不误伤）、马来西亚身份证号；数字格里的手机号也认；
- 同事按用户的话带 mask，或老板开企业开关「导出的表默认打码」→ 导出的表格、图表标签、程序输出文字一起打码；原样图没法打码就不放行；
- 没打码但表里有 → 提醒同事可以打码后再出一份；打了多少记进运行记录（只记个数）。
"""
from __future__ import annotations

import base64
import io
import json

import pytest

from poc_pharma.shared import compute_mask as cm
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, res, table_bytes  # noqa: F401


@pytest.mark.parametrize("raw,out,kind", [
    ("13812345678", "138****5678", "phone"),
    ("电话：13812345678。", "电话：138****5678。", "phone"),
    ("012-3456789", "012***6789", "phone"),
    ("+60123456789", "+6012***6789", "phone"),
    ("11010519491231002X", "110105********002X", "id_card"),
    ("900101-14-5678", "******-**-5678", "id_card"),
])
def test_认得出_打成这样(raw, out, kind):
    got, c = cm.mask_text(raw, cm.KINDS)
    assert got == out and c[kind] == 1


@pytest.mark.parametrize("raw", ["123456789012345678", "单号 202611150000000001", "金额 12345678901", "2026-11-15", "1381234567"])
def test_不误伤_订单号_金额_日期_位数不够(raw):
    got, c = cm.mask_text(raw, cm.KINDS)
    assert got == raw and not any(c.values()), raw


def test_只打要求的那种_数字格也认():
    t = {"columns": ["客户", "电话", "证件"], "rows": [["甲", 13812345678, "11010519491231002X"]]}
    got, c = cm.mask_table(t, ["phone"])
    assert got["rows"][0] == ["甲", "138****5678", "11010519491231002X"] and c == {"phone": 1, "id_card": 0}
    assert t["rows"][0][1] == 13812345678                                  # 原表不动
    assert cm.detect_table(t) == {"phone": 1, "id_card": 1}


def test_企业开关开了两种都打_同事只带登记过的(monkeypatch):
    from poc_pharma.shared import runtime_flags
    monkeypatch.setattr(runtime_flags, "is_on_for", lambda eid, name, default=None: name == cm.FLAG)
    assert cm.wanted(None, 1) == ("phone", "id_card")
    monkeypatch.setattr(runtime_flags, "is_on_for", lambda eid, name, default=None: False)
    assert cm.wanted(["id_card", "email", "shell"], 1) == ("id_card",) and cm.wanted(None, 1) == ()
    assert "FF_COMPUTE_MASK_DEFAULT" in runtime_flags.TOGGLEABLE and "FF_COMPUTE_MASK_DEFAULT" not in runtime_flags._DEFAULT_ON


def _pii_res(extra_files=()):
    tb = table_bytes(["客户", "电话"], [["甲", "13812345678"], ["乙", 13987654321]])
    return res("甲 13812345678", [({"name": "名单.table.json", "kind": "table", "size": len(tb)}, tb), *extra_files])


def test_主流程_带mask_表格和文字都打码_原样图不放行_记个数(cpipe):
    from poc_pharma.shared import compute_guard as g
    from poc_pharma.tests.unit.test_compute_sandbox_1107 import _png_with_text_chunk
    png = g.rebuild_png(_png_with_text_chunk())
    cpipe["result"] = _pii_res([({"name": "图.png", "kind": "png", "size": len(png)}, png)])
    out = go(code="import lucia\nprint(1)", mask=["phone"])
    import openpyxl
    f = next(x for x in out["files"] if x["name"] == "名单.xlsx")
    vals = [c for r in openpyxl.load_workbook(io.BytesIO(base64.b64decode(f["b64"]))).active.iter_rows(values_only=True) for c in r]
    assert "138****5678" in vals and "139****4321" in vals and 13987654321 not in vals
    assert "13812345678" not in out["summary"] and not any(x["name"] == "图.png" for x in out["files"])
    assert any("打码" in n for n in out["notes"])
    row = next(iter(cpipe["env"]["mem"].rows.values()))
    assert row["outputs"]["masked"] == {"phone": 3, "id_card": 0}


def test_主流程_没要求打码但表里有_提醒可以打码(cpipe):
    cpipe["result"] = _pii_res()
    out = go(code="import lucia\nprint(1)")
    assert any("要不要打码后再出一份" in n for n in out["notes"]) and "masked" not in next(iter(cpipe["env"]["mem"].rows.values()))["outputs"]


def test_图表标签也打码():
    spec = {"kind": "chart", "type": "bar", "title": "13812345678 的订单", "x": ["13812345678", "乙"], "series": []}
    got = cm.mask_chart(spec, ["phone"])
    assert got["x"] == ["138****5678", "乙"] and got["title"] == "138****5678 的订单"


def test_工具schema与转发():
    import asyncio

    from poc_pharma.shared import compute_tool as ct
    p = ct.COMPUTE_SCHEMA["input_schema"]["properties"]["mask"]
    assert p["items"]["enum"] == ["phone", "id_card"]
    seen = []

    async def _post(path, payload, timeout):
        seen.append(payload)
        return None
    import pytest as _pt
    mp = _pt.MonkeyPatch()
    mp.setattr(ct, "_post", _post)
    try:
        asyncio.run(ct.compute_sandbox(code="print(1)", purpose="x", mask=["phone", "id_card", "x"]))
    finally:
        mp.undo()
    assert seen[0]["mask"] == ["phone", "id_card"]
    assert json.dumps(seen[0]["mask"])
