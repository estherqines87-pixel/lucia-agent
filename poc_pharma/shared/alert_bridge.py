"""Alertmanager → 飞书自定义机器人 告警桥。

Alertmanager 的 webhook JSON 飞书机器人吃不了，这里转成文本转发。
挂在 main 网关 POST /alert_bridge（公网可达），所以必须 token 鉴权：
- ALERT_BRIDGE_TOKEN 未配 = 403 默认关闭（公网网关纪律）
- FEISHU_ONCALL_WEBHOOK 未配 = 503（桥没有去处）
最坏滥用面 = 往 on-call 群发文本，不碰业务数据，无价格链路。
"""

from __future__ import annotations

import os
from typing import Any

_STATUS_ICON = {"firing": "🔥", "resolved": "✅"}


def format_alerts(payload: dict[str, Any]) -> str:
    """Alertmanager webhook payload → 飞书文本（一条消息汇总本批告警）。"""
    alerts = payload.get("alerts") or []
    if not alerts:
        return ""
    lines: list[str] = []
    for a in alerts[:10]:  # 单批封顶 10 条，防告警风暴刷屏
        status = a.get("status", "firing")
        icon = _STATUS_ICON.get(status, "⚠️")
        labels = a.get("labels") or {}
        ann = a.get("annotations") or {}
        name = labels.get("alertname", "unknown")
        sev = labels.get("severity", "")
        summary = ann.get("summary") or ann.get("description") or ""
        seg = f"{icon} [{status}] {name}"
        if sev:
            seg += f" ({sev})"
        if summary:
            seg += f"：{summary}"
        lines.append(seg)
    if len(alerts) > 10:
        lines.append(f"…另有 {len(alerts) - 10} 条同批告警省略")
    return "Lucia 告警\n" + "\n".join(lines)


async def forward_to_feishu(payload: dict[str, Any]) -> dict[str, Any]:
    """转发到飞书 on-call 群自定义机器人。返回 {sent: bool, ...}。"""
    hook = os.environ.get("FEISHU_ONCALL_WEBHOOK", "")
    text = format_alerts(payload)
    if not text:
        return {"sent": False, "reason": "no alerts in payload"}
    from poc_pharma.shared import ops_notify
    # 中央配了运维值守应用 → 先发进「运维告警」群（模块只在中央·客户机导入不到=原路逐字节照旧）
    ops = ops_notify._ops_bot()
    if ops is not None and ops.configured():
        try:
            if await ops.send(text):
                return {"sent": True, "via": "ops_bot"}
        except Exception:  # noqa: BLE001
            pass
    if not hook:
        # 中央没配自定义机器人网址 → 飞书应用私信 （只有配了 VENDOR_ONCALL_FEISHU_OPEN_ID 的中央会走通）
        if await ops_notify.dm_ceo(text):
            return {"sent": True, "via": "dm"}
        return {"sent": False, "reason": "FEISHU_ONCALL_WEBHOOK unset"}
    from poc_pharma.shared.http_client import get_client

    client = get_client()
    resp = await client.post(hook, json={"msg_type": "text", "content": {"text": text}})
    ok = resp.status_code == 200 and ops_notify._webhook_body_ok(resp)
    if not ok and await ops_notify.dm_ceo(text):
        return {"sent": True, "via": "dm", "feishu_status": resp.status_code}
    return {"sent": ok, "feishu_status": resp.status_code}
