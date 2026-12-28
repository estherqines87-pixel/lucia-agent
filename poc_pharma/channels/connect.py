"""海外通道一键开通。

**不做 Meta 后台的自动点击**：Meta 平台条款禁止用自动化手段操作其后台，被判违规封的是客户的企业号/主页，
连带客户品牌。改用大厂通用的官方一键授权：
- WhatsApp：Embedded Signup（Meta 官方嵌入式注册·老板在 Facebook 官方窗口里选/建商业账号与号码）；
- Messenger / Instagram：Facebook Login for Business（选主页·Instagram 走主页关联的专业账号）；
- Telegram：老板粘贴 @BotFather 给的令牌 → getMe 校验 → 自动生成回调密钥 → setWebhook。

Meta 两种授权都要用**我方应用的密钥**换令牌、平台回调也用它签名——密钥只在中央（gateway/meta_broker.py），本机经实例令
牌通道取回「只授权给本企业资产」的令牌、加密存本机（creds.py），平台消息由中央验签后转来（中继模式·拉取）。安全论证见
meta_broker.py 文件头与 。

失败诊断（diagnose.py）：平台错误码 → 判断模型选类别（channel_diagnose 落点）→ 固定文案的人话原因 + 下一步；
模型不可用/拿不准 → 确定性规则。

端点（全部老板专属）：
  GET  /api/dashboard/channels/connect                     四个通道能不能一键开通 + 当前连接
  POST /api/dashboard/channels/connect/{key}/start         Meta 三通道：开授权会话 → launch_url
  POST /api/dashboard/channels/connect/{key}/progress      轮询：waiting / choose（选主页）/ done / failed
  POST /api/dashboard/channels/connect/{key}/choose        选定主页
  POST /api/dashboard/channels/connect/telegram            粘贴令牌一键接通
  POST /api/dashboard/channels/connect/{key}/selftest      连通自检（repair=true 时顺手补订阅/注册/登记）
  POST /api/dashboard/channels/connect/{key}/disconnect    断开：退订 + 删本机令牌 + 撤中央路由
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from poc_pharma.channels import base, creds, diagnose, meta
from poc_pharma.dashboard_api import _boss_only

router = APIRouter()

META_CHANNELS = ("whatsapp", "messenger", "instagram")
SESSION_TTL = 1200
_SUB_FIELDS = "messages,messaging_postbacks"
_TG_TOKEN = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,64}$")
_DIGITS = re.compile(r"^\d{3,32}$")
_SID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_PAGE_FIELDS = "id,name,access_token,instagram_business_account{id,username}"


# ── 请求体 ────────────────────────────────────────────────────────────────────
class ConnectStartBody(BaseModel):
    lang: str | None = Field(default=None, max_length=8)


class ConnectSessionBody(BaseModel):
    session: str = Field(max_length=80)


class ConnectChooseBody(BaseModel):
    session: str = Field(max_length=80)
    page_id: str = Field(max_length=40)


class ConnectTelegramBody(BaseModel):
    token: str = Field(max_length=200)


class ConnectSelftestBody(BaseModel):
    repair: bool = False


# ── 中央中转 ──────────────────────────────────────────────────────────────────
def broker_base() -> str:
    """中央中转地址＝投射地址 SOUL_REMOTE_URL（客户实例装机即有）。故意不设单独覆盖项：
    实例令牌与边缘通行证只许发往我方网关，多一个可配地址就多一条把它们发错地方的路。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        return ""
    return (os.getenv("SOUL_REMOTE_URL") or "").strip().rstrip("/")


async def _broker(method: str, path: str, body: dict[str, Any] | None = None,
                  timeout: float = 15.0) -> tuple[int, dict[str, Any]]:
    """实例 → 中央（实例令牌 + 边缘通行证头）。网络异常 → (0, {})。"""
    url = broker_base()
    if not url:
        return 0, {}
    from poc_pharma.shared.central_headers import instance_headers
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.request(method, f"{url}{path}", json=body, headers=instance_headers())
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
            return r.status_code, d if isinstance(d, dict) else {}
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 中央中转请求失败: {type(exc).__name__}")
        return 0, {}


def refresh_transient(d: dict[str, Any]) -> bool:
    """中央代理刷新令牌回了 HTTP 200 + {"status": "failed"} 时：这是「对方接口一时不通」（重试）还是「授权确实失效」（提醒重连）。
    对方令牌接口网络错 / 限流 / 5xx 时中央回的也是 200 + failed（对方状态码在 error.status 里），原来客户机只看 HTTP
    状态码，一次抖动就被永久标成授权失效。CRM（crm_sync）与进销存（erp_connect）共用这一个判定：中央明说了 retryable →
    以它为准；没说（旧版中央）→ 看 error.status：0 / 429 / ≥500 = 暂时的；400~499 = 明确拒绝；看不出对方回了什么 → 先
    当暂时的（连续失败另有提醒，不会一直没人知道）。"""
    if not isinstance(d, dict) or d.get("status") != "failed":
        return False
    if isinstance(d.get("retryable"), bool):
        return bool(d["retryable"])
    err = d.get("error")
    st = err.get("status") if isinstance(err, dict) else None
    if isinstance(st, bool) or not isinstance(st, int):
        return True
    return not (400 <= st < 500) or st == 429


_CFG: dict[str, Any] = {"at": 0.0, "data": None}


async def broker_config(force: bool = False) -> dict[str, Any] | None:
    """中央说哪些通道能一键开通（5 分钟缓存·拿不到 → None）。"""
    if not force and _CFG["data"] is not None and time.time() - float(_CFG["at"]) < 300:
        return dict(_CFG["data"])
    st, d = await _broker("GET", "/channels/meta/config", timeout=8.0)
    if st != 200 or not isinstance(d.get("available"), dict):
        return None
    _CFG.update(at=time.time(), data=d)
    return dict(d)


# ── Graph / Bot API（本机持令牌直调·令牌只放请求头/路径·绝不进日志）──────────────────
async def _graph(method: str, path: str, token: str, *, params: dict[str, Any] | None = None,
                 body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    try:
        async with base.http_client(timeout=15.0) as c:
            r = await c.request(method, meta.graph_url(path), params=params, json=body,
                                headers={"Authorization": f"Bearer {token}"})
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
            return r.status_code, d if isinstance(d, dict) else {}
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] Graph 请求失败: {type(exc).__name__}")
        return 0, {}


async def _tg(token: str, method: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    from poc_pharma.channels.telegram import API
    try:
        async with base.http_client(timeout=15.0) as c:
            r = await c.post(f"{API}/bot{token}/{method}", json=payload or {})
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
            return r.status_code, d if isinstance(d, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名（异常文本可能带含令牌的 URL）
        print(f"[channels] Telegram {method} 失败: {type(exc).__name__}")
        return 0, {}


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _ok(st: int, d: dict[str, Any]) -> bool:
    return st == 200 and not d.get("error") and d.get("ok", True) is not False


# ── 企业/会话 ─────────────────────────────────────────────────────────────────
async def _eid_for(user: dict[str, Any]) -> int:
    """只在单企业实例上开通（中央多租户栈的通道层是全局一份配置·不能按企业切）。"""
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        raise HTTPException(status_code=409, detail="当前是多企业共享部署，海外消息通道需要在企业自己的独立实例上开通")
    eid = await tenant.own_eid()
    if not eid:
        raise HTTPException(status_code=409, detail="本机还没有企业信息，请先完成开通")
    if user.get("enterprise_id") not in (None, eid):
        raise HTTPException(status_code=403, detail="无权操作此企业")
    return int(eid)


def _who(user: dict[str, Any]) -> str:
    return str(user.get("account") or user.get("user_id") or "boss")


def _key(key: str, allowed: tuple[str, ...]) -> str:
    if key not in allowed:
        raise HTTPException(status_code=404, detail="没有这个通道")
    return key


async def _sess_get(sid: str, eid: int, who: str, ch: str) -> dict[str, Any]:
    """本机会话：必须是本企业、本人、本通道发起的（别人的会话一律 404·与「不存在」同口径）。"""
    if not _SID.match(sid or ""):
        raise HTTPException(status_code=404, detail="授权会话不存在或已过期，请重新开始")
    raw = await base.kv_get(f"chanconn:sess:{sid}")
    try:
        d = json.loads(raw) if raw else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or d.get("eid") != eid or d.get("who") != who or d.get("ch") != ch:
        raise HTTPException(status_code=404, detail="授权会话不存在或已过期，请重新开始")
    return d


async def _lock(name: str, ttl: int = 90) -> bool:
    try:
        r = await base.redis()
        return bool(await r.set(f"chanconn:lock:{name}", "1", nx=True, ex=ttl))
    except Exception:  # noqa: BLE001 - Redis 不通：放行（单进程 main，最坏重复一次幂等调用）
        return True


async def _unlock(name: str) -> None:
    try:
        r = await base.redis()
        await r.delete(f"chanconn:lock:{name}")
    except Exception:  # noqa: BLE001
        pass


async def _remember(sid: str, result: dict[str, Any]) -> dict[str, Any]:
    await base.kv_set(f"chanconn:result:{sid}", json.dumps(result, ensure_ascii=False), SESSION_TTL)
    return result


def _failed(diag: dict[str, Any]) -> dict[str, Any]:
    return {"status": "failed", "diagnosis": diag}


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


# ── 选项 ──────────────────────────────────────────────────────────────────────
@router.get("/api/dashboard/channels/connect")
async def connect_options(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """四个通道：能不能一键开通（不能的说明原因）+ 当前授权连接（不含任何令牌）。"""
    from poc_pharma.shared import tenant
    multi = tenant.is_multi_tenant_sync()
    eid = None if multi else await tenant.own_eid()
    conns = await creds.load_all_public(int(eid)) if eid else {}
    cfg = None if multi else await broker_config()
    enc = creds.encryption_ready()
    out = []
    for ch in base.OVERSEAS:
        why = ""
        soon = False          # 「即将开放」只指一件事：服务商这边的平台审核/配置还没到位（老板侧无事可做）
        if multi:
            why = "当前是多企业共享部署，需要在企业自己的独立实例上开通"
        elif not enc:
            why = "本机还没有配置加密密钥，为安全起见暂不保存平台令牌，请联系服务台"
        elif ch in META_CHANNELS:
            if not broker_base():
                from poc_pharma.shared import edition
                why = edition.own_app_or("本机没有连接服务商中心，暂时只能手动填写", manual=True)
            elif cfg is None:
                why = "暂时连不上服务商中心，请稍后再试"
            elif not (cfg.get("available") or {}).get(ch):
                why, soon = "服务商正在完成平台审核，现在可以先用手动填写", True
        elif not telegram_webhook_url().startswith("https://"):
            why = "本机还没有公网地址（https），隧道配好后即可一键接入"
        out.append({"key": ch, "name": base.CHANNEL_NAMES[ch],
                    "method": "facebook" if ch in META_CHANNELS else "token",
                    "available": not why, "unavailable_reason": why, "coming_soon": soon,
                    "connection": conns.get(ch)})
    return {"channels": out}


def telegram_webhook_url() -> str:
    from poc_pharma.channels import telegram
    return telegram.webhook_url()


# ── Meta：开授权会话 ───────────────────────────────────────────────────────────
@router.post("/api/dashboard/channels/connect/{key}/start")
async def connect_start(key: str, body: ConnectStartBody | None = None,
                        user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    ch = _key(key, META_CHANNELS)
    eid = await _eid_for(user)
    if not creds.encryption_ready():
        raise HTTPException(status_code=409, detail="本机还没有配置加密密钥，为安全起见暂不保存平台令牌，请联系服务台")
    if not broker_base():
        from poc_pharma.shared import edition
        raise HTTPException(status_code=409, detail=edition.own_app_or("本机没有连接服务商中心，暂时只能手动填写", manual=True))
    who = _who(user)
    lang = (body.lang if body else None) or "zh"
    st, d = await _broker("POST", "/channels/meta/start", {"channel": ch, "initiator": f"{eid}:{who}",
                                                           "lang": lang})
    if st == 409:
        raise HTTPException(status_code=409, detail="即将开放：服务商正在完成平台审核，现在可以先用手动填写")
    if st == 429:
        raise HTTPException(status_code=429, detail="尝试次数太多，请一小时后再试")
    sid = str(d.get("session") or "")
    launch = str(d.get("launch_url") or "")
    if st != 200 or not _SID.match(sid) or not launch.startswith("https://"):
        raise HTTPException(status_code=502, detail="暂时连不上服务商中心，请稍后再试")
    await base.kv_set(f"chanconn:sess:{sid}", json.dumps({"eid": eid, "who": who, "ch": ch, "at": int(time.time())}),
                      SESSION_TTL)
    _log("channel_connect_start", channel=ch, operator=who)
    return {"session": sid, "launch_url": launch, "expires_in": int(d.get("expires_in") or 900)}


@router.post("/api/dashboard/channels/connect/{key}/progress")
async def connect_progress(key: str, body: ConnectSessionBody,
                           user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """前端每 2 秒问一次：waiting（还在 Facebook 窗口里）/ working / choose（选主页）/ done / failed。"""
    ch = _key(key, META_CHANNELS)
    eid = await _eid_for(user)
    who = _who(user)
    await _sess_get(body.session, eid, who, ch)
    sid = body.session
    cached = await base.kv_get(f"chanconn:result:{sid}")
    if cached:
        return dict(json.loads(cached))
    if not await _lock(sid):
        return {"status": "working"}
    try:
        st, d = await _broker("POST", "/channels/meta/pickup", {"session": sid})
        if st == 0 or st >= 500:
            return {"status": "waiting"}       # 一次网络抖动不结束流程（老板可能还在 Facebook 窗口里）·前端 16 分钟兜底
        if st in (404, 410):
            return await _remember(sid, _failed(await diagnose.diagnose(ch, "authorize", reason="expired")))
        if st != 200:
            return _failed(await diagnose.diagnose(ch, "authorize", st, d))
        status = str(d.get("status") or "")
        if status == "waiting":
            return {"status": "waiting"}
        if status == "failed":
            err = _dict(d.get("error"))
            reason = str(err.get("reason") or "")
            diag = await diagnose.diagnose(ch, str(err.get("step") or "authorize"), int(err.get("status") or 0),
                                           _dict(err.get("body")),
                                           reason=reason if reason in diagnose.KINDS else "")
            return await _remember(sid, _failed(diag))
        bundle = _dict(d.get("bundle"))
        if status != "ready" or not bundle or not bundle.get("token"):
            return await _remember(sid, _failed(await diagnose.diagnose(ch, "authorize", reason="expired")))
        if ch == "whatsapp":
            return await _remember(sid, await _finish_whatsapp(eid, who, sid, bundle))
        return await _pages_step(eid, who, sid, ch, bundle)
    finally:
        await _unlock(sid)


# ── WhatsApp：订阅 → 注册号码 → 登记路由 → 保存 → 自检 ───────────────────────────
def _pick(*vals: Any) -> str:
    for v in vals:
        s = str(v or "").strip()
        if _DIGITS.match(s):
            return s
    return ""


async def _finish_whatsapp(eid: int, who: str, sid: str, bundle: dict[str, Any]) -> dict[str, Any]:
    token = str(bundle["token"])
    hint = bundle.get("hint") or {}
    granted = bundle.get("granted") or {}
    waba = _pick(hint.get("waba_id"), *(granted.get("waba") or []))
    if not waba:
        return _failed(await diagnose.diagnose("whatsapp", "authorize", reason="permission_missing"))
    phone = _pick(hint.get("phone_number_id"))
    display = ""
    if not phone:
        st, d = await _graph("GET", f"{waba}/phone_numbers", token,
                             params={"fields": "id,display_phone_number,verified_name,code_verification_status"})
        if not _ok(st, d):
            return _failed(await diagnose.diagnose("whatsapp", "phone", st, d))
        rows = [x for x in (d.get("data") or []) if isinstance(x, dict) and _DIGITS.match(str(x.get("id") or ""))]
        if not rows:
            return _failed(await diagnose.diagnose("whatsapp", "phone", reason="number_unverified"))
        phone, display = str(rows[0]["id"]), str(rows[0].get("display_phone_number") or "")
    st, d = await _graph("POST", f"{waba}/subscribed_apps", token, body={})
    if not _ok(st, d):
        return _failed(await diagnose.diagnose("whatsapp", "subscribe", st, d))
    pin = f"{secrets.randbelow(10 ** 6):06d}"
    rst, rd = await _graph("POST", f"{phone}/register", token, body={"messaging_product": "whatsapp", "pin": pin})
    register_ok = _ok(rst, rd)
    st, d = await _broker("POST", "/channels/meta/route", {"session": sid, "channel": "whatsapp",
                                                           "assets": {"waba_id": waba}})
    if st != 200:
        return _failed(await _route_diag("whatsapp", st, d))
    record = {"method": "facebook", "relay": True, "label": display,
              "assets": {"waba_id": waba, "phone_number_id": phone, "business_id": _pick(hint.get("business_id"))},
              "connected_by": who, "connected_at": int(time.time()),
              "expires_at": int(bundle.get("expires_at") or 0), "scopes": list(bundle.get("scopes") or [])[:40],
              "status": "ok"}
    sec = {"token": token, "pin": pin}      # 注册没成也留着 PIN：老板在管理器里关掉旧 PIN 后「重试」照用它
    return await _save_and_check(eid, "whatsapp", record, sec,
                                 warn=None if register_ok else await diagnose.diagnose("whatsapp", "register", rst, rd))


async def _route_diag(ch: str, st: int, d: dict[str, Any]) -> dict[str, Any]:
    err = str(d.get("error") or "")
    if err == "asset_in_use":
        return await diagnose.diagnose(ch, "route", reason="asset_in_use")
    if err == "asset_not_authorized":
        return await diagnose.diagnose(ch, "route", reason="permission_missing")
    if st in (404, 410):
        return await diagnose.diagnose(ch, "route", reason="expired")
    return await diagnose.diagnose(ch, "route", reason="network")


# ── Messenger / Instagram：列主页 → （只有一个就直接用）→ 订阅 → 路由 → 保存 → 自检 ─────────
async def _list_pages(token: str, granted: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    st, d = await _graph("GET", "me/accounts", token, params={"fields": _PAGE_FIELDS, "limit": 100})
    if not _ok(st, d):
        return [], {"st": st, "d": d}
    rows = [x for x in (d.get("data") or []) if isinstance(x, dict) and _DIGITS.match(str(x.get("id") or ""))]
    if not rows:     # 系统用户令牌有时列不出 → 按授权范围里的主页逐个读
        for pid in [str(x) for x in (granted.get("page") or []) if _DIGITS.match(str(x))][:20]:
            pst, pd = await _graph("GET", pid, token, params={"fields": _PAGE_FIELDS})
            if _ok(pst, pd) and pd.get("access_token"):
                rows.append(pd)
    return rows, None


def _page_view(p: dict[str, Any]) -> dict[str, Any]:
    ig = _dict(p.get("instagram_business_account"))
    return {"id": str(p.get("id")), "name": str(p.get("name") or ""),
            "instagram": ({"username": str(ig.get("username") or "")} if ig and ig.get("id") else None)}


async def _pages_step(eid: int, who: str, sid: str, ch: str, bundle: dict[str, Any]) -> dict[str, Any]:
    pages, err = await _list_pages(str(bundle["token"]), bundle.get("granted") or {})
    if err is not None:
        return await _remember(sid, _failed(await diagnose.diagnose(ch, "pages", err["st"], err["d"])))
    if ch == "instagram":
        pages = [p for p in pages if isinstance(p.get("instagram_business_account"), dict)
                 and (p["instagram_business_account"] or {}).get("id")]
        if not pages:
            return await _remember(sid, _failed(await diagnose.diagnose(ch, "pages", reason="ig_not_linked")))
    pages = [p for p in pages if p.get("access_token")]
    if not pages:
        return await _remember(sid, _failed(await diagnose.diagnose(ch, "pages", reason="permission_missing")))
    if len(pages) == 1:
        return await _remember(sid, await _finish_page(eid, who, sid, ch, bundle, pages[0]))
    from poc_pharma.shared import field_crypto
    blob = field_crypto.encrypt(json.dumps({"bundle": bundle, "pages": pages}))
    if not blob.startswith("enc:"):
        return _failed(await diagnose.diagnose(ch, "pages", reason="other"))
    await base.kv_set(f"chanconn:pend:{sid}", blob, SESSION_TTL)
    return {"status": "choose", "pages": [_page_view(p) for p in pages][:50]}


@router.post("/api/dashboard/channels/connect/{key}/choose")
async def connect_choose(key: str, body: ConnectChooseBody,
                         user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    ch = _key(key, ("messenger", "instagram"))
    eid = await _eid_for(user)
    who = _who(user)
    await _sess_get(body.session, eid, who, ch)
    sid = body.session
    cached = await base.kv_get(f"chanconn:result:{sid}")
    if cached:
        return dict(json.loads(cached))
    blob = await base.kv_get(f"chanconn:pend:{sid}")
    from poc_pharma.shared import field_crypto
    try:
        pend = json.loads(field_crypto.decrypt(blob)) if blob else None
    except (TypeError, ValueError):
        pend = None
    if not isinstance(pend, dict):
        return _failed(await diagnose.diagnose(ch, "pages", reason="expired"))
    page = next((p for p in pend.get("pages") or [] if str(p.get("id")) == body.page_id), None)
    if page is None:
        raise HTTPException(status_code=400, detail="请从列表里选择一个主页")
    if not await _lock(sid):
        return {"status": "working"}
    try:
        res = await _finish_page(eid, who, sid, ch, pend.get("bundle") or {}, page)
    finally:
        await _unlock(sid)
    if res.get("status") == "done":
        r = await base.redis()
        await r.delete(f"chanconn:pend:{sid}")
    return await _remember(sid, res)


async def _finish_page(eid: int, who: str, sid: str, ch: str, bundle: dict[str, Any],
                       page: dict[str, Any]) -> dict[str, Any]:
    page_id, page_token = str(page.get("id")), str(page.get("access_token") or "")
    ig = _dict(page.get("instagram_business_account"))
    if ch == "instagram" and not (ig or {}).get("id"):
        return _failed(await diagnose.diagnose(ch, "pages", reason="ig_not_linked"))
    st, d = await _graph("POST", f"{page_id}/subscribed_apps", page_token, body={"subscribed_fields": _SUB_FIELDS})
    if not _ok(st, d):
        return _failed(await diagnose.diagnose(ch, "subscribe", st, d))
    assets: dict[str, Any] = {"page_id": page_id, "page_name": str(page.get("name") or "")}
    if ch == "instagram":
        assets.update(ig_id=str(ig["id"]), ig_username=str(ig.get("username") or ""))
    st, d = await _broker("POST", "/channels/meta/route", {"session": sid, "channel": ch, "assets": assets})
    if st != 200:
        return _failed(await _route_diag(ch, st, d))
    label = f"@{assets['ig_username']}" if ch == "instagram" and assets.get("ig_username") else assets["page_name"]
    record = {"method": "facebook", "relay": True, "label": label, "assets": assets, "connected_by": who,
              "connected_at": int(time.time()), "expires_at": int(bundle.get("expires_at") or 0),
              "scopes": list(bundle.get("scopes") or [])[:40], "status": "ok"}
    return await _save_and_check(eid, ch, record, {"token": page_token})


async def _was_live(eid: int, ch: str) -> bool:
    """这次接入之前，这个渠道是不是已经在接待（存过连接 / 环境变量或叠加层已配好 / 断开前接待过或近 30 天收发成功过）。判断不
    了一律当「老渠道」→ 不进试运行（与原来一样照常接待·宁可少拦也不让真客户的消息没人回）。原来「断开」删了凭证再连就
    判成新渠道 → 进试运行、真客户没人回。"""
    try:
        if await creds.load(eid, ch):
            return True
        from poc_pharma.channels import router as _rt
        ad = _rt.adapter(ch)
        if ad is not None and ad.configured():
            return True
        from poc_pharma.shared import channel_trial
        return await channel_trial.served_before(ch)
    except Exception:  # noqa: BLE001
        return True


async def trial_view(ch: str) -> dict[str, Any]:
    """连接回执 / 通道状态里带的试运行状态（前端据此显示「试运行中·真客户暂不回复」）。读不到 → on=False（与原来一样照常接待）。"""
    try:
        from poc_pharma.shared import channel_trial
        if ch not in channel_trial.channels():
            return {"on": False}
        return {"on": bool((await channel_trial.state(ch)).get("on"))}
    except Exception:  # noqa: BLE001
        return {"on": False}


async def _save_and_check(eid: int, ch: str, record: dict[str, Any], sec: dict[str, str],
                          warn: dict[str, Any] | None = None) -> dict[str, Any]:
    was_live = await _was_live(eid, ch)      # 合并修：保存前先看是不是「老渠道重新接」（重新授权 / 换令牌）
    try:
        await creds.save(eid, ch, record, sec)
    except creds.NotEncryptedError:
        return _failed(await diagnose.diagnose(ch, "save", reason="other"))
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 保存授权连接失败: {type(exc).__name__}")
        return _failed(await diagnose.diagnose(ch, "save", reason="other"))
    await creds.refresh_overlay()
    _log("channel_connected", channel=ch, operator=record.get("connected_by"), method=record.get("method"))
    from poc_pharma.shared import (
        channel_trial,  # 新接的渠道先进试运行（只接待测试名单）
    )
    await channel_trial.on_connected(ch, by=str(record.get("connected_by") or ""), was_live=was_live)
    res = await run_selftest(eid, ch)
    diag = res.get("diagnosis") or warn
    return {"status": "done", "channel": ch, "connection": res.get("connection"), "checks": res["checks"],
            "diagnosis": diag, "trial": await trial_view(ch)}


# ── Telegram：粘贴令牌 → getMe → 生成回调密钥 → setWebhook → 保存 → 自检 ─────────────────
@router.post("/api/dashboard/channels/connect/telegram")
async def connect_telegram(body: ConnectTelegramBody,
                           user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = await _eid_for(user)
    who = _who(user)
    token = (body.token or "").strip()
    if not _TG_TOKEN.match(token):
        raise HTTPException(status_code=400, detail="令牌格式不对：应形如 123456789:AA…，请在 @BotFather 里复制完整一行")
    if not creds.encryption_ready():
        raise HTTPException(status_code=409, detail="本机还没有配置加密密钥，为安全起见暂不保存平台令牌，请联系服务台")
    url = telegram_webhook_url()
    if not url.startswith("https://"):
        return _failed(await diagnose.diagnose("telegram", "webhook", reason="webhook_failed"))
    if not await _lock(f"tg:{eid}", 60):
        return {"status": "working"}
    try:
        st, d = await _tg(token, "getMe")
        me = _dict(d.get("result"))
        if not _ok(st, d) or not me.get("is_bot"):
            return _failed(await diagnose.diagnose("telegram", "verify", st, d))
        hook_secret = secrets.token_urlsafe(36)[:48]
        st, d = await _tg(token, "setWebhook", {"url": url, "secret_token": hook_secret,
                                                 "allowed_updates": ["message"], "max_connections": 10})
        if not _ok(st, d):
            return _failed(await diagnose.diagnose("telegram", "webhook", st, d))
        username = str(me.get("username") or "")
        record = {"method": "token", "relay": False, "label": f"@{username}" if username else "",
                  "assets": {"username": username, "bot_id": str(me.get("id") or "")}, "connected_by": who,
                  "connected_at": int(time.time()), "expires_at": 0, "scopes": [], "status": "ok"}
        return await _save_and_check(eid, "telegram", record, {"token": token, "webhook_secret": hook_secret})
    finally:
        await _unlock(f"tg:{eid}")


# ── 连通自检 ──────────────────────────────────────────────────────────────────
def _check(key: str, label: str, ok: bool | None, detail: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "ok": ok, "detail": detail}


def _app_listed(d: dict[str, Any], app_id: str) -> bool:
    """subscribed_apps 列表里有没有我方应用（不知道我方应用编号时：列表非空即算）。"""
    rows = [x for x in (d.get("data") or []) if isinstance(x, dict)]
    if not app_id:
        return bool(rows)
    for x in rows:
        ids = {str(x.get("id") or ""), str((x.get("whatsapp_business_api_data") or {}).get("id") or "")}
        if app_id in ids:
            return True
    return False


async def run_selftest(eid: int, ch: str, *, repair: bool = False) -> dict[str, Any]:
    """只读核对（repair=True 时先补一次订阅/注册/登记）。返回 {checks, diagnosis, connection}。"""
    rec = await creds.load(eid, ch)
    if rec is None:
        return {"checks": [], "diagnosis": None, "connection": None}
    sec = rec.get("secrets")
    if not sec:
        lost = await diagnose.diagnose(ch, "load", reason="token_invalid")
        bad = [_check("token", "授权有效", False, "本机保存的令牌无法解开")]
        await creds.update_public(eid, ch, status="error", last_check={"at": int(time.time()), "ok": False,
                                                                        "kind": lost["kind"]})
        return {"checks": bad, "diagnosis": lost, "connection": await _public(eid, ch)}
    token = sec.get("token", "")
    a = rec.get("assets") or {}
    checks: list[dict[str, Any]] = []
    fail: tuple[str, int, dict[str, Any], str] | None = None     # (步骤, 状态, 响应, 我方判明的原因)
    cfg = await broker_config() if rec.get("relay") else None
    app_id = str((cfg or {}).get("app_id") or "")

    if ch == "whatsapp":
        waba, phone = str(a.get("waba_id") or ""), str(a.get("phone_number_id") or "")
        if repair:
            await _graph("POST", f"{waba}/subscribed_apps", token, body={})
            if sec.get("pin"):
                await _graph("POST", f"{phone}/register", token,
                             body={"messaging_product": "whatsapp", "pin": sec["pin"]})
        st, d = await _graph("GET", phone, token, params={
            "fields": "display_phone_number,verified_name,code_verification_status,quality_rating,platform_type"})
        checks.append(_check("token", "授权有效", _ok(st, d), str(d.get("verified_name") or "")))
        if not _ok(st, d):
            fail = ("token", st, d, "")
        else:
            cvs = str(d.get("code_verification_status") or "")
            num_ok = cvs in ("", "VERIFIED") and str(d.get("platform_type") or "CLOUD_API") == "CLOUD_API"
            checks.append(_check("number", "号码状态", num_ok, str(d.get("display_phone_number") or "")))
            if not num_ok:
                fail = ("number", st, {"code_verification_status": cvs or "NOT_REGISTERED"}, "number_unverified")
        st, d = await _graph("GET", f"{waba}/subscribed_apps", token)
        sub_ok = _ok(st, d) and _app_listed(d, app_id)
        checks.append(_check("webhook", "消息订阅", sub_ok))
        if not sub_ok and fail is None:
            fail = ("subscribe", st, d, "" if not _ok(st, d) else "permission_missing")
    elif ch in ("messenger", "instagram"):
        page = str(a.get("page_id") or "")
        if repair:
            await _graph("POST", f"{page}/subscribed_apps", token, body={"subscribed_fields": _SUB_FIELDS})
        st, d = await _graph("GET", page, token, params={"fields": "id,name,instagram_business_account{id,username}"})
        checks.append(_check("token", "授权有效", _ok(st, d), str(d.get("name") or "")))
        if not _ok(st, d):
            fail = ("token", st, d, "")
        elif ch == "instagram":
            ig = _dict(d.get("instagram_business_account"))
            ig_ok = str((ig or {}).get("id") or "") == str(a.get("ig_id") or "")
            checks.append(_check("instagram", "Instagram 账号关联", ig_ok,
                                 f"@{(ig or {}).get('username')}" if (ig or {}).get("username") else ""))
            if not ig_ok:
                fail = ("instagram", st, d, "ig_not_linked")
        st, d = await _graph("GET", f"{page}/subscribed_apps", token)
        rows = [x for x in (d.get("data") or []) if isinstance(x, dict)]
        sub_ok = _ok(st, d) and _app_listed(d, app_id) and any(
            "messages" in (x.get("subscribed_fields") or []) for x in rows
            if not app_id or str(x.get("id") or "") == app_id)
        checks.append(_check("webhook", "消息订阅", sub_ok))
        if not sub_ok and fail is None:
            fail = ("subscribe", st, d, "" if not _ok(st, d) else "permission_missing")
    elif ch == "telegram":
        url = telegram_webhook_url()
        if repair and url.startswith("https://"):
            await _tg(token, "setWebhook", {"url": url, "secret_token": sec.get("webhook_secret", ""),
                                            "allowed_updates": ["message"], "max_connections": 10})
        st, d = await _tg(token, "getMe")
        me = _dict(d.get("result"))
        checks.append(_check("token", "授权有效", _ok(st, d), f"@{me.get('username')}" if me.get("username") else ""))
        if not _ok(st, d):
            fail = ("token", st, d, "")
        st, d = await _tg(token, "getWebhookInfo")
        info = _dict(d.get("result"))
        recent_err = bool(info.get("last_error_message")) and (
            time.time() - float(info.get("last_error_date") or 0) < 3600)
        hook_ok = _ok(st, d) and str(info.get("url") or "") == url and not recent_err
        checks.append(_check("webhook", "消息推送地址", hook_ok))
        if not hook_ok and fail is None:
            fail = ("webhook", st, {"ok": False, "description": str(info.get("last_error_message") or "")} if
                    _ok(st, d) else d, "webhook_failed" if _ok(st, d) else "")

    if rec.get("relay"):
        relay_ok = cfg is not None
        checks.append(_check("relay", "消息中转", relay_ok))
        if not relay_ok and fail is None:
            fail = ("relay", 0, {}, "network")

    diag: dict[str, Any] | None = None
    if fail is not None:
        step, st, d, reason = fail
        diag = await diagnose.diagnose(ch, step, st, d, reason=reason)
    expires_at = int(rec.get("expires_at") or 0)
    if diag is None and expires_at and expires_at < time.time():
        diag = await diagnose.diagnose(ch, "token", reason="token_invalid")
    await creds.update_public(eid, ch, status="ok" if diag is None else "error",
                              last_check={"at": int(time.time()), "ok": diag is None,
                                          "kind": diag["kind"] if diag else ""})
    return {"checks": checks, "diagnosis": diag, "connection": await _public(eid, ch)}


async def _public(eid: int, ch: str) -> dict[str, Any] | None:
    return (await creds.load_all_public(eid)).get(ch)


@router.post("/api/dashboard/channels/connect/{key}/selftest")
async def connect_selftest(key: str, body: ConnectSelftestBody | None = None,
                           user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    ch = _key(key, base.OVERSEAS)
    eid = await _eid_for(user)
    if await creds.load(eid, ch) is None:
        raise HTTPException(status_code=404, detail="这个通道还没有通过授权连接")
    res = await run_selftest(eid, ch, repair=bool(body and body.repair))
    return {"status": "done", "channel": ch, **res}


# ── 断开 ──────────────────────────────────────────────────────────────────────
@router.post("/api/dashboard/channels/connect/{key}/disconnect")
async def connect_disconnect(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """退订平台推送 → 撤中央路由 → 删本机令牌。平台侧失败也照样删本机（如实告知要去平台后台移除）。"""
    ch = _key(key, base.OVERSEAS)
    eid = await _eid_for(user)
    rec = await creds.load(eid, ch)
    if rec is None:
        raise HTTPException(status_code=404, detail="这个通道还没有通过授权连接（手动填写的配置请联系安装同事修改）")
    sec = rec.get("secrets") or {}
    a = rec.get("assets") or {}
    token = sec.get("token", "")
    remote_ok = True
    if token:
        if ch == "whatsapp":
            st, d = await _graph("DELETE", f"{a.get('waba_id')}/subscribed_apps", token)
            remote_ok = _ok(st, d)
        elif ch in ("messenger", "instagram"):
            other = "instagram" if ch == "messenger" else "messenger"
            o = (await creds.load_all_public(eid)).get(other) or {}
            if str((o.get("assets") or {}).get("page_id") or "") != str(a.get("page_id") or ""):
                st, d = await _graph("DELETE", f"{a.get('page_id')}/subscribed_apps", token)
                remote_ok = _ok(st, d)
        elif ch == "telegram":
            st, d = await _tg(token, "deleteWebhook", {"drop_pending_updates": False})
            remote_ok = _ok(st, d)
    else:
        remote_ok = False
    if rec.get("relay"):
        await _broker("POST", "/channels/meta/unroute", {"channel": ch, "assets": a})
    from poc_pharma.shared import channel_trial
    await channel_trial.mark_served(ch)      # 断开再连 = 老渠道（不进试运行）
    await creds.delete(eid, ch)
    await creds.refresh_overlay()
    _log("channel_disconnect", channel=ch, operator=_who(user), remote_ok=remote_ok)
    note = "已断开：平台不会再把消息推到本系统，本机已删除令牌" if remote_ok else (
        "本机已删除令牌；平台侧退订没有成功（授权可能已失效）。如需彻底解除，请在 Meta 商务设置 → "
        "已连接的应用（Telegram 在 @BotFather）里移除本应用")
    return {"ok": True, "remote_ok": remote_ok, "note": note}


# ── 后台：刷新覆盖层 + 拉中继事件 + 到期/失效提醒 ───────────────────────────────────
async def _notify_boss(key: str, text: str, ttl: int = 86400) -> None:
    try:
        r = await base.redis()
        if not await r.set(f"chanconn:notified:{key}", "1", nx=True, ex=ttl):
            return
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import tenant
        eid = await tenant.own_eid()
        # 改由 Argus（安全值守）只告诉老板；到期 / 失效与 Argus 周期检查同一去重键（不重复）
        from poc_pharma.shared import argus
        f = _argus_finding(key, text)
        if f is not None and await argus.signal(eid, f):
            return
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(text, from_agent="secretary", eid=eid)
    except Exception:  # noqa: BLE001
        pass


def _argus_finding(key: str, text: str) -> Any:
    """_notify_boss 的键 → Argus 发现（与 argus_checks 的 auth.channels / auth.publish 同一去重键）。认不出 → None。"""
    from poc_pharma.shared import argus
    kind, _, rest = str(key).partition(":")
    table = {"expiring": ("auth.channels", f"auth.exp:{rest}", "medium", "海外通道授权快到期", 0),
             "broken": ("auth.channels", f"auth.broken:{rest}", "high", "海外通道连接异常", 0),
             "revoked": ("auth.revoked", f"auth.revoked:{rest}", "high", "海外通道授权已被撤销", 7 * 86400),
             "pubexpiring": ("auth.publish", f"auth.pubexp:{rest}", "medium", "发布平台授权快到期", 0),
             "pubbroken": ("auth.publish", f"auth.pubbroken:{rest}", "high", "发布平台连接异常", 0),
             "pubrevoked": ("auth.revoked", f"auth.pubrevoked:{rest}", "high", "发布平台授权已被撤销", 7 * 86400),
             "pubpurged": ("auth.revoked", f"auth.pubpurged:{rest}", "high", "发布平台授权已被撤销", 7 * 86400)}
    t = table.get(kind)
    if t is None:
        return None
    return argus.Finding(t[0], t[1], t[2], t[3], text, ttl=t[4])


async def _handle_revoke(item: dict[str, Any]) -> None:
    """中央转来的撤销指令（用户在 Facebook 删除了应用/要求删数据）：删本机令牌并告诉老板。"""
    from poc_pharma.shared import tenant
    ch = str(item.get("channel") or "")
    if ch in creds.PUBLISH_KEYS:          # 发布连接：按授权用户哈希核对后删本机令牌
        from poc_pharma.channels import publish_connect
        await publish_connect.handle_revoke(item)
        return
    eid = await tenant.own_eid()
    if ch not in META_CHANNELS or not eid:
        return
    pub = (await creds.load_all_public(int(eid))).get(ch)
    if not pub:
        return
    ids = {str(v) for v in (pub.get("assets") or {}).values()}
    if str(item.get("asset") or "") not in ids:
        return
    await creds.delete(int(eid), ch)
    await creds.refresh_overlay()
    _log("channel_revoked", channel=ch)
    await _notify_boss(f"revoked:{ch}", f"{base.CHANNEL_NAMES[ch]} 的授权已在 Facebook 侧被移除，本机已删除令牌。"
                                        "如需继续使用，请在「系统状态 → 消息渠道」里重新连接。")


async def relay_once() -> int:
    """拉一批中继事件并派发。返回条数；中央不可达 → -1。"""
    st, d = await _broker("POST", "/channels/meta/events", {"max": 50}, timeout=10.0)
    if st != 200:
        return -1
    n = 0
    for ev in d.get("events") or []:
        if not isinstance(ev, dict):
            continue
        if isinstance(ev.get("lucia_revoke"), dict):
            await _handle_revoke(ev["lucia_revoke"])
            continue
        if meta.channel_of(ev) in creds.relay_channels():
            meta.dispatch_payload(ev)
            n += 1
    return n


async def health_round() -> None:
    """每 6 小时：到期前 7 天提醒；授权失效（自检判 token_invalid）提醒一次/天。"""
    from poc_pharma.shared import tenant
    eid = None if tenant.is_multi_tenant_sync() else await tenant.own_eid()
    if not eid:
        return
    for ch, pub in (await creds.load_all_public(int(eid))).items():
        if ch not in base.OVERSEAS:
            continue     # 钉钉 / LINE / Zalo / Slack / Teams / 邮件走粘贴凭证（connect_creds），这里的自检只认四个海外通道
        name = base.CHANNEL_NAMES.get(ch, ch)
        exp = int(pub.get("expires_at") or 0)
        if exp and 0 < exp - time.time() < 7 * 86400:
            days = max(1, int((exp - time.time()) // 86400))
            await _notify_boss(f"expiring:{ch}", f"{name} 的授权将在 {days} 天后到期，请在「系统状态 → 消息渠道」里重新授权，"
                                                 "否则到期后消息会收发不了。")
        try:
            res = await run_selftest(int(eid), ch)
        except Exception as exc:  # noqa: BLE001
            print(f"[channels] 定时自检失败: {type(exc).__name__}")
            continue
        diag = res.get("diagnosis")
        if diag and diag.get("kind") in ("token_invalid", "permission_missing"):
            await _notify_boss(f"broken:{ch}", f"{name} 连接异常：{diag['title']}。{diag['next']}")


async def background_loop() -> None:
    """main 生命周期里常驻：60 秒刷覆盖层（重启后自动点亮已授权通道）+ 有中继通道时 2 秒拉一次 + 6 小时体检。"""
    await asyncio.sleep(2)
    last_overlay = last_health = 0.0
    fails = idle = 0
    while True:
        try:
            now = time.monotonic()
            if now - last_overlay >= 60:
                await creds.refresh_overlay()
                last_overlay = now
            if now - last_health >= 6 * 3600 and last_overlay:
                last_health = now
                await health_round()
            if creds.relay_channels() and broker_base():
                n = await relay_once()
                fails = fails + 1 if n < 0 else 0
                idle = 0 if n > 0 else min(idle + 1, 3)
                # 有事件=0.5 秒接着拉；空闲逐步放到 5 秒（Messenger 要求 30 秒内回应·留足余量）；中央不通指数退避
                await asyncio.sleep(min(60, 2 ** fails) if n < 0 else (0.5 if n > 0 else 2 + idle))
            else:
                await asyncio.sleep(15)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台循环绝不退出
            print(f"[channels] 授权连接后台循环异常(继续): {type(exc).__name__}")
            await asyncio.sleep(10)
