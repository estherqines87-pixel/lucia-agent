"""部署形态判定 + 本机出片 / 素材本地优先的开关。

两种部署形态：
- **hosted**（服务端在我们这里）= 中央多租户栈（web.example.com 后端·多家企业共用一套库）：
  中央 `.env` 设 `FF_MULTI_TENANT=1` 且没钉 `INSTANCE_ENTERPRISE_ID` → `tenant.is_multi_tenant_sync()` 为真。
- **private**（私有化）= 客户机上的独立实例（install.sh 装·投射客户端·钉 INSTANCE_ENTERPRISE_ID）；
  开发机 / 自托管也按 private（不收算力费）。

**判定只看服务器自己的部署配置**（server-authoritative）：请求头、应用端上报、企业表里客户能改的任何字段都不参与。
客户机即使误设 FF_MULTI_TENANT=1，钉了 INSTANCE_ENTERPRISE_ID 也恒为单租户 = private（tenant 模块同一条规则）。

本模块只回答「是哪种形态 / 开关是什么」，不碰任何价格、价格红线、审批逻辑。
"""
from __future__ import annotations

import os

HOSTED = "hosted"
PRIVATE = "private"

# 派单策略（LOCAL_RENDER）：auto = hosted 应用端优先、private 只在必须时派（草稿里有只在员工电脑上的原片）
DISPATCH_MODES: tuple[str, ...] = ("auto", "desktop_first", "need_only", "off")
LOCAL_FIRST_FLAG = "FF_CONTENT_LOCAL_FIRST"


def mode() -> str:
    """hosted | private。纯服务器配置判定（同步·零 IO）。"""
    from poc_pharma.shared import tenant
    return HOSTED if tenant.is_multi_tenant_sync() else PRIVATE


def is_hosted() -> bool:
    """服务端在我们这里（中央多租户栈）——算力计费只在这里生效。"""
    return mode() == HOSTED


def dispatch_mode() -> str:
    """派单策略的生效值：desktop_first（应用端优先）| need_only（只在必须时派）| off（从不派）。
    env LOCAL_RENDER 空 / 非法 → auto；auto 按部署形态落到 desktop_first（hosted）或 need_only（private）。"""
    raw = (os.getenv("LOCAL_RENDER") or "auto").strip().lower()
    if raw not in DISPATCH_MODES:
        raw = "auto"
    if raw == "auto":
        return "desktop_first" if is_hosted() else "need_only"
    return raw


def local_first(eid: int | None) -> bool:
    """这家企业的新视频素材是否「本地优先」（原片留在员工电脑·服务器只存代理与截图）。

    企业覆盖层 / 全局 Redis / env 里显式设过 FF_CONTENT_LOCAL_FIRST → 以设定为准；都没设过 → hosted 默认开、private 默认关。
    （runtime_flags.is_on 只有在「哪里都没设过」时才用 default——所以这里传的 default 就是按部署形态的默认值。）"""
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid) if eid else None, LOCAL_FIRST_FLAG, default=is_hosted()))
    except Exception:  # noqa: BLE001 开关读不到：按部署形态默认
        return is_hosted()


def public() -> dict[str, object]:
    """给界面 / 系统页的摘要（不含任何价格与内部键名以外的东西）。"""
    return {"mode": mode(), "dispatch": dispatch_mode()}


__all__ = ["DISPATCH_MODES", "HOSTED", "LOCAL_FIRST_FLAG", "PRIVATE", "dispatch_mode", "is_hosted", "local_first",
           "mode", "public"]
