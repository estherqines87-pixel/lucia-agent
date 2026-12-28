"""遗留补齐的两组只读接口（只老板）：

  GET /api/dashboard/health-beacon/preview   使用情况上报：每天报给服务方的就是这一份（与真正发出的同一个 collect + 白名单·C10-5）
  GET /api/dashboard/cred-acceptance         真凭证上线验收：各平台本机自检（只看本机配置与开关·不发任何对外消息、不连任何外部服务·C10-4）

挂法与 support_api 同款（main.py `app.router.routes.extend`）。顶层不 import 厂商 / 网关模块（客户镜像会剥掉它们）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from poc_pharma.dashboard_api import _boss_only

router = APIRouter()


@router.get("/api/dashboard/health-beacon/preview")
async def health_beacon_preview(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """老板在「使用情况上报」开关旁点「看看报了什么」：这一刻收集到的上报体（只有档位 / 是否 / 固定名单 / 功能代号）+ 中文名对照。
    关着也能看（如实标 enabled=false·关着时一份都不发）。只读、不发任何东西。"""
    from poc_pharma.shared import edition, health_beacon
    edition.require_commercial()   # 社区版不上报使用情况
    return await health_beacon.preview(user.get("enterprise_id"))


@router.get("/api/dashboard/cred-acceptance")
async def cred_acceptance(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """真凭证上线验收·本机自检（C10-4）：海外四通道 / LINE / Zalo / Slack / Teams / 钉钉 / 邮件 / 短信 / 六个发布平台 / 海外 Lark——
    每家配没配齐（只回缺的配置项名字）、开关、回调地址、最近收发记录、去哪点现有的连通自检、验收文档在哪。
    **只读本机**：不发任何对外消息、不连任何外部服务（平台与中央都不连）。支付六家与发布授权中转在中央 → 服务方后台 /api/vendor/cred-acceptance。"""
    from poc_pharma.shared import cred_acceptance as ca
    return await ca.report(user.get("enterprise_id"))
