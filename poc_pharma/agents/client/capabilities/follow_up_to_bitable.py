"""能力: 把一次客户跟进动作写进飞书"客户跟进台账"多维表格（自动留痕）。
照 quotation_to_bitable / contract_to_bitable 模式：构造 records → write_bitable_records。
如果传了 attachment_path，文件会上传到飞书云空间并挂到"跟进附件"字段。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import ms_timestamp
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger

# PoC 阶段硬编码目标表（同"销售业务台账"文件，第3个数据表）
FOLLOW_UP_APP_TOKEN = _ws.ledger_app_token()  # "销售业务台账"文件
FOLLOW_UP_TABLE_ID = _ws.table_id("follow_up")  # "客户跟进台账"数据表


async def record_follow_up_to_bitable(
    customer_name: str,
    follow_up_type: str,
    action: str,
    result: str,
    next_follow_up_date: str = "",
    attachment_path: str | None = None,
) -> dict[str, Any]:
    """把一次跟进动作写进跟进台账，返回写入结果。

    Args:
        customer_name: 客户名（如"XX商贸(华东-三店)"）
        follow_up_type: 跟进类型（电话/邮件/微信/线下/拜访）
        action: 跟进事项（"提醒续约"/"催款"/"问候"等自由文本）
        result: 跟进结果（"已回复"/"客户考虑中"/"已签字"等自由文本）
        next_follow_up_date: 下次跟进日期（YYYY-MM-DD 或 "" 或 "无"）
        attachment_path: 可选附件路径（录音/邮件PDF/聊天截图）

    Returns:
        {"recorded": True, "customer": ..., "type": ..., "has_attachment": bool}中央多租户·托管企业：台账在中央自家飞
        书 → 不写飞书（附件也不传），本地「最近联系时间」照刷，回执 recorded=False·ledger_skipped=True。
    """
    if not write_allowed():
        from poc_pharma.shared import clock, customer_touch
        touched = await customer_touch.touch_contact(customer_name=str(customer_name))
        return skipped_receipt(customer=customer_name, type=follow_up_type, has_attachment=False,
                               recorded_at=clock.now_local().strftime("%Y-%m-%d %H:%M"),
                               last_contact_updated=bool(touched))
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )

    # 1. 构造基础字段（全文本，避开 TextFieldConvFail 坑）
    # 优先级评分映射规则（驱动仪表盘）
    # 5=紧急（投诉/合同到期/流失风险）
    # 4=重要（VIP客户）
    # 3=普通（一般跟进）
    # 2=日常（关怀/问候）
    # 1=低（无回应）
    text_blob = f"{follow_up_type} {action} {result}".lower()
    if any(k in text_blob for k in ["投诉", "complaint", "流失", "合同到期", "紧急", "urgent"]):
        priority_score = 5
    elif any(k in text_blob for k in ["vip", "重点", "大客户"]):
        priority_score = 4
    elif any(k in text_blob for k in ["关怀", "问候", "节日"]):
        priority_score = 2
    elif any(k in text_blob for k in ["无回应", "无效", "失联"]):
        priority_score = 1
    else:
        priority_score = 3  # 默认普通

    # 字段类型化：跟进类型=单选(字符串)、下次跟进日期=日期(毫秒)、优先级评分=评分(1~5)
    record: dict[str, Any] = {
        "客户": str(customer_name),
        "跟进类型": str(follow_up_type),
        "跟进事项": str(action),
        "跟进结果": str(result),
        "优先级评分": int(priority_score),
    }
    next_ms = ms_timestamp(next_follow_up_date)
    if next_ms is not None:  # "无"/"" 解析不出 → 留空，不写假日期
        record["下次跟进日期"] = next_ms

    # 2. 可选附件：上传到飞书云空间挂到附件字段
    if attachment_path:
        from pathlib import Path
        p = Path(attachment_path)
        if p.exists():
            try:
                file_token = await fc.upload_to_drive(
                    file_path=str(p),
                    file_name=p.name,
                    parent_node=_ws.ledger_app_token(),  # 现读(env→Redis回退)·别用import时固化的常量
                    parent_type="bitable_file",
                )
                record["跟进附件"] = [{"file_token": file_token}]
            except Exception as e:  # noqa: BLE001 - 附件失败不影响台账主功能
                print(f"[跟进台账] 附件上传失败（台账主体仍会写）: {e}")

    await write_ledger(fc, "follow_up", [record])
    # 时间戳：台账写成功=真联系过一次 → 刷 customers.last_contact_at（fail-soft·按客户名精确匹配，名字对不上库里客户=静默不
    # 刷；绝不让台账主功能因它失败）。
    from poc_pharma.shared import clock, customer_touch
    touched = await customer_touch.touch_contact(customer_name=str(customer_name))
    return {
        "recorded": True,
        "customer": customer_name,
        "type": follow_up_type,
        "has_attachment": "跟进附件" in record,
        "recorded_at": clock.now_local().strftime("%Y-%m-%d %H:%M"),
        "last_contact_updated": bool(touched),
    }
