"""能力: 把一次库存建议写进飞书"库存建议台账"多维表格（自动留痕）。
库存建议是【时间快照】，4字段无附件。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger
from poc_pharma.shared import money as _money  # #21 多币种：金额符号只从这一处来

# PoC 阶段硬编码目标表（同"销售业务台账"文件第9个数据表）
INVENTORY_APP_TOKEN = _ws.ledger_app_token()
INVENTORY_TABLE_ID = _ws.table_id("inventory")


async def record_inventory_advice_to_bitable(
    summary: str,
    categories: list[dict[str, Any]],
    high_value_products: list[dict[str, Any]],
    out_count: int = 0,
    critical_count: int = 0,
    low_count: int = 0,
    overstock_count: int = 0,
) -> dict[str, Any]:
    """把一次库存建议写进台账，返回写入结果。
    把 categories 和 high_value_products 拼装成可读字符串。中央多租户·托管企业：台账在中央自家飞书 → 不写，回执
    recorded=False。
    """
    if not write_allowed():
        return skipped_receipt(summary=summary)
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )

    # 重点品类拼装：处方药97/OTC69/中药61
    categories_str = "/".join(
        f"{c.get('name', '')}{c.get('count', 0)}" for c in categories[:5]
    )

    # 高价值产品拼装：达喜¥25/对乙酰氨基酚¥18；Rx 品 price=None（价格红线源头堵）→ 只列名不出价
    parts = []
    for p in high_value_products[:3]:
        price = p.get("price")
        if isinstance(price, (int, float)):
            parts.append(f"{p.get('name', '')}{_money.fmt(price, digits=0)}")
        else:
            parts.append(f"{p.get('name', '')}（价依规不展示）")
    high_value_str = "/".join(parts)

    # 字段类型化：分析日期=日期(毫秒)
    record: dict[str, Any] = {
        "分析日期": now_ms(),
        "总结": str(summary),
        "重点品类": categories_str,
        "高价值产品": high_value_str,
        "断货数": int(out_count),
        "危急数": int(critical_count),
        "偏低数": int(low_count),
        "积压数": int(overstock_count),
    }

    await write_ledger(fc, "inventory", [record])
    return {
        "recorded": True,
        "summary": summary,
    }
