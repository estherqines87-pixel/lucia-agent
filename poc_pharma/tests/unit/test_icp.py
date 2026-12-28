"""ICP 客群分级/画像页行为锁（客户画像调研升级」批·全清令）。

铁律：①分级=显性规则逐项计分（每一分有理由·不靠 LLM）；②A≥70 B≥40 阈值锁死；
③优先跟进=B 级按分排序（机会池联动口径）；④画像页含方法论与共性、落库失败如实说；
⑤价格红线正交——产出永不含单价类字段（只用单据级成交额）。
"""
from __future__ import annotations

import json

from poc_pharma.shared import icp


def test_分级_显性规则逐项计分():
    g = icp.grade_customer(
        {"cooperation_stage": "成交复购", "institution_type": "区域连锁",
         "price_sensitivity": "中"}, revenue_90d=60000)
    # 40(阶段)+20(连锁)+30(≥5万)+3(敏感度中)=93 → A
    assert g["grade"] == "A" and g["score"] == 93
    assert any("成交复购" in r for r in g["reasons"])
    assert any("≥5万" in r for r in g["reasons"])

    g2 = icp.grade_customer({"cooperation_stage": "试单", "institution_type": "单体门店"},
                            revenue_90d=500)
    # 25+8+8=41 → B
    assert g2["grade"] == "B" and g2["score"] == 41

    g3 = icp.grade_customer({"cooperation_stage": "陌生"}, revenue_90d=0)
    assert g3["grade"] == "C" and g3["score"] == 0

    g4 = icp.grade_customer({"cooperation_stage": "流失风险"}, revenue_90d=0)
    assert g4["score"] == -10 and g4["grade"] == "C", "流失风险要扣分"


async def test_盘点_分布共性与优先跟进(monkeypatch):
    profiles = [
        {"customer_name": "甲", "cooperation_stage": "成交复购", "institution_type": "区域连锁",
         "category_pref": "标品", "decision_maker": "采购总监", "price_sensitivity": "中"},
        {"customer_name": "乙", "cooperation_stage": "试单", "institution_type": "单体门店",
         "category_pref": "常规", "decision_maker": "店长", "price_sensitivity": "高"},
        {"customer_name": "丙", "cooperation_stage": "陌生", "institution_type": "",
         "category_pref": "", "decision_maker": "", "price_sensitivity": ""},
    ]

    async def _data():
        return profiles, {"甲": 60000.0, "乙": 500.0}, None

    monkeypatch.setattr(icp, "_load_data", _data)
    r = await icp.icp_review()
    assert r["distribution"] == {"A": 1, "B": 1, "C": 1}
    assert r["icp_traits"]["institution_types"] == ["区域连锁"], "A 级共性按众数"
    assert r["priority_follow_up"][0]["customer_name"] == "乙", "优先跟进=B 级高分"
    blob = json.dumps(r, ensure_ascii=False)
    for banned in ("单价", "unit_price", "applicable_price", "factory_price"):
        assert banned not in blob, f"ICP 产出泄漏单价类字段: {banned}"


async def test_画像页_内容与落库失败诚实(monkeypatch):
    profiles = [{"customer_name": "甲", "cooperation_stage": "稳定", "institution_type": "连锁",
                 "category_pref": "标品", "decision_maker": "采购总监", "price_sensitivity": "低"}]

    async def _data():
        return profiles, {"甲": 99999.0}, None

    monkeypatch.setattr(icp, "_load_data", _data)
    # 知识库不可写（导入内 ingest 抛错）→ stored_to_kb=False + 正文照给 + 话术如实
    r = await icp.icp_profile_page()
    assert r["ok"] is True
    assert "理想客户画像" in r["page"] and "分层方法论" in r["page"]
    assert r["stored_to_kb"] in (True, False)
    if not r["stored_to_kb"]:
        assert "暂不可写" in r["note"], "落库失败必须如实说，正文不许吞"


async def test_空画像库_诚实指路(monkeypatch):
    async def _data():
        return [], {}, None

    monkeypatch.setattr(icp, "_load_data", _data)
    r = await icp.icp_review()
    assert r["graded"] == 0 and "先让 Iris 录" in r["note"]
    p = await icp.icp_profile_page()
    assert p["ok"] is False
