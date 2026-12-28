"""能力: 把一次企业视觉物料生成写进飞书"企业视觉物料台账"多维表格（自动留痕）。

企业视觉物料是【企业/公司维度】的宣传资产（不绑定单个客户/产品）。
台账还冗余记一列「价格合规抹除」——若本次有产品单价被代码兜底抹掉，留痕=是。
"""

from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_tables import skipped_receipt, write_allowed, write_ledger

# PoC 阶段硬编码目标表（同"销售业务台账"文件，第11个数据表）
EV_APP_TOKEN = _ws.ledger_app_token()  # "销售业务台账"文件
EV_TABLE_ID = _ws.table_id("enterprise_visual")  # "企业视觉物料台账"数据表


async def record_enterprise_visual_to_bitable(
    company_name: str,
    output_type: str,
    slides_count: int,
    redacted_price: bool = False,
    asset_path: str | None = None,
) -> dict[str, Any]:
    """把一次企业视觉物料写进台账，返回写入结果。

    企业维度（不绑定客户/产品）。传了 asset_path（PPTX/海报）则上传飞书云空间挂"物料附件"。中央多租户·托管企业：台账在
    中央自家飞书 → 整段跳过（附件也不传），回执 recorded=False。
    """
    if not write_allowed():
        return skipped_receipt(company_name=company_name, output_type=output_type, has_attachment=False)
    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )

    # 字段类型化：物料类型=单选(字符串)、价格合规抹除=复选框(bool)、生成日期=日期(毫秒)
    record: dict[str, Any] = {
        "企业名称": str(company_name),
        "物料类型": str(output_type),
        "页数": int(slides_count),
        "价格合规抹除": bool(redacted_price),
        "生成日期": now_ms(),
    }

    if asset_path:
        from pathlib import Path

        p = Path(asset_path)
        if p.exists():
            try:
                file_token = await fc.upload_to_drive(
                    file_path=str(p),
                    file_name=p.name,
                    parent_node=_ws.ledger_app_token(),  # 现读(env→Redis回退)·别用import时固化的常量
                    parent_type="bitable_file",
                )
                record["物料附件"] = [{"file_token": file_token}]
            except Exception as e:  # noqa: BLE001 - 附件上传失败，台账主体仍写
                print(f"[企业视觉物料台账] 附件上传失败（台账主体仍会写）: {e}")

    await write_ledger(fc, "enterprise_visual", [record])
    return {
        "recorded": True,
        "company_name": company_name,
        "output_type": output_type,
        "has_attachment": "物料附件" in record,
    }
