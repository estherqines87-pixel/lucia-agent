# ruff: noqa: N802
"""（以图搜图）/ 79 项（拍照认商品）/ 81 项（现场照片检查·行业规则框架）。

指纹与素材库同一算法、几乎一样 / 很像两档、素材库按原口径（员工只看自己的）、知识库图片只老板；认商品按批准文号 / 编号 /
品名打分、**结果里没有任何价格**、受管制品类带结构化标记（出口 filter_rx_price 接管·价格红线回归）；规则只有四种确定性判断、
企业规则包只收这四种；不调云端。
"""
from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import visual_search as vs

ROOT = Path(__file__).resolve().parents[3]
np = pytest.importorskip("numpy")
PIL = pytest.importorskip("PIL")


def _png(seed: int, shift: int = 0) -> bytes:
    from PIL import Image
    rng = np.random.default_rng(seed)
    a = (rng.random((64, 64)) * 255).astype("uint8")
    a = np.kron(a, np.ones((4, 4), dtype="uint8"))
    if shift:
        a = np.clip(a.astype(int) + shift, 0, 255).astype("uint8")
    buf = io.BytesIO()
    Image.fromarray(a, "L").convert("RGB").save(buf, "PNG")
    return buf.getvalue()


def test_指纹_同图几乎一样_亮度微调很像_不同图不像() -> None:
    a, b, c = vs.hash_of(_png(1)), vs.hash_of(_png(1, shift=8)), vs.hash_of(_png(2))
    assert a is not None and b is not None and c is not None
    from poc_pharma.shared.media_shots import hamming
    assert vs._grade(hamming(a, a)) == "几乎一样"
    assert hamming(a, b) <= vs.SIMILAR
    assert vs._grade(hamming(a, c)) == ""


def test_以图搜图_素材库与知识库_按口径(monkeypatch: pytest.MonkeyPatch) -> None:
    q = _png(1)
    hq = vs.hash_of(q)
    hn = vs.hash_of(_png(2))
    seen: dict[str, Any] = {}

    async def _units(user: dict[str, Any]) -> list[dict[str, Any]]:
        seen["role"] = user["role"]
        return [{"label": "展会.jpg", "draft_id": 3, "media_id": "m1", "hs": [hq]},
                {"label": "别的.jpg", "draft_id": 4, "media_id": "m2", "hs": [hn]}]

    async def _kb(user: dict[str, Any]) -> list[tuple[str, int]]:
        return [("产品图.png", hq)] if user["role"] == "boss" else []
    monkeypatch.setattr(vs, "_media_units", _units)
    monkeypatch.setattr(vs, "_kb_images", _kb)
    boss = asyncio.run(vs.search_similar({"role": "boss", "enterprise_id": 1, "user_id": 7}, q))
    assert [(i["where"], i["title"], i["grade"]) for i in boss["items"]] == [("media", "展会.jpg", "几乎一样"),
                                                                              ("kb", "产品图.png", "几乎一样")]
    staff = asyncio.run(vs.search_similar({"role": "sales", "enterprise_id": 1, "user_id": 9}, q))
    assert [i["where"] for i in staff["items"]] == ["media"] and staff["semantic"] is False
    bad = asyncio.run(vs.search_similar({"role": "boss", "enterprise_id": 1, "user_id": 7}, b"not an image"))
    assert bad["ok"] is False


def test_真实知识库图片腿_员工不碰库() -> None:
    async def _go() -> list[tuple[str, int]]:
        return await vs._kb_images({"role": "sales", "enterprise_id": 1})
    assert asyncio.run(_go()) == []


ROWS = [
    {"product_id": "P001", "product_name": "维C咀嚼片", "generic_name": "维生素C", "brand_name": "示例牌", "category": "保健品",
     "spec": "60片/瓶", "approval_no": "国食健字G20120001", "manufacturer": "示例厂"},
    {"product_id": "P002", "product_name": "管制品A", "generic_name": "", "brand_name": "", "category": "受管制品类",
     "spec": "10mg*20", "approval_no": "示例准字H20200002", "manufacturer": ""},
    {"product_id": "P003", "product_name": "维C泡腾片", "generic_name": "维生素C", "brand_name": "", "category": "保健品",
     "spec": "20片", "approval_no": "", "manufacturer": ""},
]


def test_认商品_批准文号最高_品名次之_没有价格字段() -> None:
    got = vs.match_products("示例牌 维C咀嚼片 60片/瓶 国食健字G20120001", ROWS)
    assert got[0]["product_id"] == "P001" and "批准文号对上" in got[0]["why"]
    assert all(set(c) == {"product_id", "product_name", "spec", "category", "score", "why"} for c in got)
    assert vs.match_products("什么都不是", ROWS) == []
    fuzzy = vs.match_products("维C泡腾", ROWS)
    assert fuzzy and fuzzy[0]["product_id"] == "P003"


def test_价格红线_认出受管制品_带结构化标记_价格出不去(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared.rx_filter import filter_rx_price

    async def _rows(eid: int) -> list[dict[str, Any]]:
        return ROWS
    monkeypatch.setattr(vs, "_product_rows", _rows)
    out = asyncio.run(vs.recognize_product({"enterprise_id": 1, "user_id": 7, "role": "boss"}, b"x",
                                           ocr_text="管制品A 示例准字H20200002 10mg*20"))
    assert out["ok"] and out["candidates"][0]["product_id"] == "P002"
    assert out["is_prescription"] is True and "价格" in out["compliance_note"]
    assert "price" not in str(out).lower() or "价格请用查价功能" in out["note"]
    assert "88" not in filter_rx_price("管制品A 单价 88 元", str(out))
    ok = asyncio.run(vs.recognize_product({"enterprise_id": 1, "user_id": 7, "role": "boss"}, b"x",
                                          ocr_text="维C咀嚼片 国食健字G20120001"))
    assert "is_prescription" not in ok
    empty = asyncio.run(vs.recognize_product({"enterprise_id": 1}, b"x", ocr_text=""))
    assert empty["ok"] is False and "拍清楚" in empty["note"]


def test_现场检查_四种规则_看不出如实说() -> None:
    pack = vs.BUILTIN_PACKS["retail_display"]
    txt = "示例品牌 示例品牌 示例品牌 价签 ¥12"
    res = {r["id"]: r["result"] for r in (vs.check_rule(r, txt) for r in pack["rules"])}
    assert res == {"brand": "pass", "price_tag": "pass", "facings": "pass", "no_expired": "pass"}
    res2 = {r["id"]: r["result"] for r in (vs.check_rule(r, "示例品牌 已过期") for r in pack["rules"])}
    assert res2["facings"] == "fail" and res2["no_expired"] == "fail"
    meter = vs.BUILTIN_PACKS["meter_reading"]["rules"][0]
    assert vs.check_rule(meter, "压力 1.2 MPa")["result"] == "pass"
    assert vs.check_rule(meter, "压力 2.5 MPa")["result"] == "fail"
    assert vs.check_rule(meter, "温度正常")["result"] == "unknown"
    assert vs.check_rule(meter, "")["result"] == "unknown"
    out = asyncio.run(vs.check_photo({"enterprise_id": 1}, b"x", pack, seen_text=txt))
    assert out["summary"] == {"pass": 4, "fail": 0, "unknown": 0}


def test_企业规则包_只收四种_字段封顶() -> None:
    ok = vs.validate_pack({"name": "我的陈列", "rules": [{"id": "a", "kind": "text_present", "words": ["x"] * 50, "desc": "d"}]})
    assert len(ok["rules"][0]["words"]) == 20
    for bad in ({"rules": []}, {"rules": [{"kind": "python", "code": "import os"}]}, {"name": "x"}):
        with pytest.raises(ValueError):
            vs.validate_pack(bad)


def test_不调云端_接口与开关登记() -> None:
    src = (ROOT / "poc_pharma/shared/visual_search.py").read_text(encoding="utf-8")
    for bad in ("messages.create", "llm_client", "anthropic", "use_cloud=True"):
        assert bad not in src
    api = (ROOT / "poc_pharma/recognition_api.py").read_text(encoding="utf-8")
    for path in ("/api/dashboard/visual/similar", "/api/dashboard/visual/product", "/api/dashboard/visual/site-check"):
        assert path in api
    assert "Depends(_biz_viewer)" in api.split('@router.post("/api/dashboard/visual/site-packs/{key}")')[1][:300]
    from poc_pharma.shared import runtime_flags
    assert "FF_VISUAL_SEARCH" in runtime_flags._DEFAULT_ON
