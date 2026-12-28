"""CRM 连接：系统页「CRM」一组的接口 + 同事起草回写的内部接口。

老板专属（界面「系统状态 → CRM」）：
  GET  /api/dashboard/crm/connections            七家：能不能连 / 即将开放的原因 / 当前连接（不含任何令牌）/ 数据截至 / 接口变化提示
  POST /api/dashboard/crm/{家}/start             OAuth 五家：开授权会话 → 对方官方授权页（Dynamics 要填环境地址）
  POST /api/dashboard/crm/{家}/progress          轮询：waiting / done / failed（done = 已加密存本机 + 已自检 + 首次同步已在后台开跑）
  POST /api/dashboard/crm/{家}/credentials       纷享销客 / 销售易：粘贴客户自建应用的凭证（先试换一次令牌·通过才加密存本机·不经中央）
  POST /api/dashboard/crm/{家}/selftest          健康检查（令牌能不能用·必要时经中央刷新）
  POST /api/dashboard/crm/{家}/sync              重新同步（失败一键重跑·后台跑·不等）
  POST /api/dashboard/crm/{家}/sync/stop         暂停同步（这一页处理完就停·下次从这一页接着翻）
  GET  /api/dashboard/crm/{家}/logs              同步日志（哪次 / 谁触发 / 各类拉了多少 / 失败原因 / 有没有没翻完）
  POST /api/dashboard/crm/{家}/disconnect        断开：请对方作废授权（经中央·先核归属）+ 删本机令牌 + 删同步来的数据 + 业务全景连带删
内部（同事 → main·内部服务令牌·只认对话中枢会话）：
  POST /api/internal/crm                         op=draft：起草回写 → 确认卡（shared/crm_writeback）

凭证没配（中央没登记这家的应用 / 国内两家没核实）= 「即将开放」，本机一个请求都不发给对方。
多企业共享部署（中央多租户）不开放：CRM 连接只在客户自己的独立实例上做。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import crm_model as cm
from poc_pharma.shared import crm_store as store
from poc_pharma.shared import crm_sync

router = APIRouter()
SESSION_TTL = 1200
_SID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_DYN_ENV = re.compile(r"^https://[a-z0-9][a-z0-9-]{0,62}\.crm[0-9]{0,2}\.dynamics\.com$")
TOOL = "log_to_crm"
CAP_GROUP = "customers"

MSG = {
    "no_key": "没有这个 CRM",
    "multi": "当前是多企业共享部署，CRM 需要在企业自己的独立实例上连接",
    "off": "老板已关闭 CRM 连接（在「员工与权限 › 权限开关」里打开）",
    "no_enc": "本机还没有配置加密密钥，为安全起见暂不保存 CRM 的令牌，请联系服务台",
    "no_broker": "本机没有连接服务商中心，暂时不能连接 CRM",
    "broker_down": "暂时连不上服务商中心，请稍后再试",
    "soon": "即将开放：服务商正在完成这家 CRM 的开发者审核",
    "soon_cn": "即将开放：这家的接口正在用真实账号核对，核对完就能连接",
    "too_many": "尝试次数太多，请一小时后再试",
    "not_connected": "这家 CRM 还没有连接",
    "bad_env": "环境地址格式不对：应是 https://你的组织名.crm.dynamics.com 这样（在 Power Platform 管理中心的环境详情里能看到）",
    "need_env": "请先填写 Dynamics 365 的环境地址",
    "session": "授权会话不存在或已过期，请重新开始",
    "not_creds": "这家 CRM 用官方授权页连接，不用粘贴凭证",
    "not_oauth": "这家 CRM 用粘贴凭证连接",
    "bad_field": "「{f}」格式不对",
    "creds_fail": "用这些凭证换令牌没有成功（{why}），请核对后再试",
    "busy": "这家正在同步，等这一轮跑完再点",
    "disconnected": "已断开：本机已删除 {name} 的令牌和同步来的数据，之后不会再读写 {name}。",
    "disconnected_local": "已断开：本机已删除 {name} 的令牌和同步来的数据。{name} 那边的授权请到它的应用 / 集成设置里移除本应用。",
}
# 粘贴凭证两家要填什么（界面按这张表出输入框；secret=机密·加密存本机）
CREDS_FIELDS: dict[str, list[dict[str, Any]]] = {
    "fxiaoke": [{"key": "app_id", "label": "应用 ID（appId）", "secret": False, "re": r"^[A-Za-z0-9_-]{4,80}$"},
                {"key": "app_secret", "label": "应用密钥（appSecret）", "secret": True, "re": r"^[A-Za-z0-9_-]{8,128}$"},
                {"key": "permanent_code", "label": "永久授权码（permanentCode）", "secret": True,
                 "re": r"^[A-Za-z0-9_+/=-]{8,256}$"},
                {"key": "open_user_id", "label": "调用接口的纷享账号编号（openUserId）", "secret": False,
                 "re": r"^[A-Za-z0-9_.:-]{4,80}$"}],
    "xiaoshouyi": [{"key": "client_id", "label": "应用 Client ID", "secret": False, "re": r"^[A-Za-z0-9_-]{4,80}$"},
                   {"key": "client_secret", "label": "应用 Client Secret", "secret": True, "re": r"^[A-Za-z0-9_-]{8,128}$"},
                   {"key": "username", "label": "集成账号（登录名）", "secret": False, "re": r"^[^\s]{3,120}$"},
                   {"key": "password", "label": "集成账号密码 + 安全令牌", "secret": True, "re": r"^[^\s]{4,200}$"}],
}


class CrmConnectStartBody(BaseModel):
    lang: str | None = Field(default=None, max_length=8)
    env_url: str | None = Field(default=None, max_length=200)      # Dynamics 365 环境地址
    login: str | None = Field(default=None, max_length=12)         # Salesforce：production / sandbox


class CrmConnectSessionBody(BaseModel):
    session: str = Field(max_length=80)


class CrmConnectCredsBody(BaseModel):
    fields: dict[str, str] = Field(default_factory=dict)


class CrmInternalBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    chat_id: str = ""
    op: str = ""
    params: dict[str, Any] = {}


def _p(key: str) -> str:
    if key not in cm.PROVIDERS:
        raise HTTPException(status_code=404, detail=MSG["no_key"])
    return key


async def _eid(user: dict[str, Any]) -> int:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        raise HTTPException(status_code=409, detail=MSG["multi"])
    eid = await tenant.own_eid()
    if not eid:
        raise HTTPException(status_code=409, detail="本机还没有企业信息，请先完成开通")
    if user.get("enterprise_id") not in (None, eid):
        raise HTTPException(status_code=403, detail="无权操作此企业")
    return int(eid)


def _who(user: dict[str, Any]) -> str:
    return str(user.get("account") or user.get("user_id") or "boss")


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


# ── 中央配置 ──────────────────────────────────────────────────────────────────
_CFG: dict[str, Any] = {"at": 0.0, "data": None}


async def broker_config(force: bool = False) -> dict[str, Any] | None:
    """中央说哪几家能连（5 分钟缓存·拿不到 → None；中央还没这条路由 → 当全部即将开放）。"""
    if not force and _CFG["data"] is not None and time.time() - float(_CFG["at"]) < 300:
        return dict(_CFG["data"])
    from poc_pharma.channels import connect
    if not connect.broker_base():
        return None
    st, d = await connect._broker("GET", "/crm/config", timeout=8.0)
    if st == 404:
        d = {"available": {}}
    elif st != 200 or not isinstance(d.get("available"), dict):
        return None
    _CFG.update(at=time.time(), data=d)
    return dict(d)


def why_unavailable(p: str, cfg: dict[str, Any] | None) -> tuple[str, bool]:
    """(不能连的原因, 是不是「即将开放」)。空串 = 能连。"""
    from poc_pharma.channels import connect
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        return MSG["multi"], False
    if not crm_sync.enabled():
        return MSG["off"], False
    if not store.encryption_ready():
        return MSG["no_enc"], False
    if not connect.broker_base():
        from poc_pharma.shared import edition
        return edition.own_app_or(MSG["no_broker"]), False
    if cfg is None:
        return MSG["broker_down"], False
    if not (cfg.get("available") or {}).get(p):
        return (MSG["soon_cn"] if p in cm.CREDS_PROVIDERS else MSG["soon"]), True
    return "", False


def _conn_view(rec: dict[str, Any] | None) -> dict[str, Any] | None:
    if not rec:
        return None
    keep = ("method", "label", "connected_at", "connected_by", "status", "error", "last_check", "last_sync", "counts",
            "data_as_of", "api_notice", "fails")
    out = {k: rec.get(k) for k in keep if k in rec}
    ls = out.get("last_sync") or {}
    if isinstance(ls, dict) and ls.get("kind"):
        out["last_sync"] = {**ls, "kind_cn": crm_sync.KIND_CN.get(str(ls["kind"]), str(ls["kind"]))}
    return out


@router.get("/api/dashboard/crm/connections")
async def crm_connections(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import crm_adapters as ca
    from poc_pharma.shared import tenant
    multi = tenant.is_multi_tenant_sync()
    eid = None if multi else await tenant.own_eid()
    conns = await store.load_all_public(int(eid)) if eid else {}
    cfg = None if multi or not crm_sync.enabled() else await broker_config()
    out = []
    for p, meta in cm.PROVIDERS.items():
        why, soon = why_unavailable(p, cfg)
        ad = ca.get(p)
        row: dict[str, Any] = {"key": p, "name": meta["name"], "method": meta["auth"], "available": not why,
                               "unavailable_reason": why, "coming_soon": soon, "connection": _conn_view(conns.get(p)),
                               "reads": list(ad.reads), "writes": sorted(ad.writes)}
        if p in CREDS_FIELDS:
            row["fields"] = [{k: f[k] for k in ("key", "label", "secret")} for f in CREDS_FIELDS[p]]
        if p == "dynamics":
            row["needs_env"] = True
        if p == "salesforce":
            row["sandbox_ok"] = True
        out.append(row)
    return {"enabled": crm_sync.enabled(), "providers": out}


# ── OAuth 五家：开授权会话 → 轮询取回 ───────────────────────────────────────────
@router.post("/api/dashboard/crm/{key}/start")
async def crm_start(key: str, body: CrmConnectStartBody | None = None,
                    user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.channels import base, connect
    p = _p(key)
    if p not in cm.OAUTH_PROVIDERS:
        raise HTTPException(status_code=400, detail=MSG["not_oauth"])
    eid = await _eid(user)
    why, soon = why_unavailable(p, await broker_config())
    if why:
        raise HTTPException(status_code=409, detail=why)
    who = _who(user)
    payload: dict[str, Any] = {"initiator": f"{eid}:{who}", "lang": (body.lang if body else None) or "zh"}
    if p == "dynamics":
        env = str((body.env_url if body else "") or "").strip().rstrip("/").lower()
        if not env:
            raise HTTPException(status_code=400, detail=MSG["need_env"])
        if not _DYN_ENV.match(env):
            raise HTTPException(status_code=400, detail=MSG["bad_env"])
        payload["env_url"] = env
    if p == "salesforce" and body and body.login == "sandbox":
        payload["login"] = "sandbox"
    st, d = await connect._broker("POST", f"/crm/{p}/start", payload)
    if st == 409:
        raise HTTPException(status_code=409, detail=MSG["soon"])
    if st == 429:
        raise HTTPException(status_code=429, detail=MSG["too_many"])
    if st == 400:
        raise HTTPException(status_code=400, detail=MSG["bad_env"])
    sid, launch = str(d.get("session") or ""), str(d.get("launch_url") or "")
    if st != 200 or not _SID.match(sid) or not launch.startswith("https://"):
        raise HTTPException(status_code=502, detail=MSG["broker_down"])
    await base.kv_set(f"crm:sess:{sid}", json.dumps({"eid": eid, "who": who, "p": p, "at": int(time.time())}),
                      SESSION_TTL)
    _log("crm_connect_start", provider=p, operator=who)
    return {"session": sid, "launch_url": launch, "expires_in": int(d.get("expires_in") or 900)}


async def _sess(sid: str, eid: int, who: str, p: str) -> None:
    from poc_pharma.channels import base
    raw = await base.kv_get(f"crm:sess:{sid}") if _SID.match(sid or "") else None
    try:
        d = json.loads(raw) if raw else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or d.get("eid") != eid or d.get("who") != who or d.get("p") != p:
        raise HTTPException(status_code=404, detail=MSG["session"])


def _fail_reason(err: dict[str, Any]) -> str:
    reason = str(err.get("reason") or "")
    return {"cancelled": "授权被取消了", "expired": "授权会话已过期，请重新开始", "identify": "核对不了授权的是哪个账号",
            "bad_region": "这个数据中心暂不支持"}.get(reason, "对方没有完成授权")


async def _after_connect(eid: int, p: str) -> dict[str, Any]:
    chk = await crm_sync.probe(eid, p)
    if chk["ok"]:
        await crm_sync.start_sync(eid, p)          # 首次全量同步：后台分批跑（每页落游标·可暂停续跑·不拖慢主服务）
    return chk


@router.post("/api/dashboard/crm/{key}/progress")
async def crm_progress(key: str, body: CrmConnectSessionBody,
                       user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.channels import base, connect
    p = _p(key)
    eid, who = await _eid(user), _who(user)
    await _sess(body.session, eid, who, p)
    cached = await base.kv_get(f"crm:result:{body.session}")
    if cached:
        return dict(json.loads(cached))
    st, d = await connect._broker("POST", f"/crm/{p}/pickup", {"session": body.session})
    if st == 0 or st >= 500:
        return {"status": "waiting"}
    if st in (404, 410):
        return {"status": "failed", "reason": MSG["session"]}
    status = str(d.get("status") or "")
    if st != 200 or status == "failed":
        res = {"status": "failed", "reason": _fail_reason(connect._dict(d.get("error")))}
        await base.kv_set(f"crm:result:{body.session}", json.dumps(res, ensure_ascii=False), SESSION_TTL)
        return res
    if status in ("waiting", "done"):
        return {"status": "waiting" if status == "waiting" else "failed",
                **({} if status == "waiting" else {"reason": MSG["session"]})}
    b = connect._dict(d.get("bundle"))
    if not b.get("token") or not b.get("refresh"):
        return {"status": "failed", "reason": "对方没有给出可用的授权"}
    record = {"method": "oauth", "label": cm.clip(b.get("label"), 120), "u": str(b.get("u") or ""),
              "api_base": str(b.get("api_base") or ""), "connected_by": who, "connected_at": int(time.time()),
              "expires_at": int(b.get("expires_at") or 0), "scopes": list(b.get("scopes") or [])[:40], "status": "ok",
              "extra": {k: str(b.get(k) or "") for k in ("accounts_server", "login") if b.get(k)}}
    try:
        await store.save_conn(eid, p, record, {"token": str(b["token"]), "refresh": str(b["refresh"])})
    except store.NotEncryptedError:
        raise HTTPException(status_code=409, detail=MSG["no_enc"]) from None
    await crm_sync.clear_state(eid, p)
    chk = await _after_connect(eid, p)
    done: dict[str, Any] = {"status": "done", "label": record["label"], "check": chk}
    await base.kv_set(f"crm:result:{body.session}", json.dumps(done, ensure_ascii=False), SESSION_TTL)
    _log("crm_connected", provider=p, operator=who)
    return done


# ── 纷享销客 / 销售易：粘贴客户自建应用的凭证 ───────────────────────────────────────
@router.post("/api/dashboard/crm/{key}/credentials")
async def crm_credentials(key: str, body: CrmConnectCredsBody,
                          user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import crm_adapters as ca
    p = _p(key)
    if p not in CREDS_FIELDS:
        raise HTTPException(status_code=400, detail=MSG["not_creds"])
    eid, who = await _eid(user), _who(user)
    why, _soon = why_unavailable(p, await broker_config())
    if why:
        raise HTTPException(status_code=409, detail=why)
    sec: dict[str, str] = {}
    for f in CREDS_FIELDS[p]:
        v = str((body.fields or {}).get(f["key"]) or "").strip()
        if not re.match(f["re"], v):
            raise HTTPException(status_code=400, detail=MSG["bad_field"].format(f=f["label"]))
        sec[f["key"]] = v
    try:            # 先试换一次令牌：通过才存（客户自己的应用·直连对方·不经中央）
        if p == "fxiaoke":
            tok, corp, exp = await ca.Fxiaoke().token(sec, ca.Fxiaoke.DEFAULT_BASE)
            extra = {"corp_id": corp, "open_user_id": sec["open_user_id"]}
            api_base = ca.Fxiaoke.DEFAULT_BASE
        else:
            tok, exp = await ca.Xiaoshouyi().token(sec)
            extra, api_base = {}, ca.Xiaoshouyi.DEFAULT_BASE
    except ca.CrmError as e:
        raise HTTPException(status_code=400, detail=MSG["creds_fail"].format(
            why=crm_sync.KIND_CN.get("reconnect" if e.kind == "auth" else e.kind, e.kind))) from None
    label = sec.get("username") or sec.get("app_id") or cm.PROVIDERS[p]["name"]
    record = {"method": "creds", "label": cm.clip(label, 80), "api_base": api_base, "connected_by": who,
              "connected_at": int(time.time()), "expires_at": int(time.time()) + int(exp), "status": "ok",
              "extra": extra}
    try:
        await store.save_conn(eid, p, record, {**sec, "token": tok})
    except store.NotEncryptedError:
        raise HTTPException(status_code=409, detail=MSG["no_enc"]) from None
    await crm_sync.clear_state(eid, p)
    chk = await _after_connect(eid, p)
    _log("crm_connected", provider=p, operator=who, method="creds")
    return {"status": "done", "label": record["label"], "check": chk}


# ── 自检 / 同步 / 日志 / 断开 ───────────────────────────────────────────────────
async def _need_conn(eid: int, p: str) -> dict[str, Any]:
    rec = (await store.load_all_public(eid)).get(p)
    if not rec:
        raise HTTPException(status_code=404, detail=MSG["not_connected"])
    return rec


@router.post("/api/dashboard/crm/{key}/selftest")
async def crm_selftest(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    p = _p(key)
    eid = await _eid(user)
    await _need_conn(eid, p)
    chk = await crm_sync.probe(eid, p)
    return {**chk, "kind_cn": crm_sync.KIND_CN.get(chk["kind"], chk["kind"]) if chk["kind"] else "",
            "connection": _conn_view((await store.load_all_public(eid)).get(p))}


@router.post("/api/dashboard/crm/{key}/sync")
async def crm_sync_now(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    p = _p(key)
    eid = await _eid(user)
    rec = await _need_conn(eid, p)
    if not crm_sync.enabled():
        raise HTTPException(status_code=409, detail=MSG["off"])
    if rec.get("status") == "error":             # 授权失效的先自检一次（老板可能刚在对方那边恢复了）
        chk = await crm_sync.probe(eid, p)
        if not chk["ok"]:
            raise HTTPException(status_code=409, detail=crm_sync.NOTE_TEXT["reconnect"].format(
                name=cm.PROVIDERS[p]["name"]))
    if not await crm_sync.start_sync(eid, p):
        raise HTTPException(status_code=409, detail=MSG["busy"])
    _log("crm_sync_manual", provider=p, operator=_who(user))
    return {"ok": True, "started": True}


@router.post("/api/dashboard/crm/{key}/sync/stop")
async def crm_sync_stop(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    p = _p(key)
    eid = await _eid(user)
    await _need_conn(eid, p)
    await crm_sync.stop_sync(eid, p)
    return {"ok": True}


@router.get("/api/dashboard/crm/{key}/logs")
async def crm_logs(key: str, limit: int = 30, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    p = _p(key)
    eid = await _eid(user)
    rows = await store.sync_logs(eid, p, limit)
    for r in rows:
        if r.get("kind"):
            r["kind_cn"] = crm_sync.KIND_CN.get(str(r["kind"]), str(r["kind"]))
    return {"logs": rows}


@router.post("/api/dashboard/crm/{key}/disconnect")
async def crm_disconnect(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.channels import connect
    p = _p(key)
    eid, who = await _eid(user), _who(user)
    rec = await store.load_conn(eid, p)
    if rec is None:
        raise HTTPException(status_code=404, detail=MSG["not_connected"])
    await crm_sync.stop_sync(eid, p)              # 正在跑的那一轮先停下
    revoked = False
    sec = rec.get("secrets") or {}
    if p in cm.OAUTH_PROVIDERS and sec.get("refresh"):
        extra = dict(rec.get("extra") or {})
        st, d = await connect._broker("POST", f"/crm/{p}/revoke", {
            "token": sec["refresh"], "api_base": rec.get("api_base") or "",
            "accounts_server": extra.get("accounts_server") or "", "login": extra.get("login") or ""})
        revoked = st == 200 and bool(d.get("revoked"))
    await store.delete_conn(eid, p)
    try:
        n = await store.delete_provider(eid, p)
    except Exception:  # noqa: BLE001 - 库一时不通：令牌已删（读写都停了），数据下次断开 / 运维再清
        n = 0
    await crm_sync.forget_bizview(eid, p, by=who)
    await crm_sync.clear_state(eid, p)
    _log("crm_disconnected", provider=p, operator=who, revoked=revoked, records=n)
    name = cm.PROVIDERS[p]["name"]
    return {"ok": True, "revoked": revoked,
            "note": MSG["disconnected" if revoked else "disconnected_local"].format(name=name)}


# ── 内部：同事起草回写（只认对话中枢会话·认人与能力在这里再核一遍）───────────────────────
async def capability_allowed(user: dict[str, Any]) -> bool:
    """独立硬闸（不看 FF_RBAC）：个人 > 角色 > 出厂表（与 compute_api 同口径·能力组「客户资料与跟进」）。"""
    role = str(user.get("role") or "default")
    if role == "boss":
        return True
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT subject, allowed FROM capability_policy WHERE enterprise_id=$1 AND group_key=$2 "
                "AND subject = ANY($3::text[])", user["enterprise_id"], CAP_GROUP,
                [f"user:{user['user_id']}", f"role:{role}"])
        got = {str(r["subject"]): bool(r["allowed"]) for r in rows}
        if f"user:{user['user_id']}" in got:
            return got[f"user:{user['user_id']}"]
        if f"role:{role}" in got:
            return got[f"role:{role}"]
    except Exception:  # noqa: BLE001 - 读不到 → 出厂表
        pass
    from poc_pharma.shared import rbac
    tools = rbac.ROLE_TOOLS.get(role, rbac.ROLE_TOOLS["default"])
    return tools == rbac._ALL or TOOL in tools


@router.post("/api/internal/crm", include_in_schema=False)
async def internal_crm(body: CrmInternalBody, request: Request) -> dict[str, Any]:
    from poc_pharma import sys_actions_api as sa
    await sa._internal_ok(request)
    try:
        user = await sa._user_from_chat(body.chat_id)
    except ValueError:
        return {"error": "CRM 回写要在 Lucia 网页版或桌面端的对话里确认（飞书、企业微信等渠道里暂不支持）。"}
    if body.op != "draft":
        return {"error": "未知操作"}
    if not await capability_allowed(user):
        return {"error": "你的账号还没有「客户资料与跟进」这项能力，需要老板在「员工与权限 › 能力权限」里打开。"}
    from poc_pharma.shared import crm_writeback
    try:
        return await crm_writeback.draft(user, body.chat_id, dict(body.params or {}))
    except Exception as exc:  # noqa: BLE001
        _log("crm_draft_error", err=type(exc).__name__)
        return {"error": "这次没起草成，稍后再试。"}


__all__ = ["CREDS_FIELDS", "MSG", "broker_config", "capability_allowed", "router", "why_unavailable"]
