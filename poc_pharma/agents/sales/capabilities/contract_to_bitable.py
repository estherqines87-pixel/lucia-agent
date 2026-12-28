"""能力: 把一次合同记录写进飞书"销售合同台账"多维表格（自动留痕）。
照 quotation_to_bitable 的模式：构造 records → write_bitable_records。
如果传了 docx_path，合同DOCX会上传到飞书云空间并挂到"合同附件"字段。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger
from poc_pharma.shared.operator_context import operator_field_value

# PoC 阶段硬编码目标表（销售合同台账，与销售报价台账同一个多维表格文件）
CONTRACT_APP_TOKEN = _ws.ledger_app_token()  # "销售业务台账"文件
CONTRACT_TABLE_ID = _ws.table_id("contract")  # "销售合同台账"数据表


async def record_contract_to_bitable(
    customer_name: str,
    total_amount: float,
    items_count: int,
    docx_path: str | None = None,
) -> dict[str, Any]:
    """把一次合同写进合同台账，返回写入结果。
    字段类型化：合同总额=货币(float)、产品款数=数字(int)、合同日期=日期(毫秒)。如果传了 docx_path，DOCX 会上传到飞书云
    空间并挂到该行的"合同附件"字段。中央多租户·托管企业：台账在中央自家飞书 → 整段跳过（DOCX 也不传），回执
    recorded=False。
    """
    if not write_allowed():
        return skipped_receipt(customer=customer_name, amount=total_amount, has_attachment=False)
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )

    record: dict[str, Any] = {
        "客户": str(customer_name),
        "合同总额": round(float(total_amount), 2),
        "产品款数": int(items_count),
        "合同日期": now_ms(),
    }
    # 操作归因（碰钱操作可追溯到人）：人员字段，渲染成员头像+姓名；拿不到留空
    _op = operator_field_value()
    if _op:
        record["操作者"] = _op

    # 2. 如果有 DOCX，上传到飞书云空间，拿 file_token 挂到附件字段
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
                record["合同附件"] = [{"file_token": file_token}]
            except Exception as e:  # noqa: BLE001 - 附件失败不影响台账主功能
                print(f"[合同台账] DOCX附件上传失败（台账主体仍会写）: {e}")

    await write_ledger(fc, "contract", [record])
    return {
        "recorded": True,
        "customer": customer_name,
        "amount": total_amount,
        "has_attachment": "合同附件" in record,
    }
