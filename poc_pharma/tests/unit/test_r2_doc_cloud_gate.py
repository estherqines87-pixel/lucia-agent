"""单据 / 表格 / 图表 / 手写退云前用整页文字再判机密（原来只用空文字判 = 死代码）。

场景：本机认字已经认出「内部机密项目」等机密红线词，只是结构化（拆字段 / 读图表 / 抄手写 / 认表格）失败了——
原来整页图直接交云端；本机识别服务不在时更是一个字没看就上云。现在：
- 用本机刚认出的整页字判；没有就本机 tesseract 先认一遍再判；一个字都认不出来 = 判不了 → 不上云；
- doc_api 四处把密级（confidential）带下去。
"""
from __future__ import annotations

import io
from typing import Any

import pytest

from poc_pharma.shared import chart_restore as cr
from poc_pharma.shared import doc_fields as df
from poc_pharma.shared import doc_vision as dv
from poc_pharma.shared import handwriting as hw
from poc_pharma.shared import table_restore as tr

TERM = "内部机密项目"


def _png() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (320, 220), "white").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def gate(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """真 cloud_allowed / cloud_ok（只替换开关、机密名单、本机识别服务与云端出口）。"""
    from poc_pharma.shared import kb_vision, redline_levels
    st: dict[str, Any] = {"local": True, "ocr": "", "tess": "", "tess_calls": 0, "cloud_calls": 0,
                          "post": None, "names": set()}
    monkeypatch.setattr(kb_vision, "cloud_enabled", lambda _e: True)

    async def _terms() -> Any:
        return {TERM}

    async def _ready(_e: Any) -> bool:
        return st["local"]

    async def _task(_img: Any, task: str) -> str:
        return st["ocr"]

    async def _post(path: str, body: dict[str, Any], **kw: Any) -> Any:
        return st["post"]

    async def _gate_text(imgs: list[Any]) -> str:
        st["tess_calls"] += 1
        return st["tess"]

    async def _ok(_e: Any) -> bool:
        return True

    async def _names() -> Any:
        return st["names"]

    async def _cloud_read(images: list[Any], purpose: str, agent: str) -> str:
        st["cloud_calls"] += 1
        return "<table><tr><td>a</td><td>b</td></tr><tr><td>1</td><td>2</td></tr></table>"

    async def _cloud_extract(img: Any, doc_type: str) -> Any:
        st["cloud_calls"] += 1
        return {"fields": {"seller_name": "甲公司"}, "unsure": []}

    async def _cloud_chart(img: Any) -> Any:
        st["cloud_calls"] += 1
        return {"chart_type": "bar", "title": "t", "x_labels": ["a"], "series": [{"name": "s", "values": [1]}]}

    monkeypatch.setattr(redline_levels, "confidential_terms_strict", _terms)
    monkeypatch.setattr(dv, "local_ready", _ready)
    monkeypatch.setattr(dv, "local_task", _task)
    monkeypatch.setattr(dv, "kbv_post", _post)
    monkeypatch.setattr(dv, "gate_text", _gate_text)
    monkeypatch.setattr(dv, "billing_ok", _ok)
    monkeypatch.setattr(dv, "cloud_read", _cloud_read)
    monkeypatch.setattr(df, "_cloud_extract", _cloud_extract)
    monkeypatch.setattr(cr, "_cloud", _cloud_chart)
    monkeypatch.setattr(df, "restricted_names", _names)
    monkeypatch.setattr(cr, "restricted_names", _names)
    monkeypatch.setattr(tr, "restricted_names", _names)
    return st


# ── 公共判定 ──────────────────────────────────────────────────────────────────
async def test_cloud_ok_text_gate(gate: dict[str, Any]) -> None:
    assert await dv.cloud_ok(1, [], ocr_text=f"关于{TERM}的报价") is False
    assert gate["tess_calls"] == 0, "已有本机认字结果就不再跑 tesseract"
    assert await dv.cloud_ok(1, []) is False, "一个字都认不出来 = 判不了 → 不上云"
    gate["tess"] = f"附件：{TERM}"
    assert await dv.cloud_ok(1, []) is False
    gate["tess"] = "普通送货单"
    assert await dv.cloud_ok(1, []) is True
    assert await dv.cloud_ok(1, [], ocr_text="普通", sensitivity="confidential") is False


async def test_cloud_ok_flag_off_skips_ocr(gate: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_vision
    monkeypatch.setattr(kb_vision, "cloud_enabled", lambda _e: False)
    gate["tess"] = "普通"
    assert await dv.cloud_ok(1, []) is False and gate["tess_calls"] == 0


async def test_gate_text_uses_local_tesseract(monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import Image

    from poc_pharma.shared import ocr
    seen: list[bytes] = []

    def _ocr(raw: bytes) -> str:
        seen.append(raw)
        return "认出的字"

    monkeypatch.setattr(ocr, "ocr_image_bytes", _ocr)
    out = await dv.gate_text([Image.new("RGB", (10, 10), "white")] * 2)
    assert out == "认出的字\n认出的字" and seen[0][:4] == b"\x89PNG"


# ── 四个功能：本机认出了机密词、结构化失败 → 不上云 ─────────────────────────────
async def test_fields_local_ocr_confidential_no_cloud(gate: dict[str, Any]) -> None:
    gate["ocr"], gate["post"] = f"{TERM} 发票", None
    r = await df.extract("票.png", _png(), "invoice", eid=1)
    assert not r["ok"] and gate["cloud_calls"] == 0
    gate["ocr"] = "普通发票"            # 对照：普通内容照常退云
    r = await df.extract("票.png", _png(), "invoice", eid=1)
    assert gate["cloud_calls"] == 1 and r["ok"] and r["engine"] == "cloud"


async def test_fields_no_local_ocr_first(gate: dict[str, Any]) -> None:
    gate["local"], gate["tess"] = False, f"{TERM}"
    r = await df.extract("票.png", _png(), "invoice", eid=1)
    assert not r["ok"] and gate["cloud_calls"] == 0 and gate["tess_calls"] == 1


async def test_chart_local_ocr_confidential_no_cloud(gate: dict[str, Any]) -> None:
    gate["ocr"], gate["post"] = f"{TERM} 季度营收", None
    r = await cr.restore("图.png", _png(), eid=1)
    assert not r["ok"] and gate["cloud_calls"] == 0
    gate["ocr"] = "季度营收"
    r = await cr.restore("图.png", _png(), eid=1)
    assert gate["cloud_calls"] == 1


async def test_handwriting_tesseract_gate(gate: dict[str, Any]) -> None:
    gate["local"], gate["tess"] = False, f"会议记录 {TERM}"
    r = await hw.read("白板.png", _png(), eid=1)
    assert not r["ok"] and gate["cloud_calls"] == 0
    gate["tess"] = ""
    r = await hw.read("白板.png", _png(), eid=1)
    assert not r["ok"] and gate["cloud_calls"] == 0


async def test_table_tesseract_gate(gate: dict[str, Any]) -> None:
    gate["local"], gate["tess"] = False, f"{TERM} 报价表"
    r = await tr.restore("表.png", _png(), eid=1)
    assert not r["ok"] and gate["cloud_calls"] == 0
    gate["tess"] = "报价表"
    r = await tr.restore("表.png", _png(), eid=1)
    assert r["ok"] and r["engine"] == "cloud" and gate["cloud_calls"] == 1


# ── doc_api 四处把密级带下去 ─────────────────────────────────────────────────────
async def test_doc_api_passes_sensitivity(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.doc_api as api
    seen: dict[str, str] = {}

    async def _resolve(_u: Any, _ref: str) -> tuple[str, bytes]:
        return "a.png", _png()

    def _rec(key: str) -> Any:
        async def _f(*_a: Any, **kw: Any) -> dict[str, Any]:
            seen[key] = kw.get("sensitivity", "<没传>")
            return {"ok": False, "message": "x"}
        return _f

    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    monkeypatch.setattr(api, "resolve_upload", _resolve)
    monkeypatch.setattr(tr, "restore", _rec("table"))
    monkeypatch.setattr(cr, "restore", _rec("chart"))
    monkeypatch.setattr(hw, "read", _rec("hand"))
    monkeypatch.setattr(df, "extract", _rec("fields"))
    user = {"user_id": 1, "enterprise_id": 2, "role": "boss", "conv": "c"}
    for act in ("table_excel", "chart", "handwriting", "fields"):
        await api.run_action(user, act, "upload:latest", doc_type="invoice", sensitivity="confidential")
    assert seen == {"table": "confidential", "chart": "confidential", "hand": "confidential", "fields": "confidential"}
    seen.clear()
    for act in ("table_excel", "chart", "handwriting", "fields"):
        await api.run_action(user, act, "upload:latest", doc_type="invoice", sensitivity="random")
    assert set(seen.values()) == {""}, "只认 confidential，别的当普通"
