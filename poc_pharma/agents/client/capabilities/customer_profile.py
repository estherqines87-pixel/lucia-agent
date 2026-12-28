"""客户画像能力（ay59）：录入 + 读取。

- update_customer_profile：销售/运营一句话录画像 → 写本地权威表(带 operator)+ best-effort 镜像飞书台账。
- get_customer_profile：读本地画像 → 格式化返回,Agent 据此实时给定制方案/话术。

价格红线正交：画像不含药品价格；做方案的回复仍由各 worker 的 filter_rx_price 在出口兜底。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.db import customer_profile as store
from poc_pharma.db.customer_profile import LABELS, PROFILE_FIELDS


async def update_customer_profile(customer: str = "", **fields: Any) -> dict[str, Any]:
    """录入/更新一个客户的画像（只覆盖本次给的非空字段,其余保留）。

    可给字段：institution_type 机构类型 / scale_tier 规模档 / category_pref 品类偏好 /
    price_sensitivity 价格敏感度 / decision_maker 决策人 / cooperation_stage 合作阶段 /
    pain_points 核心痛点 / decision_psychology 决策心理 / active_channel 活跃渠道 / profile_notes 备注。
    """
    name = (customer or "").strip()
    if not name:
        return {"error": "客户名不能为空"}

    from poc_pharma.shared.operator_context import get_operator

    payload = {f: fields.get(f, "") for f in PROFILE_FIELDS}
    if not any(str(v or "").strip() for v in payload.values()):
        return {"error": "没有可更新的画像内容（机构类型/品类偏好/痛点/备注等至少给一项）"}

    merged = await store.save_profile(name, payload, updated_by=get_operator())

    board_url = ""
    try:
        from poc_pharma.feishu.profile_board import board_url as _burl
        from poc_pharma.feishu.profile_board import mirror_profile

        await mirror_profile(name, merged)
        board_url = _burl()   # 函数时现读（import 固化=先启动后配飞书时恒空）
    except Exception as exc:  # noqa: BLE001 - 镜像失败不影响本地权威画像
        print(f"[customer_profile] 镜像跳过: {exc!r}")

    updated = [LABELS[f] for f in PROFILE_FIELDS if str(payload.get(f) or "").strip()]
    reply = (f"✅ 已更新「{name}」客户画像：{('、'.join(updated))}。"
             + "\n做方案时我会据此为该客户定制组合与话术。"
             + (f"\n📊 详情见飞书[客户画像台账]({board_url})" if board_url else ""))
    return {"reply": reply, "customer": name, "profile": merged}


async def get_customer_profile(customer: str = "") -> dict[str, Any]:
    """读取一个客户的画像；用于做方案/话术前先了解客户、给定制建议。"""
    name = (customer or "").strip()
    if not name:
        return {"error": "请提供客户名"}
    prof = await store.load_profile(name)
    if not prof:
        return {
            "found": False,
            "customer": name,
            "reply": (f"暂无「{name}」的客户画像。可以先录入(机构类型/规模/品类偏好/价格敏感度/"
                      "痛点/决策心理等),我就能据此给这个客户定制更贴合的方案与话术。"),
        }
    lines = [f"· {LABELS[f]}：{prof[f]}" for f in PROFILE_FIELDS if str(prof.get(f) or "").strip()]
    reply = (f"「{name}」客户画像：\n" + "\n".join(lines)
             + "\n\n(可据此定制组合方案/报价话术——比如价格敏感就突出性价比与账期,重质量就强调批文与质控)")
    return {
        "found": True,
        "customer": name,
        "profile": {f: str(prof.get(f, "") or "") for f in PROFILE_FIELDS},
        "reply": reply,
    }
