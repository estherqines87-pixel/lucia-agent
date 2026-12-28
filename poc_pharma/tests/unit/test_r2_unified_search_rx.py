"""（价格红线）：全局搜索按整段原文 + 资料名用宽名单判，命中后片段与标题的价格写法与数字一律抹。

复现：片段只截 160 字窗口、资料名单独 rx_scrub——品名在截窗外（或只在资料名里）时，员工搜「出厂价」看到受管制品的价格。
"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import unified_search as us

RX = "管制品A"
STAFF = {"user_id": 9, "enterprise_id": 1, "role": "sales", "account": "u9"}
LONG = f"{RX} 是本公司主推的品种，" + "适应症与用法详见说明书，" * 20 + "出厂价 88 元/盒，零售 ¥128。"


@pytest.fixture()
def kb(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from poc_pharma.shared import kb_tool, knowledge_base
    st: dict[str, Any] = {"hits": [], "names": {RX}}

    async def _scope(_u: Any) -> str:
        return "internal"

    async def _search(scope: str, q: str, top_k: int = 5) -> list[dict[str, Any]]:
        return st["hits"]

    async def _names() -> Any:
        return st["names"]

    async def _rx_names() -> set[str]:          # rx_scrub 认得这个品名（证明不是 rx_scrub 漏认）
        return {RX}

    monkeypatch.setattr(us, "_kb_scope", _scope)
    monkeypatch.setattr(knowledge_base, "search", _search)
    monkeypatch.setattr(us, "_restricted_names", _names, raising=False)
    monkeypatch.setattr(kb_tool, "_rx_product_names", _rx_names)
    monkeypatch.setattr(us, "_LEGS", (("kb", us._kb_leg),))
    return st


def _items(res: dict[str, Any]) -> list[dict[str, Any]]:
    return [it for g in res["groups"] for it in g["items"]]


async def test_name_outside_snippet_window(kb: dict[str, Any]) -> None:
    kb["hits"] = [{"source_name": "产品手册.pdf", "text": LONG, "score": 0.9}]
    it = _items(await us.search_all(STAFF, "出厂价"))[0]
    assert RX not in it["snippet"], "复现前提：品名在截窗外"
    assert "88" not in it["snippet"] and "128" not in it["snippet"] and it.get("rx_masked")
    assert "_full" not in it


async def test_name_only_in_title(kb: dict[str, Any]) -> None:
    kb["hits"] = [{"source_name": f"{RX}价目2026.pdf", "text": "出厂价 88 元/盒", "score": 0.9}]
    it = _items(await us.search_all(STAFF, "出厂价"))[0]
    assert "88" not in it["snippet"] and RX in it["title"]
    assert it["ref"]["name"] == f"{RX}价目2026.pdf", "跳转键只在写了价格时才动"


async def test_price_in_filename_ref_scrubbed(kb: dict[str, Any]) -> None:
    kb["hits"] = [{"source_name": f"{RX} ¥88 报价.pdf", "text": "见附件", "score": 0.9}]
    it = _items(await us.search_all(STAFF, "报价"))[0]
    assert "88" not in it["title"] and "88" not in it["ref"]["name"]


async def test_names_unavailable_is_strict(kb: dict[str, Any]) -> None:
    kb["names"] = None
    kb["hits"] = [{"source_name": "普通.pdf", "text": "普通乙 单价 5 元", "score": 0.9}]
    it = _items(await us.search_all(STAFF, "单价"))[0]
    assert "5" not in it["snippet"] and it.get("rx_masked")


async def test_plain_result_unchanged(kb: dict[str, Any]) -> None:
    kb["hits"] = [{"source_name": "普通.pdf", "text": "普通乙 单价 5 元", "score": 0.9}]
    it = _items(await us.search_all(STAFF, "单价"))[0]
    assert "5 元" in it["snippet"] and not it.get("rx_masked")


def test_masker_keeps_digits_inside_names() -> None:
    m = us._masker({"管制B-300"})
    out = m("管制B-300 出厂 66 元，批号 2026")
    assert "管制B-300" in out and "66" not in out and "2026" not in out
