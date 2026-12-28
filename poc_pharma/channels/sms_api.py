"""短信渠道·面板接口——「渠道与数据」页的「短信」页签。

发一批短信 = 选模板（只按已审核模板发）→ 填号码与参数 →「确认卡」（看到号码数、模板、按样例填好的短信原文、退订名单会
跳过几个）→ 拿只对这一版内容有效 10 分钟的确认令牌 → 点发送 → Nova 风控（outbound_approval·risk_check 原样·命中先审批
不发）→ 逐个发。**价格红线**：按样例填好的短信原文过 rx_scrub——出现「受管制品名 + 价格」直接拒发（参数是原样发给运营商
的，抹不掉就不发）。再按**宽名单**（compute_guard.restricted_names：品名 / 通用名 / 品牌名 / 编号 / 批准文号 + 品类名）
判——名单读不到一律拒发；原文或参数里出现受管制名、且（去掉名字本身后）还有任何数字（「128/盒」这种没有货币符号的写法
rx_scrub 认不出）→ 拒发。确认令牌用完作废（缓存库 SET NX）；每号 / 每企业每天上限记进缓存库；审批单开头写明「模板 / 共
N 个号码」。权限：通知短信 = 老板 + 经理；营销短信与退订名单维护 = 老板。号码不进日志、不入库（退订名单只存指纹）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from poc_pharma.dashboard_api import _biz_viewer, _boss_only
from poc_pharma.shared import sms

router = APIRouter()
MAX_PHONES = 200
MSG = {
    "off": "短信还没开通：需要先在短信服务商那边备案签名、审核模板，再由安装同事配好凭证",
    # （需求）：界面上没有这个开关——老板在对话里开（sys_actions_api.FLAG_NAMES「短信渠道」）
    "disabled": "短信渠道已被关闭（企业总开关）。老板可以对 Nova 或 Esther 说「打开短信渠道」重新打开。",
    "no_template": "没有这个短信模板（模板要先在短信服务商那边审核通过，再登记到系统里）",
    "marketing_boss": "营销短信只有老板能发",
    "marketing_hours": "营销短信只在早 8 点到晚 9 点之间发",
    "no_phones": "请填至少一个有效的手机号",
    "too_many": "一次最多发 200 个号码",
    "bad_param": "模板参数不对：每项都要填，单项不超过 35 个字、不能换行",
    "rx_blocked": "短信里出现了受管制品类和价格，不能发送",
    "token_bad": "确认已过期或内容已改动，请重新打开确认卡再发送",
    "approval": "这批短信碰到了需要审批的内容，已提交审批单，老板批准后回到这里再点一次发送",
    "approval_failed": "这批短信碰到了需要审批的内容，但审批单没提交成功，没有发出，请稍后再试",
    "multi": "当前是多企业共享部署，需要在企业自己的独立实例上使用短信",
    "optout_bad": "手机号格式不对",
    "optout_added": "已加入退订名单：以后营销短信不再发给这个号码",
    "optout_removed": "已从退订名单移除",
}


class SmsBody(BaseModel):
    template_code: str = Field(max_length=30)
    phones: list[str] = Field(default_factory=list, max_length=1000)
    params: dict[str, str] = Field(default_factory=dict)


class SmsSendBody(SmsBody):
    token: str = Field(max_length=200)


class OptoutBody(BaseModel):
    phone: str = Field(max_length=30)
    action: str = Field(default="add", max_length=10)


async def _eid() -> int:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        raise HTTPException(status_code=409, detail=MSG["multi"])
    return int(await tenant.own_eid() or 0)


def _ready() -> None:
    if not sms.configured():
        raise HTTPException(status_code=409, detail=MSG["off"])
    if not sms.enabled():
        raise HTTPException(status_code=409, detail=MSG["disabled"])


@router.get("/api/dashboard/sms/status")
async def sms_status(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    n = None
    try:
        if sms.configured():
            n = await sms.optout_count(await _eid())
    except Exception:  # noqa: BLE001
        n = None
    is_boss = user.get("role") == "boss"
    return {"configured": sms.configured(), "enabled": sms.enabled(), "missing": sms.missing(),
            "sign_name": os.getenv("SMS_SIGN_NAME", "").strip(),
            "templates": [t for t in sms.templates() if t["kind"] == "notify" or is_boss],
            "optout_count": n, "can_marketing": is_boss, "marketing_hours_ok": sms.marketing_hours_ok(),
            "uplink": bool(os.getenv("SMS_UPLINK_TOKEN", "").strip())}


def _plan(body: SmsBody, user: dict[str, Any]) -> tuple[dict[str, Any], list[str], str]:
    """校验 → (模板, 去重后的号码, 按样例填好的原文)。不合格 → HTTPException。"""
    tpl = next((t for t in sms.templates() if t["code"] == body.template_code), None)
    if tpl is None:
        raise HTTPException(status_code=404, detail=MSG["no_template"])
    if tpl["kind"] == "marketing":
        if user.get("role") != "boss":
            raise HTTPException(status_code=403, detail=MSG["marketing_boss"])
        if not sms.marketing_hours_ok():
            raise HTTPException(status_code=409, detail=MSG["marketing_hours"])
    phones = list(dict.fromkeys(p for p in (sms.normalize_phone(x) for x in body.phones) if p))
    if not phones:
        raise HTTPException(status_code=400, detail=MSG["no_phones"])
    if len(phones) > MAX_PHONES:
        raise HTTPException(status_code=400, detail=MSG["too_many"])
    for k in tpl["params"]:
        v = str(body.params.get(k) or "")
        if not v.strip() or len(v) > 35 or re.search(r"[\r\n]", v):
            raise HTTPException(status_code=400, detail=MSG["bad_param"])
    return tpl, phones, sms.render(tpl, {k: str(body.params.get(k) or "") for k in tpl["params"]})


_DIGIT = re.compile(r"\d")


async def _rx_ok(text: str, params: dict[str, str] | None = None) -> bool:
    """能不能发（价格红线）：① 宽名单读不到 → 不能；② 原文 / 参数里有受管制名，且去掉名字本身后还有任何数字 → 不能
    （参数原样交给运营商，抹不掉就不发）；③ rx_scrub 会改动原文（品名 + 价格同现）→ 不能。判不了一律不能。"""
    try:
        from poc_pharma.shared import compute_guard
        names = await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001
        names = None
    if names is None:
        return False
    blob = "\n".join([text or "", *[str(v) for v in (params or {}).values()]])
    if compute_guard.has_rx(blob, names):
        rest = blob
        for n in sorted((n for n in names if n), key=len, reverse=True):
            rest = rest.replace(n, " ")
        if _DIGIT.search(rest):
            return False
    try:
        from poc_pharma.shared.rx_scrub import scrub_text
        return (await scrub_text(text)) == text
    except Exception:  # noqa: BLE001
        return False


_USED_LOCAL: dict[str, float] = {}


async def _claim_token(token: str) -> bool:
    """确认令牌只能用一次（真正开始发之前占用·10 分钟有效期内再用同一张令牌 → False）。缓存库不可用退进程内。"""
    k = "sms:tok:" + hashlib.sha256(str(token or "").encode()).hexdigest()[:32]
    try:
        from poc_pharma.channels import base
        r = await base.redis()
        return bool(await r.set(k, "1", nx=True, ex=900))
    except Exception:  # noqa: BLE001
        now = time.time()
        for kk in [kk for kk, t in _USED_LOCAL.items() if t < now]:
            _USED_LOCAL.pop(kk, None)
        if k in _USED_LOCAL:
            return False
        _USED_LOCAL[k] = now + 900
        return True


_PROC_KEY = secrets.token_bytes(32)


def _key() -> bytes:
    try:
        from poc_pharma.shared import field_crypto
        return field_crypto.subkey("sms-confirm") or _PROC_KEY
    except Exception:  # noqa: BLE001
        return _PROC_KEY


def batch_sig(uid: Any, code: str, phones: list[str], params: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps([uid, code, sorted(phones), sorted(params.items())], ensure_ascii=False).encode()).hexdigest()


def make_token(sig: str, now: float | None = None, nonce: str | None = None) -> str:
    """确认令牌 = 时刻.随机数.HMAC（带随机数：同一秒里打开两次确认卡也是两张不同的令牌·每张只能用一次）。"""
    ts = int(now if now is not None else time.time())
    n = nonce if nonce is not None else secrets.token_hex(8)
    return f"{ts}.{n}.{hmac.new(_key(), f'{ts}|{n}|{sig}'.encode(), hashlib.sha256).hexdigest()[:40]}"


def check_token(token: str, sig: str, now: float | None = None) -> bool:
    parts = str(token or "").split(".")
    if len(parts) != 3 or not parts[0].isdigit() or not re.fullmatch(r"[0-9a-f]{16}", parts[1]) or not parts[2]:
        return False
    ts_s, nonce, mac = parts
    if not (0 <= (now if now is not None else time.time()) - int(ts_s) <= 600):
        return False
    return hmac.compare_digest(make_token(sig, now=int(ts_s), nonce=nonce).rsplit(".", 1)[1], mac)


@router.post("/api/dashboard/sms/preview")
async def sms_preview(body: SmsBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    _ready()
    eid = await _eid()
    tpl, phones, text = _plan(body, user)
    skipped = 0
    if tpl["kind"] == "marketing":
        skipped = len(await sms.optout_phones(eid, phones))
    from poc_pharma.shared.risk_control import risk_check
    hit, reason = risk_check(text)
    params = {k: str(body.params.get(k) or "") for k in tpl["params"]}
    return {"template": {"code": tpl["code"], "name": tpl["name"], "kind": tpl["kind"]}, "count": len(phones),
            "optout_skipped": skipped, "text": text, "rx_blocked": not await _rx_ok(text, params),
            "risk": {"hit": hit, "reason": reason},
            "token": make_token(batch_sig(user.get("user_id"), tpl["code"], phones, params))}


@router.post("/api/dashboard/sms/send")
async def sms_send(body: SmsSendBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    _ready()
    eid = await _eid()
    tpl, phones, text = _plan(body, user)
    params = {k: str(body.params.get(k) or "") for k in tpl["params"]}
    sig = batch_sig(user.get("user_id"), tpl["code"], phones, params)
    if not check_token(body.token, sig):
        raise HTTPException(status_code=409, detail=MSG["token_bad"])
    if not await _rx_ok(text, params):
        raise HTTPException(status_code=409, detail=MSG["rx_blocked"])
    from poc_pharma.shared import outbound_approval
    uid = user.get("user_id")
    g = await outbound_approval.gate("sms", sig[:16], text, uid=int(uid) if uid is not None else None,
                                     note=f"短信·模板「{tpl['name']}」（{tpl['code']}）·共 {len(phones)} 个号码")
    if not g.get("ok"):
        if g.get("ticket"):
            _log("sms_send_held", operator=_who(user), n=len(phones), ticket=int(g["ticket"]))
            return {"status": "approval", "ticket": int(g["ticket"]), "note": MSG["approval"]}
        return {"status": "failed", "note": MSG["approval_failed"]}
    if not await _claim_token(body.token):      # 用完作废：同一张确认令牌 10 分钟内重发整批 → 不认
        raise HTTPException(status_code=409, detail=MSG["token_bad"])
    blocked: set[str] = set()
    if tpl["kind"] == "marketing":
        blocked = await sms.optout_phones(eid, phones)
    per_phone = int(os.getenv("SMS_PER_PHONE_DAY", "5") or 5)
    day_cap = int(os.getenv("SMS_DAILY_CAP", "1000") or 1000)
    out: dict[str, Any] = {"sent": 0, "skipped_optout": 0, "skipped_cap": 0, "failed": {}}
    sent_to: list[str] = []
    for p in phones:
        h = sms.phone_hash(p)
        if p in blocked:
            out["skipped_optout"] += 1
            continue
        if not await sms.daily_take(f"p:{eid}:{h}", per_phone) or not await sms.daily_take(f"e:{eid}", day_cap):
            out["skipped_cap"] += 1
            continue
        ok, why = await sms.send_one(p, tpl["code"], params)
        if ok:
            out["sent"] += 1
            sent_to.append(p)
        else:
            out["failed"][why] = out["failed"].get(why, 0) + 1
    _log("sms_sent", operator=_who(user), template=tpl["code"], kind=tpl["kind"], sent=out["sent"],
         skipped=out["skipped_optout"] + out["skipped_cap"], failed=sum(out["failed"].values()))
    _omni_sms(eid, sent_to, direction="out", template=str(tpl.get("name") or ""), uid=uid)
    return {"status": "done", **out}


def _omni_sms(eid: int, phones: list[str], *, direction: str, template: str = "", uid: Any = None,
              texts: list[str] | None = None) -> None:
    """短信往来 → 业务视图：认号码是哪位客户（只交指纹）+ 记一条往来（发出 = 模板名·收到 = 是不是退订·不放内容）。丢后台、绝
    不影响发送 / 上行；地基不在 / 关着 → 不做。一批最多记 200 个号码（与单批上限一致）。"""
    try:
        from poc_pharma.shared import omni_link
        if not omni_link.on() or not phones:
            return
        bodies = list(texts or [])

        async def _run() -> None:
            for i, p in enumerate(phones[:MAX_PHONES]):
                n = sms.normalize_phone(p) or p
                body = bodies[i] if i < len(bodies) else ""
                if direction == "out":
                    await omni_link.interaction(eid, channel="sms", uid=n, phone=n, direction="out", kinds=["sms"],
                                                chars=0, outcome="sent", origin="sms", who="公司",
                                                note=f"模板：{template}" if template else "",
                                                by_uid=int(uid) if uid is not None else None, force=True)
                else:
                    unsub = sms.is_unsubscribe(body)
                    await omni_link.interaction(eid, channel="sms", uid=n, phone=n, direction="in", kinds=["sms"],
                                                text=body, chars=len(body.strip()),
                                                outcome="unsubscribe" if unsub else "", origin="sms")
                    if not unsub and body.strip():   # C11-3：客户回的短信话题预筛命中才进缓冲
                        from poc_pharma.shared import biz_facts
                        await biz_facts.enqueue(eid, channel="sms", uid=n, text=body, phone=n)
        omni_link.spawn(_run())
    except Exception:  # noqa: BLE001
        pass


@router.post("/api/dashboard/sms/optout")
async def sms_optout(body: OptoutBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = await _eid()
    ok = await (sms.optout_remove(eid, body.phone) if body.action == "remove" else sms.optout_add(eid, body.phone, "manual"))
    if not ok:
        raise HTTPException(status_code=400, detail=MSG["optout_bad"])
    return {"ok": True, "note": MSG["optout_removed"] if body.action == "remove" else MSG["optout_added"]}


@router.post("/sms/uplink", include_in_schema=False)
async def sms_uplink(request: Request, token: str = "") -> JSONResponse:
    """阿里云上行消息推送：回复退订字样的号码进退订名单。按阿里云要求回 {"code": 0}。"""
    want = os.getenv("SMS_UPLINK_TOKEN", "").strip()
    if not want or not sms.configured():
        return JSONResponse({"detail": "not configured"}, status_code=404)
    if not hmac.compare_digest(want.encode(), str(token or "").encode()):
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    try:
        payload = json.loads((await request.body()).decode("utf-8") or "[]")
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"code": 1, "msg": "bad request"}, status_code=400)
    items = payload if isinstance(payload, list) else [payload]
    try:
        eid = await _eid()
    except HTTPException:
        return JSONResponse({"code": 0, "msg": "ok"})
    n = 0
    replied: list[str] = []
    bodies: list[str] = []
    for it in items[:500]:
        if isinstance(it, dict) and str(it.get("phone_number") or ""):
            replied.append(str(it.get("phone_number") or ""))
            bodies.append(str(it.get("content") or "")[:500])
        if isinstance(it, dict) and sms.is_unsubscribe(str(it.get("content") or "")):
            if await sms.optout_add(eid, str(it.get("phone_number") or ""), "reply"):
                n += 1
    _log("sms_uplink_optout", n=n)
    _omni_sms(eid, replied, direction="in", texts=bodies)
    return JSONResponse({"code": 0, "msg": "ok"})


def _who(user: dict[str, Any]) -> str:
    return str(user.get("account") or user.get("user_id") or "")[:60]


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass
