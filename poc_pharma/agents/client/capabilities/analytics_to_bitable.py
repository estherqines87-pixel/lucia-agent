"""能力: 把客户分析结果写进飞书多维表格。

调 analyze_customers() 拿统计 → 转成多行记录 → 写多维表格。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.agents.client.capabilities.sales_analytics import analyze_customers
from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import SKIPPED_NOTE, write_allowed, write_ledger

# PoC 阶段硬编码目标表（将来可移到配置）
BITABLE_APP_TOKEN = _ws.ledger_app_token()  # "销售业务台账"文件（迁移自旧的"未命名多维表格"）
BITABLE_TABLE_ID = _ws.table_id("analytics")  # "客户分析台账"数据表（语义字段名）


async def export_analytics_to_bitable() -> dict[str, Any]:
    """把客户分析写进飞书多维表格，返回写入条数。"""
    stats = await analyze_customers()
    total = stats.get("total_customers", 0)
    records: list[dict[str, Any]] = []

    # 字段类型化：分析维度=单选(字符串)、客户数=数字(int)、占比=进度(0~1 float)
    for dim, dist in (("客户类型", stats.get("by_type", {})),
                      ("客户等级", stats.get("by_tier", {}))):
        for name, count in dist.items():
            ratio = round(count / total, 3) if total else 0.0
            records.append({
                "分析维度": dim, "分类名称": str(name),
                "客户数": int(count), "占比": ratio,
            })

    if not write_allowed():
        # 中央多租户·托管企业：表格在中央自家飞书 → 不写；分析结果照常给，如实说没写表
        return {
            "written": 0,
            "total_customers": total,
            "recorded": False,
            "ledger_skipped": True,
            "analysis": records,
            "message": f"客户分析已完成（{len(records)} 项），但{SKIPPED_NOTE}",
        }
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )
    await write_ledger(fc, "analytics", records)
    from poc_pharma.feishu.ledger_links import ledger_footer
    return {
        "written": len(records),
        "total_customers": total,
        "message": f"已把客户分析（{len(records)} 项）写入多维表格" + ledger_footer("客户分析台账"),
    }
