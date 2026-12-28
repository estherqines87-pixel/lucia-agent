# ruff: noqa: N802
"""价格红线：AI 买家前台。

R1 受管制品的「介绍」等自由文字里夹着价格、又没重复品名 → 原来只拿描述自己判、不命中、原样发给外部 AI。
   修后：判定带上这个产品自己的品名 / 品类；受管制品在目录里任何字段都不出价（描述里的价格写法与裸数字、规格等栏里的价格写法）。
Y4 前台问答最后一道闸只看答句：问句里有受管制品名、答句只有裸价 → 原来放行。修后：问句与答句一起判。
"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import agent_storefront as sf
from poc_pharma.shared import compute_guard, rx_categories
from poc_pharma.tests.unit._stable import stable

NAMES = {"管制品A", "管制品B", "管制品类", "RX001", "RX002"}
ROWS: list[dict[str, Any]] = [
    # 描述里**不重复品名**（审计复现样本）
    {"product_id": "RX001", "product_name": "管制品A", "generic_name": "", "brand_name": "", "category": "管制品类",
     "spec": "10mg", "unit": "盒", "manufacturer": "", "stock": 5,
     "description": "镇痛用。零售价 128 元/盒，批发价 ¥99，满 10 盒 95 折。", "status": "on", "off_shelf_until": None},
    # 描述里自己带品名（原来就抹）
    {"product_id": "RX002", "product_name": "管制品B", "generic_name": "", "brand_name": "", "category": "管制品类",
     "spec": "5ml", "unit": "支", "manufacturer": "", "stock": 5,
     "description": "管制品B 每支 66 元。", "status": "on", "off_shelf_until": None},
    # 普通品：描述里夹着批发价 / 出厂价（对外目录的价格只有「零售价」一格）
    {"product_id": "N001", "product_name": "普通品甲", "generic_name": "", "brand_name": "", "category": "日用",
     "spec": "500ml", "unit": "瓶", "manufacturer": "", "stock": 9,
     "description": "家用清洁，每箱 12 瓶。批发价 ¥7.5，出厂价 5.2", "status": "on", "off_shelf_until": None},
    # 受管制品：价格写在「规格」「单位」栏里
    {"product_id": "RX003", "product_name": "某针剂", "generic_name": "", "brand_name": "", "category": "管制品类",
     "spec": "2ml×10支（¥350/盒）", "unit": "盒 单价 35 元", "manufacturer": "某厂 出厂价 20", "stock": 1,
     "description": "", "status": "on", "off_shelf_until": None},
]
FIELDS = ["category", "spec", "unit", "brand", "manufacturer", "description", "price", "stock"]


@pytest.fixture
def env(monkeypatch):
    box: dict[str, Any] = {"names": set(NAMES)}

    async def _names() -> set[str] | None:
        return None if box["names"] is None else set(box["names"])

    async def _noop() -> None:
        return None

    async def _fetch(ids: list[str]) -> list[dict[str, Any]]:
        return [r for r in ROWS if r["product_id"] in ids]

    async def _price(pid: str) -> float | None:
        return 128.0
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    monkeypatch.setattr(rx_categories, "refresh_extra", _noop)
    monkeypatch.setattr(rx_categories, "_extra", {"管制品类"})
    monkeypatch.setattr(sf, "_fetch_products", _fetch)
    monkeypatch.setattr(sf, "_retail_price", _price)
    monkeypatch.setattr("poc_pharma.db.db_client.is_off_shelf", lambda r: False)
    return box


async def _catalog(ids: list[str]) -> dict[str, dict[str, Any]]:
    out = await sf.catalog(1, {"products": ids, "fields": FIELDS})
    return {it["id"]: it for it in out["items"]}


async def test_r1_受管制品描述不重复品名_价格也不出(env):
    items = await _catalog(["RX001", "RX002"])
    a, b = items["RX001"], items["RX002"]
    assert a["regulated"] is True and a["price"] is None
    for bad in ("128", "99", "95"):
        assert bad not in stable(a["description"]), a["description"]
    assert "镇痛用" in a["description"], "不是价格的文字照常给"
    assert "66" not in stable(b["description"])


async def test_r1_受管制品规格单位厂家栏里的价格写法也不出(env):
    it = (await _catalog(["RX003"]))["RX003"]
    blob = stable({k: it.get(k) for k in ("spec", "unit", "manufacturer", "brand", "category")})
    for bad in ("350", "35 元", "出厂价 20"):
        assert bad not in blob, blob
    assert "2ml×10支" in it["spec"], "规格本身（不是价格）照常给"


async def test_r1_普通品描述里的批发价出厂价写法不对外(env):
    it = (await _catalog(["N001"]))["N001"]
    assert it["regulated"] is False and it["price"] == 128.0, "普通品零售价一格照常给"
    assert "7.5" not in stable(it["description"]) and "5.2" not in stable(it["description"])
    assert "每箱 12 瓶" in it["description"], "普通品描述里不是价格的数字不动"


async def test_r1_名单在商品公开之后才变_按此刻名单判(env):
    """老板先公开了商品，后来才把品类 / 品名列进红线名单：目录每次现读名单，不留旧结论。"""
    env["names"] = {"别的品类"}
    monkey = dict(ROWS[0], category="后来才管制的品类")
    ROWS.append(dict(monkey, product_id="LATE1", product_name="后来才管制的品"))
    try:
        before = (await _catalog(["LATE1"]))["LATE1"]
        assert before["regulated"] is False
        env["names"] = {"别的品类", "后来才管制的品类", "后来才管制的品", "LATE1"}
        after = (await _catalog(["LATE1"]))["LATE1"]
        assert after["regulated"] is True and after["price"] is None
        assert "128" not in stable(after["description"]) and "99" not in stable(after["description"])
    finally:
        ROWS.pop()


async def test_r1_名单读不到_描述整栏不出_规格栏价格写法也抹(env):
    env["names"] = None
    items = await _catalog(["RX001", "RX003", "N001"])
    assert all("description" not in it and it["price"] is None and it["regulated"] for it in items.values())
    assert "350" not in stable(items["RX003"]["spec"])


# ── Y4：前台问答最后一道闸 ─────────────────────────────────────────────────────────────
@pytest.fixture
def ask_env(monkeypatch):
    box: dict[str, Any] = {"names": {"管制品A", "管制品类", "RX001"}}

    async def _names() -> set[str] | None:
        return None if box["names"] is None else set(box["names"])

    async def _kb() -> list[str]:
        return ["管制品A"]

    async def _rev(q: str, r: str, **kw: Any) -> str:
        return r
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    monkeypatch.setattr("poc_pharma.shared.kb_tool._rx_product_names", _kb)
    monkeypatch.setattr("poc_pharma.shared.output_reviewer.review", _rev)
    return box


async def test_y4_问句有受管制品名_答句只有裸价_拦(ask_env):
    from poc_pharma.agents.concierge import storefront_api as sapi
    out = await sapi._guard_answer("管制品A 多少钱一盒？", "每盒 128 元，10 盒起订。")
    assert "128" not in stable(out), out
    out2 = await sapi._guard_answer("管制品A 多少钱一盒？", "管制品A 每盒 128 元。")
    assert "128" not in stable(out2)


async def test_y4_问句与答句都不沾受管制品_原样(ask_env):
    from poc_pharma.agents.concierge import storefront_api as sapi
    reply = "普通品甲每瓶 12 元，满 10 瓶包邮。"
    assert await sapi._guard_answer("普通品甲多少钱？", reply) == reply


async def test_y4_名单读不到_答句里的数字一律抹(ask_env):
    from poc_pharma.agents.concierge import storefront_api as sapi
    ask_env["names"] = None
    out = await sapi._guard_answer("这个多少钱？", "每盒 128 元。")
    assert "128" not in stable(out)
