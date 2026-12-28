"""功能（118–127·115）统一挂载点：main 只在这里拿路由与后台循环，各功能的逻辑在自己的模块里。

main.py 只有两处接线：启动时 `for coro in biz_extras.loops(): create_task(coro)`，挂路由时 `extend(biz_extras.routes())`。
"""
from __future__ import annotations

from typing import Any


def routes() -> list[Any]:
    from poc_pharma.agent_storefront_api import router as agent_storefront_router
    from poc_pharma.assistants_api import router as assistants_router
    from poc_pharma.bizview_conflicts_api import router as bizview_conflicts_router
    from poc_pharma.booking_api import router as booking_router
    from poc_pharma.face_meeting_api import router as face_meeting_router
    from poc_pharma.inquiry_api import router as inquiry_router
    from poc_pharma.meeting_issues_api import router as meeting_issues_router
    from poc_pharma.mini_apps_api import router as mini_apps_router
    from poc_pharma.prospects_api import router as prospects_router
    from poc_pharma.triggers_api import router as triggers_router
    out: list[Any] = []
    for r in (assistants_router, face_meeting_router, inquiry_router, triggers_router, mini_apps_router,
              meeting_issues_router, booking_router, prospects_router,
              agent_storefront_router,   # C7 AI 买家前台·老板设置（对外接口挂在对外客服服务上）
              bizview_conflicts_router):   # 业务全景·信息不一致
        out.extend(r.routes)
    return out


def loops() -> list[Any]:
    """后台循环（协程对象）。各循环自己判开关、自己吞错，绝不拖垮 main。"""
    from poc_pharma.shared import (
        auto_triggers,
        bizview_conflicts,
        booking,
        face_meeting,
        inquiry_router,
    )
    return [face_meeting.loop(), inquiry_router.loop(), auto_triggers.loop(), booking.loop(),
            bizview_conflicts.loop()]   # 信息不一致巡看 / 提醒 / 周报（bizview 不在时空转）
