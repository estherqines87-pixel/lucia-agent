"""新增通道的「粘贴凭证」接入（钉钉 / LINE / Zalo / Slack / Teams）。

这几家都没有给第三方服务商的「一键授权代建」通道（或者要服务商资质才有），平台条款也不允许对它们的后台做自动点击——
所以与 Telegram 同一条路：老板在平台官方后台建好应用 → 把平台给的几项凭证粘贴进来 → 本机**先向平台核对一次**（能换到令牌 /
能读到机器人信息）才保存 → 令牌经 field_crypto 加密存本机（creds.py·没配加密密钥拒存）→ 解密进本进程覆盖层 → 适配器点亮。

失败诊断：只按平台回包的状态码 / 错误码选类别，原因与下一步一律来自本文件固定表（不让任何模型写给老板看的话）。
只在客户独立实例上能用（中央多企业共享部署的通道层是全局一份配置）。全部端点老板专属；保存凭证要 10 分钟内验过身。

端点：
  GET  /api/dashboard/channels/creds                    五个通道：能不能接、要填哪几项、当前连接（不含任何凭证）
  POST /api/dashboard/channels/creds/{key}              粘贴凭证 → 核对 → 保存 → 登记（能自动登记回调的顺手登记）
  POST /api/dashboard/channels/creds/{key}/disconnect   断开：删本机凭证（平台侧需要老板自己去后台停用的如实说）
"""
from __future__ import annotations

import importlib
import re
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from poc_pharma.channels import creds
from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup
from poc_pharma.shared import im_channels

router = APIRouter()

# 每个通道要填的项：(环境变量名, 是否必填, 格式)。界面上的说明文字在前端（三语词典），这里只管名字与格式。
_ID = re.compile(r"^[A-Za-z0-9_.:-]{4,128}$")
_SECRET = re.compile(r"^[A-Za-z0-9_.:/+=~-]{8,512}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_.:/+=~-]{20,1024}$")
FIELDS: dict[str, tuple[tuple[str, bool, re.Pattern[str]], ...]] = {
    "dingtalk": (("DINGTALK_CLIENT_ID", True, _ID), ("DINGTALK_CLIENT_SECRET", True, _SECRET),
                 ("DINGTALK_ROBOT_CODE", False, _ID)),
    "line": (("LINE_CHANNEL_ACCESS_TOKEN", True, _TOKEN), ("LINE_CHANNEL_SECRET", True, re.compile(r"^[0-9a-f]{32}$"))),
    "zalo": (("ZALO_APP_ID", True, re.compile(r"^\d{6,24}$")), ("ZALO_APP_SECRET", True, _SECRET),
             ("ZALO_OA_SECRET_KEY", True, _SECRET), ("ZALO_REFRESH_TOKEN", True, _TOKEN)),
    "slack": (("SLACK_BOT_TOKEN", True, re.compile(r"^xoxb-[A-Za-z0-9-]{20,250}$")),
              ("SLACK_SIGNING_SECRET", True, re.compile(r"^[0-9a-f]{32}$"))),
    "teams": (("TEAMS_APP_ID", True, re.compile(r"^[0-9a-fA-F-]{36}$")), ("TEAMS_APP_PASSWORD", True, _SECRET),
              ("TEAMS_TENANT_ID", True, re.compile(r"^[0-9a-fA-F-]{36}$"))),   # 必填（只接本公司租户）
}
# 每个通道的「核对凭证 / 收尾登记」在它自己的适配器模块里：check_credentials(values) → (ok, http 状态, 回包)
# 与可选的 after_connect(values) → (自动登记成了吗, 一句说明)。模块还没有 → 「即将开放」。
_MODULES = {"dingtalk": "poc_pharma.channels.dingtalk", "line": "poc_pharma.channels.line",
            "zalo": "poc_pharma.channels.zalo", "slack": "poc_pharma.channels.slack",
            "teams": "poc_pharma.channels.teams"}

# 失败诊断固定表：类别 → (原因, 下一步)
KINDS: dict[str, tuple[str, str]] = {
    "bad_format": ("填写的内容格式不对", "请对照「怎么开通」逐项核对，注意不要多复制空格或换行"),
    "auth_failed": ("平台没有接受这组凭证", "请到平台后台重新复制后再粘贴；刚重置过密钥的话，请用新的那一组"),
    "permission_missing": ("凭证有效，但应用缺少收发消息需要的权限",
                           "请在平台后台给应用加上消息收发权限，重新发布或安装应用后再试"),
    "rate_limited": ("平台暂时限制了请求频率", "请过几分钟再试"),
    "network": ("暂时连不上平台", "请检查本机网络后再试；持续失败请联系服务台"),
    "other": ("平台返回了一个未能识别的错误", "请再试一次；仍然失败请联系服务台"),
}
MSG = {
    "multi": "当前是多企业共享部署，需要在企业自己的独立实例上接入",
    "no_enc": "本机还没有配置加密密钥，为安全起见暂不保存平台凭证，请联系服务台",
    "soon": "即将开放",
    "off": "这个通道已被关闭（企业总开关）。老板可以对 Nova 或 Esther 说「打开钉钉」或「打开更多聊天工具」重新打开。",
    "no_channel": "没有这个通道",
    "not_connected": "这个通道还没有通过粘贴凭证接入（手动填写的配置请联系安装同事修改）",
    "disconnected": "已断开：本机已删除凭证，消息不会再被处理",
    "disconnected_platform": "已断开：本机已删除凭证。平台那边的应用请到平台后台自行停用或删除",
}
# 断开后平台还会继续推消息（只是本机不再处理）的通道：提醒老板去平台后台停用
_PLATFORM_SIDE = {"line", "zalo", "slack", "teams"}


class CredsBody(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)


def _flag(key: str) -> bool:
    """企业总开关：钉钉 FF_DINGTALK；LINE / Zalo / Slack / Teams 共用 FF_IM_MORE（都是出厂开·凭证没配齐本来就不点亮）。"""
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on("FF_DINGTALK" if key == "dingtalk" else "FF_IM_MORE")
    except Exception:  # noqa: BLE001
        return True


def _module(key: str) -> Any:
    try:
        return importlib.import_module(_MODULES[key])
    except (KeyError, ImportError):
        return None


def classify(status: int, body: dict[str, Any] | None) -> str:
    """平台回包 → 诊断类别（纯函数）。"""
    b = body if isinstance(body, dict) else {}
    text = " ".join(str(b.get(k) or "") for k in ("code", "error", "message", "error_description",
                                                  "errmsg", "error_name")).lower()
    if not status:
        return "network"
    if status == 429 or "ratelimit" in text or "rate_limit" in text:
        return "rate_limited"
    if status == 403 or "missing_scope" in text or "forbidden" in text or "permission" in text:
        return "permission_missing"
    if status in (400, 401) or "invalid" in text or "auth" in text or "unauthorized" in text:
        return "auth_failed"
    return "other"


def diagnosis(kind: str, status: int = 0) -> dict[str, Any]:
    reason, nxt = KINDS.get(kind, KINDS["other"])
    return {"kind": kind, "reason": reason, "next": nxt, "code": int(status or 0)}


def validate(key: str, values: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """只收本通道登记过的项；去首尾空白；必填缺了 / 格式不对的列出来（只回名字，绝不回值）。"""
    clean: dict[str, str] = {}
    bad: list[str] = []
    for name, required, rx in FIELDS[key]:
        v = str((values or {}).get(name) or "").strip()
        if not v:
            if required:
                bad.append(name)
            continue
        if not rx.match(v):
            bad.append(name)
            continue
        clean[name] = v
    return clean, bad


def _split(key: str, clean: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """按 creds.CHANNEL_ENV 拆成机密块（secret:）与非机密（asset:）。"""
    secrets: dict[str, str] = {}
    assets: dict[str, str] = {}
    for env_name, src in creds.CHANNEL_ENV.get(key, {}).items():
        kind, _, field = src.partition(":")
        if env_name in clean:
            (secrets if kind == "secret" else assets)[field] = clean[env_name]
    return secrets, assets


def _unavailable(key: str) -> tuple[str, bool]:
    """(不能接的原因, 是不是「即将开放」)。"""
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return MSG["multi"], False
    if not creds.encryption_ready():
        return MSG["no_enc"], False
    if _module(key) is None or not hasattr(_module(key), "check_credentials"):
        return MSG["soon"], True
    if not _flag(key):
        return MSG["off"], False
    return "", False


async def _eid(user: dict[str, Any]) -> int:
    from poc_pharma.shared import tenant
    eid = await tenant.own_eid()
    if not eid:
        raise HTTPException(status_code=409, detail=MSG["multi"])
    return int(eid)


def _who(user: dict[str, Any]) -> str:
    return str(user.get("account") or user.get("user_id") or "")[:60]


@router.get("/api/dashboard/channels/creds")
async def creds_options(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import tenant
    eid = None if tenant.is_multi_tenant_sync() else await tenant.own_eid()
    conns = await creds.load_all_public(int(eid)) if eid else {}
    from poc_pharma.channels import router as chrouter
    out = []
    for key in im_channels.EXTRA:
        why, soon = _unavailable(key)
        ad = chrouter.adapter(key)
        # 要填到平台后台的回调地址（钉钉 Stream 模式不需要 → 空）；没有本机公网地址时也是空（界面如实提示）
        cb = ad.callback_url() if ad is not None and getattr(ad, "needs_callback", True) else ""
        out.append({"key": key, "name": im_channels.NAMES[key], "available": not why,
                    "unavailable_reason": why, "coming_soon": soon,
                    "fields": [{"name": n, "required": r} for n, r, _ in FIELDS[key]],
                    "needs_callback": bool(ad is not None and getattr(ad, "needs_callback", True)),
                    "callback_url": cb, "connection": conns.get(key)})
    return {"channels": out}


@router.post("/api/dashboard/channels/creds/{key}")
async def creds_connect(key: str, body: CredsBody, user: dict[str, Any] = Depends(_boss_only_stepup)
                        ) -> dict[str, Any]:
    if key not in im_channels.EXTRA:
        raise HTTPException(status_code=404, detail=MSG["no_channel"])
    why, _soon = _unavailable(key)
    if why:
        raise HTTPException(status_code=409, detail=why)
    eid = await _eid(user)
    clean, bad = validate(key, body.values)
    if bad:
        return {"status": "failed", "fields": bad, "diagnosis": diagnosis("bad_format")}
    mod = _module(key)
    ok, st, resp = await mod.check_credentials(clean)
    if not ok:
        _log("channel_creds_check_failed", channel=key, operator=_who(user), code=int(st or 0))
        return {"status": "failed", "fields": [], "diagnosis": diagnosis(classify(st, resp), st)}
    secrets, assets = _split(key, clean)
    from poc_pharma.channels import connect as _conn
    was_live = await _conn._was_live(eid, key)   # 保存前判（粘贴接入原来不走试运行）
    extra_assets = getattr(mod, "assets_from_check", None)
    if callable(extra_assets):
        assets.update({k: str(v) for k, v in (extra_assets(resp) or {}).items() if v})
    extra_secrets = getattr(mod, "secrets_from_check", None)   # Zalo：核对时换出的新 refresh token 替换粘贴的旧的（旧的已作废）
    if callable(extra_secrets):
        secrets.update({k: str(v) for k, v in (extra_secrets(resp) or {}).items() if v})
    try:
        await creds.save(eid, key, {"method": "creds", "assets": assets, "connected_by": _who(user),
                                    "connected_at": int(time.time()), "status": "ok"}, secrets)
    except creds.NotEncryptedError as exc:
        raise HTTPException(status_code=409, detail=MSG["no_enc"]) from exc
    await creds.refresh_overlay()
    note = ""
    after = getattr(mod, "after_connect", None) or getattr(mod, "register", None)
    registered = None
    if callable(after):
        try:
            registered, note = await after()
        except Exception as exc:  # noqa: BLE001
            registered, note = False, ""
            print(f"[channels] {key} 接入后登记失败(忽略): {type(exc).__name__}")
    _log("channel_creds_connect", channel=key, operator=_who(user), registered=bool(registered))
    from poc_pharma.shared import channel_trial
    await channel_trial.on_connected(key, by=_who(user), was_live=was_live)
    return {"status": "done", "connection": (await creds.load_all_public(eid)).get(key),
            "registered": registered, "note": note, "trial": await _conn.trial_view(key)}


@router.post("/api/dashboard/channels/creds/{key}/disconnect")
async def creds_disconnect(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    if key not in im_channels.EXTRA:
        raise HTTPException(status_code=404, detail=MSG["no_channel"])
    eid = await _eid(user)
    if await creds.load(eid, key) is None:
        raise HTTPException(status_code=404, detail=MSG["not_connected"])
    from poc_pharma.shared import channel_trial
    await channel_trial.mark_served(key)     # 断开再连 = 老渠道（不进试运行）
    await creds.delete(eid, key)
    await creds.refresh_overlay()
    _log("channel_creds_disconnect", channel=key, operator=_who(user))
    return {"ok": True, "note": MSG["disconnected_platform"] if key in _PLATFORM_SIDE else MSG["disconnected"]}


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass
