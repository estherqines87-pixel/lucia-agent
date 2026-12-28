"""信息不一致转行动。

按风险分级（讨论全文「全自动」一节的表）：
- **低风险 = 全自动**：在内部渠道问负责人（通知中心点名 + 他绑定的飞书 / 企业微信机器人私信·按本地账号表·**不调通讯录**）
  「ERP 显示已验收，但客户说还没验收，现在是什么情况？」，并生成「补凭证」待办（进他的「我的待办」·到期提醒）。
- **中风险（给客户发确认消息）**：开关 `FF_BIZVIEW_ASK_CUSTOMER`（企业级·**出厂关**）——开了也只**备好草稿**（固定模板·
  不带我们内部的数字·过 compute_guard.outbound_ok）放在卡片上，由负责人经现有渠道发出；本批不自动发。
- **高风险（金额 / 价格 / 合同 / 承诺 / 受管制品）**：问负责人的同时告诉老板；AI 不自动改任何东西——只有老板或经理能点确认
  （界面再验身份）。

负责人回复 = 在「信息不一致」卡上选「以某个来源为准」/「实际是…」/「不是一回事」→ 系统提议（确认卡：改什么 / 记成什么）→
有权的人点「确认」→ 写一条 `human` 来源的断言（bizview.record_assertion·source="human"）+ 单据结案 + 待办关掉 +
记下哪个来源对（C2-5 可信度学习）。客户聊天里的一句话永远改不了系统里的价格 / 金额：只有内部的人点了确认才记，钱的只有老板 / 经理能点。
节流：每家企业每天最多自动问 BIZVIEW_ASK_DAILY_CAP（默认 30）次；没回的 BIZVIEW_ASK_REMIND_H（默认 48）小时后再提醒一次；
Argus 紧急锁定期间不打扰人（单据照记）。每周一给老板 / 经理一条周报汇总（只有条数）。
"""
from __future__ import annotations

import os
import re
import secrets
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared import bizview_compare as bc
from poc_pharma.shared import bizview_conflicts as bvc
from poc_pharma.shared import bizview_flow as bf

ASK_FLAG = "FF_BIZVIEW_ASK_CUSTOMER"
TODO = "todo"            # 与面谈纪要同一类待办（shared/face_meeting·「我的待办」里能看到·到期提醒一次）
DIGEST = "bv_digest"
FROM_AGENT = "cockpit"   # 通知以 Atlas（经营）署名
CARD_TTL = 86400
CARD_TTL_ESCALATED = 3 * 86400
VALUE_MAX = 300
NOTE_MAX = 300

MSG = {
    "not_live": "这条已经处理过了",
    "card_gone": "这张确认卡已过期或已被更新，请重新选一次",
    "bad_choice": "请选以哪个为准，或写下实际情况",
    "bad_source": "没有这个来源的说法",
    "bad_value": "实际情况没写，或者写得看不懂",
    "bad_number": "这一项要填一个数字",
    "bad_date": "这一项要填一个日期，例如 2026-11-03",
    "bad_status": "没认出这是流程里的哪一步，请写「已交付」「未验收」「已回款」这类说法",
    "record_failed": "这次没记上，请稍后再试",
    "high_needs": "这件事涉及钱、合同或对外承诺，已请老板或经理确认",
}

_VOUCHER_BY_KIND = {bc.MONEY: "合同或发票上的金额", bc.PRICE: "报价单或合同上的价格", bc.DATE: "交货单或客户确认的日期",
                    bc.COMMIT: "签字合同里的条款原文", bc.QTY: "送货单或签收单上的数量"}


def _now() -> datetime:
    return datetime.now(UTC)


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


# ── 人（只查本地账号表·绝不调通讯录）───────────────────────────────────────────────
async def _active(eid: Any, uids: set[int]) -> set[int]:
    """这些账号里本企业在职、账号没停用的。查不到 → 空集。"""
    ids = sorted({int(u) for u in uids if u})
    if not ids:
        return set()
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT user_id, enterprise_id, status FROM app_users WHERE user_id = ANY($1::bigint[])",
                                    ids)
    except Exception:  # noqa: BLE001
        return set()
    return {int(r["user_id"]) for r in rows if r["enterprise_id"] == eid and (r["status"] or "active") == "active"}


async def _biz_people(eid: Any, uids: set[int]) -> set[int]:
    """这些账号里本企业在职的老板 / 经理（经营数据只给他们）。查不到 → 空集。"""
    ids = sorted({int(u) for u in uids if u})
    if not ids:
        return set()
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT user_id, enterprise_id, role, status FROM app_users WHERE user_id = ANY($1::bigint[])",
                                    ids)
    except Exception:  # noqa: BLE001
        return set()
    return {int(r["user_id"]) for r in rows if r["enterprise_id"] == eid and (r["status"] or "active") == "active"
            and r["role"] in ("boss", "manager")}


async def _bosses(eid: Any) -> list[int]:
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT user_id FROM app_users WHERE role='boss' AND COALESCE(status,'active')='active' "
                                    "AND enterprise_id IS NOT DISTINCT FROM $1 ORDER BY user_id LIMIT 5", eid)
    except Exception:  # noqa: BLE001
        return []
    return [int(r["user_id"]) for r in rows]


async def _push(eid: Any, uid: int, text: str) -> bool:
    """通知中心点名到人 + 绑定机器人私信（与审批通知同一套出口·中央托管企业不借中央机器人）。文字调用方已过价格红线。"""
    ok = False
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        ok = bool(await notify_secretary(text, from_agent=FROM_AGENT, eid=eid, to_uid=int(uid)))
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import approval_chain
        ok = bool(await approval_chain._dm(int(uid), eid, text)) or ok
    except Exception:  # noqa: BLE001
        pass
    return ok


async def _locked(eid: Any) -> bool:
    try:
        from poc_pharma.shared import lockdown
        return bool(await lockdown.is_locked(eid))
    except Exception:  # noqa: BLE001
        return False


# ── C6 动作风险登记表 + AI 工作日志（接上）──────────────────────────────
# 自动做之前问 action_risk.begin：企业把这类动作调严成「要审批」/ 这一类熔断暂停 / 紧急锁定 / 判不了 → 不自动做，照实写进这条的处理记录；
# 做了之后记一条 AI 工作日志（安全值守与每周价值报告「冲突自动收敛 / 追凭证」按 key 数）。动作 key 在 action_risk._R 已预留。
async def gov_begin(eid: Any, key: str) -> tuple[bool, str]:
    try:
        from poc_pharma.shared import action_risk
        d = await action_risk.begin(int(eid), key)
    except Exception:  # noqa: BLE001 - 判不了 = 宁可不自动做
        return False, "自动操作状态暂时判断不了，这次先不自动办"
    return bool(d.get("allowed")), str(d.get("reason") or "")


async def gov_log(eid: Any, key: str, *, summary: str, why: str, basis: str, owner_uid: int | None = None,
                  ok: bool = True) -> None:
    try:
        from poc_pharma.shared import ai_worklog
        await ai_worklog.record(int(eid), key, actor="bizview", owner_uid=owner_uid, summary=summary, why=why,
                                basis=basis, ok=ok)
    except Exception:  # noqa: BLE001 - 日志写不进不影响主流程
        pass


_LOCAL: dict[str, int] = {}


async def _quota_ok(eid: Any) -> bool:
    return await cap_ok(eid, "ask", _int_env("BIZVIEW_ASK_DAILY_CAP", 30))


async def cap_ok(eid: Any, what: str, cap: int) -> bool:
    """每家企业每天最多做多少次（缓存库计数·与条件触发同口径；拿不到计数 → 进程内计数）。"""
    key = f"bizview:{what}:{eid}:{_now().strftime('%Y%m%d')}"
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        n = await r.incr(key)
        if n == 1:
            await r.expire(key, 2 * 86400)
        return int(n) <= cap
    except Exception:  # noqa: BLE001
        _LOCAL[key] = _LOCAL.get(key, 0) + 1
        return _LOCAL[key] <= cap


# ── 文案（价格红线 + 注入在这里过）─────────────────────────────────────────────────────
def _pick_pair(doc: dict[str, Any]) -> tuple[bc.Claim, bc.Claim] | None:
    """挑最该问的一对：先找判成矛盾的那对，没有就取最新两条。"""
    claims = bvc.claims_of(doc)
    if len(claims) < 2:
        return None
    by_src = {c.source: c for c in claims}
    for p in (doc.get("data") or {}).get("pairs") or []:
        if p.get("verdict") == bc.CONFLICT and p.get("a") in by_src and p.get("b") in by_src:
            return by_src[p["a"]], by_src[p["b"]]
    return claims[-2], claims[-1]


def _clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def question_text(doc: dict[str, Any], names: set[str] | None, force: bool = False) -> str:
    """发给负责人 / 老板的那一句。force＝这个对象此刻按整体判沾受管制品（bvc.rx_entities·单子里没存商品，光看这句话判不出）→
    各方说法里的价格与数字直接抹，对象名不抹（与 bvc.view 同口径·合并时补：读出口复核 × 推送文字）。"""
    d = doc.get("data") or {}
    pair = _pick_pair(doc)
    kind = str(d.get("kind") or bc.TEXT)
    entity, fl = str(d.get("entity_label") or ""), str(d.get("field_label") or "")
    if pair is None:
        return ""
    a, b = pair
    va, vb = (bvc.show_value(c, kind) for c in (a, b))
    va, vb = (bvc.neutral(v) if c.tainted or bvc.is_external(c.source) else v for v, c in ((va, a), (vb, b)))
    if force:      # 钱类（或拿不准）数字全抹；肯定不是钱的（交货日期 / 数量 / 状态）只抹价格写法（bvc.numbers_plain）
        va, vb = bvc.guard([va, vb], names, force=True, bare=not bvc.numbers_plain(d))
    head = "对不上" if d.get("verdict") == bc.CONFLICT else "可能对不上（系统拿不准）"
    more = len(bvc.claims_of(doc)) - 2
    text = (f"「{_clip(entity, 40)}」的{fl}{head}：{bvc.source_label(a.source)}（{bc.fmt_day(a.as_of)}）说「{_clip(va, 60)}」，"
            f"{bvc.source_label(b.source)}（{bc.fmt_day(b.as_of)}）说「{_clip(vb, 60)}」"
            + (f"，另有 {more} 个来源" if more > 0 else "") + "。现在是什么情况？")
    if d.get("risk") == "high":
        text += "这件事涉及钱、合同或对外承诺，要老板或经理确认，AI 不会自己改。"
    text += "请到 Lucia「业务全景 → 信息不一致」里点一下以哪个为准，或写下实际情况。"
    return bvc.guard([text], names)[0]


def _conflict_step(doc: dict[str, Any]) -> dict[str, Any] | None:
    """状态冲突落在流程哪一步（取各说法里提到的、最靠前的「没做完」那一步；没有就最靠后的「做完了」）。"""
    flow = bf.flow_map()
    st = bf.steps(flow)
    marks: set[tuple[int, bool]] = set()
    for c in bvc.claims_of(doc):
        marks |= bf.parse_status(bc._text(c.value), flow) or set()
    nots = sorted(i for i, dn in marks if not dn)
    dones = sorted(i for i, dn in marks if dn)
    idx = nots[0] if nots else (dones[-1] if dones else -1)
    return st[idx] if 0 <= idx < len(st) else None


def voucher_for(doc: dict[str, Any]) -> str:
    d = doc.get("data") or {}
    kind = str(d.get("kind") or "")
    if kind == bc.STATUS:
        step = _conflict_step(doc)
        if step and step.get("voucher"):
            return str(step["voucher"])
    return _VOUCHER_BY_KIND.get(kind, "能证明实际情况的单据或记录")


def todo_text(doc: dict[str, Any], names: set[str] | None, force: bool = False) -> str:
    d = doc.get("data") or {}
    why = _clip(str(d.get('reason') or '各来源说法不一致'), 40)
    if force:      # 同 question_text：对象此刻沾受管制品 → 原因里的价格与数字直接抹（肯定不是钱的单子只抹价格写法）
        why = bvc.guard([why], names, force=True, bare=not bvc.numbers_plain(d))[0]
    t = f"补凭证：「{_clip(str(d.get('entity_label') or ''), 40)}」的{d.get('field_label') or ''}——{voucher_for(doc)}" \
        f"（{why}）"
    return bvc.guard([t], names)[0]


def customer_draft(doc: dict[str, Any]) -> str:
    """请客户确认的固定模板（只问情况，不带我们内部记录里的任何数字 / 价格）。"""
    d = doc.get("data") or {}
    entity = _clip(str(d.get("entity_label") or ""), 40)
    if d.get("kind") == bc.STATUS:
        step = _conflict_step(doc)
        sname = str((step or {}).get("name") or "进展")
        return (f"您好，关于「{entity}」，想跟您确认一下{sname}的情况：目前是否已经完成{sname}？"
                "如果还有需要我们处理的地方，请直接告诉我们，谢谢。")
    return f"您好，关于「{entity}」，想跟您确认一下{d.get('field_label') or ''}，方便的时候回复一下，谢谢。"


# ── 新发现 / 自动消除 ───────────────────────────────────────────────────────────
BLOCKED_RETRY = timedelta(hours=1)      # 被紧急锁定 / 熔断拦下的「问负责人」多久后再试一次
NO_TARGET_TRIES = 24                    # 一个人都没找到（连老板都查不到）时最多再试这么多次（每次隔 BLOCKED_RETRY）


def _note_once(d: dict[str, Any], what: str) -> None:
    """记一句处理记录；和上一句一样就不重复记（被拦着反复重试时不刷屏）。"""
    h = d.get("history") or []
    if h and str((h[-1] or {}).get("what") or "") == what[:60]:
        return
    bvc._history(d, what)


async def on_conflict(eid: Any, doc: dict[str, Any]) -> dict[str, Any]:
    """新的（或刚升级成重要的）不一致：重要的才找人（低风险问负责人 + 待办；高风险再告诉老板）；一般的只记进周报。"""
    from poc_pharma.shared import biz_store
    d = dict(doc.get("data") or {})
    if d.get("level") != "important":
        return {"acted": False, "why": "normal"}
    # 紧急锁定 / 这一类暂停或到上限时发现的，原来只记一句、之后永远不补问——现在排上下一次（BLOCKED_RETRY 之后由 remind_due
    # 再试·与「当天次数到上限」同一个出口），恢复 / 解锁后自己补问。顺序改成先问熔断、再占当天名额：暂停期间的反复重试不耗
    # 名额。同一句处理记录不重复记。
    if await _locked(eid):
        _note_once(d, "紧急锁定中，暂不打扰人")
        await biz_store.store().update(bvc.KIND, eid, doc["id"], {"data": d, "due_at": _now() + BLOCKED_RETRY})
        return {"acted": False, "why": "lockdown"}
    ok, why = await gov_begin(eid, "ask_owner")
    if not ok:
        _note_once(d, f"没有自动去问：{why}")
        await biz_store.store().update(bvc.KIND, eid, doc["id"], {"data": d, "due_at": _now() + BLOCKED_RETRY})
        return {"acted": False, "why": "governance", "reason": why}
    # **先找到人、再占当天名额**。原来名额先占、人后找——一个人都找不到（查老板那一下库出错）时名额白占，而且照样写「已问」
    # 时间、不排下一次，这条之后永远不会再问。现在：找不到人 → 不占名额、不记「已问」，隔一会儿再试（最多NO_TARGET_TRIES 次
    # ·不无限空转）。负责人按**此刻**的取（bvc.live_owner）：补问时原来用的是落库那一刻的负责人。
    owner = await bvc.live_owner(eid, doc)
    owners = await _active(eid, {int(owner)}) if owner else set()
    if owners and bvc.money_only(doc):
        owners = await _biz_people(eid, owners)      # 牵涉钱 = 经营数据：负责人不是老板 / 经理就只问老板
    targets: list[int] = sorted(owners)
    if d.get("risk") == "high" or not targets:
        for b in await _bosses(eid):
            if b not in targets:
                targets.append(b)
    if not targets:
        tries = int(d.get("no_target_tries") or 0) + 1
        d["no_target_tries"] = tries
        again = tries < NO_TARGET_TRIES
        _note_once(d, "没找到可以问的人，稍后再试" if again else "没找到负责人，先记下")
        retry_at = (_now() + BLOCKED_RETRY) if again else None
        await biz_store.store().update(bvc.KIND, eid, doc["id"], {"data": d, "due_at": retry_at})
        return {"acted": False, "why": "no_target"}
    if not await _quota_ok(eid):
        _note_once(d, "今天自动提醒次数到上限了，明天再问")
        await biz_store.store().update(bvc.KIND, eid, doc["id"], {"data": d,
                                                                   "due_at": _now() + timedelta(hours=12)})
        return {"acted": False, "why": "quota"}
    names = await bvc.names_now()
    rx = bool(await bvc.rx_entities(eid, [doc]))      # 对象此刻沾不沾受管制品（出错从严）——推送与待办文字同样按它抹
    text = question_text(doc, names, rx)
    sent: list[int] = []
    for uid in targets:
        if text and await _push(eid, uid, text):
            sent.append(uid)
    todo_uid = targets[0] if targets else None
    if todo_uid and not d.get("todo_id") and (await gov_begin(eid, "create_todo"))[0]:
        try:
            d["todo_id"] = await biz_store.store().insert(
                TODO, eid, {"text": todo_text(doc, names, rx), "customer": _clip(str(d.get("entity_label") or ""), 80),
                            "due": "", "source": "bizview", "conflict_id": int(doc["id"])},
                status="open", owner_uid=int(todo_uid), ref=f"bvc{int(doc['id'])}", due_at=_now() + timedelta(days=2))
        except Exception:  # noqa: BLE001
            pass
    if d.get("customer_ok") and _ask_customer_on(eid) and (await gov_begin(eid, "ask_customer"))[0]:
        draft = customer_draft(doc)
        if await _outbound_ok(draft):
            d["customer_draft"] = draft
            bvc._history(d, "已备好请客户确认的草稿（由负责人经现有渠道发出）")
    d["asked_at"] = _now().isoformat()
    d["asked_uids"] = targets
    d.pop("no_target_tries", None)
    bvc._history(d, f"已问{len(targets)}位负责人")
    patch: dict[str, Any] = {"status": "asked", "data": d,
                             "due_at": _now() + timedelta(hours=_int_env("BIZVIEW_ASK_REMIND_H", 48))}
    if (int(owner) if owner else None) != (int(doc["owner_uid"]) if doc.get("owner_uid") else None):
        patch["owner_uid"] = int(owner) if owner else None      # 负责人换过了：单据上的跟着写回
    await biz_store.store().update(bvc.KIND, eid, doc["id"], patch)
    bvc._audit("bizview_conflict_asked", eid=eid, id=doc["id"], risk=d.get("risk"), people=len(targets),
               delivered=len(sent))
    if targets:
        await gov_log(eid, "ask_owner", owner_uid=int(targets[0]), ok=bool(sent),
                      summary=f"「{_clip(str(d.get('entity_label') or ''), 40)}」的{d.get('field_label') or '信息'}对不上，"
                              f"问了 {len(targets)} 位负责人（送达 {len(sent)} 位）",
                      why="两个来源的说法不一致，需要负责人说明实际情况",
                      basis="平台规则：重要的信息不一致先问负责人，牵涉钱 / 合同 / 承诺再告诉老板")
    return {"acted": True, "targets": targets, "delivered": sent}


def _ask_customer_on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(eid, ASK_FLAG))
    except Exception:  # noqa: BLE001
        return False


async def _outbound_ok(text: str) -> bool:
    try:
        from poc_pharma.shared import compute_guard
        return bool(await compute_guard.outbound_ok(text))
    except Exception:  # noqa: BLE001
        return False


async def _close_todo(eid: Any, d: dict[str, Any]) -> None:
    tid = d.get("todo_id")
    if not tid:
        return
    try:
        from poc_pharma.shared import biz_store
        await biz_store.store().update(TODO, eid, int(tid), {"status": "done", "due_at": None})
    except Exception:  # noqa: BLE001
        pass


async def on_gone(eid: Any, doc: dict[str, Any]) -> None:
    """数据自己对上了：问过的人告诉一声不用管了；待办关掉。"""
    d = doc.get("data") or {}
    await _close_todo(eid, d)
    uids = await _still_asked(eid, doc)
    if not uids:
        return
    names = await bvc.names_now()
    text = bvc.guard([f"「{_clip(str(d.get('entity_label') or ''), 40)}」的{d.get('field_label') or ''}已经对上了，不用再处理。"],
                     names)[0]
    for uid in sorted(uids):
        await _push(eid, uid, text)


async def _still_asked(eid: Any, doc: dict[str, Any]) -> set[int]:
    """当初问过的人里**此刻**还该收到这张单据消息的：老板 / 经理照旧；员工只有此刻仍是这个对象的负责人才算——客户换了负责人，
    旧负责人不再收到带各方说法的提醒。都要在职。查不到 → 空集。"""
    d = doc.get("data") or {}
    act = await _active(eid, {int(u) for u in (d.get("asked_uids") or []) if isinstance(u, int)})
    if not act:
        return set()
    biz = await _biz_people(eid, act)
    rest = act - biz
    if rest:
        now = await bvc.live_owner(eid, doc)
        rest = {u for u in rest if now is not None and u == int(now)}
    return biz | rest


# ── 负责人回复 → 提议（确认卡）→ 确认 ──────────────────────────────────────────────
def _clean_text(s: Any, n: int) -> str:
    t = unicodedata.normalize("NFKC", str(s or ""))
    t = re.sub(r"[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁠-⁤﻿]", "", t)
    return re.sub(r"\s+", " ", t).strip()[:n]


def parse_value(kind: str, raw: str) -> Any:
    """人写的「实际是…」按字段类型认：金额 / 数量要数、日期要日期、状态要认得出流程步骤。认不出抛 ConflictError。"""
    s = bvc.neutral(_clean_text(raw, VALUE_MAX))
    if not s:
        raise bvc.ConflictError("bad_value", MSG["bad_value"])
    probe = bc.Claim(source="human", value=s, as_of=time.time())
    if kind in (bc.MONEY, bc.PRICE):
        v, _m = bc.money_of(probe)
        if v is None:
            raise bvc.ConflictError("bad_number", MSG["bad_number"])
        return s
    if kind == bc.QTY:
        if bc.qty_of(probe)[0] is None:
            raise bvc.ConflictError("bad_number", MSG["bad_number"])
        return s
    if kind == bc.DATE:
        dd = bc.date_of(probe)
        if dd is None:
            raise bvc.ConflictError("bad_date", MSG["bad_date"])
        return dd.isoformat()
    if kind == bc.STATUS and bf.parse_status(s) is None:
        raise bvc.ConflictError("bad_status", MSG["bad_status"])
    return s


async def _live_doc(user: dict[str, Any], cid: int) -> dict[str, Any]:
    doc = (await bvc.as_of_now(user, [await bvc._doc(user.get("enterprise_id"), cid)]))[0]   # 员工：负责人按此刻的
    if not bvc.can_see(user, doc):
        raise bvc.ConflictError("not_found")
    if doc.get("status") not in bvc.LIVE:
        raise bvc.ConflictError("not_live", MSG["not_live"])
    return doc


async def propose(user: dict[str, Any], cid: int, *, choice: str, source: str = "", value: str = "",
                  note: str = "") -> dict[str, Any]:
    """负责人（或老板 / 经理）的回复 → 一张确认卡（还没生效）。高风险由员工提的 → 同时请老板确认。"""
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    doc = await _live_doc(user, cid)
    d = dict(doc.get("data") or {})
    kind = str(d.get("kind") or bc.TEXT)
    names = await bvc.names_now()
    note_c = bvc.neutral(_clean_text(note, NOTE_MAX))
    claims = bvc.claims_of(doc)
    entity, fl = _clip(str(d.get("entity_label") or ""), 40), str(d.get("field_label") or "")
    if choice == "source":
        c = next((x for x in claims if x.source == source), None)
        if c is None:
            raise bvc.ConflictError("bad_source", MSG["bad_source"])
        val: Any = c.value
        shown = bvc.show_value(c, kind)
        lines = [f"以「{bvc.source_label(c.source)}」的说法为准：{_clip(shown, 80)}"]
    elif choice == "value":
        val = parse_value(kind, value)
        shown = str(val)
        lines = [f"实际情况：{_clip(shown, 80)}"]
    elif choice == "dismiss":
        val, shown = None, ""
        lines = ["这几种说法不是一回事（或不用处理），这条结案、什么都不改"]
    else:
        raise bvc.ConflictError("bad_choice", MSG["bad_choice"])
    if choice != "dismiss":
        lines.append(f"确认后记一条「人工确认」：{entity}的{fl}以这个为准（各系统里的原始记录不会被改动）")
    if note_c:
        lines.append(f"说明：{_clip(note_c, 120)}")
    me = int(user.get("user_id") or 0)
    escalated = not bvc.can_confirm(user, doc)
    if escalated:
        lines.append(MSG["high_needs"])
    card = {"id": secrets.token_urlsafe(12), "by_uid": me, "choice": choice, "source": source if choice == "source" else "",
            "value": val, "value_shown": shown[:VALUE_MAX], "note": note_c, "title": f"{entity}的{fl}",
            "lines": lines, "needs": "boss_manager" if escalated else "",
            "created": time.time(), "expires": time.time() + (CARD_TTL_ESCALATED if escalated else CARD_TTL)}
    d["card"] = card
    bvc._history(d, "负责人回复了处理意见，等确认" if escalated else "提出了处理意见，等确认", me)
    if not await biz_store.store().update(bvc.KIND, eid, doc["id"], {"data": d}, expect_status=doc.get("status")):
        raise bvc.ConflictError("not_live", MSG["not_live"])
    rx_ents = await bvc.rx_entities(eid, [doc])      # 对象此刻沾不沾受管制品（出错从严）
    if escalated:
        who = str(user.get("name") or user.get("account") or "负责人")[:20]
        first = _clip(lines[0], 60)
        if rx_ents:     # 这一句原来只按句子自己判（合并时补的 on_conflict / remind_due 漏了这一处）
            first = bvc.guard([first], names, force=True, bare=not bvc.numbers_plain(d))[0]     # 回复里夹的价格 / 数字同样直接抹
        txt = bvc.guard([f"{who}回复了「{entity}」的{fl}怎么处理（{first}），涉及钱、合同或对外承诺，"
                         "请到 Lucia「业务全景 → 信息不一致」里确认。"], names)[0]
        for b in await _bosses(eid):
            await _push(eid, b, txt)
    doc["data"] = d
    return bvc.view(doc, names, user, rx_ents)


async def cancel(user: dict[str, Any], cid: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await _live_doc(user, cid)
    d = dict(doc.get("data") or {})
    card = d.get("card") or {}
    if card and (int(card.get("by_uid") or -1) == int(user.get("user_id") or -2) or bvc.can_confirm(user, doc)):
        d["card"] = None
        bvc._history(d, "撤回了处理意见", int(user.get("user_id") or 0))
        await biz_store.store().update(bvc.KIND, user.get("enterprise_id"), doc["id"], {"data": d})
        doc["data"] = d
    return bvc.view(doc, await bvc.names_now(), user, await bvc.rx_entities(user.get("enterprise_id"), [doc]))


async def confirm(user: dict[str, Any], cid: int, card_id: str) -> dict[str, Any]:
    """有权的人点「确认」：写一条 human 断言（或结案不改）→ 结案 → 关待办 → 记来源对错（C2-5）。只执行一次。"""
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    doc = await _live_doc(user, cid)
    d = dict(doc.get("data") or {})
    card = d.get("card") or {}
    if not card or card.get("id") != card_id or float(card.get("expires") or 0) < time.time():
        raise bvc.ConflictError("card_gone", MSG["card_gone"])
    if not bvc.can_confirm(user, doc):
        raise bvc.ConflictError("forbidden")
    me = int(user.get("user_id") or 0)
    status = "dismissed"
    aid: int | None = None
    if card.get("choice") != "dismiss":
        m = bvc.bv()
        if m is None:
            raise bvc.ConflictError("off")
        ekind = str(d.get("entity_kind") or "")
        if not ekind:      # 旧单据没记上对象类型（F2 之前接真业务全景时取不到）→ 现查一次；还查不到才按原来的「项目」
            ekind = bvc.entity_info(int(d.get("entity_id") or 0),
                                    await bvc._state(int(eid or 0), int(d.get("entity_id") or 0)), [])["kind"] or "project"
        try:
            aid = await m.record_assertion(
                int(eid or 0), source="human", source_ref=f"bvc:{int(doc['id'])}", entity_kind=ekind,
                entity_key={"entity_id": int(d.get("entity_id") or 0)}, field=str(d.get("field") or ""),
                value=card.get("value"), as_of=time.time(),
                evidence={"conflict_id": int(doc["id"]), "chosen_source": card.get("source") or "",
                          "note": card.get("note") or "", "proposed_by": card.get("by_uid"), "confirmed_by": me},
                confidence=1.0, tainted=False, by_uid=me)
        except Exception:  # noqa: BLE001
            aid = None
        if aid is None:
            raise bvc.ConflictError("record_failed", MSG["record_failed"])
        status = "resolved"
    d["resolution"] = {"by_uid": me, "proposed_by": card.get("by_uid"), "at": _now().isoformat(),
                       "choice": card.get("choice"), "source": card.get("source") or "", "value": card.get("value"),
                       "value_shown": card.get("value_shown") or "", "note": card.get("note") or "", "assertion_id": aid}
    d["card"] = None
    bvc._history(d, "已确认，以这个为准" if status == "resolved" else "已确认：不是一回事，结案", me)
    if not await biz_store.store().update(bvc.KIND, eid, doc["id"], {"status": status, "data": d, "due_at": None},
                                          expect_status=doc.get("status"), expect_data={"fp": d.get("fp")}):
        raise bvc.ConflictError("not_live", MSG["not_live"])
    await _close_todo(eid, d)
    doc.update(status=status, data=d)
    if status == "resolved":
        try:
            from poc_pharma.shared import bizview_trust
            await bizview_trust.record_outcome(int(eid or 0), doc, d["resolution"])
        except Exception as exc:  # noqa: BLE001
            print(f"[信息不一致] 来源对错没记上: {type(exc).__name__}")
    proposer = card.get("by_uid")
    if proposer and int(proposer) != me:
        names = await bvc.names_now()
        txt = bvc.guard([f"你对「{_clip(str(d.get('entity_label') or ''), 40)}」的{d.get('field_label') or ''}的处理意见已确认。"],
                        names)[0]
        await _push(eid, int(proposer), txt)
    bvc._audit("bizview_conflict_confirmed", eid=eid, id=doc["id"], uid=me, choice=card.get("choice"),
               risk=d.get("risk"), recorded=bool(aid))
    fresh = (await bvc.as_of_now(user, [await bvc._doc(eid, int(doc["id"]))]))[0]
    return bvc.view(fresh, await bvc.names_now(), user, await bvc.rx_entities(eid, [doc]))


async def dismiss(user: dict[str, Any], cid: int, note: str = "") -> dict[str, Any]:
    """「不是一回事 / 不用处理」一键结案（不写任何断言）：负责人（低风险）/ 老板 / 经理。"""
    doc = await _live_doc(user, cid)
    if not bvc.can_confirm(user, doc):
        raise bvc.ConflictError("forbidden")
    await propose(user, cid, choice="dismiss", note=note)
    d = (await bvc._doc(user.get("enterprise_id"), cid)).get("data") or {}
    return await confirm(user, cid, str((d.get("card") or {}).get("id") or ""))


# ── 后台：提醒 / 周报 / 可信度建议 ─────────────────────────────────────────────────
async def remind_due() -> int:
    """问过、到点还没处理的：再提醒一次（只一次）。"""
    from poc_pharma.shared import biz_store
    n = 0
    for doc in await biz_store.store().due(bvc.KIND, _now(), status=("asked", "open"), limit=200):
        eid = doc.get("enterprise_id")
        d = dict(doc.get("data") or {})
        if doc.get("status") == "open" and not d.get("asked_at"):        # 上次因额度 / 锁定没问成 → 再试一次
            if bvc.enabled(eid):
                res = await bvc.in_enterprise(int(eid), on_conflict, eid, doc)
                if isinstance(res, dict) and res.get("why") == "normal":     # 已经不算重要了：不用再排
                    await biz_store.store().update(bvc.KIND, eid, doc["id"], {"due_at": None})
            else:
                await biz_store.store().update(bvc.KIND, eid, doc["id"], {"due_at": None})
            continue
        await biz_store.store().update(bvc.KIND, eid, doc["id"], {"due_at": None})
        if d.get("reminded") or not bvc.enabled(eid) or await _locked(eid):
            continue
        names = await bvc.names_now()
        text = question_text(doc, names, bool(await bvc.rx_entities(eid, [doc])))
        if not text:
            continue
        for uid in sorted(await _still_asked(eid, doc)):
            await _push(eid, uid, "提醒：" + text)
        d["reminded"] = True
        bvc._history(d, "又提醒了一次")
        await biz_store.store().update(bvc.KIND, eid, doc["id"], {"data": d})
        n += 1
    return n


def _week_key(now: datetime) -> str:
    y, w, _ = now.isocalendar()
    return f"{y}-W{w:02d}"


async def weekly_digest(now: datetime | None = None) -> int:
    """每周一 9 点后给老板 / 经理一条本周汇总（只有条数·通知中心）；每家企业每周一次。"""
    from poc_pharma.shared import biz_store
    from poc_pharma.shared.clock import tz
    loc = (now or _now()).astimezone(tz())
    if loc.weekday() != 0 or loc.hour < 9:
        return 0
    wk = _week_key(loc)
    n = 0
    for eid in await biz_store.store().enterprises(bvc.KIND):
        if eid is None or not bvc.enabled(eid):
            continue
        if await biz_store.store().list(DIGEST, eid, ref=wk, limit=1):
            continue
        await biz_store.store().insert(DIGEST, eid, {"week": wk}, status="sent", ref=wk)
        dg = await bvc.digest(eid, days=7)
        imp = dg["important"]
        if not imp["total"] and not dg["normal_count"] and not dg["flow_chases"]:
            continue
        text = (f"上周信息不一致汇总：重要 {imp['total']} 条（已处理 {imp['done']}、待处理 {imp['open']}），"
                f"一般 {dg['normal_count']} 条已记录在案，自动追凭证 {dg['flow_chases']} 次。"
                "详情在 Lucia「业务全景 → 信息不一致 → 周报汇总」。")
        try:
            from poc_pharma.shared.secretary_outbox import notify_secretary
            await notify_secretary(text, from_agent=FROM_AGENT, eid=eid, audience="all")
            n += 1
        except Exception:  # noqa: BLE001
            pass
    return n


async def sweep() -> None:
    """main 后台每一轮：提醒到点的 / 周报 / 可信度建议（C2-5）。各自吞错。"""
    for fn in (remind_due, weekly_digest):
        try:
            await fn()
        except Exception as exc:  # noqa: BLE001
            print(f"[信息不一致] {fn.__name__} 跳过: {type(exc).__name__}")
    try:
        from poc_pharma.shared import bizview_trust
        await bizview_trust.sweep()
    except Exception as exc:  # noqa: BLE001
        print(f"[信息不一致] 可信度建议跳过: {type(exc).__name__}")
