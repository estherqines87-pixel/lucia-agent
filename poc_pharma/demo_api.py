"""演示和练习企业的接口（shared/demo_enterprise）。

- 厂商（服务方后台·`current_vendor`；建 / 重置 / 删除要再验身 `_vendor_stepup`）：列出 / 新建 / 重置 / 删除 / 停用到期的。
- 客户老板（`_boss_only`·只读）：本部署能不能建（客户机恒不能·如实说为什么）+ 挂在本企业名下的练习企业（邀请码给新员工注册）。
单企业部署（客户机）上新建一律 409 + 人话（演示企业没法和真实数据完全隔开）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import demo_enterprise as de

router = APIRouter()          # 老板（客户机也挂）
@router.get("/api/dashboard/demo-enterprises")
async def boss_demo_view(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    if not de.available():
        return {"available": False, "note": de.MSG["single"], "items": []}
    eid = user.get("enterprise_id")
    items = await de.list_all(parent_eid=int(eid)) if eid is not None else []
    for it in items:
        it.pop("created_by", None)
    return {"available": True, "items": items}
