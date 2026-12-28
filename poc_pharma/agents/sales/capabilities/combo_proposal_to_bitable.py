"""能力: 把一次组合方案记录写进飞书"组合方案台账"多维表格（自动留痕）。
照 quotation_to_bitable / contract_to_bitable 模式：构造 records → write_bitable_records。
如果传了 docx_path，组合方案DOCX会上传到飞书云空间并挂到"方案附件"字段。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger

# PoC 阶段硬编码目标表（同"销售业务台账"文件第5个数据表）
COMBO_APP_TOKEN = _ws.ledger_app_token()  # "销售业务台账"文件
COMBO_TABLE_ID = _ws.table_id("combo")  # "组合方案台账"数据表


async def record_combo_proposal_to_bitable(
    customer_name: str,
    scenario: str,
    products_count: int,
    docx_path: str | None = None,
) -> dict[str, Any]:
    """把一次组合方案写进台账，返回写入结果。
    字段类型化：产品款数=数字(int)、方案日期=日期(毫秒)。如果传了 docx_path，DOCX 会上传到飞书云空间并挂到"方案附件"字
    段。中央多租户·托管企业：台账在中央自家飞书 → 整段跳过（DOCX 也不传），回执 recorded=False。
    """
    if not write_allowed():
        return skipped_receipt(customer=customer_name, scenario=scenario, has_attachment=False)
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )

    record: dict[str, Any] = {
        "客户": str(customer_name),
        "应用场景": str(scenario),
        "产品款数": int(products_count),
        "方案日期": now_ms(),
    }

    if docx_path:
        from pathlib import Path
        p = Path(docx_path)
        if p.exists():
            try:
                file_token = await fc.upload_to_drive(
                    file_path=str(p),
                    file_name=p.name,
                    parent_node=_ws.ledger_app_token(),  # 现读(env→Redis回退)·别用import时固化的常量
                    parent_type="bitable_file",
                )
                record["方案附件"] = [{"file_token": file_token}]
            except Exception as e:  # noqa: BLE001
                print(f"[组合方案台账] DOCX附件上传失败（台账主体仍会写）: {e}")

    await write_ledger(fc, "combo", [record])
    return {
        "recorded": True,
        "customer": customer_name,
        "scenario": scenario,
        "has_attachment": "方案附件" in record,
    }
