"""一句话搜所有东西——界面接口。

  GET /api/dashboard/search/everything?q=…   本人能看到的资料 / 图片 / 录音 / 视频片段 / 素材库 / 以前的对话一起搜

认人只认登录会话（不收任何「替谁搜」的参数）；在职账号才行、厂商账号不行；每人每分钟 30 次。
检索全程本机、按各处原来的权限口径过滤、片段过价格红线文本侧出口——见 shared/unified_search.py。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from poc_pharma.dashboard_api import _rate_limit, current_user

router = APIRouter()

MSG = {
    "off": "全局搜索没有打开（老板可以在「功能开关」里打开）。",
    "vendor": "厂商账号不能用全局搜索。",
}


@router.get("/api/dashboard/search/everything")
async def search_everything(q: str = Query("", max_length=200),
                            user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import unified_search as us
    if str(user.get("role") or "") == "vendor" or user.get("enterprise_id") is None or user.get("user_id") is None:
        raise HTTPException(status_code=403, detail=MSG["vendor"])
    if not us.flag_on(user.get("enterprise_id")):
        raise HTTPException(status_code=403, detail=MSG["off"])
    await _rate_limit(f"usearch:{user.get('enterprise_id')}:{user.get('user_id')}", 30, "搜得太快了，请稍后再试。")
    res = await us.search_all(user, q)
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("unified_search", uid=user.get("user_id"), q_len=len(us.clean_query(q)), total=res.get("total"),
                     partial=res.get("partial"))
    except Exception:  # noqa: BLE001
        pass
    return res
