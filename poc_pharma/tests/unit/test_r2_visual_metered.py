"""拍照认商品 / 现场照片检查的本机识别圈进 Metered + 先看积分（托管企业原来一张都不计量）。"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import visual_search as vs

USER = {"user_id": 3, "enterprise_id": 77, "role": "sales"}
PACK = {"name": "示例", "rules": [{"id": "a", "kind": "text_present", "words": ["安全第一"], "desc": "x"}]}


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from poc_pharma.shared import compute_billing, doc_vision, kb_vision
    st: dict[str, Any] = {"ok": True, "charged": [], "reads": 0}

    async def _quick(name: str, raw: bytes, *, describe: bool | None = None, deadline: float | None = None) -> str:
        st["reads"] += 1
        kb_vision._count(images=2)          # 认字 + 图意各一张
        return "安全第一 工程概况"

    async def _ok(_e: Any) -> bool:
        return st["ok"]

    async def _charge(eid: Any, *, images: int = 0, audio_minutes: float = 0.0) -> int:
        st["charged"].append((eid, images))
        return 0

    async def _rows(_eid: int) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(kb_vision, "quick_read", _quick)
    monkeypatch.setattr(doc_vision, "billing_ok", _ok)
    monkeypatch.setattr(compute_billing, "charge_kb_ai", _charge)
    monkeypatch.setattr(vs, "_product_rows", _rows)
    return st


async def test_product_photo_is_metered(env: dict[str, Any]) -> None:
    await vs.recognize_product(USER, b"img", "p.jpg")
    assert env["charged"] == [(77, 2)]


async def test_site_check_is_metered(env: dict[str, Any]) -> None:
    out = await vs.check_photo(USER, b"img", PACK, "s.jpg")
    assert out["ok"] and out["summary"]["pass"] == 1 and env["charged"] == [(77, 2)]


async def test_no_points_skips_reading(env: dict[str, Any]) -> None:
    env["ok"] = False
    a = await vs.recognize_product(USER, b"img", "p.jpg")
    b = await vs.check_photo(USER, b"img", PACK, "s.jpg")
    assert a["reason"] == b["reason"] == "no_points" and env["reads"] == 0 and env["charged"] == []


async def test_given_text_not_metered(env: dict[str, Any]) -> None:
    """调用方已经给了认出的字（不再识别）→ 不计量。"""
    await vs.check_photo(USER, b"img", PACK, "s.jpg", seen_text="安全第一")
    assert env["reads"] == 0 and env["charged"] == []
