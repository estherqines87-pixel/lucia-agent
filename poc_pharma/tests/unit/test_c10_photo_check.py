"""拍照认商品 / 现场照片检查的界面（第 79 / 81 项接口早已就绪）。

锁住：
① 拍照认商品的结果「永远不带价格」：候选只有编号 / 品名 / 规格 / 品类 / 为什么像；照片上认出的字先抹价格写法，
   出现受管制 / 敏感品名（宽名单读不到 = 从严）再抹其余裸数字（价格红线回归）；
② 现场检查只回四种确定性规则的判定；照片里有受管制品名时依据里的数字也抹；普通照片依据原样；
③ 界面放在素材库（两壳共享 ContentCenter → MediaLibrary）；读接口三态；不出现任何价格字段；不用原生弹框。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import compute_guard, visual_search

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"
ROWS = [
    {"product_id": "P0012", "product_name": "维C泡腾片", "generic_name": "", "brand_name": "示例品牌", "category": "保健品",
     "spec": "20片", "approval_no": "", "manufacturer": ""},
    {"product_id": "RX001", "product_name": "管制甲片", "generic_name": "", "brand_name": "", "category": "受管制品类",
     "spec": "10mg", "approval_no": "国药准字H2026", "manufacturer": ""},
]
USER = {"user_id": 3, "role": "staff", "enterprise_id": 7}


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _rows(eid: int) -> list[dict[str, Any]]:
        return ROWS
    monkeypatch.setattr(visual_search, "_product_rows", _rows)


def _names(monkeypatch: pytest.MonkeyPatch, names: set[str] | None) -> None:
    async def _rn() -> set[str] | None:
        return names
    monkeypatch.setattr(compute_guard, "restricted_names", _rn)


async def test_普通商品_认出的字里价签价格抹掉_候选没有价格字段(rows: None, monkeypatch: pytest.MonkeyPatch) -> None:
    _names(monkeypatch, {"受管制品类", "管制甲片", "RX001"})
    r = await visual_search.recognize_product(USER, b"", ocr_text="示例品牌 维C泡腾片 20片 ¥39.90 特价 29元")
    assert r["ok"] and r["candidates"][0]["product_id"] == "P0012"
    assert "39.90" not in r["text_seen"] and "29元" not in r["text_seen"] and "【价格不显示】" in r["text_seen"]
    assert "20片" in r["text_seen"]                                     # 规格不是价格·保留
    for c in r["candidates"]:
        assert set(c) == {"product_id", "product_name", "spec", "category", "score", "why"}
    assert "is_prescription" not in r


async def test_价格红线_受管制品_认出的字里所有裸数字都抹_带合规提示(rows: None, monkeypatch: pytest.MonkeyPatch) -> None:
    _names(monkeypatch, {"受管制品类", "管制甲片", "RX001", "国药准字H2026"})
    r = await visual_search.recognize_product(USER, b"", ocr_text="管制甲片 国药准字H2026 10mg 单价 88 批发 66.5")
    assert r["candidates"][0]["product_id"] == "RX001" and r["is_prescription"] is True
    assert "88" not in r["text_seen"] and "66.5" not in r["text_seen"]
    assert "管制甲片" in r["text_seen"] and "国药准字H2026" in r["text_seen"] and "10mg" in r["text_seen"]


async def test_价格红线_名单读不到从严(rows: None, monkeypatch: pytest.MonkeyPatch) -> None:
    _names(monkeypatch, None)
    r = await visual_search.recognize_product(USER, b"", ocr_text="维C泡腾片 规格 20片 价 35")
    assert not re.search(r"(?<![A-Za-z0-9])35(?![0-9])", r["text_seen"])


async def test_现场检查_普通照片依据原样_受管制品名出现依据里的数字抹(monkeypatch: pytest.MonkeyPatch) -> None:
    pack = {"name": "仪表读数", "rules": [{"id": "r", "kind": "number_range", "min": 0, "max": 100, "near": ["读数"], "desc": "读数"},
                                      {"id": "c", "kind": "count_at_least", "word": "示例品牌", "n": 1, "desc": "排面"}]}
    _names(monkeypatch, {"受管制品类", "管制甲片"})
    ok = await visual_search.check_photo(USER, b"", pack, seen_text="压力表 读数 42 示例品牌")
    assert [x["result"] for x in ok["results"]] == ["pass", "pass"]
    assert ok["results"][0]["evidence"] == "读数 42"                    # 普通照片：依据原样（逐字节同原来）
    rx = await visual_search.check_photo(USER, b"", pack, seen_text="管制甲片 读数 42 示例品牌")
    assert "42" not in rx["results"][0]["evidence"]
    assert set(rx["results"][0]) == {"id", "desc", "result", "evidence"}
    assert {r["result"] for r in rx["results"]} <= {"pass", "fail", "unknown"}


def test_界面_放在素材库_不出价_三态_不用原生弹框() -> None:
    pc = (SRC / "PhotoCheck.tsx").read_text(encoding="utf-8")
    ml = (SRC / "MediaLibrary.tsx").read_text(encoding="utf-8")
    assert 'import PhotoCheck from "./PhotoCheck";' in ml and "<PhotoCheck " in ml
    assert not re.search(r"\b(price|applicable_price|factory|wholesale|retail)\b", pc.split("const DEMO_PRODUCT", 1)[1])
    for bad in ("window.prompt", "window.confirm", "window.alert", "prompt(", "alert(", " confirm("):
        assert bad not in pc, bad
    assert "LoadFail" in pc and "404" in pc                            # 读失败三态
    assert "/api/dashboard/visual/product" in (SRC / "c10Api.ts").read_text(encoding="utf-8")


def test_规则只有四种() -> None:
    assert visual_search.RULE_KINDS == ("text_present", "text_absent", "number_range", "count_at_least")
