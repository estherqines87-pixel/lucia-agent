"""客服帮客户预约：上门、到店、试用——Ann 在对外网页客服 / 海外渠道里直接约时间。

老板在「助手与自动化 › 预约」里设好：开不开、能约哪几种（名字 / 每次多长 / 同一时段最多几位）、哪几天几点到几点、
最多提前几天约、约好了通知谁、要不要同时建飞书日程。**设好并打开之前 Ann 根本拿不到预约工具**（对外口径照旧）。
  · Ann 的两个工具：list_booking_slots（某天还空着的时段·只读）/ book_appointment（约下来）；
  · 约之前核：是这几种之一、在营业时段里、在未来且不超过提前天数、这个时段还有名额（同一把咨询锁排队·防两人抢最后一个）、
    访客留了联系方式；同一会话每天最多约 2 次、同一来源 IP 每天最多 5 次（防刷）；
  · 约下来：记一条预约（联系方式按字段加密）→ 通知中心点名告诉要通知的人 → 设了就建飞书日程（只调日历基础接口
    calendar/v4·失败不影响预约本身）→ 开始前 1 小时再提醒一次；
  · 不报价、不承诺价格：预约只记时间、名字、联系方式、需求。
员工在页面上看 / 改状态（完成 / 取消）；老板可按条删除；联系方式 / 称呼 / 需求原话在预约时间过后保留
BOOKING_KEEP_DAYS（默认 180）天，到期清掉。总开关 FF_BOOKING（企业级·出厂开，但没设好就不出现）。
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

FLAG = "FF_BOOKING"
KIND = "booking"
CFG = "booking_cfg"
LIVE = ("booked",)
DEFAULT_KINDS = [{"key": "visit", "label": "上门拜访", "minutes": 60, "capacity": 1},
                 {"key": "store", "label": "到店", "minutes": 30, "capacity": 2},
                 {"key": "trial", "label": "试用", "minutes": 60, "capacity": 1}]
DEFAULT_CFG: dict[str, Any] = {"enabled": False, "kinds": DEFAULT_KINDS, "weekdays": [1, 2, 3, 4, 5], "start": "09:00",
                               "end": "18:00", "days_ahead": 14, "notify": [], "calendar": False, "address": ""}
SESSION_DAY_CAP, IP_DAY_CAP = 2, 5

MSG = {
    "off": "预约功能已关闭（老板可在「助手与自动化」页打开）",
    "not_found": "没有这条预约",
    "bad_time": "营业时间格式不对（例如 09:00）",
    "bad_kind": "预约类型不对",
    "bad_user": "这个人不在本公司的账号里，或已停用",
    "role": "只有老板和经理能做这一步",
    "boss_only": "只有老板能删除预约",
}


class BookingError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _tz() -> Any:
    from poc_pharma.shared import clock
    return clock.tz()


def keep_days() -> int:
    """预约里客户的联系方式 / 称呼 / 需求原话在预约时间过后保留几天（BOOKING_KEEP_DAYS·默认 180·最少 7）。"""
    try:
        return max(7, min(3650, int(os.getenv("BOOKING_KEEP_DAYS", "180"))))
    except ValueError:
        return 180


def _ext(text: Any, limit: int = 60) -> str:
    """访客原话进内部通知：号码 / 邮箱打码 + 中和注入 + 标成外部数据（同询盘口径）。"""
    from poc_pharma.shared.inquiry_router import _ext as ext
    return ext(text, limit)


def _note_of(d: dict[str, Any]) -> str:
    from poc_pharma.shared import biz_store
    v = biz_store.unseal(d.get("note"), "")
    return v if isinstance(v, str) else ""


def _hm(s: Any) -> tuple[int, int] | None:
    m = re.match(r"^(\d{1,2}):(\d{2})$", str(s or "").strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return int(m.group(1)), int(m.group(2))


# ── 配置 ──────────────────────────────────────────────────────────────────────
_CACHE: dict[Any, tuple[float, dict[str, Any]]] = {}


async def get_cfg(eid: Any, *, fresh: bool = False) -> tuple[dict[str, Any], int | None]:
    from poc_pharma.shared import biz_store
    hit = _CACHE.get(eid)
    if hit and not fresh and time.monotonic() - hit[0] < 60:
        return hit[1], hit[1].get("_id")
    rows = await biz_store.store().list(CFG, eid, limit=1)
    cfg = {**DEFAULT_CFG, **((rows[0].get("data") or {}) if rows else {})}
    cfg["_id"] = rows[0]["id"] if rows else None
    _CACHE[eid] = (time.monotonic(), cfg)
    return cfg, cfg["_id"]


async def save_cfg(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store, webauth
    if user.get("role") not in ("boss", "manager"):
        raise BookingError(MSG["role"])
    eid = user.get("enterprise_id")
    cfg, cid = await get_cfg(eid, fresh=True)
    kinds = []
    for k in (body.get("kinds") or [])[:6]:
        if not isinstance(k, dict):
            continue
        key = re.sub(r"[^a-z0-9_]", "", str(k.get("key") or "").lower())[:20]
        label = re.sub(r"\s+", " ", str(k.get("label") or "")).strip()[:20]
        if not key or not label:
            raise BookingError(MSG["bad_kind"])
        kinds.append({"key": key, "label": label, "minutes": max(15, min(480, int(k.get("minutes") or 60))),
                      "capacity": max(1, min(50, int(k.get("capacity") or 1)))})
    if not kinds:
        kinds = DEFAULT_KINDS
    start, end = _hm(body.get("start", cfg["start"])), _hm(body.get("end", cfg["end"]))
    if not start or not end or start >= end:
        raise BookingError(MSG["bad_time"])
    members = {int(m["user_id"]) for m in await webauth.list_enterprise_members(int(eid))
               if str(m.get("status") or "") == "active"} if eid is not None else set()
    notify = [int(u) for u in (body.get("notify") or []) if str(u).isdigit()][:20]
    if any(u not in members for u in notify):
        raise BookingError(MSG["bad_user"])
    new = {"enabled": bool(body.get("enabled")), "kinds": kinds,
           "weekdays": sorted({int(d) for d in (body.get("weekdays") or cfg["weekdays"]) if str(d).isdigit() and 1 <= int(d) <= 7}),
           "start": f"{start[0]:02d}:{start[1]:02d}", "end": f"{end[0]:02d}:{end[1]:02d}",
           "days_ahead": max(1, min(90, int(body.get("days_ahead") or cfg["days_ahead"]))), "notify": notify,
           "calendar": bool(body.get("calendar")), "address": re.sub(r"\s+", " ", str(body.get("address") or "")).strip()[:200]}
    if cid is None:
        await biz_store.store().insert(CFG, eid, new, status="active", owner_uid=_uid(user), ref="cfg")
    else:
        await biz_store.store().update(CFG, eid, cid, {"data": new})
    _CACHE.pop(eid, None)
    return new


async def public_enabled(eid: Any) -> bool:
    """Ann 要不要拿到预约工具：总开关开 + 老板设好并打开了。读不到 → False（宁可不给）。"""
    try:
        from poc_pharma.shared import runtime_flags
        if not runtime_flags.is_on_for(eid, FLAG):
            return False
        cfg, _ = await get_cfg(eid)
        return bool(cfg.get("enabled") and cfg.get("kinds"))
    except Exception:  # noqa: BLE001
        return False


# ── 时段 ──────────────────────────────────────────────────────────────────────
def _kind(cfg: dict[str, Any], key: str) -> dict[str, Any] | None:
    s = str(key or "").strip()
    return next((k for k in cfg.get("kinds") or [] if s in (k["key"], k["label"])), None)


def slot_ok(cfg: dict[str, Any], kind: dict[str, Any], start: datetime) -> str:
    """这个开始时间能不能约（不看名额）。能 → ""；不能 → 原因（给访客听的人话）。"""
    local = start.astimezone(_tz())
    if start <= _now() + timedelta(minutes=30):
        return "这个时间太近了，请约半小时以后的时间"
    if start > _now() + timedelta(days=int(cfg.get("days_ahead") or 14)):
        return f"最多只能约 {cfg.get('days_ahead')} 天以内的时间"
    if local.isoweekday() not in (cfg.get("weekdays") or []):
        return "那天不营业"
    s, e = _hm(cfg.get("start")) or (9, 0), _hm(cfg.get("end")) or (18, 0)
    begin = local.replace(hour=s[0], minute=s[1], second=0, microsecond=0)
    close = local.replace(hour=e[0], minute=e[1], second=0, microsecond=0)
    if local < begin or local + timedelta(minutes=int(kind["minutes"])) > close:
        return f"营业时间是 {cfg.get('start')}–{cfg.get('end')}"
    if (local - begin).total_seconds() % (int(kind["minutes"]) * 60):
        return f"请按整点或每 {kind['minutes']} 分钟一档约"
    return ""


def parse_local(text: str) -> datetime | None:
    m = re.match(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})\s*$", str(text or ""))
    if not m:
        return None
    try:
        return datetime(*(int(x) for x in m.groups()), tzinfo=_tz()).astimezone(UTC)
    except ValueError:
        return None


def slot_ref(kind: dict[str, Any], start: datetime) -> str:
    return f"{kind['key']}:{start.astimezone(_tz()).strftime('%Y-%m-%d %H:%M')}"


async def free_slots(eid: Any, kind_key: str, day: str) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    cfg, _ = await get_cfg(eid)
    kind = _kind(cfg, kind_key)
    if not kind:
        return {"error": "能约的有：" + "、".join(k["label"] for k in cfg.get("kinds") or [])}
    m = re.match(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*$", str(day or ""))
    if not m:
        return {"error": "日期请写成 2026-11-20 这样"}
    s, e = _hm(cfg.get("start")) or (9, 0), _hm(cfg.get("end")) or (18, 0)
    try:
        t = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), s[0], s[1], tzinfo=_tz())
    except ValueError:
        return {"error": "日期请写成 2026-11-20 这样"}
    out: list[str] = []
    day_str = t.strftime("%Y-%m-%d")
    while t.hour * 60 + t.minute + int(kind["minutes"]) <= e[0] * 60 + e[1]:
        st = t.astimezone(UTC)
        if not slot_ok(cfg, kind, st):
            taken = len(await biz_store.store().list(KIND, eid, status=LIVE, ref=slot_ref(kind, st), limit=60))
            if taken < int(kind["capacity"]):
                out.append(t.strftime("%H:%M"))
        t += timedelta(minutes=int(kind["minutes"]))
    return {"kind": kind["label"], "date": day_str, "free": out[:24],
            "note": "这一天没有空的时段了" if not out else ""}


# ── 约下来 ────────────────────────────────────────────────────────────────────
async def _rate_ok(session_id: str | None) -> bool:
    """同一会话每天最多 2 次、同一来源 IP 每天最多 5 次。缓存库不可用 → 放行（预约本身还有名额与营业时间闸）。"""
    day = _now().strftime("%Y%m%d")
    keys = [(f"booking:s:{session_id or '-'}:{day}", SESSION_DAY_CAP)]
    try:
        from poc_pharma.agents.concierge.external_gate import _WEB_ORIGIN
        origin = _WEB_ORIGIN.get()
        if origin and origin.get("ip"):
            keys.append((f"booking:ip:{origin['ip']}:{day}", IP_DAY_CAP))
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        for k, cap in keys:
            n = await r.incr(k)
            if n == 1:
                await r.expire(k, 2 * 86400)
            if int(n) > cap:
                return False
    except Exception:  # noqa: BLE001
        return True
    return True


async def book(eid: Any, *, kind_key: str, when: str, contact: str, name: str = "", note: str = "",
               session_id: str | None = None, source: str = "web", return_id: bool = False) -> dict[str, Any]:
    """Ann 的 book_appointment 落到这里。返回给模型看的结果（成功 / 人话原因）——绝不抛。
    return_id（C7·AI 买家前台要按记录号生成回执）：成功时结果里多一个 id；不传 = 与原来逐字节一样（Ann 看不到记录号）。"""
    try:
        from poc_pharma.shared import biz_store, field_crypto, rx_scrub
        if not await public_enabled(eid):
            return {"ok": False, "note": "暂时不能在线预约，请留下联系方式，我们的顾问会联系您安排。"}
        cfg, _ = await get_cfg(eid)
        kind = _kind(cfg, kind_key)
        if not kind:
            return {"ok": False, "note": "能约的有：" + "、".join(k["label"] for k in cfg.get("kinds") or [])}
        start = parse_local(when)
        if start is None:
            return {"ok": False, "note": "时间请按 2026-11-20 15:00 这样的格式给我"}
        why = slot_ok(cfg, kind, start)
        if why:
            return {"ok": False, "note": why}
        contact = re.sub(r"\s+", " ", str(contact or "")).strip()[:120]
        if len(re.sub(r"\D", "", contact)) < 6 and "@" not in contact:
            return {"ok": False, "note": "请留一个电话或邮箱，方便我们确认"}
        if not await _rate_ok(session_id):
            return {"ok": False, "note": "今天已经帮您约过了，要改时间请留言，我们的顾问会联系您"}
        from poc_pharma.shared.inquiry_router import mask
        note_text = await rx_scrub.scrub_text(re.sub(r"\s+", " ", str(note or "")).strip()[:300])
        data = {"kind": kind["key"], "kind_label": kind["label"], "start": start.isoformat(),
                "local": start.astimezone(_tz()).strftime("%Y-%m-%d %H:%M"), "minutes": kind["minutes"],
                "name": re.sub(r"\s+", " ", str(name or "")).strip()[:40],
                "contact_enc": field_crypto.encrypt(contact), "contact_masked": mask(contact),
                "note": biz_store.seal(note_text),   # 访客需求原话：配了钥匙按字段加密
                "session": str(session_id or "")[:80], "source": source, "event_id": ""}
        rid = await biz_store.store().insert_capped(KIND, eid, slot_ref(kind, start), int(kind["capacity"]), LIVE, data,
                                                    status="booked", due_at=start - timedelta(hours=1))
        if rid is None:
            return {"ok": False, "note": "这个时段刚好约满了，换一个时间吧"}
        text = (f"新预约：{data['kind_label']} {data['local']}，{_who(data['name'])}（{data['contact_masked']}）"
                + (f"，需求：{_ext(note_text)}" if note_text else "") + "。详情在「助手与自动化 › 预约」")
        await _tell(eid, cfg.get("notify") or [], text)
        if cfg.get("calendar"):
            await _calendar(eid, rid, data, cfg)
        _audit("booking_created", eid=eid, id=rid, kind=kind["key"])
        out = {"ok": True, "when": data["local"], "kind": kind["label"], "address": cfg.get("address") or "",
               "note": "已经约好了，到时候我们的同事会准时联系 / 接待您。"}
        if return_id:
            out["id"] = rid
        return out
        # C11-4：业务视图记一笔（联系方式只交指纹·需求原话不进·丢后台）
        from poc_pharma.shared import omni_events
        omni_events.booking_nowait(eid, rid, contact=contact, name=data["name"], kind=data["kind_label"],
                                   when=data["local"], source=source, start=data["start"])
        return {"ok": True, "when": data["local"], "kind": kind["label"], "address": cfg.get("address") or "",
                "note": "已经约好了，到时候我们的同事会准时联系 / 接待您。"}
    except Exception as exc:  # noqa: BLE001
        print(f"[预约] 没约上: {type(exc).__name__}")
        return {"ok": False, "note": "预约暂时没成功，请留下联系方式，我们的顾问会联系您安排。"}


async def _calendar(eid: Any, rid: int, data: dict[str, Any], cfg: dict[str, Any]) -> None:
    """飞书日程（只调日历基础接口）：通知名单里绑了飞书的人加成参与人。失败不影响预约（只留痕）。"""
    try:
        from poc_pharma.feishu.calendar import FeishuCalendar
        from poc_pharma.feishu.client import FeishuClient
        from poc_pharma.shared import biz_store, webauth
        if not os.getenv("FEISHU_APP_ID"):
            return
        oids = [str(m.get("feishu_open_id")) for m in await webauth.list_enterprise_members(int(eid))
                if int(m["user_id"]) in (cfg.get("notify") or []) and m.get("feishu_open_id")] if eid is not None else []
        start = datetime.fromisoformat(data["start"])
        ev = await FeishuCalendar(FeishuClient(app_id=os.getenv("FEISHU_APP_ID"), app_secret=os.getenv("FEISHU_APP_SECRET"))
                                  ).create_event(f"预约·{data['kind_label']}·{data['name'] or '客户'}",
                                                 str(int(start.timestamp())),
                                                 str(int((start + timedelta(minutes=int(data["minutes"]))).timestamp())),
                                                 attendees=oids, location=str(cfg.get("address") or ""))
        doc = await biz_store.store().get(KIND, eid, rid)
        if doc:
            await biz_store.store().update(KIND, eid, rid, {"data": {**doc["data"], "event_id": str(ev.get("event_id") or "")}})
    except Exception as exc:  # noqa: BLE001
        _audit("booking_calendar_failed", eid=eid, id=rid, err=type(exc).__name__)


# ── 员工侧 ────────────────────────────────────────────────────────────────────
def _staff(user: dict[str, Any], cfg: dict[str, Any]) -> bool:
    return user.get("role") in ("boss", "manager") or int(user.get("user_id") or -1) in (cfg.get("notify") or [])


async def list_for(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store, field_crypto
    eid = user.get("enterprise_id")
    cfg, _ = await get_cfg(eid)
    if not _staff(user, cfg):
        return []
    out = []
    for r in await biz_store.store().list(KIND, eid, limit=300):
        d = r.get("data") or {}
        out.append({"id": r["id"], "status": r.get("status"), "kind": d.get("kind_label", ""), "when": d.get("local", ""),
                    "start": d.get("start", ""), "name": d.get("name", ""),
                    "contact": field_crypto.decrypt(d.get("contact_enc", "")), "note": _note_of(d),
                    "source": d.get("source", ""), "calendar": bool(d.get("event_id")), "pruned": bool(d.get("pruned"))})
    out.sort(key=lambda x: x["start"])
    return out


async def set_status(user: dict[str, Any], rid: int, status: str) -> None:
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    cfg, _ = await get_cfg(eid)
    if not _staff(user, cfg) or status not in ("done", "cancelled", "booked"):
        raise BookingError(MSG["role"])
    doc = await biz_store.store().get(KIND, eid, int(rid))
    if not doc:
        raise BookingError(MSG["not_found"])
    await biz_store.store().update(KIND, eid, doc["id"], {"status": status, "due_at": None})
    try:   # C11-4：预约状态（完成 / 取消）→ 业务视图记一笔
        from poc_pharma.shared import field_crypto, omni_events
        d = doc.get("data") or {}
        omni_events.booking_status_nowait(eid, doc["id"], status=status, by_uid=_uid(user),
                                          contact=field_crypto.decrypt(str(d.get("contact_enc") or "")),
                                          name=str(d.get("name") or ""))
    except Exception:  # noqa: BLE001
        pass


def _who(name: Any) -> str:
    """访客自报的称呼进内部通知：打码 + 中和（同一处出口）；没报 → 「客户」。"""
    n = re.sub(r"\s+", " ", str(name or "")).strip()[:40]
    if not n:
        return "客户"
    from poc_pharma.shared.inquiry_router import mask
    try:
        from poc_pharma.shared import injection_guard
        return injection_guard.neutralize(mask(n))[:60]
    except Exception:  # noqa: BLE001
        return mask(n)


async def remove(user: dict[str, Any], rid: int) -> None:
    """老板按条删除（联系方式 + 需求原话整条删·个人信息删除请求走这里）。"""
    from poc_pharma.shared import biz_store
    if user.get("role") != "boss":
        raise BookingError(MSG["boss_only"])
    eid = user.get("enterprise_id")
    doc = await biz_store.store().get(KIND, eid, int(rid))
    if not doc:
        raise BookingError(MSG["not_found"])
    await biz_store.store().delete(KIND, eid, doc["id"])
    if (doc.get("data") or {}).get("source") == "agent":   # C7：AI 买家前台约的 → 业务全景里那条断言一并删
        from poc_pharma.shared import agent_storefront
        await agent_storefront.forget_bizview(eid, "booking", doc["id"])
    _audit("booking_deleted", eid=eid, id=doc["id"])
    # C11-5：以这条预约为出处的业务视图断言一起删
    from poc_pharma.shared import omni_link
    omni_link.forget_ref_nowait(eid, f"booking:{int(doc['id'])}:", by="booking_deleted")


async def prune_old() -> int:
    """预约时间过去 BOOKING_KEEP_DAYS 天后清掉联系方式 / 称呼 / 需求原话 / 会话号（类型、时间、状态留着）。返回处理条数。
    原来永久保留、没有删除入口。"""
    from poc_pharma.shared import biz_store
    st = biz_store.store()
    cutoff = _now() - timedelta(days=keep_days())
    n, after = 0, 0
    while True:
        page = await st.list_before(KIND, cutoff, after_id=after, limit=500)
        for r in page:
            after = max(after, int(r["id"]))
            d = dict(r.get("data") or {})
            try:
                past = datetime.fromisoformat(str(d.get("start") or "")) < cutoff
            except ValueError:
                past = True
            if d.get("pruned") or not past:
                continue
            d.update({"contact_enc": "", "contact_masked": "", "name": "", "note": "", "session": "", "pruned": True})
            await st.update(KIND, r["enterprise_id"], r["id"], {"data": d})
            n += 1
        if len(page) < 500:
            break
    return n


async def remind_due() -> int:
    """开始前 1 小时提醒通知名单一次。"""
    from poc_pharma.shared import biz_store
    n = 0
    for r in await biz_store.store().due(KIND, _now(), status=LIVE, limit=200):
        await biz_store.store().update(KIND, r["enterprise_id"], r["id"], {"due_at": None})
        cfg, _ = await get_cfg(r["enterprise_id"])
        d = r.get("data") or {}
        await _tell(r["enterprise_id"], cfg.get("notify") or [],
                    f"一小时后有预约：{d.get('kind_label')} {d.get('local')}，{_who(d.get('name'))}（{d.get('contact_masked')}）")
        n += 1
    return n


async def loop() -> None:
    """main 后台：每 5 分钟看一次快开始的预约。BOOKING_LOOP_SEC=0 关。"""
    try:
        every = int(os.getenv("BOOKING_LOOP_SEC", "300"))
    except ValueError:
        every = 300
    if every <= 0:
        return
    last_prune = 0.0
    while True:
        await asyncio.sleep(every)
        try:
            await remind_due()
            if time.monotonic() - last_prune > 86400:   # 每天清一次到期的联系方式 / 需求原话
                await prune_old()
                last_prune = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            print(f"[预约] 提醒一轮跳过: {type(exc).__name__}")


async def _tell(eid: Any, uids: list[int], text: str) -> None:
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        targets = [u for u in dict.fromkeys(uids) if u][:10]
        if not targets:
            await notify_secretary(text, from_agent="concierge", eid=eid, audience="boss")
        for u in targets:
            await notify_secretary(text, from_agent="concierge", eid=eid, to_uid=int(u))
    except Exception:  # noqa: BLE001
        pass


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user.get("user_id"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass
