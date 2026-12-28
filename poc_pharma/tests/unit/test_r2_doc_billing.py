"""单据 / 表格 / 图表 / 手写识别的三个入口都钉计费上下文，页面接口补积分闸。

原来 run_action（同事工具）/ 内部接口 / 单据识别页都不 _set_billing_ctx——云端看图走 vision_read → log_cache_usage 时
operator 空、chat_id 空（dash_eid=0）→ 托管企业一分不扣；页面接口也不看积分，用尽了照样跑云端。
"""
from __future__ import annotations

import io
from datetime import UTC, datetime
from typing import Any

import pytest

import poc_pharma.doc_api as api
from poc_pharma.shared import doc_fields as df
from poc_pharma.shared import doc_records as dr
from poc_pharma.shared import doc_vision as dv
from poc_pharma.shared import table_restore as tr

USER = {"user_id": 5, "enterprise_id": 42, "role": "boss", "name": "老板", "conv": "c1"}


def _png() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def vault(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import upload_vault
    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    monkeypatch.setattr(upload_vault, "status", lambda: {"enabled": True})

    async def _list(*_a: Any) -> list[dict[str, Any]]:
        return [{"id": "c" * 32, "name": "票.png", "mime": "image/png", "created_at": datetime.now(UTC)}]

    async def _read(_u: Any, _v: str) -> tuple[str, str, bytes]:
        return "票.png", "image/png", _png()

    monkeypatch.setattr(upload_vault, "conv_uploads", _list)
    monkeypatch.setattr(upload_vault, "read", _read)


async def test_tool_path_pins_enterprise_billing(vault: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """同事工具 → 表格还原：识别进行时计费上下文已是 dash:{企业}:sys（usage_tracker 按它扣本企业）。"""
    from poc_pharma.shared import usage_tracker
    seen: dict[str, Any] = {}

    async def _restore(name: str, raw: bytes, **kw: Any) -> dict[str, Any]:
        seen["ent"] = usage_tracker._dash_eid()
        return {"ok": False, "message": "x"}

    monkeypatch.setattr(tr, "restore", _restore)
    await api.run_action(USER, "table_excel", "upload:latest")
    assert seen["ent"] == 42


async def test_cloud_read_is_attributed(vault: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """真走到云端看图那一步（vision_read._call）时，用量能归到本企业。"""
    from poc_pharma.shared import kb_vision, redline_levels, usage_tracker, vision_read
    seen: list[int] = []

    class _R:
        ok, text = True, '{"fields": {"seller_name": "甲公司"}, "unsure": []}'

    async def _call(*_a: Any, **_k: Any) -> Any:
        seen.append(usage_tracker._dash_eid())
        return _R()

    async def _false(_e: Any) -> bool:
        return False

    async def _true(_e: Any) -> bool:
        return True

    async def _terms() -> Any:
        return set()

    async def _gate_text(_i: Any) -> str:
        return "普通发票"

    async def _names() -> Any:
        return set()

    class _Mem:
        async def insert(self, row: dict[str, Any]) -> int:
            return 1

    monkeypatch.setattr(vision_read, "_call", _call)
    monkeypatch.setattr(kb_vision, "cloud_enabled", lambda _e: True)
    monkeypatch.setattr(redline_levels, "confidential_terms_strict", _terms)
    monkeypatch.setattr(dv, "local_ready", _false)
    monkeypatch.setattr(dv, "billing_ok", _true)
    monkeypatch.setattr(dv, "gate_text", _gate_text)
    monkeypatch.setattr(df, "restricted_names", _names)
    monkeypatch.setattr(dr, "_backend", _Mem())
    r = await api.run_action(USER, "fields", "upload:latest", doc_type="invoice")
    assert r["ok"], r
    assert seen and set(seen) == {42}, "云端看图那一刻计费上下文没钉到企业"


async def test_tool_path_points_exhausted(vault: None, monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.dashboard_api as dash
    called: list[int] = []

    async def _no(_u: Any) -> bool:
        return False

    async def _restore(*_a: Any, **_k: Any) -> dict[str, Any]:
        called.append(1)
        return {"ok": False, "message": "x"}

    monkeypatch.setattr(dash, "_points_ok", _no)
    monkeypatch.setattr(tr, "restore", _restore)
    r = await api.run_action(USER, "table_excel", "upload:latest")
    assert r["code"] == "no_points" and not called


def test_page_extract_points_gate_402(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import poc_pharma.dashboard_api as dash
    from poc_pharma.dashboard_api import current_user
    called: list[int] = []

    async def _user() -> dict[str, Any]:
        return USER

    async def _no(_u: Any) -> bool:
        return False

    async def _extract(*_a: Any, **_k: Any) -> dict[str, Any]:
        called.append(1)
        return {"ok": False, "message": "x"}

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[current_user] = _user
    monkeypatch.setattr(api, "flag_on", lambda _e: True)
    monkeypatch.setattr(dash, "_points_ok", _no)
    monkeypatch.setattr(api, "extract_and_save", _extract)
    r = TestClient(app).post("/api/dashboard/doc/extract", files={"file": ("a.png", _png(), "image/png")},
                             data={"doc_type": "invoice"})
    assert r.status_code == 402 and r.headers.get("X-QK-402") == "points" and not called


async def test_page_extract_pins_billing(monkeypatch: pytest.MonkeyPatch) -> None:
    """单据识别页走 extract_and_save：识别时计费上下文已钉到企业。"""
    from poc_pharma.shared import usage_tracker
    seen: dict[str, Any] = {}

    async def _extract(*_a: Any, **_k: Any) -> dict[str, Any]:
        seen["ent"] = usage_tracker._dash_eid()
        return {"ok": False, "message": "x"}

    monkeypatch.setattr(df, "extract", _extract)
    await api.extract_and_save(USER, "a.png", _png(), "invoice")
    assert seen["ent"] == 42
