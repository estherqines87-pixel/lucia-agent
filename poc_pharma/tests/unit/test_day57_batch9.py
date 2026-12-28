"""补价格红线测试缺口 + 工具报错口径统一。

1. 报价/合同 PDF 内容级价格红线冒烟（审计缺口）：OTC+Rx 混合下,Rx 不进明细/不进金额/不进
   PDF 数据源,只 OTC 进——原 test_robustness 只测「全是 Rx」,没测混合。
2. 工具报错口径：worker run_tool 工具抛异常 → 统一返回 {error:...} 给 LLM(像 Nova 的
   run_project_tool),而非炸穿成「请再发一次」笼统兜底（半成功场景诱导重复提交）。
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

# ---------------- 1. 报价单 PDF 内容级价格红线：混合 OTC+Rx ----------------


@pytest.mark.asyncio
async def test_报价_混合OTC与Rx_Rx不进明细金额PDF(monkeypatch, tmp_path) -> None:
    import poc_pharma.agents.sales.capabilities.quotation_gen as qg

    async def _product(pid: str) -> dict[str, Any] | None:
        return {
            "P_OTC": {"product_name": "维生素C片", "spec": "100片"},
            "P_RX": {"product_name": "阿莫西林胶囊", "spec": "0.25g"},
        }.get(pid)

    async def _price(pid: str, cid: str) -> dict[str, Any]:
        if pid == "P_RX":
            return {"applicable_price": None, "is_prescription": True, "compliance_note": "处方药依规不报价"}
        return {"applicable_price": 12.0}

    captured: dict[str, Any] = {}
    monkeypatch.setattr(qg, "fetch_customer_by_id", AsyncMock(return_value={"customer_name": "济世堂", "tier": "A"}))
    monkeypatch.setattr(qg, "fetch_product_by_id", _product)
    monkeypatch.setattr(qg, "lookup_price", _price)
    monkeypatch.setattr(qg, "generate_quotation_pdf", lambda data, path: captured.update(pdf_data=data))

    out = await qg.generate_quotation("C1", ["P_OTC", "P_RX"], [10, 5], output_dir=tmp_path)

    assert out["items_count"] == 1                      # 只 OTC 进明细
    assert out["total_amount"] == 120.0                 # 12×10，绝不含 Rx 价
    assert "阿莫西林胶囊" in out["rx_excluded"]          # Rx 单列交人工
    # 价格红线·PDF 内容级：传给 PDF 渲染器的数据源里不得出现 Rx 品名（PDF 从它渲染→必不含）
    pdf_blob = json.dumps(captured["pdf_data"], ensure_ascii=False, default=str)
    assert "阿莫西林" not in pdf_blob
    assert "维生素C片" in pdf_blob                       # OTC 正常在


@pytest.mark.asyncio
async def test_合同_混合OTC与Rx_Rx不进合同金额(monkeypatch, tmp_path) -> None:
    import poc_pharma.agents.sales.capabilities.contract_gen as cg

    async def _product(pid: str) -> dict[str, Any] | None:
        return {
            "P_OTC": {"product_name": "达喜", "spec": "20片"},
            "P_RX": {"product_name": "吗啡注射液", "spec": "10mg"},
        }.get(pid)

    async def _price(pid: str, cid: str) -> dict[str, Any]:
        if pid == "P_RX":
            return {"applicable_price": None, "is_prescription": True, "compliance_note": "麻醉药依规不报价"}
        return {"applicable_price": 25.0}

    captured: dict[str, Any] = {}
    import poc_pharma.db.db_client as _dbc
    # 后走 db_client.resolve_customer_ref（名字也认）——mock 对准新咽喉
    monkeypatch.setattr(_dbc, "resolve_customer_ref",
                        AsyncMock(return_value=({"customer_name": "示例连锁药店B", "tier": "A"}, "")))
    monkeypatch.setattr(cg, "fetch_product_by_id", _product)
    monkeypatch.setattr(cg, "lookup_price", _price)
    monkeypatch.setattr(cg, "generate_contract_docx", lambda data, path: captured.update(doc_data=data))

    out = await cg.generate_contract("C1", ["P_OTC", "P_RX"], [4, 2], output_dir=tmp_path)

    assert out["items_count"] == 1
    assert out["total_amount"] == 100.0                 # 25×4，不含麻醉药价
    assert "吗啡注射液" in out["rx_excluded"]
    doc_blob = json.dumps(captured["doc_data"], ensure_ascii=False, default=str)
    assert "吗啡" not in doc_blob and "达喜" in doc_blob


# ---------------- 2. 工具报错口径统一 ----------------


@pytest.mark.asyncio
async def test_sales_run_tool_工具抛异常_返回error而非炸穿(monkeypatch) -> None:
    from poc_pharma.agents.sales import tool_runner as tr

    # 让某个工具执行抛异常，验证 run_tool 捕获后返回 {error:...}（给 LLM 用人话转述具体问题）
    async def _boom(**kw: Any) -> dict:
        raise RuntimeError("数据库连接超时")

    # 替换 TOOL_DISPATCH 里的工具为抛异常的桩（dict 存的是函数引用，改模块属性无效）
    first_tool = next(iter(tr.TOOL_DISPATCH))
    monkeypatch.setitem(tr.TOOL_DISPATCH, first_tool, _boom)
    out = await tr.run_tool(first_tool, {})
    assert isinstance(out, dict) and "error" in out      # 不炸穿，统一 error 口径
    assert "未知工具" not in out["error"]                # 是执行异常，不是未知工具
