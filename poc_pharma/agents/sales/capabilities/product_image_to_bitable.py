"""能力: 把一次产品图记录写进飞书"产品图台账"多维表格（自动留痕）。
产品图是【产品维度】的资产（不是客户维度），台账字段不同于报价/合同/PPT。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger

# PoC 阶段硬编码目标表（同"销售业务台账"文件第7个数据表）
IMAGE_APP_TOKEN = _ws.ledger_app_token()  # "销售业务台账"文件
IMAGE_TABLE_ID = _ws.table_id("product_image")  # "产品图台账"数据表


async def record_product_image_to_bitable(
    product_name: str,
    product_id: str,
    specification: str = "",
    indication: str = "",
    image_path: str | None = None,
) -> dict[str, Any]:
    """把一次产品图写进台账，返回写入结果。
    产品图是产品维度（不绑定客户）。
    如果传了 image_path，PNG 会上传到飞书云空间并挂到"产品图附件"字段。中央多租户·托管企业：台账在中央自家飞书 → 整段
    跳过（图也不传），回执 recorded=False。
    """
    if not write_allowed():
        return skipped_receipt(product_name=product_name, product_id=product_id, has_attachment=False)
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )

    record: dict[str, Any] = {
        "产品名称": str(product_name),
        "产品ID": str(product_id),
        "规格": str(specification or ""),
        "适用说明": str(indication or ""),
        "生成日期": now_ms(),  # 字段类型化：日期(毫秒)
    }

    if image_path:
        from pathlib import Path
        p = Path(image_path)
        if p.exists():
            try:
                file_token = await fc.upload_to_drive(
                    file_path=str(p),
                    file_name=p.name,
                    parent_node=_ws.ledger_app_token(),  # 现读(env→Redis回退)·别用import时固化的常量
                    parent_type="bitable_file",
                )
                record["产品图附件"] = [{"file_token": file_token}]
            except Exception as e:  # noqa: BLE001
                print(f"[产品图台账] PNG附件上传失败（台账主体仍会写）: {e}")

    await write_ledger(fc, "product_image", [record])
    return {
        "recorded": True,
        "product_name": product_name,
        "product_id": product_id,
        "has_attachment": "产品图附件" in record,
    }
