"""表格还原 Excel / 图表还原数据 / 拆票据字段 = op（出文件 / 写待确认单据 / 可能扣积分）。

复现：三项原来定 read → 「先出方案」模式照样出文件、写待确认单、扣分（价目表 generate_price_list 是 op）。
"""
from __future__ import annotations

from poc_pharma.shared import plan_mode, tool_risk


def test_three_doc_tools_are_op() -> None:
    for t in ("restore_table_excel", "chart_to_table", "extract_document_fields"):
        assert tool_risk.TIERS[t] == "op", t
    assert tool_risk.TIERS["check_seal_signature"] == tool_risk.TIERS["read_handwriting"] == "read"


def test_plan_only_blocks_them() -> None:
    tok = plan_mode.PLAN_ONLY.set(True)
    try:
        for t in ("restore_table_excel", "chart_to_table", "extract_document_fields"):
            assert plan_mode.guard(t) is not None, f"先出方案模式下 {t} 不该执行"
        assert plan_mode.guard("read_handwriting") is None
    finally:
        plan_mode.PLAN_ONLY.reset(tok)
