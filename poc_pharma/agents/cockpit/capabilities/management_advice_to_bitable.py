"""能力: 把一次经营建议写进飞书"经营建议台账"多维表格（自动留痕）。
经营建议特殊：
- 完整建议文本写入飞书云文档（FeishuDocs）
- 台账只存日期/关注领域/文档链接（3字段）
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms, url_value
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.docs import FeishuDocs
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger

# PoC 阶段硬编码目标表（同"销售业务台账"文件第10个数据表）
MGMT_APP_TOKEN = _ws.ledger_app_token()
MGMT_TABLE_ID = _ws.table_id("management_advice")


async def record_management_advice_to_bitable(
    advice: str,
    focus_area: str,
    data_basis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把经营建议写进台账：
    1. 创建飞书云文档（标题=经营建议-YYYYMMDD-focus_area，内容=完整advice文本）
    2. 拿文档URL → 写台账（日期/关注领域/文档链接）
    中央多租户·托管企业：云文档与台账都在中央自家飞书 → 两样都不建，回执 recorded=False。
    """
    if not write_allowed():
        return skipped_receipt(focus_area=focus_area, doc_url="")
    # 1. 创建飞书云文档
    docs = FeishuDocs()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    title = f"经营建议-{focus_area}-{timestamp}"

    # advice 文本 + 数据基础
    content_parts = [advice]
    if data_basis:
        content_parts.append("\n\n【数据基础】")
        for k, v in data_basis.items():
            content_parts.append(f"- {k}: {v}")

    doc_result = await docs.create_doc_with_content(
        title=title,
        content="\n".join(content_parts),
    )
    doc_url = doc_result["url"]

    # 2. 写台账
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )

    # 字段类型化：分析日期=日期(毫秒)、文档链接=超链接（非 http 链接留空）
    record: dict[str, Any] = {
        "分析日期": now_ms(),
        "关注领域": str(focus_area),
    }
    link = url_value(doc_url)
    if link is not None:
        record["文档链接"] = link
    await write_ledger(fc, "management_advice", [record])

    return {
        "recorded": True,
        "focus_area": focus_area,
        "doc_url": doc_url,
    }
