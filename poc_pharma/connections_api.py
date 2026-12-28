"""连接中心：所有对外连接一页看状态——聊天渠道 / 内容发布平台 / CRM / 进销存·财务软件 / 邮件 / 短信。

原来各家连接的状态散在不同页面（系统状态里的渠道与 CRM、内容中心的发布平台、渠道与数据里的导入 / 邮件 / 短信），
老板要一个个点进去才知道哪家断了、哪家快过期。这里**不新造任何判断**：逐个调各模块原有的状态接口函数（同一个登录用户·
权限照各接口原样），归一成同一个形状：
    {"group", "key", "name", "state": connected / attention / not_connected / coming_soon / off, "detail", "last_ok_at", "page"}
某一组读不到 → 这一组标「读不到」（read_error），别的组照常显示——绝不把读不到显示成「没连」。只老板（渠道 / CRM 接口本来就只老板）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from poc_pharma.dashboard_api import _boss_only

router = APIRouter()

STATES = ("connected", "attention", "not_connected", "coming_soon", "off")
GROUPS: tuple[tuple[str, str, str], ...] = (
    ("im", "聊天渠道", "系统状态"), ("publish", "内容发布平台", "内容中心"), ("crm", "CRM", "系统状态"),
    ("erp", "进销存 / 财务软件", "渠道与数据"), ("mail", "邮件与短信", "渠道与数据"),
)


def _row(group: str, key: str, name: str, state: str, detail: str = "", last_ok_at: Any = None) -> dict[str, Any]:
    page = next((g[2] for g in GROUPS if g[0] == group), "")
    return {"group": group, "key": key, "name": name, "state": state if state in STATES else "attention",
            "detail": str(detail or "")[:200], "last_ok_at": last_ok_at, "page": page}


async def _im(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma.channels import api as ch
    out = []
    for c in (await ch.channels_status(user=user)).get("channels") or []:
        st = str(c.get("state") or "")
        state = "not_connected" if st == "off" or not c.get("configured") else ("attention" if st == "error" else "connected")
        detail = c.get("reason") or ("；".join(c.get("warnings") or []) if state == "connected" else "")
        out.append(_row("im", str(c.get("key")), str(c.get("name") or c.get("key")), state, detail, c.get("last_ok_at")))
    return out


def _conn_state(available: bool, soon: bool, conn: dict[str, Any] | None) -> tuple[str, str]:
    if soon or not available:
        return "coming_soon", ""
    if not conn:
        return "not_connected", ""
    st = str(conn.get("status") or "")
    if st in ("needs_reauth", "expired", "error", "revoked"):
        return "attention", str(conn.get("error") or {"needs_reauth": "授权过期，需要重新授权", "expired": "授权过期，需要重新授权",
                                                       "revoked": "授权已被撤销"}.get(st, "最近同步出错"))
    return "connected", ""


async def _publish(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma.channels import publish_connect as pc
    out = []
    for p in (await pc.publish_options(user=user)).get("platforms") or []:
        state, why = _conn_state(bool(p.get("available")), bool(p.get("coming_soon")), p.get("connection"))
        out.append(_row("publish", str(p.get("key")), str(p.get("name") or p.get("key")), state,
                        why or (p.get("unavailable_reason") if state == "coming_soon" else ""),
                        (p.get("connection") or {}).get("connected_at")))
    return out


async def _crm(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma import crm_api
    out = []
    for p in (await crm_api.crm_connections(user=user)).get("providers") or []:
        conn = p.get("connection")
        state, why = _conn_state(bool(p.get("available")), bool(p.get("coming_soon")), conn)
        last = (conn or {}).get("data_as_of") or ((conn or {}).get("last_sync") or {}).get("at")
        out.append(_row("crm", str(p.get("key")), str(p.get("name") or p.get("key")), state,
                        why or (p.get("unavailable_reason") if state == "coming_soon" else ""), last))
    return out


async def _erp(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma import erp_api
    m = {"connected": "connected", "needs_reauth": "attention", "error": "attention", "not_connected": "not_connected",
         "coming_soon": "coming_soon"}
    out = []
    for it in (await erp_api.erp_api_status(user=user)).get("items") or []:
        state = m.get(str(it.get("state") or ""), "attention")
        asof = [k.get("as_of") for k in it.get("kinds") or [] if k.get("as_of")]
        detail = it.get("reason") if state in ("attention", "coming_soon") else ""
        if state == "attention" and not detail:
            detail = "授权过期，需要重新授权" if it.get("state") == "needs_reauth" else "最近同步出错"
        out.append(_row("erp", str(it.get("key")), str(it.get("name") or it.get("key")), state, detail,
                        max(asof) if asof else None))
    return out


async def _mail(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma.channels import email_api, sms_api
    out = []
    e = await email_api.email_status(user=user)
    e_state = "connected" if e.get("configured") else ("coming_soon" if not e.get("available", True) else "not_connected")
    out.append(_row("mail", "email", "邮件", e_state, e.get("unavailable_reason") if e_state == "coming_soon" else ""))
    s = await sms_api.sms_status(user=user)
    s_state = ("connected" if s.get("enabled") else "off") if s.get("configured") else "not_connected"
    out.append(_row("mail", "sms", "短信", s_state, "已配好但没打开" if s_state == "off" else ""))
    return out


_LOADERS = {"im": _im, "publish": _publish, "crm": _crm, "erp": _erp, "mail": _mail}


@router.get("/api/dashboard/connections/overview")
async def connections_overview(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    groups: list[dict[str, Any]] = []
    total = {s: 0 for s in STATES}
    for key, name, page in GROUPS:
        try:
            rows = await _LOADERS[key](user)
            err = ""
        except Exception as exc:  # noqa: BLE001 - 某一组读不到：这一组标出来，别的组照常（绝不当「没连」）
            print(f"[connections] {key} 读不到: {type(exc).__name__}")
            rows, err = [], "暂时读不到这一组的状态，请稍后刷新"
        for r in rows:
            total[r["state"]] += 1
        groups.append({"key": key, "name": name, "page": page, "items": rows, "read_error": err})
    return {"groups": groups, "total": total}
