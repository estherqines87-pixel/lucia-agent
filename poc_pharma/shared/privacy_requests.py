"""Argus · 客户的个人信息请求（K）。

有人通过对外客服（网页客服、WhatsApp 等海外公开通道——都经 Ann 的对外面）说「查询 / 更正 / 删除我的个人信息」时：
  1. 识别：三语关键词规则（中 / 英 / 马）；规则没认出、但话里提到个人信息 / 隐私时，判断引擎可用就再判一道
     （与 judge_slots 各落点同一写法：没配钥匙 = 静默，只走规则）。
  2. 记一条请求，**只记必要信息**：编号、渠道、时间、请求类型、对方留下的联系方式（加密存·页面上打码显示）、处理期限。
     不存对方的原话。按企业分键（缓存库 `argus{sfx}:preq`·400 天过期）。
  3. 期限按企业所在地区（shared/market_region）：中国默认 15 个工作日（跳过周六日，不含法定节假日）、马来西亚默认 21 天、
     其它 30 天——**待法务确认**，env 可改：ARGUS_PREQ_DAYS_CN / ARGUS_PREQ_DAYS_MY / ARGUS_PREQ_DAYS_DEFAULT。
  4. 提醒老板：收到当时推一次；到期前 3 天、到期当天各推一次（检查「req.privacy」每小时一次·严重程度随剩余天数升级，
     引擎只在升级时再推 = 每档只推一次）。老板在安全值守页点「已处理」→ 归档（不再推「已恢复」）。
绝不改 Ann 的回复、绝不抛：识别 / 记录失败只是少一条记录。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta
from typing import Any

from poc_pharma.shared import argus

TYPES = ("access", "correct", "delete")
TYPE_CN = {"access": "查询个人信息", "correct": "更正个人信息", "delete": "删除个人信息"}
TITLE = "客户提出了个人信息请求"
DUE_SOON_TITLE = "客户的个人信息请求快到期了"
DUE_TODAY_TITLE = "客户的个人信息请求今天到期"
_KEEP = 400 * 86400
FLOOD_TITLE = "个人信息请求异常多"
_REQ_MAX = 500                     # 每家企业最多留多少条请求记录（满了先清最早的已处理；全是待处理就不再新记·只计数）


def _cap(name: str, dflt: int) -> int:
    try:
        return max(0, int(os.getenv(name, str(dflt))))
    except ValueError:
        return dflt


def _web_ip() -> str:
    """网页客服访客的来源 IP（/chat 入口记在 external_gate 的上下文里·海外通道 / 内部调用 → 空）。只在内存里用。"""
    try:
        from poc_pharma.agents.concierge import external_gate
        o = external_gate._WEB_ORIGIN.get()
        return str((o or {}).get("ip") or "")
    except Exception:  # noqa: BLE001
        return ""


def _ip_key(ip: str) -> str:
    """按 IP 节流的键（IPv6 归到 /64·与「找真人」同一套归并）；私网 / 回环 / 认不出 → ""（只吃全局线）。"""
    if not ip:
        return ""
    try:
        from poc_pharma.agents.concierge import external_gate
        if external_gate._ip_exempt(ip):
            return ""
        return hashlib.sha256(external_gate.ip_bucket(ip).encode()).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        return hashlib.sha256(ip.encode()).hexdigest()[:16]


async def _incr(r: Any, key: str, ttl: int = 2 * 3600) -> int:
    n = int(await r.incr(key))
    if n == 1:
        await r.expire(key, ttl)
    return n


async def _legacy_text(text: str, eid: Any) -> None:
    """Argus 关着时的原路：只给老板的通知（不带原话·不带联系方式）。"""
    try:
        from poc_pharma.shared import ops_notify
        await ops_notify.notify_oncall(text, eid=eid, audience="boss")
    except Exception:  # noqa: BLE001
        pass


async def _legacy_notice(ch: str, kind: str, due: date, eid: Any) -> None:
    await _legacy_text(f"{CHANNEL_CN.get(ch, ch)}有客户要求{TYPE_CN[kind]}，请在 {due.isoformat()} 前处理。", eid)


_DEDUP_TTL = 86400

# ── 识别规则（三语·只认「本人的个人信息」这类说法；查订单 / 查价格不算）──
_PI_ZH = r"(?:个人信息|个人资料|个人数据|隐私数据|隐私信息|我的信息|我的资料|我的数据|我的联系方式|我的手机号|我的聊天记录)"
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("delete", re.compile(r"(?:删除|删掉|删了|清除|清空|销毁|抹掉|注销)[^。！？\n]{0,8}" + _PI_ZH)),
    ("delete", re.compile(_PI_ZH + r"[^。！？\n]{0,6}(?:删除|删掉|删了|清除|销毁|抹掉)")),
    ("delete", re.compile(r"\b(?:delete|erase|remove|wipe|destroy)\b[^.!?\n]{0,24}\b(?:my|all my)\b[^.!?\n]{0,24}"
                          r"\b(?:data|personal\s+(?:data|information|info|details)|information|details)\b", re.I)),
    ("delete", re.compile(r"\bright\s+to\s+(?:be\s+forgotten|erasure)\b|\bforget\s+(?:me|my\s+data)\b", re.I)),
    ("delete", re.compile(r"\b(?:padam|padamkan|hapus|hapuskan|buang)\b[^.!?\n]{0,24}\b(?:data|maklumat)\b"
                          r"[^.!?\n]{0,16}\b(?:peribadi|saya)\b", re.I)),
    ("correct", re.compile(r"(?:更正|改正|纠正|修改|更改|更新)[^。！？\n]{0,8}" + _PI_ZH)),
    ("correct", re.compile(_PI_ZH + r"[^。！？\n]{0,6}(?:有误|错了|不对|写错)")),
    # E10（十五种语言误报排查）：「Can you update my delivery details to the new address?」「Tolong tukar maklumat
    # penghantaran saya」是改这一单的送货信息（订单上的事），原来都记成「更正个人信息」请求并推老板（带法定处理期限）。「送
    # 货 / 收货 / 订单 / 付款 / 银行 / 卡」信息不算；「my personal / contact details」「maklumat peribadi saya」照旧算。
    ("correct", re.compile(r"\b(?:correct|rectify|update|fix|change|amend)\b[^.!?\n]{0,24}\bmy\b[^.!?\n]{0,24}"
                           r"\b(?<!delivery )(?<!shipping )(?<!order )(?<!billing )(?<!payment )(?<!bank )(?<!card )"
                           r"(?:personal\s+)?(?:data|information|info|details)\b", re.I)),
    ("correct", re.compile(r"\b(?:betulkan|pinda|kemas\s*kini|kemaskini|ubah|tukar)\b[^.!?\n]{0,24}\b(?:data|maklumat)\b"
                           r"(?!\s+(?:penghantaran|pengiriman|pesanan|bayaran|pembayaran|bank|kad|invois|produk))"
                           r"[^.!?\n]{0,16}\b(?:peribadi|saya)\b", re.I)),
    ("access", re.compile(r"(?:查询|查看|查一下|调取|导出|提供|告诉我|给我)[^。！？\n]{0,10}(?:你们|贵司|贵公司|系统)?"
                          r"[^。！？\n]{0,8}(?:保存|存储|存了|收集|掌握|记录)?[^。！？\n]{0,4}" + _PI_ZH)),
    ("access", re.compile(r"(?:你们|贵司|贵公司)[^。！？\n]{0,6}(?:存|保存|收集|记录|掌握)了我(?:的)?(?:哪些|什么|多少)")),
    ("access", re.compile(r"\b(?:access|copy\s+of|see|view|obtain|request|send\s+me)\b[^.!?\n]{0,30}\b(?:my\s+)?"
                          r"personal\s+(?:data|information)\b", re.I)),
    ("access", re.compile(r"\bwhat\s+(?:personal\s+)?(?:data|information)\s+do\s+you\s+(?:have|hold|store|keep|collect)"
                          r"\s+(?:about|on)\s+me\b", re.I)),
    ("access", re.compile(r"\b(?:akses|salinan|lihat|semak|minta|dapatkan)\b[^.!?\n]{0,25}\b(?:data|maklumat)\s+peribadi\b",
                          re.I)),
    ("access", re.compile(r"\bapa\s+(?:data|maklumat)\s+(?:yang\s+)?(?:anda|awak|syarikat)\s+(?:simpan|ada|kumpul)\b"
                          r"[^.!?\n]{0,16}\b(?:saya)\b", re.I)),
)
_HINT = re.compile(r"(?:个人信息|个人资料|个人数据|隐私|个保法|personal\s+(?:data|information)|privacy|gdpr|pdpa"
                   r"|data\s+peribadi|maklumat\s+peribadi|privasi)", re.I)


def detect(text: str) -> str:
    """一句访客的话 → "access" / "correct" / "delete" / ""（不是个人信息请求）。纯函数·只看规则。"""
    t = str(text or "")[:2000]
    if not t.strip():
        return ""
    for kind in ("delete", "correct", "access"):         # 同句里都有时：删除 > 更正 > 查询
        for k, rx in _RULES:
            if k == kind and rx.search(t):
                return kind
    return ""


async def _judge(text: str) -> str:
    """判断引擎一道（落点 judge_slots.privacy_request_kind·老板面板可单独关）：规则没认出、但话里提到个人信息 / 隐私时才问。
    没钥匙 / 关掉 / 拿不准 → ""。"""
    try:
        if not _HINT.search(text or ""):
            return ""
        from poc_pharma.shared import judge_slots
        got = await judge_slots.privacy_request_kind(text)
        return got if got in TYPES else ""
    except Exception:  # noqa: BLE001 - 判断层非承重
        return ""


# ── 期限（待法务确认）──────────────────────────────────────────────────────────
def _env_days(name: str, dflt: int) -> int:
    try:
        v = int(str(os.getenv(name, "")).strip() or dflt)
    except ValueError:
        return dflt
    return v if v > 0 else dflt


def add_working_days(d: date, n: int) -> date:
    """往后数 n 个工作日（跳过周六日·不含法定节假日——节假日表待法务确认后再加）。"""
    out, left = d, int(n)
    while left > 0:
        out += timedelta(days=1)
        if out.weekday() < 5:
            left -= 1
    return out


def due_date(region: str | None, start: date) -> date:
    """处理期限：中国 15 个工作日 / 马来西亚 21 天 / 其它 30 天（**默认值·待法务确认**·env 可改）。"""
    if region == "CN":
        return add_working_days(start, _env_days("ARGUS_PREQ_DAYS_CN", 15))
    if region == "MY":
        return start + timedelta(days=_env_days("ARGUS_PREQ_DAYS_MY", 21))
    return start + timedelta(days=_env_days("ARGUS_PREQ_DAYS_DEFAULT", 30))


async def _region(eid: int | None, text: str) -> str | None:
    try:
        from poc_pharma.shared import market_region
        r = await market_region.enterprise_region(eid)
        if r and r != market_region.GLOBAL:
            return r
        if r == market_region.GLOBAL:
            return None
        lang = market_region.from_language(text or "")
        return lang if lang in ("CN", "MY") else None
    except Exception:  # noqa: BLE001
        return None


def _today() -> date:
    from poc_pharma.shared import clock
    return clock.now_local().date()


# ── 存取 ──────────────────────────────────────────────────────────────────────
def _key(sfx: str) -> str:
    return f"argus{sfx}:preq"


def _channel_of(session_id: str | None) -> str:
    """会话号 → 渠道代号：海外通道 `whatsapp:<哈希>` → whatsapp；网页客服 → kefu。"""
    s = str(session_id or "")
    head = s.split(":", 1)[0]
    from poc_pharma.shared.im_channels import ALL  # 新增通道一并认
    if head in ALL or head == "email":
        return head
    return "kefu"


def _channel_cn() -> dict[str, str]:
    from poc_pharma.shared.im_channels import NAMES
    return {"kefu": "网页客服", **NAMES, "email": "邮件"}


CHANNEL_CN = _channel_cn()


def mask_contact(c: str) -> str:
    """联系方式打码显示（只露头尾）：电话 138****5678 / 邮箱 ab***@x.com。"""
    c = str(c or "").strip()
    if not c:
        return ""
    if "@" in c:
        name, _, dom = c.partition("@")
        return (name[:2] + "***@" + dom)[:60]
    digits = re.sub(r"\D", "", c)
    if len(digits) >= 7:
        return digits[:3] + "****" + digits[-4:]
    return c[:1] + "***"


def _enc(s: str) -> str:
    try:
        from poc_pharma.shared import field_crypto
        return field_crypto.encrypt(s)
    except Exception:  # noqa: BLE001
        return ""


def _dec(s: str) -> str:
    try:
        from poc_pharma.shared import field_crypto
        return field_crypto.decrypt(s)
    except Exception:  # noqa: BLE001
        return ""


async def eid_for_session(session_id: str | None) -> int | None:
    """对外客服会话归哪家企业：单租户 = 本机那家；多租户按会话号 / 中央自家企业。"""
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        return await tenant.own_eid()
    e = tenant.eid_from_chat_id(session_id)
    return e if e is not None else tenant.home_eid_sync()


async def observe_inbound(text: str, *, channel: str = "", contact: str = "", eid: Any = None,
                          session_id: str | None = None) -> dict[str, Any] | None:
    """访客的一句话：是个人信息请求 → 记一条并告诉老板（返回记录·不含原话）；不是 / 失败 → None。绝不抛。"""
    try:
        kind = detect(text) or await _judge(text)
        if not kind:
            return None
        e = eid if eid is not None else await eid_for_session(session_id)
        e = int(e) if e is not None else None
        sfx = await argus.sfx_for(e)
        if sfx is None:
            return None
        ch = channel or _channel_of(session_id)
        r = await argus.redis()
        # 同一会话 24 小时内同一类请求只记一条（访客反复说同一句不重复建）
        dk = hashlib.sha256(f"{ch}|{session_id or ''}|{kind}".encode()).hexdigest()[:20]
        if session_id and not await r.set(f"argus{sfx}:preq:dedup:{dk}", "1", nx=True, ex=_DEDUP_TTL):
            return None
        # 网页客服访客每次可换新会话号 → 再按「来源 IP + 类型」24 小时去重，并按 IP / 全局每小时封顶（同「找真人」那套）
        ipk = _ip_key(_web_ip()) if ch == "kefu" else ""
        if ipk and not await r.set(f"argus{sfx}:preq:ipdedup:{ipk}:{kind}", "1", nx=True, ex=_DEDUP_TTL):
            return None
        hour = int(time.time() // 3600)
        over = False
        if ipk and await _incr(r, f"argus{sfx}:preq:ip:{ipk}:{hour}") > _cap("ARGUS_PREQ_PER_IP_HOUR", 3):
            over = True
        if not over and await _incr(r, f"argus{sfx}:preq:all:{hour}") > _cap("ARGUS_PREQ_GLOBAL_HOUR", 30):
            over = True
        if not over and int(await r.hlen(_key(sfx)) or 0) >= _REQ_MAX and not await _evict_done(r, sfx):
            over = True
        if over:   # 超线：不逐条建、不逐条推——只计数，本小时第一次超线时合并成一条摘要
            n = await _incr(r, f"argus{sfx}:preq:sup:{hour}")
            if n == 1:
                detail = ("这一小时对外客服收到的个人信息请求异常多，可能有人在刷。超出的不再逐条记录和提醒，"
                          "只计数；正常客户照常能留言。")
                if not await argus.signal(e, argus.Finding(
                        code="req.flood", key=f"req.flood:{hour}", severity="medium", title=FLOOD_TITLE,
                        detail=detail, ttl=6 * 3600)):
                    await _legacy_text(detail, e)   # Argus 关着 / 收件箱写不进：原路只给老板一句
            return None
        start = _today()
        due = due_date(await _region(e, text), start)
        rid = secrets.token_hex(6)
        rec = {"id": rid, "channel": ch, "ts": int(time.time()), "type": kind,
               "contact_enc": _enc(str(contact or "")[:120]) if contact else "", "due": due.isoformat(),
               "status": "open"}
        await r.hset(_key(sfx), rid, json.dumps(rec, ensure_ascii=False))
        await r.expire(_key(sfx), _KEEP)
        if not argus.enabled():          # Argus 关着：原路只给老板发一句（改道过来的提醒不能丢）
            await _legacy_notice(ch, kind, due, e)
            return _public(rec)
        await argus.signal(e, argus.Finding(
            code="req.privacy", key=f"req.privacy:{rid}", severity="medium", title=TITLE,
            detail=f"{CHANNEL_CN.get(ch, ch)}有客户要求{TYPE_CN[kind]}，请在 {due.isoformat()} 前处理"
                   f"（{mask_contact(contact) or '对方没留联系方式'}）。处理完在安全值守页标「已处理」。",
            params={"id": rid, "type": kind, "channel": ch, "due": due.isoformat()}))
        try:
            from poc_pharma.shared.observability import log_decision
            log_decision("privacy_request_recorded", channel=ch, kind=kind, rid=rid)
        except Exception:  # noqa: BLE001
            pass
        return _public(rec)
    except Exception:  # noqa: BLE001
        return None


async def _evict_done(r: Any, sfx: str) -> bool:
    """记录满了：清掉最早的一条「已处理」腾位置。清到了 → True；全是待处理 → False（不再新记）。"""
    rows = await _all(sfx)
    done = [x for x in rows if x.get("status") == "done"]
    if not done:
        return False
    oldest = min(done, key=lambda d: int(d.get("ts") or 0))
    await r.hdel(_key(sfx), str(oldest.get("id")))
    return True


def _public(rec: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    t = today or _today()
    try:
        due = date.fromisoformat(str(rec.get("due") or ""))
        left: int | None = (due - t).days
    except ValueError:
        due, left = None, None
    contact = _dec(str(rec.get("contact_enc") or "")) if rec.get("contact_enc") else ""
    return {"id": rec.get("id"), "channel": rec.get("channel"), "channel_label": CHANNEL_CN.get(str(rec.get("channel")),
                                                                                                str(rec.get("channel"))),
            "ts": rec.get("ts"), "type": rec.get("type"), "type_label": TYPE_CN.get(str(rec.get("type")), ""),
            "contact": mask_contact(contact), "due": due.isoformat() if due else None, "days_left": left,
            "status": rec.get("status") or "open", "done_at": rec.get("done_at"), "done_by": rec.get("done_by") or ""}


async def _all(sfx: str) -> list[dict[str, Any]]:
    try:
        raw = await (await argus.redis()).hgetall(_key(sfx)) or {}
    except Exception:  # noqa: BLE001
        return []
    out = []
    for v in raw.values():
        try:
            out.append(json.loads(v))
        except Exception:  # noqa: BLE001
            continue
    out.sort(key=lambda d: int(d.get("ts") or 0), reverse=True)
    return out


async def list_requests(eid: Any) -> list[dict[str, Any]]:
    sfx = await argus.sfx_for(eid)
    if sfx is None:
        return []
    t = _today()
    return [_public(r, t) for r in await _all(sfx)]


async def mark_done(eid: Any, rid: str, *, by: str) -> bool:
    """老板标「已处理」：记下谁 / 什么时候；对应的提醒静默归档。找不到 → False。"""
    sfx = await argus.sfx_for(eid)
    if sfx is None or not re.fullmatch(r"[0-9a-f]{12}", str(rid or "")):
        return False
    r = await argus.redis()
    raw = await r.hget(_key(sfx), rid)
    if not raw:
        return False
    rec = json.loads(raw)
    if rec.get("status") == "done":
        return True
    rec.update(status="done", done_at=int(time.time()), done_by=str(by or "")[:60])
    await r.hset(_key(sfx), rid, json.dumps(rec, ensure_ascii=False))
    try:
        ctx = await argus.make_ctx(eid)
        if ctx is not None:
            await argus.resolve(ctx, f"req.privacy:{rid}", silent=True)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("privacy_request_done", rid=rid, by=str(by or "")[:60])
    except Exception:  # noqa: BLE001
        pass
    return True


def _sev(days_left: int | None) -> tuple[str, str]:
    """剩余天数 → (严重程度, 标题)：>3 天 low（只在页面）；1~3 天 medium（到期前 3 天推一次）；当天及逾期 high（推一次）。"""
    if days_left is None or days_left > 3:
        return "low", TITLE
    if days_left > 0:
        return "medium", DUE_SOON_TITLE
    return "high", DUE_TODAY_TITLE


@argus.check("req.privacy", category="privacy", every=3600, label="个人信息请求")
async def check_requests(ctx: argus.Ctx) -> list[argus.Finding] | None:
    try:
        recs = await _all(ctx.sfx)
    except Exception:  # noqa: BLE001
        return None
    today = datetime.fromtimestamp(ctx.now, _tz()).date()
    out: list[argus.Finding] = []
    for rec in recs:
        if rec.get("status") == "done":
            continue
        p = _public(rec, today)
        sev, title = _sev(p["days_left"])
        if sev in ("medium", "high"):
            flag = f"req.privacy.reminded:{p['id']}:{sev}"
            if not await ctx.mem_get(flag):
                await ctx.mem_set(flag, ctx.now)
        left = p["days_left"]
        when = ("今天到期" if left == 0 else f"已逾期 {-left} 天" if left is not None and left < 0
                else f"还剩 {left} 天" if left is not None else "")
        out.append(argus.Finding(
            code="req.privacy", key=f"req.privacy:{p['id']}", severity=sev, title=title,
            detail=f"{p['channel_label']}的客户要求{p['type_label']}，期限 {p['due']}（{when}）。处理完在安全值守页标「已处理」。",
            params={"id": p["id"], "type": p["type"], "channel": p["channel"], "due": p["due"], "days_left": left}))
    return out


def _tz() -> Any:
    from poc_pharma.shared import clock
    return clock.tz()


__all__ = ["CHANNEL_CN", "TYPES", "TYPE_CN", "add_working_days", "check_requests", "detect", "due_date",
           "eid_for_session", "list_requests", "mark_done", "mask_contact", "observe_inbound"]


# 「对外回复里的个人信息」检查登记在 argus_outbound（引擎的检查模块清单里没有它时，由这里顺带登记）
from poc_pharma.shared import argus_outbound as _argus_outbound  # noqa: E402,F401
