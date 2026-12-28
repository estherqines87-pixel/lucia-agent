"""所有生成产物的内容级价格红线覆盖（生图/PPT/Word/组合方案）。

按产物形态分两类：
- **碰价的**（产品图/生图）：Rx 必须不画价（price=None），OTC 正常——实质断言。
- **不碰单品价的**（营销PPT/组合方案/经营报告）：产物数据源无任何价格——守护断言，
  外加「防回归守护」：这些生成器一旦开始 import lookup_price（碰价了），测试失败提醒
  必须同步补 Rx 价格红线处理，杜绝「悄悄加了价却漏价格红线」。

已覆盖（前批）：报价单/合同 PDF（batch9）、企业视觉海报/PPT/生图（enterprise_visual _redact_prices）。
不涉价：邮件（纯模板）、话术（无单品价）、晨报/经营分析（聚合无单品价）。
视频：本项目无「生成带价视频」路径（视频=AI 提示词交付，见 memory）。
"""

from __future__ import annotations

import inspect
import json
import re
from typing import Any
from unittest.mock import AsyncMock

import pytest

_PRICE_PAT = re.compile(r"[¥￥]\s*\d|\d+(?:\.\d+)?\s*元|(?:出厂价|批发价|零售价|协议价|VIP\s*价|单价)\s*[:：]?\s*\d")


# ---------------- 1. 产品图/生图：Rx 不画价、OTC 画价 ----------------


@pytest.mark.asyncio
async def test_产品图_Rx不画价_OTC正常(monkeypatch, tmp_path) -> None:
    import poc_pharma.agents.sales.capabilities.product_image_gen as pig
    import poc_pharma.agents.sales.capabilities.product_image_to_bitable as pib

    captured: dict[str, Any] = {}
    monkeypatch.setattr(pig, "generate_product_card", lambda data, path: captured.update(data=data))
    monkeypatch.setattr(pig, "knowledge_for_doc", lambda *a, **k: {"indication": "适应症", "selling": "卖点"})
    monkeypatch.setattr(pib, "record_product_image_to_bitable", AsyncMock(return_value={}))
    monkeypatch.setattr(pig, "gpt_image_available", lambda: False)   # 无 key → 走本地 Pillow（确定性·验数据源价格红线）

    # Rx：lookup_price 返回 applicable_price=None → 图上 price 必须 None（image_designer 的 if price 不画）
    monkeypatch.setattr(pig, "fetch_product_by_id",
                        AsyncMock(return_value={"product_name": "阿莫西林胶囊", "spec": "0.25g", "generic_name": "阿莫西林"}))
    monkeypatch.setattr(pig, "lookup_price",
                        AsyncMock(return_value={"applicable_price": None, "is_prescription": True, "compliance_note": "x"}))
    await pig.generate_product_image("P_RX", customer_id="C1", output_dir=tmp_path)
    assert captured["data"]["price"] is None                  # 价格红线：生图不画处方药价
    blob = json.dumps(captured["data"], ensure_ascii=False, default=str)
    assert not _PRICE_PAT.search(blob)                        # 整个图数据源无任何价格

    # OTC：正常画价（不误伤）
    monkeypatch.setattr(pig, "fetch_product_by_id",
                        AsyncMock(return_value={"product_name": "维生素C片", "spec": "100片"}))
    monkeypatch.setattr(pig, "lookup_price", AsyncMock(return_value={"applicable_price": 12.0}))
    await pig.generate_product_image("P_OTC", customer_id="C1", output_dir=tmp_path)
    assert captured["data"]["price"] == 12.0


@pytest.mark.asyncio
async def test_产品图_gptimage_prompt价格红线无价(monkeypatch) -> None:
    # 切 gpt-image-2 后：图 prompt 绝不含价格（rx_filter 抓不到图内文字 → 价格在源头就不进 prompt）
    import poc_pharma.agents.sales.capabilities.product_image_gen as pig
    p = {"product_name": "阿莫西林胶囊", "spec": "0.25g", "indication": "适应症",
         "advantage": "卖点", "price": 99.0, "company_name": "演示集团"}
    prompt = pig._build_prompt(p)
    assert not _PRICE_PAT.search(prompt)        # 即便 price 有值也不进 prompt
    assert "99" not in prompt                   # 价格数字绝不出现
    assert "阿莫西林胶囊" in prompt and "适应症" in prompt   # 品名/卖点照常进


# ---------------- 2. 组合方案 Word：含 Rx 时产物数据源无价 ----------------


@pytest.mark.asyncio
async def test_组合方案Word_含Rx_数据源无价(monkeypatch, tmp_path) -> None:
    import poc_pharma.agents.sales.capabilities.combo_proposal as cp
    import poc_pharma.agents.sales.capabilities.combo_proposal_to_bitable as cpb

    captured: dict[str, Any] = {}
    monkeypatch.setattr(cp, "generate_proposal_docx", lambda data, path: captured.update(data=data))
    # mock to_bitable：否则真调 FeishuClient→http_client 共享单例，污染其他测试（resilience close 测试）
    monkeypatch.setattr(cpb, "record_combo_proposal_to_bitable", AsyncMock(return_value={}))
    import poc_pharma.db.db_client as _dbc
    # 后走 db_client.resolve_customer_ref（名字也认）——mock 对准新咽喉
    monkeypatch.setattr(_dbc, "resolve_customer_ref",
                        AsyncMock(return_value=({"customer_name": "示例连锁药店B", "tier": "A"}, "")))
    monkeypatch.setattr(cp, "fetch_product_by_id",
                        AsyncMock(return_value={"product_name": "阿莫西林胶囊", "spec": "0.25g", "category": "处方药", "generic_name": "阿莫西林"}))
    monkeypatch.setattr(cp, "knowledge_for_doc", lambda *a, **k: {"indication": "适应症", "selling": "卖点"})

    out = await cp.generate_combo_proposal("C1", ["P_RX"], "感冒季组合", output_dir=tmp_path)
    blob = json.dumps(captured["data"], ensure_ascii=False, default=str)
    assert not _PRICE_PAT.search(blob)                        # 组合方案产物无任何价格（含 Rx 也不漏）
    assert out.get("products_count", 0) >= 0


# ---------------- 3. 防回归守护：不碰价的生成器一旦开始查价 → 必须补价格红线 ----------------


def test_防回归_不碰价生成器未私自引入查价() -> None:
    """marketing_ppt/combo_proposal 结构上不查 lookup_price——若将来有人加了查价逻辑却没
    同步加 Rx 价格红线处理+内容级测试，本守护会失败,逼出「加价必补价格红线」。"""
    from poc_pharma.agents.sales.capabilities import combo_proposal, marketing_ppt_gen

    for mod in (marketing_ppt_gen, combo_proposal):
        src = inspect.getsource(mod)
        assert "lookup_price" not in src, (
            f"{mod.__name__} 开始查价了——必须同步加 Rx 价格红线处理（Rx→不出价）+内容级价格红线测试，"
            f"再把它从本守护名单移除"
        )
