"""个人资料 + 账户安全 API（同日追加账户/设备与会话/动态头像）。

挂法与 price_api 同款（main.py `app.router.routes.extend`）；鉴权复用 dashboard_api.current_user。
**全部端点只作用于「当前登录的本人」**（user_id 一律取自会话，请求体里没有任何「改谁」的字段）——
员工能改自己的资料，改不了别人的；老板也一样（老板管员工走「员工管理」，不走这里）。

模块分工：shared/user_profile（资料/头像/个人指令注入）· shared/avatar_media（头像转码）·
shared/account_security（会话/设备/受信任设备/新设备提醒）· shared/account_lifecycle（删除账户）。
"""
from __future__ import annotations

import html
import json
from typing import Any

from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import current_user
from poc_pharma.shared import (
    account_lifecycle,
    account_security,
    avatar_media,
    backup_status,
    second_factor,
    stepup,
    user_profile,
)

router = APIRouter()
# 高危操作再验身（shared/stepup）：删除账户申请 / 移出受信任设备 / 全员安全策略开关 走这个
_guarded = stepup.guarded(current_user)


# ── 请求体 ───────────────────────────────────────────────────────────────
class ProfileUpdateBody(BaseModel):
    """任意子集；没给/给 null 的字段不动。长度在端点里按人话校验（不靠 422）。"""
    model_config = ConfigDict(extra="ignore")
    display_name: str | None = None
    preferred_name: str | None = None
    job_role: str | None = None
    personal_instructions: str | None = None


class AvatarPresetBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    preset: str = Field(default="", max_length=60)


class SessionRevokeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sid: str = Field(default="", max_length=40)


class DeviceRemoveBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str | int = Field(default="", union_mode="left_to_right")   # 前端可能传数字/字符串，统一 str() 再校验


class ToggleBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    on: bool = False


class LoginDecideBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str | int = Field(default="", union_mode="left_to_right")
    approve: bool = False


class DeletionRequestBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    confirm_account: str = Field(default="", max_length=120)


class TwoFaCodeBody(BaseModel):
    """二次验证：验证器 6 位码或恢复码（XXXX-XXXX）。"""
    model_config = ConfigDict(extra="ignore")
    code: str = Field(default="", max_length=40)


# ── 工具 ─────────────────────────────────────────────────────────────────
def _uid(user: dict[str, Any]) -> int:
    uid = user.get("user_id")
    if user.get("legacy") or uid is None:
        raise HTTPException(status_code=400, detail="请使用个人账号登录后再操作")
    try:
        return int(uid)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="请使用个人账号登录后再操作") from None


def _eid(user: dict[str, Any]) -> int | None:
    v = user.get("enterprise_id")
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _tok(x_session_token: str | None, session: str | None) -> str:
    return str(x_session_token or session or "")


# ── 个人资料 ─────────────────────────────────────────────────────────────
@router.get("/api/dashboard/me/profile")
async def me_profile(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    uid = _uid(user)
    row = await user_profile.get_row(uid)
    if not row:
        raise HTTPException(status_code=404, detail="账号不存在")
    return user_profile.view(row)


@router.put("/api/dashboard/me/profile")
async def me_profile_update(body: ProfileUpdateBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    uid = _uid(user)
    try:
        return await user_profile.update_profile(uid, body.model_dump())
    except user_profile.ProfileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/api/dashboard/me/avatar")
async def me_avatar_upload(file: UploadFile = File(...), user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    uid = _uid(user)
    data = await file.read(avatar_media.MAX_UPLOAD_BYTES + 1)
    scan: dict[str, Any] | None = None
    if 0 < len(data) <= avatar_media.MAX_UPLOAD_BYTES:
        # 转码之前先查毒（与其它上传入口同一口径）——拦下 → 422 + 那句话，不转码不保存；空文件 / 超大的照原样交给转码那一步报错
        # （不记查毒记录）
        from poc_pharma.dashboard_api import _scan_or_422
        scan = await _scan_or_422(str(file.filename or "avatar"), data, "avatar", user)
    try:
        av = await avatar_media.process_async(data)
    except avatar_media.AvatarError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    out: dict[str, Any] = {"ok": True, "avatar": await user_profile.set_avatar_upload(uid, _eid(user), av)}
    if scan is not None:
        out["scan"] = scan
    return out


@router.post("/api/dashboard/me/avatar/preset")
async def me_avatar_preset(body: AvatarPresetBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    uid = _uid(user)
    try:
        return {"ok": True, "avatar": await user_profile.set_avatar_preset(uid, body.preset.strip().lower())}
    except user_profile.ProfileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.delete("/api/dashboard/me/avatar")
async def me_avatar_delete(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    await user_profile.clear_avatar(_uid(user))
    return {"ok": True}


@router.get("/api/dashboard/avatars/{user_id}")
async def avatar_image(user_id: int, still: int = Query(default=0), v: str = Query(default="", max_length=40),
                       user: dict[str, Any] = Depends(current_user)) -> Response:
    """头像图片：只给同企业登录用户（跨企业/查不到一律 404·不区分「不存在」与「无权」）。"""
    got = await user_profile.read_avatar(int(user_id), _eid(user), still=bool(still),
                                         requester_uid=user.get("user_id"))
    if not got:
        raise HTTPException(status_code=404, detail="没有头像")
    data, mime, ver = got
    return Response(content=data, media_type=mime if mime in ("image/webp", "image/png") else "image/webp",
                    headers={"Cache-Control": "private, max-age=86400", "ETag": f'"{ver}"',
                             "X-Content-Type-Options": "nosniff",
                             "Content-Security-Policy": "default-src 'none'; sandbox"})


# ── 账户安全 ─────────────────────────────────────────────────────────────
@router.get("/api/dashboard/me/security")
async def me_security(user: dict[str, Any] = Depends(current_user),
                      x_session_token: str | None = Header(default=None),
                      session: str | None = Cookie(default=None)) -> dict[str, Any]:
    uid = _uid(user)
    eid = _eid(user)
    dh = str(user.get("dh") or "")
    sessions = await account_security.list_sessions(uid, _tok(x_session_token, session))
    apps, trusted = await account_security.list_devices(uid, dh)
    bind = await account_security.bindings(uid)
    from poc_pharma.shared.clock import tz
    return {
        "enterprise_id": eid,
        "require_trusted": await account_security.personal_required(uid),
        "enterprise_forced": account_security.enterprise_forced(eid),
        "can_force": user.get("role") == "boss",
        "bindings": {"feishu": bind["feishu"], "wecom": bind["wecom"]},
        "current_sid": next((s["sid"] for s in sessions if s.get("current")), ""),
        "sessions": sessions,
        "apps": apps,
        "trusted": trusted,
        "pending_logins": await account_security.pending_challenges(uid),
        "notices": await account_security.list_notices(uid),
        "deletion": await account_lifecycle.pending_request(user),
        "delete_allowed": not account_lifecycle.delete_block_reason(user),
        "delete_block_reason": account_lifecycle.delete_block_reason(user),
        "tz": str(getattr(tz(), "key", "") or "UTC+8"),
        # 客户机每日备份的结果（只给老板·没有记录 = null·界面按提示码查三语词典）
        "backup": await backup_status.for_panel(str(user.get("role") or "")),
        # 二次验证（开没开 / 策略是否强制 / 本人是否须先去开 / 老板能否为全员要求）
        "twofa": await second_factor.panel(user),
    }


# ── 二次验证（TOTP·老板/经理）────────────────────────────────────
@router.get("/api/dashboard/me/2fa")
async def me_twofa(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    _uid(user)
    return await second_factor.panel(user)


@router.post("/api/dashboard/me/2fa/setup")
async def me_twofa_setup(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """开始设置：服务端生成密钥（加密落库·待确认）→ 返回手动输入密钥 + otpauth 链接。没配加密钥匙拒开（409）。"""
    uid = _uid(user)
    try:
        r = await second_factor.begin_setup(uid, _eid(user), str(user.get("account") or ""),
                                            role=str(user.get("role") or ""))
    except second_factor.SetupError as exc:
        code = 403 if exc.message == second_factor.MSG_ROLE else 409
        raise HTTPException(status_code=code, detail=exc.message) from None
    return {"ok": True, **r}


@router.post("/api/dashboard/me/2fa/enable")
async def me_twofa_enable(body: TwoFaCodeBody, user: dict[str, Any] = Depends(current_user),
                          x_session_token: str | None = Header(default=None),
                          session: str | None = Cookie(default=None)) -> dict[str, Any]:
    """输入一次验证码确认 → 生效，恢复码只在这里返回一次。顺手解除本会话的「须先去开启」标记并记为已验身。"""
    uid = _uid(user)
    try:
        codes = await second_factor.confirm_setup(uid, _eid(user), body.code)
    except second_factor.LockedError as exc:
        raise HTTPException(status_code=429, detail=exc.message) from None
    except second_factor.SetupError as exc:
        raise HTTPException(status_code=409, detail=exc.message) from None
    except second_factor.SecondFactorError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from None
    import time as _time

    from poc_pharma.shared import webauth
    try:
        await webauth.update_session(_tok(x_session_token, session), tfa_setup=None, reauth_at=_time.time())
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "enabled": True, "recovery_codes": codes}


@router.post("/api/dashboard/me/2fa/disable")
async def me_twofa_disable(body: TwoFaCodeBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """关闭要再验一次码。策略强制时本人关掉后，下次登录又会被要求开启（策略由老板管）。"""
    uid = _uid(user)
    try:
        await second_factor.disable(uid, _eid(user), body.code)
    except second_factor.LockedError as exc:
        raise HTTPException(status_code=429, detail=exc.message) from None
    except second_factor.SetupError as exc:
        raise HTTPException(status_code=409, detail=exc.message) from None
    except second_factor.SecondFactorError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from None
    return {"ok": True, "enabled": False}


@router.put("/api/dashboard/me/security/require-2fa")
async def me_require_twofa(body: ToggleBody, user: dict[str, Any] = Depends(_guarded)) -> dict[str, Any]:
    """老板要求管理人员（老板/经理）开启二次验证（FF_REQUIRE_2FA_BOSS·多租户写本企业覆盖层·单租户写全局键·
    同 enterprise-trusted 口径）。老板自己得先开了才能要求别人（否则开完下次登录把自己锁在设置页）。"""
    if user.get("role") != "boss":
        raise HTTPException(status_code=403, detail="只有管理员可以为全体成员设置")
    uid = _uid(user)
    from poc_pharma.shared import runtime_flags
    from poc_pharma.shared import tenant as _tenant
    eid = None
    if await _tenant.is_multi_tenant():
        eid = _eid(user)
        if eid is None:
            raise HTTPException(status_code=403, detail="当前账号未绑定企业，无法调整")
    if body.on and not await second_factor.is_enabled(uid):
        raise HTTPException(status_code=409, detail=second_factor.MSG_FORCE_SELF_FIRST)
    r = await runtime_flags.set_flag(second_factor.FLAG, bool(body.on), eid=eid, by=str(user.get("account", "")))
    if "error" in r:
        raise HTTPException(status_code=400, detail=str(r["error"]))
    return {"ok": True, "enforced": second_factor.enforced(_eid(user))}


@router.get("/api/dashboard/me/security/pending")
async def me_security_pending(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    uid = _uid(user)
    return {"pending_logins": await account_security.pending_challenges(uid),
            "notices": await account_security.list_notices(uid, unread_only=True)}


@router.post("/api/dashboard/me/security/notices/read")
async def me_security_notices_read(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    await account_security.mark_notices_read(_uid(user))
    return {"ok": True}


@router.post("/api/dashboard/me/sessions/revoke")
async def me_session_revoke(body: SessionRevokeBody, user: dict[str, Any] = Depends(current_user),
                            x_session_token: str | None = Header(default=None),
                            session: str | None = Cookie(default=None)) -> dict[str, Any]:
    uid = _uid(user)
    tok = _tok(x_session_token, session)
    cur = bool(tok) and account_security.sid_of(tok) == body.sid
    ok = await account_security.revoke_one(uid, body.sid)
    if not ok:
        raise HTTPException(status_code=404, detail="该会话已退出或不存在")
    return {"ok": True, "current": cur}


@router.post("/api/dashboard/me/sessions/revoke-all")
async def me_session_revoke_all(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    n = await account_security.revoke_all(_uid(user))
    return {"ok": True, "revoked": n}


@router.post("/api/dashboard/me/trusted-devices/remove")
async def me_trusted_remove(body: DeviceRemoveBody, user: dict[str, Any] = Depends(_guarded)) -> dict[str, Any]:
    if not await account_security.remove_trusted(_uid(user), str(body.id)[:40]):
        raise HTTPException(status_code=404, detail="没有找到这台设备")
    return {"ok": True}


@router.put("/api/dashboard/me/security/trusted-required")
async def me_trusted_required(body: ToggleBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """本人开关。开启时把**当前这台设备**记为受信任（否则开完自己就成了新设备）。

    **关闭**＝拆掉一道登录防线（偷到密码的人就能在新设备上直接进），要先再验身；打开只加保护，不拦。"""
    uid = _uid(user)
    if not body.on:
        await stepup.require_recent(user)
    warning = ""
    if body.on:
        dh = str(user.get("dh") or "")
        if not dh:
            raise HTTPException(status_code=409, detail="请退出后重新登录一次，再开启此功能")
        await account_security.mark_trusted(uid, _eid(user), dh)
        bind = await account_security.bindings(uid)
        if not (bind["feishu"] or bind["wecom"]):
            warning = "建议先绑定飞书或企业微信，以便在新设备上确认登录"
    await account_security.set_personal_required(uid, body.on)
    out: dict[str, Any] = {"ok": True, "require_trusted": bool(body.on)}
    if warning:
        out["warning"] = warning
    return out


@router.put("/api/dashboard/me/security/enterprise-trusted")
async def me_enterprise_trusted(body: ToggleBody, user: dict[str, Any] = Depends(_guarded)) -> dict[str, Any]:
    """老板为全体成员开启/关闭（FF_TRUSTED_DEVICES·多租户写本企业覆盖层·单租户写全局键·同 /flags 口径）。"""
    if user.get("role") != "boss":
        raise HTTPException(status_code=403, detail="只有管理员可以为全体成员设置")
    from poc_pharma.shared import runtime_flags
    from poc_pharma.shared import tenant as _tenant
    eid = None
    if await _tenant.is_multi_tenant():
        eid = _eid(user)
        if eid is None:
            raise HTTPException(status_code=403, detail="当前账号未绑定企业，无法调整")
    if body.on:   # 老板自己这台先记为受信任，免得开完把自己锁在门外
        dh = str(user.get("dh") or "")
        if dh and user.get("user_id") is not None:
            await account_security.mark_trusted(int(user["user_id"]), _eid(user), dh)
    r = await runtime_flags.set_flag("FF_TRUSTED_DEVICES", bool(body.on), eid=eid,
                                     by=str(user.get("account", "")))
    if "error" in r:
        raise HTTPException(status_code=400, detail=str(r["error"]))
    return {"ok": True, "enterprise_forced": account_security.enterprise_forced(_eid(user))}


@router.post("/api/dashboard/me/login-requests/decide")
async def me_login_decide(body: LoginDecideBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    uid = _uid(user)
    res = await account_security.decide_challenge(uid, str(body.id)[:40], body.approve, str(user.get("dh") or ""))
    if res == "untrusted":
        raise HTTPException(status_code=403, detail="请在受信任的设备上操作")
    if res != "ok":
        raise HTTPException(status_code=404, detail="这条登录请求已处理或已过期")
    return {"ok": True}


@router.post("/api/dashboard/me/deletion-request")
async def me_deletion_request(body: DeletionRequestBody, user: dict[str, Any] = Depends(_guarded)) -> dict[str, Any]:
    try:
        ticket = await account_lifecycle.request_deletion(user, body.confirm_account)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "ticket": ticket}


@router.post("/api/dashboard/me/deletion-request/cancel")
async def me_deletion_cancel(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    _uid(user)
    if not await account_lifecycle.cancel_request(user):
        raise HTTPException(status_code=404, detail="没有待处理的删除申请")
    return {"ok": True}


@router.get("/api/dashboard/me/export")
async def me_export(user: dict[str, Any] = Depends(current_user)) -> Response:
    """导出本人数据（个人资料含个人指令、设备、会话、安全提示、聊天记录云同步快照、同事记住的你的相处习惯）。"""
    from poc_pharma.shared import lockdown
    if await lockdown.is_locked(user.get("enterprise_id")):   # Argus 紧急锁定：导出暂停
        raise HTTPException(status_code=423, detail=lockdown.EXPORT_PAUSED)
    uid = _uid(user)
    row = await user_profile.get_row(uid) or {}
    prof = user_profile.view(row) if row else {}
    prof.pop("limits", None)
    prof.pop("job_roles", None)
    apps, trusted = await account_security.list_devices(uid)
    convs = None
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            convs = await conn.fetchval("SELECT data FROM user_conversations WHERE user_id=$1", uid)
    except Exception:  # noqa: BLE001 - 没同步过/表不存在
        convs = None
    habits: list[dict[str, Any]] = []
    try:   # 同事记住的「你」的相处习惯（个人级）
        from poc_pharma.dashboard_api import _auto_mem_eid
        from poc_pharma.shared import auto_memory, colleague_habits
        habits = await colleague_habits.list_mine(await _auto_mem_eid(user), await auto_memory.owner_keys_for_user(user))
    except Exception:  # noqa: BLE001
        habits = []
    doc = {
        "profile": prof,
        "colleague_habits": habits,
        "job_role_label": user_profile.JOB_ROLE_CN.get(str(prof.get("job_role") or ""), ""),
        "devices": {"apps": apps, "trusted": trusted},
        "sessions": [{k: v for k, v in s.items() if k != "sid"}
                     for s in await account_security.list_sessions(uid)],
        "security_notices": await account_security.list_notices(uid),
        "conversations_snapshot": json.loads(convs) if isinstance(convs, str) and convs.startswith(("[", "{"))
        else (convs or None),
    }
    return Response(content=json.dumps(doc, ensure_ascii=False, indent=1), media_type="application/json",
                    headers={"Content-Disposition": "attachment; filename=\"lucia-personal-data.json\"",
                             "Cache-Control": "no-store"})


# ── 飞书/企业微信里的一次性登录确认链接（无会话·链接密钥即凭证·只存哈希·一次有效）────────
_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Lucia · 登录确认</title>
<style>body{{margin:0;background:#f6f5f9;font:15px/1.6 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#18171d}}
.c{{max-width:420px;margin:12vh auto;background:#fff;border:1px solid #ebe9f1;border-radius:16px;padding:28px}}
h1{{font-size:18px;margin:0 0 12px}}p{{color:#55535f;margin:6px 0}}.row{{display:flex;gap:10px;margin-top:20px}}
button{{flex:1;height:40px;border-radius:10px;font-size:15px;cursor:pointer}}.p{{background:#6d28d9;color:#fff;border:0}}
.s{{background:#fff;color:#2a2733;border:1px solid #d9d5e3}}</style></head><body><div class="c">{body}</div></body></html>"""


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(body=body), status_code=status,
                        headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                 "Referrer-Policy": "no-referrer"})


@router.get("/api/auth/device/approve", response_class=HTMLResponse)
async def device_approve_page(c: str = Query(default="", max_length=40), k: str = Query(default="", max_length=100)) -> HTMLResponse:
    """只展示确认页（GET 不改状态——防飞书/企业微信的链接预览抓取把登录自动批了）。"""
    info = await account_security.peek_link(c, k)
    if not info:
        return _page("<h1>链接已失效</h1><p>这条确认链接已使用或已过期（10 分钟内有效）。如需登录，请在新设备上重新点登录。</p>", 410)
    esc = {kk: html.escape(str(vv)) for kk, vv in info.items()}
    return _page(
        f"<h1>是您本人在登录吗？</h1><p>设备：{esc['label']}</p><p>位置：{esc['location']}</p><p>时间：{esc['time']}</p>"
        f"<form method=\"post\" action=\"/api/auth/device/approve\"><input type=\"hidden\" name=\"c\" value=\"{html.escape(c)}\">"
        f"<input type=\"hidden\" name=\"k\" value=\"{html.escape(k)}\"><div class=\"row\">"
        "<button class=\"s\" name=\"action\" value=\"deny\">不是我</button>"
        "<button class=\"p\" name=\"action\" value=\"approve\">是我，允许登录</button></div></form>")


@router.post("/api/auth/device/approve", response_class=HTMLResponse)
async def device_approve_submit(c: str = Form(default="", max_length=40), k: str = Form(default="", max_length=100),
                                action: str = Form(default="", max_length=10)) -> HTMLResponse:
    approve = action == "approve"
    res = await account_security.decide_by_link(c, k, approve)
    if res != "ok":
        return _page("<h1>链接已失效</h1><p>这条确认链接已使用或已过期。</p>", 410)
    if approve:
        return _page("<h1>已允许</h1><p>请回到新设备上，再点一次「登录」即可。</p>")
    return _page("<h1>已拒绝</h1><p>这次登录不会成功。如果不是您本人操作，请尽快修改密码。</p>")
