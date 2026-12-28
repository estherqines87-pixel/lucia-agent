"""Argus（安全值守）能执行的动作：紧急锁定 / 解除锁定 / 定点下线 / 个人信息到期删除。

全部只老板。页面按钮与 Argus 问答都只「出确认卡」（sys_actions_api.propose_card）——真执行走现有的
`/api/dashboard/sys-actions/{id}/confirm`（只认发起人·老板·再验身·只执行一次·10 分钟过期）。
飞书里老板私聊发起的锁定 / 定点下线：一次性确认链接落到本模块的 /api/argus/confirm/{cid}（GET 只展示、POST 才执行）。
"""
from __future__ import annotations

import html
import json
import time
from typing import Any

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import lockdown

router = APIRouter()

ACTIONS = ("lock", "unlock", "kick", "purge")
PURGE_KINDS = {"resume": "没录用候选人的简历", "staff": "离职（停用）员工的资料", "chat": "超过保存期的聊天记录"}
ROLE_CN = {"boss": "老板", "manager": "经理", "sales": "销售", "ops": "运营", "default": "只读", "vendor": "服务方"}


class ArgusProposeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str = Field(default="", max_length=16)
    params: dict[str, Any] = Field(default_factory=dict)


async def _purge_count(eid: Any, kind: str) -> int | None:
    try:
        from poc_pharma.shared import argus_retention
        fn = getattr(argus_retention, "summary", None)
        if fn is None:
            return None
        s = await fn(eid)
        v = (s or {}).get(kind) if isinstance(s, dict) else None
        if isinstance(v, dict):
            return int(v.get("count") or 0)
        return int(v) if isinstance(v, int) else None
    except Exception:  # noqa: BLE001
        return None


AGENT_ACTIONS = ("lock", "kick")     # Argus 问答能提议的（解锁 / 删除只能从页面按钮发起）


async def propose(user: dict[str, Any], action: str, params: dict[str, Any] | None = None, *,
                  source: str = "page") -> dict[str, Any]:
    """建确认卡 → {"card": {...}}；参数不对 / 没必要 → {"error": 人话}。页面按钮（source=page）与 Argus 问答（source=agent）共用。
    问答提议不了解锁和删除——那两样只能老板在「安全值守」页上自己点按钮发起。"""
    from poc_pharma import sys_actions_api as sa
    p = dict(params or {})
    if str(user.get("role") or "") != "boss":
        return {"error": "这个只有老板能做。"}
    if action not in ACTIONS:
        return {"error": "不认识这个操作。"}
    if source != "page" and action not in AGENT_ACTIONS:
        return {"error": "解除锁定和删除个人信息只能在「安全值守」页上点按钮发起。"}
    st = await lockdown.state(user.get("enterprise_id"))
    if action == "lock":
        if st.get("on"):
            return {"error": "系统已经在紧急锁定中了。"}
        sa_action, params2 = "argus_lock", {"reason": str(p.get("reason") or "")[:100]}
        title = "紧急锁定整个系统"
        lines = ["对外客服（网页客服、海外公开通道）马上暂停", "除老板以外所有人立即退出登录，锁定期间登不进来",
                 "其他老板账号和你其他设备上的登录也会退出（防老板账号被盗），只保留你现在这台设备",
                 "内容中心自动发布、定时群里冒泡与长期目标续跑暂停（解锁后自动继续）",
                 "数据导出暂停（整库导出、订单明细、价目表、研究报告、价格变更表·老板也一样）；安全值守的体检报告与数据去向表照常可下载",
                 "员工在飞书、企业微信里找 AI 同事会收到「系统已临时锁定，请联系老板」",
                 "解锁只能在「安全值守」页操作，还要再验证一次身份"]
    elif action == "unlock":
        if not st.get("on"):
            return {"error": "系统现在没有锁定。"}
        sa_action, params2 = "argus_unlock", {}
        title = "解除紧急锁定"
        lines = ["对外客服、员工登录、自动发布与数据导出恢复", "员工需要重新登录",
                 "只能在这里解锁（飞书里不能解），确认前要再验证一次身份"]
    elif action == "kick":
        t = await lockdown.find_target(user, target_uid=p.get("target_uid"), device_id=str(p.get("device_id") or ""))
        if t.get("error"):
            return {"error": str(t["error"])}
        sa_action = "argus_kick"
        params2 = {"target_uid": t["uid"]} if t["kind"] == "person" else {"device_id": t["device_hash"][:16]}
        title = lockdown.describe("kick", t)
        lines = ([f"{'账号' if t['role'] == 'boss' else '员工'}：{t['name']}（{ROLE_CN.get(t['role'], t['role'])}）",
                  "他在所有设备上的登录立即退出",
                  "他可以重新登录；如果怀疑密码泄露，请让他改密码或在「员工与权限」里停用"]
                 if t["kind"] == "person" else
                 [f"设备：{t['label']}" + (f"（{t['platform']}）" if t.get("platform") else ""),
                  f"账号：{t['name']}", "这台设备上的登录立即退出，并移出受信任设备", "建议随后修改密码"])
    else:
        kind = str(p.get("kind") or "")
        if kind not in PURGE_KINDS:
            return {"error": "要删哪一类？没录用候选人的简历 / 离职员工的资料 / 超过保存期的聊天记录。"}
        n = await _purge_count(user.get("enterprise_id"), kind)
        if n == 0:
            return {"error": f"现在没有到期的{PURGE_KINDS[kind]}。"}
        sa_action, params2 = "argus_purge", {"kind": kind}
        title = f"删除到期的{PURGE_KINDS[kind]}"
        lines = ([f"共 {n} 条到期" if n is not None else "按保存期限到期的全部删除"]
                 + ["删除或去掉个人信息后不能恢复", "删除前后都会记进审计（只记类别与条数）"])
    try:
        card = await sa.propose_card(user, sa_action, params2, title, lines)
    except PermissionError:
        return {"error": "这个只有老板能做。"}
    return {"card": card}


@router.get("/api/argus/lock")
async def argus_lock_state(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    st = await lockdown.state(user.get("enterprise_id"))
    return {"locked": bool(st.get("on")), "since": st.get("since"), "by": st.get("by_name") or "",
            "channel": st.get("channel") or ""}


@router.post("/api/argus/actions/propose")
async def argus_propose(body: ArgusProposeBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    res = await propose(user, body.action, body.params, source="page")
    if res.get("error"):
        raise HTTPException(status_code=400, detail=res["error"])
    return res


# ── 本企业的人 / 设备 / 会话（只读·给「定点下线」挑对象）───────────────────────────
async def _live_sessions(uid: int) -> list[dict[str, Any]]:
    """只读数活着的会话（不清理台账·令牌绝不出本函数）。"""
    from poc_pharma.shared import account_security, webauth
    r = await account_security._redis()
    h = await r.hgetall(f"qk_usess:{uid}") or {}
    mn_raw = await r.get(f"qk_sess_min:{uid}")
    try:
        mn = float(mn_raw) if mn_raw else 0.0
    except (TypeError, ValueError):
        mn = 0.0
    out = []
    for _sid, raw in h.items():
        try:
            d = json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        tok = str(d.get("tok") or "")
        if not tok or float(d.get("created") or 0) < mn or not await r.exists(f"{webauth._SESS_PREFIX}{tok}"):
            continue
        out.append({"dh": str(d.get("dh") or ""), "last": float(d.get("last") or 0)})
    return out


@router.get("/api/argus/devices")
async def argus_devices(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.db import db_client
    from poc_pharma.shared import account_security
    me = int(user.get("user_id") or -1)
    cur_dh = str(user.get("dh") or "")
    members = await lockdown._members(user.get("enterprise_id"))
    ids = [int(m["user_id"]) for m in members if m.get("user_id") is not None]
    devs: dict[int, list[dict[str, Any]]] = {}
    if ids:
        try:
            async with db_client.get_connection() as conn:
                await account_security.ensure_tables(conn)
                rows = await conn.fetch(
                    "SELECT user_id, device_hash, client, label, platform, trusted, last_seen_at FROM user_devices "
                    "WHERE user_id = ANY($1::int[]) ORDER BY last_seen_at DESC", ids)
            for r in rows:
                devs.setdefault(int(r["user_id"]), []).append(dict(r))
        except Exception:  # noqa: BLE001
            devs = {}
    out = []
    for m in members:
        uid = int(m["user_id"])
        role = str(m.get("role") or "")
        vendor_row = role == "vendor"
        try:
            live = await _live_sessions(uid)
        except Exception:  # noqa: BLE001
            live = []
        dl = []
        for d in devs.get(uid, [])[:20]:
            dh = str(d.get("device_hash") or "")
            current = bool(cur_dh) and uid == me and dh == cur_dh
            last_seen: Any = d.get("last_seen_at")
            dl.append({"id": account_security.public_id(dh), "label": d.get("label") or "未知设备",
                       "platform": d.get("platform") or "", "client": d.get("client") or "browser",
                       "trusted": bool(d.get("trusted")), "current": current,
                       "last_seen": last_seen.isoformat() if hasattr(last_seen, "isoformat") else None,
                       "sessions": sum(1 for s in live if s["dh"] == dh),
                       "removable": role != "vendor" and not current})
        out.append({"user_id": uid, "name": m.get("name") or m.get("account") or f"#{uid}",
                    "role": role, "role_cn": ROLE_CN.get(role, role), "status": m.get("status") or "active",
                    "me": uid == me,
                    "kickable": not vendor_row and uid != me and str(m.get("status") or "active") == "active",
                    "sessions": len(live), "last_active": max((s["last"] for s in live), default=None),
                    "devices": dl})
    return {"members": out, "locked": await lockdown.is_locked(user.get("enterprise_id"))}


# ── 飞书一次性确认链接（无会话·链接密钥即凭证·只存哈希·一次有效·按浏览器语言出中 / 英 / 马）──────────────
_PAGE = """<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>{title}</title>
<style>body{{margin:0;background:#f6f5f9;font:15px/1.6 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#18171d}}
.c{{max-width:420px;margin:12vh auto;background:#fff;border:1px solid #ebe9f1;border-radius:16px;padding:28px}}
h1{{font-size:18px;margin:0 0 12px}}p{{color:#55535f;margin:6px 0}}.row{{display:flex;gap:10px;margin-top:20px}}
button{{flex:1;height:40px;border-radius:10px;font-size:15px;cursor:pointer;background:#6d28d9;color:#fff;border:0}}</style>
</head><body><div class="c">{body}</div></body></html>"""


def _txt(lang: str) -> dict[str, str]:
    return lockdown.CONFIRM_PAGE_TEXT.get(lang) or lockdown.CONFIRM_PAGE_TEXT["zh"]


def _page(body: str, lang: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(body=body, lang=html.escape(lang), title=html.escape(_txt(lang)["title"])),
                        status_code=status,
                        headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})


def _gone(lang: str) -> HTMLResponse:
    tx = _txt(lang)
    return _page(f"<h1>{html.escape(tx['gone_h'])}</h1><p>{html.escape(tx['gone'])}</p>", lang, 410)


@router.get("/api/argus/confirm/{cid}", response_class=HTMLResponse)
async def argus_confirm_page(cid: str, k: str = Query(default="", max_length=100),
                             accept_language: str = Header(default="", max_length=200)) -> HTMLResponse:
    """只展示（GET 不改状态——防飞书链接预览抓取误执行）。"""
    lang = lockdown.page_lang(accept_language if isinstance(accept_language, str) else "")
    tx = _txt(lang)
    info = await lockdown.peek_link(cid[:40], k)
    if not info:
        return _gone(lang)
    what = lockdown.what_text(info, lang)
    return _page(
        f"<h1>{html.escape(tx['confirm_h'])}</h1><p>{html.escape(tx['confirm_q'].format(what=what))}</p>"
        f"<p>{html.escape(tx['time'].format(t=info['time']))}</p>"
        f"<form method=\"post\" action=\"/api/argus/confirm/{html.escape(cid[:40])}\">"
        f"<input type=\"hidden\" name=\"k\" value=\"{html.escape(k)}\"><div class=\"row\">"
        f"<button name=\"action\" value=\"confirm\">{html.escape(tx['btn'])}</button></div></form>"
        f"<p>{html.escape(tx['ignore'])}</p>", lang)


@router.post("/api/argus/confirm/{cid}", response_class=HTMLResponse)
async def argus_confirm_submit(cid: str, k: str = Form(default="", max_length=100),
                               action: str = Form(default="", max_length=10),
                               accept_language: str = Header(default="", max_length=200)) -> HTMLResponse:
    lang = lockdown.page_lang(accept_language if isinstance(accept_language, str) else "")
    tx = _txt(lang)
    if action != "confirm":
        return _page(f"<h1>{html.escape(tx['cancel_h'])}</h1><p>{html.escape(tx['cancel'])}</p>", lang)
    info = await lockdown.peek_link(cid[:40], k)      # 执行前取「要做什么」（回执为空时兜底用）
    res = await lockdown.confirm_link(cid[:40], k, lang=lang)
    if res is None:
        return _gone(lang)
    # 原来英 / 马页面不看执行结果一律写成「Done: …」——失败也说成已执行。现在回执按页面语言由执行那一步直接给出；成了 → 「已
    # 执行」+ 回执，没成 → 「没有执行」+ 原因（三语）。
    ok = bool(res.get("ok"))
    msg = str(res.get("message") or "")
    if ok and not msg and info:
        msg = tx["done_body"].format(what=lockdown.what_text(info, lang))
    head = tx["done_h"] if ok else tx["fail_h"]
    return _page(f"<h1>{html.escape(head)}</h1><p>{html.escape(msg)}</p>"
                 f"<p>{html.escape(tx['done_time'].format(t=_now_hm()))}</p>", lang)


def _now_hm() -> str:
    """回执时间按应用时区（shared/clock·与发起时间同一个时钟），不用容器本地时区。"""
    try:
        from poc_pharma.shared import clock
        return clock.now_local().strftime("%H:%M")
    except Exception:  # noqa: BLE001
        return time.strftime("%H:%M", time.gmtime())


__all__ = ["ArgusProposeBody", "propose", "router"]
