"""询盘自动评级和分配。

进来的询盘（对外网页客服 / 海外渠道里客户留的联系方式·`lead_bridge.record_external_lead` 落地时顺手交过来；
也可以在「助手与自动化 › 询盘」里手动录）→
  1. 按意向打分（0–100·规则打分、每一分都写得出原因：要批量 / 问价格报价 / 有时间要求 / 报了公司 / 留了电话邮箱…；
     测试、广告、求职一类扣分）→ A / B / C 三档（线可调）；
  2. 按老板配的分配规则交给对应销售（按关键词 / 地区 / 来源 / 最低档位逐条匹配，第一条命中的；都不中 → 在轮流名单里轮着派；
     都没配 → 不分配，A 档提醒老板）；
  3. 通知中心点名告诉被派的人；到点还没跟进 → 提醒他一次（A 档默认 2 小时、B 档 24、C 档 72），再到点还没动 → 告诉老板，之后不再催。
联系方式按字段加密存（field_crypto·没配钥匙时带明文前缀，与其它业务字段同口径）；客户原话配了钥匙也加密存（biz_store.seal）；
只有被派的人、老板、经理看得到原文，员工通知里只出打码后的号码、原话打码 + 中和后标成外部数据。
客户原话 / 联系方式 / 称呼 / 公司保留 INQUIRY_KEEP_DAYS（默认 180）天，到期清掉（打分 / 状态留着）；老板可以按条删除。分配规则只老板能改；运行时认人只用本系统的账号表（绝不调任何平台的通讯录接口）。
总开关 FF_INQUIRY_ROUTING（企业级·出厂开：不配规则就只打分、不派人）。
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import UTC, datetime, timedelta
from typing import Any

FLAG = "FF_INQUIRY_ROUTING"
KIND = "inquiry"
CFG = "inquiry_cfg"
OPEN = ("new", "assigned")
STATUSES = ("new", "assigned", "contacted", "won", "closed", "invalid")
DEFAULT_CFG: dict[str, Any] = {"rules": [], "pool": [], "rr": 0, "grade_a": 70, "grade_b": 40,
                               "remind_hours": {"A": 2, "B": 24, "C": 72}}
SOURCE_CN = {"web": "网页客服", "channel": "海外渠道", "manual": "手动录入", "contact": "留联系方式", "bulk": "大单咨询",
             "rebate": "返点咨询", "rx": "受管制品咨询",
             "agent": "AI 买家前台"}   # 别人的 AI agent 经对外前台提交的询盘（shared/agent_storefront）

MSG = {
    "off": "询盘自动分配功能已关闭（老板可在「助手与自动化」页打开）",
    "not_found": "没有这条询盘",
    "no_text": "请写一句客户要什么",
    "bad_status": "状态不对",
    "bad_user": "这个人不在本公司的账号里，或已停用",
    "no_see": "这条询盘没派给你",
    "rules_max": "分配规则最多 30 条",
    "boss_only": "只有老板能删除询盘",
    # 改派成功、但这条询盘对上的是老客户（或拿不准）时给经理的回执
    "assign_existing": "已改派。这条询盘是按对方填的联系方式对到一位老客户的，TA 暂时看不到这位客户的金额；"
                       "需要的话到「业务全景」给这位客户指定负责人。",
    "assign_maybe": "已改派。这条询盘可能对应一位老客户（对方填的名称或联系方式和已有客户对得上，还没确认），"
                    "TA 暂时看不到这位客户的金额；需要的话到「业务全景」给这位客户指定负责人。",
}

# 打分信号：(正则, 分数, 原因)。只看客户原话与他报的公司 / 联系方式——不调模型、不出公司外。
_SIGNALS: tuple[tuple[re.Pattern[str], int, str], ...] = (
    (re.compile(r"批量|大量|长期|每月|每周|采购|订货|进货|代理|经销|合作|wholesale|bulk|distribut|order", re.I), 20, "要批量 / 长期合作"),
    (re.compile(r"\d+\s*(?:件|箱|盒|台|套|吨|个|瓶|包|kg|pcs|units?|cartons?)", re.I), 10, "说了数量"),
    (re.compile(r"报价|价格|多少钱|价钱|预算|price|quote|quotation|how much|harga", re.I), 15, "问价格 / 要报价"),
    (re.compile(r"尽快|马上|今天|明天|本周|这周|下周|月底|急|urgent|asap|segera", re.I), 15, "有时间要求"),
    (re.compile(r"公司|集团|有限|门店|连锁|医院|诊所|学校|工厂|Sdn\.?\s*Bhd|Ltd|Inc|Co\.|LLC|GmbH", re.I), 10, "报了单位"),
    (re.compile(r"样品|试用|看样|demo|sample|trial", re.I), 10, "要样品 / 试用"),
)
_NEG: tuple[tuple[re.Pattern[str], int, str], ...] = (
    (re.compile(r"测试|test|随便问问|广告|推广|seo|招聘|求职|应聘|简历|贷款|兼职", re.I), -40, "像测试 / 广告 / 求职"),
)
_PHONE = re.compile(r"(?<!\d)(?:\+?\d[\d\s-]{6,16}\d)(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


class InquiryError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def score(text: str, *, contact: str = "", company: str = "", category: str = "") -> tuple[int, list[str]]:
    """意向分 + 原因（人话）。纯函数。"""
    body = f"{text or ''} {company or ''}"
    pts, why = 20, ["基础分 20"]
    for rx, n, reason in _SIGNALS:
        if rx.search(body):
            pts += n
            why.append(f"{reason} +{n}")
    if _PHONE.search(contact or "") or _EMAIL.search(contact or ""):
        pts += 20
        why.append("留了电话 / 邮箱 +20")
    elif (contact or "").strip():
        pts += 10
        why.append("留了联系方式 +10")
    if category in ("bulk", "rebate"):
        pts += 10
        why.append("大单 / 返点咨询 +10")
    for rx, n, reason in _NEG:
        if rx.search(body):
            pts += n
            why.append(f"{reason} {n}")
    if len((text or "").strip()) < 6:
        pts -= 10
        why.append("话太短 -10")
    return max(0, min(100, pts)), why


def keep_days() -> int:
    """询盘里客户原话 / 联系方式 / 称呼 / 公司保留几天（INQUIRY_KEEP_DAYS·默认 180·最少 7）。到期只清这几样，打分 / 档位 / 状态留着。"""
    try:
        return max(7, min(3650, int(os.getenv("INQUIRY_KEEP_DAYS", "180"))))
    except ValueError:
        return 180


def _ext(text: Any, limit: int = 60) -> str:
    """客户原话进内部通知：先把号码 / 邮箱打码，再中和注入片段、截断、标成「外部数据」（external_gate.external_excerpt）。
    原来 text[:60] 原样进通知——访客写进原话里的手机号没打码、注入话术没中和。"""
    body = mask(str(text or ""))
    try:
        from poc_pharma.agents.concierge.external_gate import external_excerpt
        return external_excerpt(body, limit)
    except Exception:  # noqa: BLE001 - 拿不到中和器 → 至少打码 + 截断
        return "「" + " ".join(body.split())[:limit] + "」"


def _text_of(d: dict[str, Any]) -> str:
    from poc_pharma.shared import biz_store
    v = biz_store.unseal(d.get("text"), "")
    return v if isinstance(v, str) else ""


def grade_of(pts: int, cfg: dict[str, Any]) -> str:
    return "A" if pts >= int(cfg.get("grade_a", 70)) else ("B" if pts >= int(cfg.get("grade_b", 40)) else "C")


def mask(contact: str) -> str:
    s = str(contact or "")
    s = _EMAIL.sub(lambda m: m.group(0)[:2] + "***@" + m.group(0).split("@")[-1], s)
    return _PHONE.sub(lambda m: (re.sub(r"\D", "", m.group(0))[:3] + "****" + re.sub(r"\D", "", m.group(0))[-2:]), s)


# ── 配置 ──────────────────────────────────────────────────────────────────────
async def get_cfg(eid: Any) -> tuple[dict[str, Any], int | None]:
    from poc_pharma.shared import biz_store
    rows = await biz_store.store().list(CFG, eid, limit=1)
    if not rows:
        return dict(DEFAULT_CFG), None
    return {**DEFAULT_CFG, **(rows[0].get("data") or {})}, rows[0]["id"]


def _clean_rule(r: dict[str, Any]) -> dict[str, Any] | None:
    try:
        uid = int(r.get("assignee_uid"))
    except (TypeError, ValueError):
        return None
    kw = [str(x).strip()[:30] for x in (r.get("keywords") or []) if str(x).strip()][:20]
    region = [str(x).strip()[:30] for x in (r.get("regions") or []) if str(x).strip()][:20]
    src = [str(x) for x in (r.get("sources") or []) if str(x) in SOURCE_CN][:10]
    min_grade = str(r.get("min_grade") or "C")
    return {"keywords": kw, "regions": region, "sources": src,
            "min_grade": min_grade if min_grade in ("A", "B", "C") else "C", "assignee_uid": uid}


async def _members(eid: Any) -> dict[int, dict[str, Any]]:
    from poc_pharma.shared import webauth
    if eid is None:
        return {}
    rows = await webauth.list_enterprise_members(int(eid))
    return {int(m["user_id"]): m for m in rows if str(m.get("status") or "active") == "active"}


async def save_cfg(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    cfg, cid = await get_cfg(eid)
    members = await _members(eid)
    rules = [x for x in (_clean_rule(r) for r in (body.get("rules") or []) if isinstance(r, dict)) if x]
    if len(rules) > 30:
        raise InquiryError(MSG["rules_max"])
    pool = [int(u) for u in (body.get("pool") or []) if str(u).isdigit()][:50]
    for uid in [r["assignee_uid"] for r in rules] + pool:
        if uid not in members:
            raise InquiryError(MSG["bad_user"])
    rh = body.get("remind_hours") or {}
    new = {**cfg, "rules": rules, "pool": list(dict.fromkeys(pool)),
           "grade_a": max(1, min(100, int(body.get("grade_a") or cfg["grade_a"]))),
           "grade_b": max(0, min(99, int(body.get("grade_b") or cfg["grade_b"]))),
           "remind_hours": {g: max(1, min(720, int(rh.get(g) or cfg["remind_hours"].get(g) or 24))) for g in "ABC"}}
    if new["grade_b"] >= new["grade_a"]:
        new["grade_b"] = max(0, new["grade_a"] - 1)
    if cid is None:
        await biz_store.store().insert(CFG, eid, new, status="active", owner_uid=_uid(user), ref="cfg")
    else:
        await biz_store.store().update(CFG, eid, cid, {"data": new})
    _audit("inquiry_cfg_saved", eid=eid, rules=len(rules), pool=len(new["pool"]))
    return new


def match_rule(cfg: dict[str, Any], *, text: str, region: str, source: str, grade: str) -> int | None:
    order = {"A": 3, "B": 2, "C": 1}
    blob = f"{text} {region}"
    for r in cfg.get("rules") or []:
        if order[grade] < order.get(str(r.get("min_grade") or "C"), 1):
            continue
        if r.get("sources") and source not in r["sources"]:
            continue
        if r.get("keywords") and not any(k and k in blob for k in r["keywords"]):
            continue
        if r.get("regions") and not any(k and k in blob for k in r["regions"]):
            continue
        return int(r["assignee_uid"])
    return None


# ── 进来一条询盘 ──────────────────────────────────────────────────────────────
async def ingest(eid: Any, *, text: str, contact: str = "", name: str = "", company: str = "", region: str = "",
                 source: str = "web", category: str = "", created_by: int | None = None,
                 notify: bool = True, tags: list[str] | None = None, link_owner: bool = True) -> int | None:
    """打分 + 分配 + 通知。开关关 / 企业认不出（多租户）→ None。绝不抛（调用方是对外客服主路径）。notify=False：上游留资限流
    已判这一条不逐条推送（lead_bridge push=False）——照样记、照样分配，只是不逐条通知（原来不管限流都逐条通知，换会话号
    能把销售的通知刷满）。tags（C7·AI 买家前台）：要销售特别注意的标记（如「金额达到大额审批线」「涉及受管制品类」）——
    记进 data.tags、追加进打分原因、通知里前缀「需人工报价」。不传 / 空 = 与原来逐字节一样。link_owner：False = 业务全
    景里不因这条询盘给被分到的人记任何关系（员工自己手动录的那种）。"""
    try:
        from poc_pharma.shared import biz_store, field_crypto, runtime_flags, tenant
        if eid is None and await tenant.is_multi_tenant():
            return None
        if not runtime_flags.is_on_for(eid, FLAG):
            return None
        text = re.sub(r"\s+", " ", str(text or "")).strip()[:1000]
        if not text and not contact:
            return None
        cfg, cid = await get_cfg(eid)
        pts, why = score(text, contact=contact, company=company, category=category)
        flags = [re.sub(r"\s+", " ", str(x)).strip()[:40] for x in (tags or []) if str(x).strip()][:8]
        if flags:
            why = [*why, *(f"需人工报价：{x}" for x in flags)]
        grade = grade_of(pts, cfg)
        src = source if source in SOURCE_CN else (category if category in SOURCE_CN else "web")
        members = await _members(eid)
        assignee = match_rule(cfg, text=f"{text} {company}", region=region, source=src, grade=grade)
        if assignee not in members:
            assignee = None
        if assignee is None and cfg.get("pool"):
            pool = [u for u in cfg["pool"] if u in members]
            if pool:
                idx = int(cfg.get("rr") or 0) % len(pool)
                assignee = pool[idx]
                if cid is not None:
                    await biz_store.store().update(CFG, eid, cid, {"data": {**cfg, "rr": idx + 1}})
        due = _now() + timedelta(hours=int((cfg.get("remind_hours") or {}).get(grade, 24))) if assignee else None
        data = {"text": biz_store.seal(text), "contact_enc": field_crypto.encrypt(str(contact or "")[:120]),
                "contact_masked": mask(contact), "name": str(name or "")[:60], "company": str(company or "")[:120],
                "region": str(region or "")[:60], "source": src, "score": pts, "grade": grade, "reasons": why,
                "reminders": 0, "created_by": created_by, "assigned_at": _now().isoformat() if assignee else ""}
        if flags:
            data["tags"] = flags
        head = f"【需人工报价：{'、'.join(flags)}】" if flags else ""
        did = await biz_store.store().insert(KIND, eid, data, status="assigned" if assignee else "new",
                                             owner_uid=assignee, ref=grade, due_at=due)
        # C11-4：业务视图记一笔（联系方式只交指纹·丢后台）
        from poc_pharma.shared import omni_events
        omni_events.inquiry_nowait(eid, did, contact=str(contact or ""), name=str(name or ""), company=str(company or ""),
                                   grade=grade, score=pts, source=src, assignee=assignee, link_owner=link_owner)
        if assignee and notify:
            await _notify(eid, f"{head}新询盘（{grade} 级·{pts} 分）：{_ext(text)}；联系方式 {data['contact_masked'] or '未留'}。"
                               "请到「助手与自动化 › 询盘」跟进", to_uid=assignee)
        elif (grade == "A" or flags) and notify:
            await _notify(eid, f"{head}有一条{' A 级' if grade == 'A' else ''}询盘还没分配：{_ext(text)}。"
                               "请到「助手与自动化 › 询盘」派给销售", audience="boss")
        _audit("inquiry_ingested", eid=eid, id=did, grade=grade, assigned=bool(assignee), source=src)
        try:   # 开放接口「新询盘」事件（只带编号 / 档位 / 分数 / 来源·不带联系方式与原话·没人订阅 = 什么都不发）
            from poc_pharma.shared import open_api_hooks
            open_api_hooks.emit_nowait(eid, "inquiry.created", {"inquiry_id": did, "grade": grade, "score": pts,
                                                                 "source": src, "created_at": _now().isoformat()})
        except Exception:  # noqa: BLE001
            pass
        return did
    except Exception as exc:  # noqa: BLE001
        print(f"[询盘分配] 这条没记上: {type(exc).__name__}")
        return None


_BG: set[asyncio.Task] = set()


def ingest_nowait(**kw: Any) -> None:
    """对外客服主路径用：丢后台跑，不拖慢、不打断回复。eid 在后台按本请求上下文解析（多租户认不出 → 不记）。"""
    async def _run() -> None:
        from poc_pharma.shared import tenant
        eid = kw.pop("eid", None)
        if eid is None:
            try:
                eid = await tenant.request_eid() or await tenant.own_eid()
            except Exception:  # noqa: BLE001
                eid = None
        await ingest(eid, **kw)
    try:
        t = asyncio.get_running_loop().create_task(_run())
        _BG.add(t)
        t.add_done_callback(_BG.discard)
    except RuntimeError:
        pass


# ── 看 / 改 ───────────────────────────────────────────────────────────────────
def _manager(user: dict[str, Any]) -> bool:
    return user.get("role") in ("boss", "manager")


def view(doc: dict[str, Any], user: dict[str, Any], names: dict[int, str]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store, field_crypto
    d = doc.get("data") or {}
    mine = int(doc.get("owner_uid") or -1) == int(user.get("user_id") or -2)
    show = mine or _manager(user)
    return {"id": doc["id"], "status": doc.get("status"), "grade": d.get("grade"), "score": d.get("score"),
            "reasons": d.get("reasons") or [], "text": _text_of(d), "name": d.get("name", ""),
            "company": d.get("company", ""), "region": d.get("region", ""), "source": d.get("source", ""),
            "contact": field_crypto.decrypt(d.get("contact_enc", "")) if show else d.get("contact_masked", ""),
            "assignee_uid": doc.get("owner_uid"), "assignee": names.get(int(doc.get("owner_uid") or 0), ""),
            "created_at": biz_store.iso(doc.get("created_at")), "mine": mine, "pruned": bool(d.get("pruned")),
            "tags": list(d.get("tags") or [])}


async def list_for(user: dict[str, Any], *, status: str = "") -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    st = (status,) if status in STATUSES else None
    owner = None if _manager(user) else int(user.get("user_id") or 0)
    rows = await biz_store.store().list(KIND, eid, status=st, owner_uid=owner, limit=300)
    names = {uid: str(m.get("display_name") or m.get("name") or m.get("account") or "")
             for uid, m in (await _members(eid)).items()}
    return [view(r, user, names) for r in rows]


async def _get(user: dict[str, Any], did: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(KIND, user.get("enterprise_id"), int(did))
    if not doc:
        raise InquiryError(MSG["not_found"])
    if not _manager(user) and int(doc.get("owner_uid") or -1) != int(user.get("user_id") or -2):
        raise InquiryError(MSG["not_found"])
    return doc


async def set_status(user: dict[str, Any], did: int, status: str) -> None:
    from poc_pharma.shared import biz_store
    if status not in STATUSES or status in ("new", "assigned"):
        raise InquiryError(MSG["bad_status"])
    doc = await _get(user, did)
    await biz_store.store().update(KIND, user.get("enterprise_id"), doc["id"], {"status": status, "due_at": None})
    _audit("inquiry_status", eid=user.get("enterprise_id"), id=doc["id"], status=status)
    _omni_change(user, doc, status=status)


def _omni_change(user: dict[str, Any], doc: dict[str, Any], **kw: Any) -> None:
    """C11-4：询盘状态 / 改派 → 业务视图记一笔（联系方式现解密只交指纹·丢后台·绝不影响原流程）。"""
    try:
        from poc_pharma.shared import field_crypto, omni_events
        d = doc.get("data") or {}
        omni_events.inquiry_change_nowait(user.get("enterprise_id"), doc["id"], by_uid=_uid(user),
                                          contact=field_crypto.decrypt(str(d.get("contact_enc") or "")),
                                          name=str(d.get("company") or d.get("name") or ""), **kw)
    except Exception:  # noqa: BLE001
        pass


async def _lead_state(eid: Any, did: int, source: str = "") -> str:
    """这条询盘在业务全景里对上的客户：new（这位客户是因这条询盘才有的）/ existing（对上的是一位已经在的客户）/ maybe（拿不准）/
    ""（业务全景 / 全渠道没在记——本来就不会给任何人记客户关系，不用判）。
    只有地基明确答「新客户」才算新客户；答不上来、答了别的、旧版地基没有这个判断、出错 → 一律不算（从严）。"""
    try:
        from poc_pharma.shared import omni_link
        if eid is None or not omni_link.active(eid):
            return ""
        bv = omni_link._bv()
        fn = getattr(bv, "born_from", None) if bv is not None else None
        if fn is None:
            return "maybe"
        same: list[tuple[str, str]] = []
        if source == "agent":      # AI 买家前台进来的：前台自己也往业务全景记了一条同一件事（先后不定）
            from poc_pharma.shared import agent_storefront as sf
            same = [(sf.SOURCE, sf.bizview_ref("inquiry", int(did))[:80])]
        got = await fn(int(eid), "lucia", f"inquiry:{int(did)}:new", same=same)
        return "new" if got == "new" else "existing" if got == "existing" else "maybe"
    except Exception:  # noqa: BLE001
        return "maybe"


async def assign(user: dict[str, Any], did: int, uid: int) -> dict[str, str]:
    """改派（老板 / 经理）。返回 {"owner": 业务全景里给被派的人记了哪种关系（assigned 负责人 / handled 只算接待过 / "" 没在记）,
    "note": 要告诉经理的一句话（没有就是空串）}。"""
    from poc_pharma.shared import biz_store
    if not _manager(user):
        raise InquiryError(MSG["not_found"])
    doc = await _get(user, did)
    eid = user.get("enterprise_id")
    if int(uid) not in await _members(eid):
        raise InquiryError(MSG["bad_user"])
    cfg, _ = await get_cfg(eid)
    d = doc["data"]
    due = _now() + timedelta(hours=int((cfg.get("remind_hours") or {}).get(d.get("grade", "B"), 24)))
    await biz_store.store().update(KIND, eid, doc["id"], {"owner_uid": int(uid), "status": "assigned", "due_at": due,
                                                          "data": {**d, "reminders": 0,
                                                                   "assigned_at": _now().isoformat()}})
    await _notify(eid, f"派给你一条询盘（{d.get('grade')} 级）：{_ext(_text_of(d))}；"
                       f"联系方式 {d.get('contact_masked') or '未留'}。请到「助手与自动化 › 询盘」跟进", to_uid=int(uid))
    _audit("inquiry_assigned", eid=eid, id=doc["id"], to=int(uid))
    # 这条询盘是**被派的这个人自己手动录的**（联系方式是他自己填的）→ 改派只记「接待过」（与自动分到的同一种·看得到客户、金
    # 额不放开），不算负责人——否则员工录一条填了别人客户手机号的询盘、请经理「这条是我录的，派给我」，就成了那位客户的负责
    # 人（改派界面上看不出这条询盘的联系方式对上了一位现有客户）。经理把别人录的 / 渠道进来的询盘改派给某人，照旧算负责人（
    # 已定口径）。
    own_manual = str(d.get("source") or "") == "manual" and d.get("created_by") is not None \
        and str(d.get("created_by")) == str(int(uid))
    # （选「收紧」）：询盘里的联系方式 / 名称是对方自己填的。这条询盘对上的是一位**已经存在**的客户（凭手机 / 邮箱指纹认到
    # 了老客户、名称对上还挂着待确认、或拿不准）→ 改派同样只记「接待过」——否则有人在公开询盘表单里填别人客户的手机号，经理
    # 不知情地把这条派给某员工，他就成了那位客户的负责人、看到金额。要让他看金额，老板 / 经理到业务全景另行指定负责人。这位
    # 客户是**因这条询盘才有的**（新客户）→ 改派照旧算负责人。判定只在这一处。
    lead = await _lead_state(eid, int(doc["id"]), str(d.get("source") or ""))
    handled = own_manual or lead not in ("", "new")
    from poc_pharma.shared import omni_link
    _omni_change(user, doc, assignee=int(uid), **({"owner_via": omni_link.INQUIRY_AUTO_VIA} if handled else {}))
    if not lead:                                              # 业务全景没在记：那边什么也不会记，也就没有回执
        return {"owner": "", "note": ""}
    note = "" if lead == "new" else MSG["assign_existing"] if lead == "existing" else MSG["assign_maybe"]
    if note:
        _audit("inquiry_assign_handled_only", eid=eid, id=doc["id"], to=int(uid), why=lead)
    return {"owner": "handled" if handled else "assigned", "note": note}


async def remove(user: dict[str, Any], did: int) -> None:
    """老板按条删除（客户原话 + 联系方式整条删·个人信息删除请求走这里）。"""
    from poc_pharma.shared import biz_store
    if user.get("role") != "boss":
        raise InquiryError(MSG["boss_only"])
    doc = await _get(user, did)
    await biz_store.store().delete(KIND, user.get("enterprise_id"), doc["id"])
    if (doc.get("data") or {}).get("source") == "agent":   # C7：AI 买家前台进来的 → 业务全景里那条断言一并删
        from poc_pharma.shared import agent_storefront
        await agent_storefront.forget_bizview(user.get("enterprise_id"), "inquiry", doc["id"])
    _audit("inquiry_deleted", eid=user.get("enterprise_id"), id=doc["id"])
    # C11-5：以这条询盘为出处的业务视图断言一起删
    from poc_pharma.shared import omni_link
    omni_link.forget_ref_nowait(user.get("enterprise_id"), f"inquiry:{int(doc['id'])}:", by="inquiry_deleted")


async def prune_old() -> int:
    """到期（INQUIRY_KEEP_DAYS）的询盘清掉客户原话 / 联系方式 / 称呼 / 公司，打分 / 档位 / 状态 / 跟进人留着。返回处理条数。
    原来访客原话与联系方式永久保留、没有删除入口。"""
    from poc_pharma.shared import biz_store
    st = biz_store.store()
    cutoff = _now() - timedelta(days=keep_days())
    n, after = 0, 0
    while True:
        page = await st.list_before(KIND, cutoff, after_id=after, limit=500)
        for r in page:
            after = max(after, int(r["id"]))
            d = dict(r.get("data") or {})
            if d.get("pruned"):
                continue
            d.update({"text": "", "contact_enc": "", "contact_masked": "", "name": "", "company": "", "pruned": True})
            await st.update(KIND, r["enterprise_id"], r["id"], {"data": d})
            n += 1
        if len(page) < 500:
            break
    return n


async def manual(user: dict[str, Any], body: dict[str, Any]) -> int:
    text = str(body.get("text") or "").strip()
    if not text:
        raise InquiryError(MSG["no_text"])
    did = await ingest(user.get("enterprise_id"), text=text, contact=str(body.get("contact") or ""),
                       name=str(body.get("name") or ""), company=str(body.get("company") or ""),
                       region=str(body.get("region") or ""), source="manual", created_by=_uid(user),
                       link_owner=_manager(user))     # 员工自己录的：联系方式是他填的，不据此让谁「看到」对上的那位现有客户
    if did is None:
        raise InquiryError(MSG["off"])
    return did


# ── 跟进提醒 ──────────────────────────────────────────────────────────────────
async def remind_due() -> int:
    """到点还没跟进：第一次提醒被派的人（再给一个同样长的窗口）；第二次告诉老板；之后不再催。"""
    from poc_pharma.shared import biz_store
    n = 0
    for r in await biz_store.store().due(KIND, _now(), status=("assigned",), limit=200):
        eid, d = r["enterprise_id"], dict(r["data"] or {})
        k = int(d.get("reminders") or 0)
        cfg, _ = await get_cfg(eid)
        hours = int((cfg.get("remind_hours") or {}).get(d.get("grade", "B"), 24))
        if k == 0 and r.get("owner_uid"):
            await _notify(eid, f"这条询盘还没跟进（{d.get('grade')} 级）：{_ext(_text_of(d))}",
                          to_uid=int(r["owner_uid"]))
            await biz_store.store().update(KIND, eid, r["id"], {"due_at": _now() + timedelta(hours=hours),
                                                                "data": {**d, "reminders": 1}})
        else:
            await _notify(eid, f"一条 {d.get('grade')} 级询盘派出去后一直没人跟进：{_ext(_text_of(d))}",
                          audience="boss")
            await biz_store.store().update(KIND, eid, r["id"], {"due_at": None, "data": {**d, "reminders": k + 1}})
        n += 1
    return n


async def loop() -> None:
    """main 后台：每 5 分钟看一次到点没跟进的询盘。INQUIRY_LOOP_SEC=0 关。"""
    try:
        every = int(os.getenv("INQUIRY_LOOP_SEC", "300"))
    except ValueError:
        every = 300
    if every <= 0:
        return
    import time
    last_prune = 0.0
    while True:
        await asyncio.sleep(every)
        try:
            await remind_due()
            if time.monotonic() - last_prune > 86400:   # 每天清一次到期的客户原话 / 联系方式
                await prune_old()
                last_prune = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            print(f"[询盘分配] 提醒一轮跳过: {type(exc).__name__}")


async def _notify(eid: Any, text: str, *, to_uid: int | None = None, audience: str = "") -> None:
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        if to_uid:
            await notify_secretary(text, from_agent="client", eid=eid, to_uid=int(to_uid))
        else:
            await notify_secretary(text, from_agent="client", eid=eid, audience=audience or "boss")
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
