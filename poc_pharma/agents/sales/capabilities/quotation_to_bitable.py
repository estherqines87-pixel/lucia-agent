"""能力: 把一次报价记录写进飞书"报价台账"多维表格（自动留痕）。
照 Iris 的 analytics_to_bitable 模式：构造 records → write_bitable_records。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger
from poc_pharma.shared.operator_context import operator_field_value

# PoC 阶段硬编码目标表（报价台账，与客户分析表同一个多维表格、不同 table）
QUOTATION_APP_TOKEN = _ws.ledger_app_token()  # 独立"销售报价台账表"文件
QUOTATION_TABLE_ID = _ws.table_id("quotation")  # 独立"销售报价台账"数据表


async def record_quotation_to_bitable(
    customer_name: str,
    total_amount: float,
    items_count: int,
    pdf_path: str | None = None,
    discount_pct: float | None = None,
    approval_ticket: int | None = None,
) -> dict[str, Any]:
    """把一次报价写进报价台账，返回写入结果。
    字段类型化：金额=货币(float)、产品款数=数字(int)、报价时间=日期(毫秒)。如果传了 pdf_path，PDF 会上传到飞书云空间并
    挂到该行的"报价单PDF"附件字段。中央多租户·托管企业：台账在中央自家飞书 → 整段跳过（PDF 也不传），回执
    recorded=False。本单特批折扣 → 多写「特批折扣」「审批单号」两列（金额照旧是折后合计）；老表没有这两列先补建，补不
    上就不写这一栏（整行照写）。没有折扣 = 记录与改前逐字段一样、不多调一次接口。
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
        "金额": round(float(total_amount), 2),
        "产品款数": int(items_count),
        "报价时间": now_ms(),
    }
    # 操作归因（碰钱操作可追溯到人）：人员字段，渲染成员头像+姓名；拿不到留空
    _op = operator_field_value()
    if _op:
        record["操作者"] = _op

    # 2. 如果有 PDF，上传到飞书云空间，拿 file_token 挂到附件字段
    if pdf_path:
        from pathlib import Path
        p = Path(pdf_path)
        if p.exists():
            try:
                file_token = await fc.upload_to_drive(
                    file_path=str(p),
                    file_name=p.name,
                    parent_node=_ws.ledger_app_token(),  # 现读(env→Redis回退)·别用import时固化的常量
                    parent_type="bitable_file",
                )
                record["报价单PDF"] = [{"file_token": file_token}]
            except Exception as e:  # noqa: BLE001 - 附件失败不影响台账主功能
                print(f"[报价台账] PDF附件上传失败（台账主体仍会写）: {e}")

    if discount_pct:   # E7 本单特批折扣
        extra = {"特批折扣": f"{float(discount_pct):g}%", "审批单号": f"#{int(approval_ticket)}" if approval_ticket else ""}
        extra = {k: v for k, v in extra.items() if v}
        from poc_pharma.feishu.ledger_tables import ensure_columns
        ok_cols = await ensure_columns(fc, "quotation", {k: "示例" for k in extra})
        record.update({k: v for k, v in extra.items() if k in ok_cols})

    await write_ledger(fc, "quotation", [record])
    return {
        "recorded": True,
        "customer": customer_name,
        "amount": total_amount,
        "has_attachment": "报价单PDF" in record,
    }
