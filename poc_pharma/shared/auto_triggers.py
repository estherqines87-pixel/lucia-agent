"""条件触发自动做事：比如「客户 30 天没下单」「库存低于安全线」「客户很久没联系」→ 让对应同事处理。

一条规则 = 条件（固定几种·确定性查库·不调模型）+ 动作（固定两种）：
  · 条件 `customer_no_order_days`（最近一次下单超过 N 天）/ `inventory_below`（在售产品库存低于 N·可限品类）/
    `customer_no_contact_days`（最近一次联系超过 N 天·从没联系过的不算）；只取名字与天数 / 库存数——**不带任何价格**；
  · 动作 `notify`（通知中心点名告诉设规则的人：命中了哪些）/ `ask_agent`（以设规则的人的身份把命中清单 + 他写的交代
    交给 Iris / Atlas / Aria 办，同事的回复再推给他）。
**不绕过任何闸**：ask_agent 走同事的 /ask 原路——权限按设规则的人判（他的角色 / 能力勾选）、风控与审批照旧建单等批、
价格红线照旧；这一轮登记成「界面显示不了确认卡」，所以要确认卡的操作同事只会说明、不会执行；无人值守，写程序算数不会起。
积分按设规则的人所在企业扣（会话号 dash:{企业}:{人}:sys:trg{规则号}·系统会话：不进对话中枢记录、习惯不学、自动记忆不记、
用量按后台记）；积分用尽 / 低水位让路时这轮不派；Argus 紧急锁定期间整条暂停。
节流：每条规则至少隔 `check_hours`（默认 6 小时）查一次；同一个客户 / 产品 `cooldown_days`（默认 7 天）内只处理一次；
每家企业每天最多派 AUTO_TRIGGER_DAILY_CAP（默认 20）次同事。
设规则的人停用 / 删号 → 规则自动暂停。只老板和经理能建规则（命中清单含全公司客户名）。
总开关 FF_AUTO_TRIGGERS（企业级·出厂开：没人建规则就什么都不发生）。
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import UTC, datetime, timedelta
from typing import Any

FLAG = "FF_AUTO_TRIGGERS"
KIND = "trigger"
MAX_RULES = 30
MAX_HITS = 20
CONDITIONS: dict[str, dict[str, Any]] = {
    "customer_no_order_days": {"name": "客户多少天没下单", "param": "days", "default": 30, "min": 1, "max": 365},
    "inventory_below": {"name": "库存低于安全线", "param": "threshold", "default": 50, "min": 0, "max": 1_000_000},
    "customer_no_contact_days": {"name": "客户多少天没联系", "param": "days", "default": 30, "min": 1, "max": 365},
}
ACTIONS = {"notify": "通知我", "ask_agent": "交给同事处理"}
AGENTS = {"client": "Iris", "cockpit": "Atlas", "sales": "Aria"}

MSG = {
    "off": "条件触发功能已关闭（老板可在「助手与自动化」页打开）",
    "not_found": "没有这条规则",
    "too_many": "每家公司最多 30 条触发规则",
    "bad_cond": "条件不对",
    "bad_action": "动作不对",
    "name": "请给规则起个名字（最多 30 个字）",
    "instr": "交给同事时请写一句要他做什么（最多 500 个字）",
    "role": "只有老板和经理能设触发规则",
}


class TriggerError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def normalize(body: dict[str, Any]) -> dict[str, Any]:
    name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:30]
    if not name:
        raise TriggerError(MSG["name"])
    ctype = str(body.get("condition") or "")
    if ctype not in CONDITIONS:
        raise TriggerError(MSG["bad_cond"])
    spec = CONDITIONS[ctype]
    try:
        val = int(body.get(spec["param"], spec["default"]))
    except (TypeError, ValueError):
        val = int(spec["default"])
    val = max(spec["min"], min(spec["max"], val))
    atype = str(body.get("action") or "notify")
    if atype not in ACTIONS:
        raise TriggerError(MSG["bad_action"])
    agent = str(body.get("agent") or "client")
    instr = str(body.get("instruction") or "").strip()
    if atype == "ask_agent":
        if agent not in AGENTS:
            raise TriggerError(MSG["bad_action"])
        if not instr or len(instr) > 500:
            raise TriggerError(MSG["instr"])
    return {"name": name, "condition": ctype, spec["param"]: val,
            "category": str(body.get("category") or "").strip()[:50] if ctype == "inventory_below" else "",
            "vip_only": bool(body.get("vip_only")) and ctype != "inventory_below",
            "action": atype, "agent": agent if atype == "ask_agent" else "", "instruction": instr[:500],
            "check_hours": _clampi(body.get("check_hours"), 6, 1, 168),
            "cooldown_days": _clampi(body.get("cooldown_days"), 7, 1, 90)}


def _clampi(v: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


# ── 条件：确定性查库（只取名字与天数 / 库存·不带价格）────────────────────────────────
async def evaluate(eid: Any, rule: dict[str, Any]) -> list[dict[str, Any]]:
    """→ [{"key": 唯一键, "label": 人话一行}]（最多 MAX_HITS 条）。查不到 / 出错 → []。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import tenant
    ctype = rule.get("condition")
    params: list[Any] = []
    try:
        async with db_client.get_connection() as conn:
            if ctype == "customer_no_order_days":
                params.append(int(rule.get("days") or 30))
                vip = " AND c.is_vip" if rule.get("vip_only") else ""
                t1 = tenant.tenant_and(eid, params, "c.")
                rows = await conn.fetch(
                    "SELECT c.customer_id, c.customer_name, MAX(o.order_date) AS last_at FROM customers c "
                    f"JOIN orders o ON o.customer_id = c.customer_id WHERE TRUE{vip}{t1} "
                    "GROUP BY c.customer_id, c.customer_name "
                    "HAVING MAX(o.order_date) < now() - make_interval(days => $1) "
                    f"ORDER BY MAX(o.order_date) LIMIT {MAX_HITS}", *params)
                return [{"key": f"c:{r['customer_id']}",
                         "label": f"{r['customer_name']}（{_days(r['last_at'])} 天没下单）"} for r in rows]
            if ctype == "customer_no_contact_days":
                params.append(int(rule.get("days") or 30))
                vip = " AND c.is_vip" if rule.get("vip_only") else ""
                t1 = tenant.tenant_and(eid, params, "c.")
                rows = await conn.fetch(
                    "SELECT c.customer_id, c.customer_name, c.last_contact_at FROM customers c "
                    f"WHERE c.last_contact_at IS NOT NULL AND c.last_contact_at < now() - make_interval(days => $1){vip}{t1} "
                    f"ORDER BY c.last_contact_at LIMIT {MAX_HITS}", *params)
                return [{"key": f"c:{r['customer_id']}",
                         "label": f"{r['customer_name']}（{_days(r['last_contact_at'])} 天没联系）"} for r in rows]
            if ctype == "inventory_below":
                params.append(int(rule.get("threshold") or 0))
                cat = ""
                if rule.get("category"):
                    params.append(str(rule["category"]))
                    cat = f" AND p.category = ${len(params)}"
                t1 = tenant.tenant_and(eid, params, "p.")
                rows = await conn.fetch(
                    "SELECT p.product_id, p.product_name, p.stock FROM products p "
                    f"WHERE COALESCE(p.status, 'on_sale') = 'on_sale' AND COALESCE(p.stock, 0) < $1{cat}{t1} "
                    f"ORDER BY p.stock LIMIT {MAX_HITS}", *params)
                return [{"key": f"p:{r['product_id']}", "label": f"{r['product_name']}（库存 {int(r['stock'] or 0)}）"}
                        for r in rows]
    except Exception as exc:  # noqa: BLE001
        print(f"[条件触发] 查库失败: {type(exc).__name__}")
    return []


def _days(ts: Any) -> int:
    if not isinstance(ts, datetime):
        return 0
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return max(0, (_now() - ts).days)


# ── 增删改 ─────────────────────────────────────────────────────────────────────
def _check_role(user: dict[str, Any]) -> None:
    if user.get("role") not in ("boss", "manager"):
        raise TriggerError(MSG["role"])


async def create(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    _check_role(user)
    eid = user.get("enterprise_id")
    spec = normalize(body)
    if len(await biz_store.store().list(KIND, eid, limit=200)) >= MAX_RULES:
        raise TriggerError(MSG["too_many"])
    spec.update({"acted": {}, "last_run_at": "", "last_hits": [], "last_result": ""})
    did = await biz_store.store().insert(KIND, eid, spec, status="active", owner_uid=int(user["user_id"]),
                                         due_at=_now())
    _audit("trigger_created", eid=eid, id=did, cond=spec["condition"], action=spec["action"])
    return view(await biz_store.store().get(KIND, eid, did) or {"id": did, "data": spec})


async def _own(user: dict[str, Any], did: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(KIND, user.get("enterprise_id"), int(did))
    if not doc or (user.get("role") != "boss" and int(doc.get("owner_uid") or -1) != int(user.get("user_id") or -2)):
        raise TriggerError(MSG["not_found"])
    return doc


async def update(user: dict[str, Any], did: int, body: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    _check_role(user)
    doc = await _own(user, did)
    spec = normalize(body)
    keep = {k: doc["data"].get(k) for k in ("acted", "last_run_at", "last_hits", "last_result")}
    await biz_store.store().update(KIND, user.get("enterprise_id"), doc["id"], {"data": {**spec, **keep},
                                                                                 "due_at": _now()})
    return view(await biz_store.store().get(KIND, user.get("enterprise_id"), doc["id"]) or doc)


async def set_status(user: dict[str, Any], did: int, status: str) -> None:
    from poc_pharma.shared import biz_store
    if status not in ("active", "paused"):
        raise TriggerError(MSG["not_found"])
    doc = await _own(user, did)
    await biz_store.store().update(KIND, user.get("enterprise_id"), doc["id"],
                                   {"status": status, "due_at": _now() if status == "active" else None})


async def remove(user: dict[str, Any], did: int) -> None:
    from poc_pharma.shared import biz_store
    doc = await _own(user, did)
    await biz_store.store().delete(KIND, user.get("enterprise_id"), doc["id"])


def view(doc: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    d = doc.get("data") or {}
    out = {k: d.get(k) for k in ("name", "condition", "days", "threshold", "category", "vip_only", "action", "agent",
                                 "instruction", "check_hours", "cooldown_days", "last_run_at", "last_hits", "last_result")}
    out.update({"id": doc["id"], "status": doc.get("status"), "owner_uid": doc.get("owner_uid"),
                "created_at": biz_store.iso(doc.get("created_at"))})
    return out


async def list_for(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    owner = None if user.get("role") == "boss" else int(user.get("user_id") or 0)
    return [view(d) for d in await biz_store.store().list(KIND, user.get("enterprise_id"), owner_uid=owner, limit=200)]


# ── 跑一条规则 ─────────────────────────────────────────────────────────────────
async def _creator(eid: Any, uid: int) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        r = await conn.fetchrow("SELECT user_id, account, name, role, enterprise_id, status, feishu_open_id "
                                "FROM app_users WHERE user_id=$1", int(uid))
    if not r or r["status"] != "active" or r["enterprise_id"] != eid:
        return None
    return {"user_id": int(r["user_id"]), "account": r["account"], "name": r["name"] or "", "role": r["role"],
            "enterprise_id": r["enterprise_id"], "open_id": r["feishu_open_id"] or ""}


def chat_id_for(eid: Any, uid: Any, rule_id: Any) -> str:
    """条件触发派活的会话号：系统会话 `dash:{企业}:{人}:sys:trg{规则}`。

    原来是 `dash:{企业}:{人}:trg{规则}`——正好是对话中枢的严格形状（hub_transcript.HUB_RE），同事每次派活都从老底账补最
    多 200 轮 / 30 万字历史、main 又不写记录不压缩 → 越派越贵；相处习惯 / 自动记忆也把机器拼的交代当人说的话学。带
    `:sys:` 后：不进中枢记录（只有短历史）、习惯不学、自动记忆不记、同事那边的用量按「后台」记（usage_tracker 认这个会
    话号·扣分照旧扣这家企业）。"""
    return f"dash:{int(eid)}:{int(uid)}:sys:trg{int(rule_id)}"


async def _dispatch(user: dict[str, Any], rule_id: int, agent: str, text: str) -> str:
    """以设规则的人的身份交给同事（同事 /ask 原路·权限 / 风控 / 审批 / 价格红线照旧）。返回同事的回复。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.sys_actions_api import note_client_cards
    chat_id = chat_id_for(user["enterprise_id"], user["user_id"], rule_id)
    await note_client_cards(chat_id, False)          # 这一轮显示不了确认卡 → 要确认的操作同事只说明不执行
    res = await d._run_task(d._agent_url(agent), text, str(user.get("open_id") or ""), chat_id, None,
                            str(user["user_id"]))
    return str(res.get("reply") or "")


async def _quota_ok(eid: Any) -> bool:
    """每家企业每天最多派多少次同事（缓存库计数·拿不到计数 → 放行一次但不超过进程内计数）。"""
    cap = _int_env("AUTO_TRIGGER_DAILY_CAP", 20)
    key = f"autotrig:day:{eid}:{_now().strftime('%Y%m%d')}"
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


_LOCAL: dict[str, int] = {}


async def run_rule(doc: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    """跑一条规则：查条件 → 去掉冷却期内处理过的 → 有新命中就做动作 → 记结果、排下一次。"""
    from poc_pharma.shared import biz_store, runtime_flags
    eid, rid, d = doc["enterprise_id"], doc["id"], dict(doc.get("data") or {})
    nxt = _now() + timedelta(hours=int(d.get("check_hours") or 6))
    if not runtime_flags.is_on_for(eid, FLAG):
        await biz_store.store().update(KIND, eid, rid, {"due_at": nxt})
        return {"skipped": "off"}
    if await _locked(eid):
        # Argus 紧急锁定期间不派活、不发通知（手动「立即跑」同样）；一小时后再看，解锁后接着跑
        msg = "紧急锁定中，这一轮暂停（解锁后自动接着跑）"
        await biz_store.store().update(KIND, eid, rid, {"due_at": min(nxt, _now() + timedelta(hours=1)),
                                                        "data": {**d, "last_result": msg}})
        return {"skipped": "lockdown", "result": msg}
    user = await _creator(eid, int(doc.get("owner_uid") or 0)) if doc.get("owner_uid") else None
    if user is None or user.get("role") not in ("boss", "manager"):
        await biz_store.store().update(KIND, eid, rid, {"status": "paused", "due_at": None,
                                                        "data": {**d, "last_result": "设规则的人已停用或不再是老板 / 经理，规则已暂停"}})
        return {"skipped": "owner"}
    hits = await evaluate(eid, d)
    cool = _now() - timedelta(days=int(d.get("cooldown_days") or 7))
    acted = {k: v for k, v in (d.get("acted") or {}).items() if str(v) > cool.isoformat()}
    fresh = [h for h in hits if h["key"] not in acted]
    result = "没有新命中"
    if fresh:
        lines = "\n".join(f"- {h['label']}" for h in fresh)
        if d.get("action") == "ask_agent":
            from poc_pharma import dashboard_api as dapi
            from poc_pharma.shared import bg_quota
            if not await dapi._points_ok(user) or not await bg_quota.background_allowed("auto_trigger"):
                result = "积分不足，这一轮没交给同事"
                fresh = []
            elif not await _quota_ok(eid):
                result = "今天自动派活次数到上限了，明天再处理"
                fresh = []
            else:
                text = (f"【自动触发·{d.get('name')}】{CONDITIONS[d['condition']]['name']}，命中下面这些：\n{lines}\n\n"
                        f"要你做的：{d.get('instruction')}")
                reply = await _dispatch(user, rid, str(d.get("agent") or "client"), text)
                result = f"已交给 {AGENTS.get(str(d.get('agent')), '')}：{reply[:300]}"
                await _notify(eid, user["user_id"], f"自动触发「{d.get('name')}」命中 {len(fresh)} 条，"
                                                    f"已交给 {AGENTS.get(str(d.get('agent')), '')}。回复：{reply[:300]}")
        else:
            await _notify(eid, user["user_id"], f"自动触发「{d.get('name')}」命中 {len(fresh)} 条：\n{lines}")
            result = f"已通知（{len(fresh)} 条）"
        for h in fresh:
            acted[h["key"]] = _now().isoformat()
    if len(acted) > 500:
        acted = dict(sorted(acted.items(), key=lambda kv: kv[1])[-500:])
    d.update({"acted": acted, "last_run_at": _now().isoformat(), "last_hits": [h["label"] for h in hits][:MAX_HITS],
              "last_result": result})
    await biz_store.store().update(KIND, eid, rid, {"data": d, "due_at": nxt})
    _audit("trigger_run", eid=eid, id=rid, hits=len(hits), fresh=len(fresh), forced=force)
    return {"hits": len(hits), "fresh": len(fresh), "result": result}


async def run_now(user: dict[str, Any], did: int) -> dict[str, Any]:
    doc = await _own(user, did)
    return await run_rule(doc, force=True)


async def _locked(eid: Any) -> bool:
    """这家企业正在紧急锁定吗（Argus·lockdown）。判不了 → False（照常跑·与其它后台动作同口径）。"""
    try:
        from poc_pharma.shared import lockdown
        return bool(await lockdown.is_locked(eid))
    except Exception:  # noqa: BLE001
        return False


async def run_due() -> int:
    # 紧急锁定按每条规则所属企业在 run_rule 里判（不用 lockdown.background_paused：那个只看本机归属企业，
    # 中央托管时会把别家企业的规则也一起停掉；单租户两者等价）
    from poc_pharma.shared import biz_store
    n = 0
    for doc in await biz_store.store().due(KIND, _now(), status=("active",), limit=100):
        try:
            await run_rule(doc)
            n += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[条件触发] 规则 {doc.get('id')} 这轮跳过: {type(exc).__name__}")
    return n


async def loop() -> None:
    """main 后台：每 15 分钟看一次到点的规则。AUTO_TRIGGER_LOOP_SEC=0 关。"""
    every = _int_env("AUTO_TRIGGER_LOOP_SEC", 900)
    if every <= 0:
        return
    while True:
        await asyncio.sleep(every)
        try:
            await run_due()
        except Exception as exc:  # noqa: BLE001
            print(f"[条件触发] 一轮跳过: {type(exc).__name__}")


async def _notify(eid: Any, uid: int, text: str) -> None:
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(text, from_agent="cockpit", eid=eid, to_uid=int(uid))
    except Exception:  # noqa: BLE001
        pass


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass
