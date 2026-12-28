"""能力: 把一次营销PPT记录写进飞书"营销PPT台账"多维表格（自动留痕）。
照 quotation_to_bitable / contract_to_bitable / combo_proposal_to_bitable 模式。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger

# PoC 阶段硬编码目标表（同"销售业务台账"文件第6个数据表）
PPT_APP_TOKEN = _ws.ledger_app_token()  # "销售业务台账"文件
PPT_TABLE_ID = _ws.table_id("marketing_ppt")  # "营销PPT台账"数据表


async def record_marketing_ppt_to_bitable(
    customer_name: str,
    theme: str,
    products_count: int,
    pptx_path: str | None = None,
) -> dict[str, Any]:
    """把一次营销PPT写进台账，返回写入结果。
    如果传了 pptx_path，PPTX 会上传到飞书云空间并挂到"PPT附件"字段。中央多租户·托管企业：台账在中央自家飞书 → 整段跳过
    （PPTX 也不传），回执 recorded=False。
    """
    if not write_allowed():
        return skipped_receipt(customer=customer_name, theme=theme, has_attachment=False)
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )

    # 字段类型化：产品款数=数字(int)、生成日期=日期(毫秒)
    record: dict[str, Any] = {
        "客户": str(customer_name),
        "PPT主题": str(theme),
        "产品款数": int(products_count),
        "生成日期": now_ms(),
    }

    if pptx_path:
        from pathlib import Path
        p = Path(pptx_path)
        if p.exists():
            try:
                file_token = await fc.upload_to_drive(
                    file_path=str(p),
                    file_name=p.name,
                    parent_node=_ws.ledger_app_token(),  # 现读(env→Redis回退)·别用import时固化的常量
                    parent_type="bitable_file",
                )
                record["PPT附件"] = [{"file_token": file_token}]
            except Exception as e:  # noqa: BLE001
                print(f"[营销PPT台账] PPTX附件上传失败（台账主体仍会写）: {e}")

    await write_ledger(fc, "marketing_ppt", [record])
    return {
        "recorded": True,
        "customer": customer_name,
        "theme": theme,
        "has_attachment": "PPT附件" in record,
    }
