"""能力: 把一次周期经营报告写进飞书"经营报告台账"多维表格（自动留痕）。
照 Aria 报价/合同模式。Atlas 的 periodic_report 支持 weekly/monthly/quarterly 三种周期。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger
from poc_pharma.shared.company_identity import company_display_name

# PoC 阶段硬编码目标表（同"销售业务台账"文件第8个数据表）
REPORT_APP_TOKEN = _ws.ledger_app_token()  # "销售业务台账"文件
REPORT_TABLE_ID = _ws.table_id("periodic_report")  # "经营报告台账"数据表

# 周期英文 -> 中文
PERIOD_ZH = {
    "weekly": "周报",
    "monthly": "月报",
    "quarterly": "季报",
}


async def record_periodic_report_to_bitable(
    period: str,
    kpis: dict[str, Any],
    company_name: str = "",
    pptx_path: str | None = None,
) -> dict[str, Any]:
    """把一次周期经营报告写进台账，返回写入结果。
    如果传了 pptx_path，PPTX 会上传到飞书云空间并挂到"报告附件"字段。中央多租户·托管企业：台账在中央自家飞书 → 整段跳
    过（PPTX 也不传），回执 recorded=False。
    """
    if not write_allowed():
        return skipped_receipt(period=period, has_attachment=False)
    company_name = (company_name or "").strip() or await company_display_name()
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )

    # 拼装KPI摘要字符串（可读）
    kpi_summary = (
        f"客户{kpis.get('total_customers', 0)}"
        f"/产品{kpis.get('total_products', 0)}"
        f"/VIP{kpis.get('vip_count', 0)}({kpis.get('vip_ratio', '0%')})"
        f"/协议{kpis.get('agreements', 0)}"
        f"/品类{kpis.get('categories', 0)}"
    )

    # 字段类型化：报告周期=单选(字符串)、报告日期=日期(毫秒)
    record: dict[str, Any] = {
        "报告周期": PERIOD_ZH.get(period, period),
        "报告日期": now_ms(),
        "KPI摘要": kpi_summary,
        "公司": str(company_name),
        "客户总数": int(kpis.get("total_customers", 0) or 0),
        "VIP数": int(kpis.get("vip_count", 0) or 0),
        "产品数": int(kpis.get("total_products", 0) or 0),
        "协议数": int(kpis.get("agreements", 0) or 0),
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
                record["报告附件"] = [{"file_token": file_token}]
            except Exception as e:  # noqa: BLE001
                print(f"[经营报告台账] PPTX附件上传失败（台账主体仍会写）: {e}")

    await write_ledger(fc, "periodic_report", [record])
    return {
        "recorded": True,
        "period": period,
        "kpi_summary": kpi_summary,
        "has_attachment": "报告附件" in record,
    }
