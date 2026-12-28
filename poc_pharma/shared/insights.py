"""ERP 之上的经营增值（C8）·编排：经营异常提醒（C8-1）的检测 → 记录 → 讲清楚 → 通知 / 周报，以及四栏总览。

  · **判定确定性**：五类异常、补货、账龄、比价全在 `insights_core` 用公式算（不调模型）；阈值平台定范围、企业在范围里调；
  · **AI 只负责讲清楚**：命中后由 Atlas 写一段人话解释 + 建议下一步（`biz_llm`·按积分扣·积分明细「经营提醒解读」）——
    AI 写的话里出现了事实里没有的数字，或碰到受管制品名 + 数字，就不用它、换成固定话术（绝不让 AI 编数）；
  · **只提建议**：不替人下采购单、不改任何价格 / 金额、不往任何会计软件写；
  · **按影响分级·不刷屏**：同一件事 `cooldown_days` 内只提醒一次；每轮最多推 `INSIGHT_NOTIFY_PER_RUN`（默认 5）条，其余进每周汇总；
    每家企业每天最多请 AI 讲 `INSIGHT_EXPLAIN_DAILY_CAP`（默认 10）条，超了用固定话术。
  · 复用条件触发的口径：每家企业至少隔 `check_hours` 查一次；Argus 紧急锁定期间整轮暂停；积分不够 / 低水位让路时只用固定话术；
    调模型按「后台」记（usage_tracker.mark_background·扣分照旧扣这家企业）。
  · 通知只点名给本企业的老板与经理（通知中心·`to_uid`）——不进企业微信群机器人这类别人也可能看到的渠道。
总开关 FF_BIZ_INSIGHTS（企业级·出厂开：没有数据时什么都不发生）。
自动发催收邮件 FF_DUNNING_AUTO_SEND（企业级·出厂开·D3-2）：保险在 shared/insights_dunning 模块说明 ①~⑤。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

from poc_pharma.shared import byline
from poc_pharma.shared import insights_core as core
from poc_pharma.shared import insights_data as data_mod
from poc_pharma.shared.content_pack import text as content_text

FLAG = "FF_BIZ_INSIGHTS"
AUTO_SEND_FLAG = "FF_DUNNING_AUTO_SEND"
ALERT_KIND = "insight"
CFG_KIND = "insight_cfg"
RUN_KIND = "insight_run"
AGENT = "insights"           # 积分明细用途代号（usage_tracker._NOTE_AGENT_CN「经营提醒解读」）
OPEN, DONE, DISMISSED, RESOLVED = "open", "done", "dismissed", "resolved"

MSG = {
    "off": "经营提醒已关闭（老板可在「员工与权限」的开关里打开）",
    "not_found": "没有这条提醒",
    "bad_status": "状态不对",
    "boss_cfg": "只有老板和经理能改提醒的阈值",
}

NEXT_STEP: dict[str, str] = {
    "margin": "核对最近的进价和让价：看看是采购成本涨了，还是给客户的折扣变多了；需要的话让 Atlas 拆开看是哪些品拖累了毛利。",
    "silent": "让负责这个客户的销售问一句近况（是不是换了供应商、库存还够不够），必要时安排一次回访。",
    "pay_slow": "看一下这几笔回款的账期约定，已经逾期的到「应收」栏起草一条礼貌的提醒；整体都变慢的话，考虑收紧新单的账期。",
    "sku_spike": "看看库存够不够、是不是有大客户集中下单，必要时提前补货（「补货」栏有建议量）。",
    "sku_drop": "看看是不是缺货、改了价或者竞品在促销，问一下平时买这个品最多的客户。",
    "returns": "按退货原因拆一下（质量问题、发错货、客户取消），先从退货最多的几个品查起。",
    "restock": "到「补货」栏核对建议量和最晚下单日期，确认后由采购去下单（系统不会自己下单）。",
}


def _now() -> datetime:
    return datetime.now(UTC)


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def enabled(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return True


# ═══════════════════════════ 阈值设置 ═══════════════════════════
async def _cfg_doc(eid: int | None) -> dict[str, Any] | None:
    from poc_pharma.shared import biz_store
    docs = await biz_store.store().list(CFG_KIND, eid, limit=1)
    return docs[0] if docs else None


async def get_cfg(eid: int | None) -> dict[str, float]:
    try:
        d = await _cfg_doc(eid)
    except Exception:  # noqa: BLE001
        d = None
    return core.clamp_cfg(((d or {}).get("data") or {}).get("params"))


CFG_ROLES = ("boss", "manager")      # 经理也能改；每次改动留痕，经理改的另外告诉老板
CFG_LOG_MAX = 30


def can_edit_cfg(user: dict[str, Any]) -> bool:
    return str(user.get("role") or "") in CFG_ROLES


def _num_text(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f == int(f) else f"{f:g}"


async def set_cfg(eid: int | None, user: dict[str, Any], params: dict[str, Any]) -> dict[str, float]:
    """老板 / 经理改阈值：只认平台登记过的项，夹到上下限之内存。传 null = 回平台默认。
    每次真有变化都留痕（谁、哪几项、从多少改到多少·文档里留最近 CFG_LOG_MAX 次 + audit_log）；经理改的另外点名告诉老板。"""
    from poc_pharma.shared import biz_store
    if not can_edit_cfg(user):
        raise PermissionError(MSG["boss_cfg"])
    d = await _cfg_doc(eid)
    old_data = dict((d or {}).get("data") or {})
    cur = dict(old_data.get("params") or {})
    before = core.clamp_cfg(cur)
    for k, v in (params or {}).items():
        if k not in core.PARAMS:
            continue
        if v is None:
            cur.pop(k, None)
        else:
            cur[k] = core.clamp_cfg({k: v})[k]
    after = core.clamp_cfg(cur)
    changes = [{"key": k, "name": core.PARAMS[k][3], "from": before[k], "to": after[k]}
               for k in core.PARAMS if before[k] != after[k]]
    who = byline.name_of(user)   # 只存姓名（没填姓名不回落到登录账号）·显示时按账号号现取（shared/byline）
    role = str(user.get("role") or "")
    now = _now().isoformat()
    log = [x for x in (old_data.get("log") or []) if isinstance(x, dict)]
    if changes:
        log.append({"at": now, "by": who, "by_uid": int(user.get("user_id") or 0) or None, "role": role, "changes": changes})
    body = {"params": cur, "by": who, "by_uid": byline.uid_of(user), "at": now, "log": log[-CFG_LOG_MAX:]}
    if d:
        await biz_store.store().update(CFG_KIND, eid, d["id"], {"data": body})
    else:
        await biz_store.store().insert(CFG_KIND, eid, body, status="active", owner_uid=int(user.get("user_id") or 0) or None)
    _audit("insight_cfg_set", eid=eid, keys=sorted(cur), by_uid=int(user.get("user_id") or 0) or None, role=role,
           changes=[{"key": c["key"], "from": c["from"], "to": c["to"]} for c in changes])
    if changes and role != "boss":
        await _tell_boss_cfg(eid, user, who, changes)
    return after


async def _boss_uids(eid: int | None) -> list[int]:
    """本企业在职的老板（最多 10 位）。读不到 → 空（调用方照实处理）。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT user_id FROM app_users WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                    "AND role = 'boss' AND COALESCE(status, 'active') = 'active' "
                                    "ORDER BY user_id LIMIT 10", eid)
        return [int(r["user_id"]) for r in rows]
    except Exception:  # noqa: BLE001
        return []


async def notify_bosses(eid: int | None, text: str) -> int:
    """只点名给本企业的老板（各自的通知中心）。返回送达了几位。"""
    from poc_pharma.shared.secretary_outbox import notify_secretary
    n = 0
    for uid in await _boss_uids(eid):
        with contextlib.suppress(Exception):
            if await notify_secretary(text, from_agent="cockpit", eid=eid, to_uid=uid):
                n += 1
    return n


async def _tell_boss_cfg(eid: int | None, user: dict[str, Any], who: str, changes: list[dict[str, Any]]) -> None:
    """经理改了阈值 → 告诉老板改了哪几项（最多列 6 项·通知送不到不影响保存，留痕里照样有）。"""
    parts = "；".join(f"{c['name']} {_num_text(c['from'])} → {_num_text(c['to'])}" for c in changes[:6])
    more = f" 等 {len(changes)} 项" if len(changes) > 6 else ""
    text = (f"经营提醒的阈值被改了：{who or '一位经理'}（经理）改了 {parts}{more}。"
            "不合适的话可以在「经营提醒」页底部的「提醒的阈值」里改回来，那里也能看到改动记录。")
    try:
        sent = await notify_bosses(eid, text)
    except Exception:  # noqa: BLE001
        sent = 0
    if not sent:
        _audit("insight_cfg_notify_failed", eid=eid, by_uid=int(user.get("user_id") or 0) or None)


async def cfg_log(eid: int | None, limit: int = 10) -> list[dict[str, Any]]:
    """最近几次阈值改动（新 → 旧）。读不到 → 空。"""
    try:
        d = await _cfg_doc(eid)
    except Exception:  # noqa: BLE001
        return []
    log = [x for x in (((d or {}).get("data") or {}).get("log") or []) if isinstance(x, dict)]
    out = [{"at": x.get("at"), "by": x.get("by"), "by_uid": x.get("by_uid"), "role": x.get("role"),
            "changes": [{"name": c.get("name"), "from": c.get("from"), "to": c.get("to")}
                        for c in (x.get("changes") or []) if isinstance(c, dict)]} for x in log]
    out = list(reversed(out))[:max(1, int(limit))]
    await byline.show(out)     # 删了账号的显示「已离开的同事」·账号号不出接口
    return out


def cfg_view(cfg: dict[str, float]) -> list[dict[str, Any]]:
    return [{"key": k, "name": v[3], "value": cfg.get(k, v[0]), "default": v[0], "min": v[1], "max": v[2]}
            for k, v in core.PARAMS.items()]


# ═══════════════════════════ 四栏总览（确定性·不调模型）═══════════════════════════
async def snapshot(eid: int | None, *, today: date | None = None) -> dict[str, Any]:
    today = today or _now().date()
    data = await data_mod.load(eid, today)
    names = await data_mod.restricted_names()
    rfn = data_mod.restricted_fn(names)
    cfg = await get_cfg(eid)
    restock = core.restock(data["stock"], data["lines"], data["purchases"], cfg, today)
    hits = core.detect_all(data, cfg, today, rfn) + core.restock_hits(restock)
    aging = core.aging(data["ars"], today)
    return {"today": today.isoformat(), "cfg": cfg, "hits": hits, "restock": restock,
            "aging": aging, "purchases": core.purchase_compare(data["purchases"], today, rfn),
            "sources": data["sources"], "errors": data["errors"], "names_ok": names is not None,
            "ar": await data_mod.ar_meta(eid, data)}       # 应收从哪来、最近一次更新（自动催收据此判断数据新旧·F3）


# ═══════════════════════════ 提醒的存取 ═══════════════════════════
def alert_view(doc: dict[str, Any]) -> dict[str, Any]:
    d = doc.get("data") or {}
    return {"id": doc["id"], "key": doc.get("ref") or d.get("key"), "status": doc.get("status"),
            **{k: d.get(k) for k in ("kind", "kind_cn", "severity", "title", "subject", "evidence", "explain", "next",
                                     "explained_by", "first_at", "last_at", "notified_at", "resolved_at")}}


async def list_alerts(eid: int | None, *, include_closed: bool = False, limit: int = 100) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    st = None if include_closed else (OPEN,)
    docs = await biz_store.store().list(ALERT_KIND, eid, status=st, limit=limit)
    sev = {"high": 0, "mid": 1, "low": 2}
    out = [alert_view(x) for x in docs]
    out.sort(key=lambda a: (a["status"] != OPEN, sev.get(str(a.get("severity")), 3), str(a.get("last_at") or "")))
    return out


async def set_alert_status(eid: int | None, user: dict[str, Any], alert_id: int, status: str) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    if status not in (OPEN, DONE, DISMISSED):
        raise ValueError(MSG["bad_status"])
    doc = await biz_store.store().get(ALERT_KIND, eid, int(alert_id))
    if not doc:
        raise LookupError(MSG["not_found"])
    d = dict(doc.get("data") or {})
    d.update(**byline.stamp(user, "closed_by"), closed_at=_now().isoformat())
    await biz_store.store().update(ALERT_KIND, eid, doc["id"], {"status": status, "data": d})
    _audit("insight_alert_status", eid=eid, id=int(alert_id), status=status)
    return alert_view(await biz_store.store().get(ALERT_KIND, eid, doc["id"]) or doc)


def template_explain(hit: dict[str, Any]) -> tuple[str, str]:
    """固定话术（AI 不可用 / 写的不合格 / 超过每天上限时用）：解释 = 标题 + 依据；下一步按类型给。"""
    ev = "；".join(str(x) for x in (hit.get("evidence") or [])[:3])
    return (f"{hit.get('title')}。{ev}" if ev else str(hit.get("title") or ""), NEXT_STEP.get(str(hit.get("kind")), ""))


async def _explain_ai(eid: int | None, hit: dict[str, Any], names: set[str] | None) -> tuple[str, str] | None:
    """请 Atlas 用人话讲清楚这条提醒（事实全部由系统给定）。不合格 → None（调用方用固定话术）。"""
    from poc_pharma.shared import biz_llm, compute_guard
    facts = {"类型": hit.get("kind_cn"), "标题": hit.get("title"), "依据": hit.get("evidence"), "数据": hit.get("facts"),
             "可以参考的下一步": NEXT_STEP.get(str(hit.get("kind")), "")}
    material, _tainted = biz_llm.as_material(json.dumps(facts, ensure_ascii=False, default=str), limit=6000)
    system = content_text("business.insight_explain_sys")
    with _bill_to(eid):
        res = await biz_llm.structure(eid, system, material, purpose=AGENT, max_tokens=600, tag="facts")
    if not res:
        return None
    exp, nxt = str(res.get("explain") or "").strip()[:300], str(res.get("next") or "").strip()[:240]
    if not exp:
        return None
    allowed = [facts, hit.get("title"), hit.get("evidence")]
    if core.invented_numbers(exp, allowed) or core.invented_numbers(nxt, allowed):
        _audit("insight_explain_rejected", eid=eid, kind=hit.get("kind"), why="numbers")
        return None
    texts, hit_rx = compute_guard.guard_texts([exp, nxt], names, context=[str(hit.get("subject") or "")])
    if hit_rx:
        return None   # 碰到受管制品：宁可用固定话术（固定话术里受管制品本来就不带金额）
    try:
        from poc_pharma.shared import rx_scrub
        exp, nxt = await rx_scrub.scrub_text(texts[0]), await rx_scrub.scrub_text(texts[1])
    except Exception:  # noqa: BLE001
        return None
    return exp, nxt


@contextlib.contextmanager
def _bill_to(eid: int | None) -> Iterator[None]:
    """后台调模型：按 dash:{企业} 记账（无操作人·按企业扣），并标成后台（老板「成本与用量」算后台）。与知识库段落背景同口径。"""
    from poc_pharma.shared import kb_tool, usage_tracker
    tok = kb_tool.current_chat_id.set(f"dash:{int(eid or 0)}:{AGENT}")
    btok = usage_tracker.mark_background()
    try:
        yield
    finally:
        usage_tracker.unmark_background(btok)
        kb_tool.current_chat_id.reset(tok)


async def _points_ok(eid: int | None) -> bool:
    """客户机看中央余额（低水位让路·中央另有 402 兜底）；托管企业看本机积分态。查不到 → 不调模型（用固定话术）。"""
    try:
        from poc_pharma.shared import points
        if points.is_projection_client():
            from poc_pharma.shared import bg_quota
            return bool(await bg_quota.background_allowed(AGENT))
        return bool((await points.points_state(int(eid or 0))).get("ok", True))
    except Exception:  # noqa: BLE001
        return False


_LOCAL: dict[str, int] = {}


async def _daily_ok(eid: int | None, what: str, cap: int) -> bool:
    key = f"insights:{what}:{eid}:{_now().strftime('%Y%m%d')}"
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


async def _recipients(eid: int | None) -> list[int]:
    """本企业在职的老板与经理（只点名给他们·最多 20 人）。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT user_id FROM app_users WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                    "AND role = ANY($2::text[]) AND COALESCE(status, 'active') = 'active' "
                                    "ORDER BY user_id LIMIT 20", eid, ["boss", "manager"])
        return [int(r["user_id"]) for r in rows]
    except Exception:  # noqa: BLE001
        return []


async def notify(eid: int | None, text: str) -> int:
    from poc_pharma.shared.secretary_outbox import notify_secretary
    n = 0
    for uid in await _recipients(eid):
        with contextlib.suppress(Exception):
            if await notify_secretary(text, from_agent="cockpit", eid=eid, to_uid=uid):
                n += 1
    return n


async def _locked(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import lockdown
        return bool(await lockdown.is_locked(eid))
    except Exception:  # noqa: BLE001
        return False


# ═══════════════════════════ 跑一轮 ═══════════════════════════
_RUNNING: set[Any] = set()


async def run(eid: int | None, *, today: date | None = None, force: bool = False) -> dict[str, Any]:
    """检测 → 新命中记下来（同一件事 cooldown 内不重复提醒；不再命中的自动标「已恢复」）→ 讲清楚 → 通知 → 排下一次。
    同一家企业同一时刻只跑一轮（页面连开几次 / 立即检查与后台循环撞上时，后来的直接跳过·免得同一件事记两条）。"""
    if not enabled(eid):
        return {"skipped": "off"}
    if eid in _RUNNING:
        return {"skipped": "running"}
    _RUNNING.add(eid)
    try:
        return await _run(eid, today=today, force=force)
    finally:
        _RUNNING.discard(eid)


async def _run(eid: int | None, *, today: date | None = None, force: bool = False) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    if await _locked(eid):
        return {"skipped": "lockdown"}
    snap = await snapshot(eid, today=today)
    cfg = snap["cfg"]
    names = await data_mod.restricted_names()
    now = _now()
    cool = now - timedelta(days=int(cfg["cooldown_days"]))
    existing = {str(d.get("ref")): d for d in await biz_store.store().list(ALERT_KIND, eid, limit=2000)}
    fresh: list[tuple[dict[str, Any], dict[str, Any]]] = []
    hit_keys = set()
    for h in snap["hits"]:
        key = h["key"][:80]
        hit_keys.add(key)
        doc = existing.get(key)
        base = {k: h[k] for k in ("kind", "kind_cn", "severity", "title", "subject", "evidence", "facts")}
        if doc is None:
            body = {**base, "key": key, "first_at": now.isoformat(), "last_at": now.isoformat(), "notified_at": None,
                    "explain": None, "next": None, "explained_by": ""}
            did = await biz_store.store().insert(ALERT_KIND, eid, body, status=OPEN, ref=key)
            fresh.append(({"id": did, "data": body, "status": OPEN}, h))
            continue
        d = dict(doc.get("data") or {})
        st = doc.get("status")
        if st in (DONE, DISMISSED) and str(d.get("closed_at") or "") > cool.isoformat():
            continue                                    # 人刚处理 / 忽略过：冷却期内不再打扰
        reopened = st != OPEN
        escalated = d.get("severity") == "mid" and h["severity"] == "high"
        d.update(base)
        d["last_at"] = now.isoformat()
        if reopened or escalated:
            d.update(first_at=now.isoformat() if reopened else d.get("first_at"), explain=None, next=None, explained_by="")
            if st in (DONE, DISMISSED) or escalated:
                d["notified_at"] = None                 # 人处理过又出现 / 升级成高：可以再提醒；自动恢复后又出现的仍按冷却期
        await biz_store.store().update(ALERT_KIND, eid, doc["id"], {"status": OPEN, "data": d})
        if reopened or escalated or not d.get("explain"):
            fresh.append(({"id": doc["id"], "data": d, "status": OPEN}, h))
    resolved = 0
    for key, doc in existing.items():
        if doc.get("status") == OPEN and key not in hit_keys:
            d = dict(doc.get("data") or {})
            d["resolved_at"] = now.isoformat()
            await biz_store.store().update(ALERT_KIND, eid, doc["id"], {"status": RESOLVED, "data": d})
            resolved += 1
    explained = notified = 0
    cap_ai = _int_env("INSIGHT_EXPLAIN_DAILY_CAP", 10)
    cap_push = _int_env("INSIGHT_NOTIFY_PER_RUN", 5)
    ai_ok = await _points_ok(eid)
    for doc, h in fresh:
        d = doc["data"]
        got = None
        if ai_ok and await _daily_ok(eid, "explain", cap_ai):
            got = await _explain_ai(eid, h, names)
        exp, nxt = got or template_explain(h)
        d.update(explain=exp, next=nxt, explained_by="atlas" if got else "template")
        explained += 1 if got else 0
        recent = str(d.get("notified_at") or "") > cool.isoformat()
        if not recent and notified < cap_push and h["severity"] in ("mid", "high"):
            sent = await notify(eid, f"经营提醒：{h['title']}。{nxt} 详情在「经营提醒」页。")
            if sent:
                d["notified_at"] = now.isoformat()
                notified += 1
        await biz_store.store().update(ALERT_KIND, eid, doc["id"], {"data": d})
    digest = await _maybe_digest(eid, now)
    await _mark_run(eid, now, cfg)
    auto = {}
    if _auto_send_on(eid):
        try:
            from poc_pharma.shared import insights_dunning
            auto = await insights_dunning.auto_round(eid, snap)
        except Exception as exc:  # noqa: BLE001
            auto = {"error": type(exc).__name__}
        if auto.get("retry_in_min"):      # F3（Y-7）：有催收邮件一时没发出去 → 把下一次检查提前，短间隔再试（次数有上限）
            await _run_sooner(eid, now, int(auto["retry_in_min"]))
    else:   # D3-2：关着 → 把首封提醒的状态清掉（以后再打开：重新提醒、重新等 24 小时·函数自己绝不抛）
        from poc_pharma.shared import insights_dunning
        await insights_dunning.auto_off_seen(eid)
    _audit("insight_run", eid=eid, hits=len(snap["hits"]), fresh=len(fresh), resolved=resolved, ai=explained,
           notified=notified, forced=force)
    return {"hits": len(snap["hits"]), "fresh": len(fresh), "resolved": resolved, "explained_by_ai": explained,
            "notified": notified, "digest": digest, "auto_send": auto}


def _auto_send_on(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, AUTO_SEND_FLAG)
    except Exception:  # noqa: BLE001
        return False


async def _run_doc(eid: int | None) -> dict[str, Any] | None:
    from poc_pharma.shared import biz_store
    docs = await biz_store.store().list(RUN_KIND, eid, limit=1)
    return docs[0] if docs else None


async def _mark_run(eid: int | None, now: datetime, cfg: dict[str, float]) -> None:
    from poc_pharma.shared import biz_store
    doc = await _run_doc(eid)
    nxt = now + timedelta(hours=float(cfg["check_hours"]))
    d = dict((doc or {}).get("data") or {})
    d["last_run_at"] = now.isoformat()
    d.setdefault("digest_at", now.isoformat())         # 每周汇总从第一轮起算
    if doc:
        await biz_store.store().update(RUN_KIND, eid, doc["id"], {"data": d, "due_at": nxt})
    else:
        await biz_store.store().insert(RUN_KIND, eid, d, status="active", due_at=nxt)


async def _run_sooner(eid: int | None, now: datetime, minutes: int) -> None:
    """把这家企业的下一次经营检查提前到 minutes 分钟之后（只提前、不推后）。绝不抛。"""
    try:
        from poc_pharma.shared import biz_store
        doc = await _run_doc(eid)
        nxt = now + timedelta(minutes=max(1, int(minutes)))
        if doc is not None and (doc.get("due_at") is None or doc["due_at"] > nxt):
            await biz_store.store().update(RUN_KIND, eid, doc["id"], {"due_at": nxt})
    except Exception:  # noqa: BLE001
        pass


async def last_run_at(eid: int | None) -> str:
    try:
        doc = await _run_doc(eid)
    except Exception:  # noqa: BLE001
        return ""
    return str(((doc or {}).get("data") or {}).get("last_run_at") or "")


async def _maybe_digest(eid: int | None, now: datetime) -> bool:
    """每周一次（距上次 ≥ 7 天）：上次汇总以来新出的提醒按类型数一下，推给老板与经理（不调模型）。没有新提醒不推。"""
    from poc_pharma.shared import biz_store
    doc = await _run_doc(eid)
    last = str(((doc or {}).get("data") or {}).get("digest_at") or "")
    if doc is not None and not last:                   # 第一次：从这一刻起算一周（不在第一天就推汇总）
        await biz_store.store().update(RUN_KIND, eid, doc["id"],
                                       {"data": {**(doc.get("data") or {}), "digest_at": now.isoformat()}})
        return False
    if last and last > (now - timedelta(days=7)).isoformat():
        return False
    week = last or (now - timedelta(days=7)).isoformat()    # 从上次汇总以来新出现的
    counts: dict[str, int] = {}
    for a in await biz_store.store().list(ALERT_KIND, eid, limit=2000):
        d = a.get("data") or {}
        if str(d.get("first_at") or "") >= week:
            counts[str(d.get("kind_cn") or "")] = counts.get(str(d.get("kind_cn") or ""), 0) + 1
    if doc is None:
        return False                                   # 第一轮：先只记下运行时间，下周再汇总
    d = dict(doc.get("data") or {})
    d["digest_at"] = now.isoformat()
    await biz_store.store().update(RUN_KIND, eid, doc["id"], {"data": d})
    if not counts:
        return False
    parts = "，".join(f"{k} {v} 条" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))
    await notify(eid, f"经营提醒每周汇总：这一周新出现 {sum(counts.values())} 条（{parts}）。详情在「经营提醒」页。")
    return True


async def weekly_lines(eid: int | None, limit: int = 5) -> list[str]:
    """经营周报用：过去 7 天新出现、还开着的提醒标题（确定性·关着 / 没有 → 空）。"""
    from poc_pharma.shared import biz_store
    if not enabled(eid):
        return []
    week = (_now() - timedelta(days=7)).isoformat()
    out = []
    try:
        for a in await biz_store.store().list(ALERT_KIND, eid, status=(OPEN,), limit=200):
            d = a.get("data") or {}
            if str(d.get("first_at") or "") > week:
                out.append(str(d.get("title") or ""))
    except Exception:  # noqa: BLE001
        return []
    return [x for x in out if x][:limit]


# ═══════════════════════════ 后台循环 ═══════════════════════════
async def _enterprises() -> list[Any]:
    from poc_pharma.shared import biz_store, tenant
    if tenant.is_multi_tenant_sync():
        return list(await biz_store.store().enterprises(RUN_KIND))   # 托管：只跑打开过「经营提醒」页的企业
    eid = await tenant.own_eid()
    return [eid]


async def run_due() -> int:
    n = 0
    now = _now()
    for eid in await _enterprises():
        try:
            doc = await _run_doc(eid)
            if doc is not None and doc.get("due_at") is not None and doc["due_at"] > now:
                continue
            await run(eid)
            n += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[经营提醒] 企业 {eid} 这轮跳过: {type(exc).__name__}")
    return n


async def loop() -> None:
    """main 后台：每 INSIGHTS_LOOP_SEC（默认 15 分钟）看一次哪家到点了。=0 关。"""
    every = _int_env("INSIGHTS_LOOP_SEC", 900)
    if every <= 0:
        return
    await asyncio.sleep(min(every, 300))
    while True:
        try:
            await run_due()
        except Exception as exc:  # noqa: BLE001
            print(f"[经营提醒] 一轮跳过: {type(exc).__name__}")
        await asyncio.sleep(every)


async def ensure_scheduled(eid: int | None) -> None:
    """打开页面时：还没排过就排上（托管企业从这一刻起才会被后台检查）。"""
    with contextlib.suppress(Exception):
        if await _run_doc(eid) is None:
            from poc_pharma.shared import biz_store
            await biz_store.store().insert(RUN_KIND, eid, {}, status="active", due_at=_now())


def _audit(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


# ═══════════════════════════ Atlas 的工具（对话里问「最近经营上有什么要注意的」）═══════════════════════════
ALERTS_TOOL_SCHEMA: dict[str, Any] = {
    "name": "business_alerts",
    "description": (
        "查经营提醒四栏（系统按公式算出、不是猜的）：异常（毛利率下降 / 客户突然不下单 / 回款变慢 / 单品销量异常 / 退货率上升 / 需要补货）、"
        "补货建议（建议量与最晚下单日）、应收账龄与催收优先级、采购比价。只读，只给建议，不会下单、不改任何价格和金额。"
        "仅当老板 / 经理问「经营上有什么异常 / 要注意什么 / 该补什么货 / 谁欠款最久 / 哪家供应商便宜」时调用。"
        "不要用于：销售额统计（analyze_sales）、库存体检（analyze_inventory）、出报表文件（generate_periodic_report）。"
        "受管制品类的价格与金额由系统自动不显示，不要试图绕过。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
    ),
    "input_schema": {"type": "object", "properties": {
        "kind": {"type": "string", "enum": ["all", "alerts", "restock", "receivables", "purchases"],
                 "description": "看哪一栏（不传 = 全部，每栏最多 10 条）"},
    }},
}


async def business_alerts_tool(kind: str = "all", **_: Any) -> dict[str, Any]:
    from poc_pharma.shared import operator_context, rbac, tenant
    if not rbac.sees_factory_price():
        return {"error": "经营提醒只给老板和经理"}
    eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    if not enabled(eid):
        return {"error": MSG["off"]}
    snap = await snapshot(eid)
    out: dict[str, Any] = {"note": "以下由系统按公式算出，只是建议：不会下单、不改任何价格和金额；受管制品类的价格与金额依规不显示。"}
    k = kind if kind in ("alerts", "restock", "receivables", "purchases") else "all"
    if k in ("all", "alerts"):
        out["alerts"] = [{"title": a.get("title"), "explain": a.get("explain"), "next": a.get("next"), "severity": a.get("severity")}
                         for a in (await list_alerts(eid))[:10]]
    if k in ("all", "restock"):
        out["restock"] = [{x: r.get(x) for x in ("item", "stock", "in_transit", "days_cover", "suggest_qty", "order_by", "urgency")}
                          for r in (snap["restock"].get("items") or [])[:10]]
        if snap["restock"].get("note"):
            out["restock_note"] = snap["restock"]["note"]
    if k in ("all", "receivables"):
        out["receivables"] = {"buckets": snap["aging"].get("buckets"),
                              "customers": [{x: c.get(x) for x in ("customer", "total", "max_days", "bucket", "priority")}
                                            for c in (snap["aging"].get("customers") or [])[:10]]}
    if k in ("all", "purchases"):
        out["purchases"] = [{"item": p.get("item"), "advice": p.get("advice"), "saving": p.get("saving")}
                            for p in (snap["purchases"].get("items") or [])[:10]]
    unread = [e.split(":", 1)[0] for e in snap["errors"]]
    if unread:
        out["unreadable_sources"] = unread
    return out


__all__ = ["AGENT", "ALERTS_TOOL_SCHEMA", "ALERT_KIND", "business_alerts_tool", "AUTO_SEND_FLAG", "CFG_ROLES", "FLAG", "MSG", "NEXT_STEP",
           "can_edit_cfg", "cfg_log", "cfg_view", "enabled", "get_cfg", "notify_bosses",
           "list_alerts", "loop", "notify", "run", "run_due", "set_alert_status", "set_cfg", "snapshot",
           "template_explain", "weekly_lines"]
