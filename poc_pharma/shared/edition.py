"""版本判定：这一份是社区版还是商业版——全系统只问这里。

社区版 = 源码里有 `poc_pharma/_community.py`；不看环境变量、数据库、缓存库或请求内容。
社区版的口径：注册的第一个账号即老板、企业即开通；不收积分（用量照记）；没有远程停用 / 许可；不向服务方任何地址发请求。
调用一律写 `edition.is_community()`（别把函数 import 出去，单测要能替换）。
"""
from __future__ import annotations

import importlib
import sys
from typing import Any

COMMUNITY = "community"
MARKER = "poc_pharma._community"

MSG_NOT_IN_COMMUNITY = "社区版没有这项"
# 平台授权（海外渠道一键开通 / 自动发布 / CRM / 进销存授权）：商业版由服务方的开发者应用统一授权，社区版没有这个中转
MSG_OWN_APP = "社区版需要你自己在该平台注册开发者应用，授权连接这一步还没有做好"
MSG_OWN_APP_MANUAL = "社区版需要你自己在该平台注册开发者应用，请用手动填写把应用凭证填进来"

_present: bool | None = None


def _compiled() -> bool:
    f = str(getattr(sys.modules.get(__name__), "__file__", "") or "")
    return not f.endswith((".py", ".pyc"))


def _detect() -> bool:
    if _compiled():
        return False
    try:
        importlib.import_module(MARKER)
    except ImportError:
        return False
    return True


def is_community() -> bool:
    """是不是社区版（进程内只判一次）。"""
    global _present
    if _present is None:
        _present = _detect()
    return _present


def name() -> str | None:
    """给接口用：社区版回 "community"，商业版回 None（调用方据此不带这个键）。"""
    return COMMUNITY if is_community() else None


def require_commercial() -> None:
    """接口依赖：充值 / 开票 / 工单 / 兑换码这类只有商业版才有的接口，社区版一律回「社区版没有这项」。商业版什么都不做。"""
    if is_community():
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail=MSG_NOT_IN_COMMUNITY)


def own_app_or(msg: str, *, manual: bool = False) -> str:
    """「没连服务商中心」这类提示：社区版换成「需要自己的开发者应用」；商业版原句不动。"""
    if not is_community():
        return msg
    return MSG_OWN_APP_MANUAL if manual else MSG_OWN_APP


__all__: list[Any] = ["COMMUNITY", "MARKER", "MSG_NOT_IN_COMMUNITY", "MSG_OWN_APP", "MSG_OWN_APP_MANUAL",
                      "is_community", "name", "own_app_or", "require_commercial"]
