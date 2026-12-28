"""C6-8 自动化熔断：AI 自动做的事按类别设上限，出异常就先停下、找老板。

类别（shared/action_risk.CATEGORIES）：对外消息 / 写外部系统 / 建单 / 通知。每类两道：
1. **上限**：每小时 / 每天最多自动做多少件——平台默认值（下面 `DEFAULTS`·env 可调低不可调高）+ 企业只能调更严（更小）；
   到上限 = 这一类本小时 / 本天不再自动做（不算故障、不打扰老板·到点自动恢复）；
2. **熔断**：短时间内异常激增（最近一小时 ≥ max(`BREAKER_SURGE_MIN` 默认 20, 平时每小时均值 × `BREAKER_SURGE_X` 默认 5)）
   或连续失败（最近 `BREAKER_FAIL_RUN` 默认 5 件全失败）→ 这一类立即暂停（写进 gov_breaker·各进程几秒内跟上），
   Argus 推老板一条（中级·Argus 关着 → 通知中心只给老板），老板在「员工与权限 → 自动化分级」一键恢复。
3. **紧急锁定**（Argus·shared/lockdown）期间：全部类别一律暂停（复用 lockdown 状态·不另存）。

**各动作自己的名额**：有些动作所在的模块自己就有一道更低的名额（追凭证每天 20、问负责人每天 30、邮件回执每小时 15、自
动催收每天 5·登记在 `OWN_QUOTA`·读的是模块自己的那个环境变量）。原来激增下限 20 正好等于追凭证的当天名额——名额一小时内
用完就把整类停掉、要老板手动恢复。现在：
  · 名额以内的量不算「异常激增」：激增看的是这一小时里**超出各动作名额的部分 + 没登记名额的动作**加起来的量；
  · 一个动作这一小时已经**超出**自己的名额（它所在模块自己那道名额没拦住）→ 只停它自己（`check(…, key)`·下个小时自动恢复·
    不惊动老板），同类的别的动作照常——正好做满名额时仍由模块自己那道名额说「到上限」，这里只是兜底；
  · 整类只在超出名额的量到了下限、且远超平时才暂停（要老板恢复）。连续失败那一道不变。

计数来源 = AI 工作日志（shared/ai_worklog·同一个事实来源）。判不了（库 / 缓存出问题）→ 不自动做（宁可停）；
工作日志被运维总闸关掉（AI_WORKLOG=0）→ 数不了件数，上限这一道不拦（暂停与紧急锁定照拦）。
应急总闸与分级表同一个 `FF_ACTION_RISK`：关 = 熔断不拦（紧急锁定照旧拦）。
"""
from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

# 平台默认上限（每小时, 每天）——企业只能调更小；env BREAKER_<类别>_HOUR / _DAY 只能调更小（运维收紧用）
DEFAULTS: dict[str, tuple[int, int]] = {
    "external_msg": (60, 300),
    "external_write": (120, 1000),
    "ticket": (30, 200),
    "notify": (200, 2000),
}
# 动作 → (它所在模块自己那道名额的环境变量, 默认值)。锁 test_fix1375_f3_auto_actions 核对与各模块读的是同一个变量与默认值。
OWN_QUOTA: dict[str, tuple[str, int]] = {
    "chase_evidence": ("BIZVIEW_FLOW_DAILY_CAP", 20),
    "ask_owner": ("BIZVIEW_ASK_DAILY_CAP", 30),
    "email_auto_receipt": ("EMAIL_RECEIPT_HOUR_CAP", 15),
    "dunning_auto_send": ("DUNNING_AUTO_DAILY_CAP", 5),
}
MSG: dict[str, str] = {
    "key_cap": "「{x}」这一小时已经超出它自己的名额（{n} 件），下个小时自动恢复",
    "locked": "紧急锁定中，所有自动操作已暂停",
    "paused": "「{x}」这一类自动操作已暂停（{why}），老板在「员工与权限 → 自动化分级」恢复后才会继续",
    "hour_cap": "「{x}」这一类自动操作这一小时已到上限（{n} 件），下个小时自动恢复",
    "day_cap": "「{x}」这一类自动操作今天已到上限（{n} 件），明天自动恢复",
    "unknown": "自动操作状态暂时判断不了，这次先不自动办",
    "surge": "一小时内做了 {n} 件，远超平时",
    "fails": "连续 {n} 件都没办成",
    "bad_cat": "没有这一类自动操作",
    "looser": "企业只能把上限调得更严（更小），不能超过平台默认",
    "bad_num": "上限要是不小于 0 的整数",
}


def _env_int(name: str, default: int, lo: int = 1) -> int:
    try:
        return max(lo, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def own_quota(key: str | None) -> int | None:
    """这个动作自己的名额（没登记 → None）。"""
    spec = OWN_QUOTA.get(str(key or ""))
    return _env_int(spec[0], spec[1], 0) if spec else None


async def _within_quota(eid: int | None, cat: str) -> int:
    """这一类最近一小时里，落在各动作自己名额以内的件数（这部分是正常量，不算异常激增）。"""
    from poc_pharma.shared import action_risk, ai_worklog
    n = 0
    for key in OWN_QUOTA:
        if action_risk.category_of(key) != cat:
            continue
        n += min(int(await ai_worklog.count_key_since(eid, key, 3600)), int(own_quota(key) or 0))
    return n


def platform_caps(cat: str) -> tuple[int, int]:
    """平台上限（env 只能往小调）。"""
    h, d = DEFAULTS[cat]
    return (min(h, _env_int(f"BREAKER_{cat.upper()}_HOUR", h, 0)), min(d, _env_int(f"BREAKER_{cat.upper()}_DAY", d, 0)))


def caps(eid: int | None, cat: str) -> tuple[int, int]:
    """这家企业此刻的上限 = min(平台, 企业设的)。"""
    h, d = platform_caps(cat)
    try:
        from poc_pharma.shared import governance
        row = governance.breaker(eid).get(cat) or {}
    except Exception:  # noqa: BLE001
        row = {}
    eh, ed = row.get("per_hour"), row.get("per_day")
    if isinstance(eh, int) and eh >= 0:
        h = min(h, eh)
    if isinstance(ed, int) and ed >= 0:
        d = min(d, ed)
    return h, d


def _on() -> bool:
    try:
        from poc_pharma.shared import action_risk
        return action_risk.policy_on()
    except Exception:  # noqa: BLE001
        return True


def _cat_name(cat: str) -> str:
    from poc_pharma.shared.action_risk import CATEGORIES
    return CATEGORIES.get(cat, cat)


async def _locked(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import lockdown
        return bool(await lockdown.is_locked(eid))
    except Exception:  # noqa: BLE001
        return False


async def check(eid: int | None, cat: str | None, key: str | None = None) -> tuple[bool, str]:
    """这一类此刻能不能再自动做一件。cat=None（不计入熔断的动作）只看紧急锁定。判不了 → (False, 人话)。
    key（哪个动作·可不传）：这个动作这一小时已经超出它自己的名额 → 只停它自己（同类别的动作不受影响）。"""
    if await _locked(eid):
        return False, MSG["locked"]
    if not cat or not _on():
        return True, ""
    if cat not in DEFAULTS:
        return False, MSG["unknown"]
    try:
        from poc_pharma.shared import ai_worklog, governance
        row = governance.breaker(eid).get(cat) or {}
        if row.get("paused"):
            return False, MSG["paused"].format(x=_cat_name(cat), why=str(row.get("paused_reason") or "异常"))
        if not ai_worklog.enabled():
            return True, ""            # 工作日志被运维关掉（AI_WORKLOG=0）：数不了件数，只看暂停与紧急锁定
        h, d = caps(eid, cat)
        nh = await ai_worklog.count_since(eid, cat, 3600)
        if nh >= h:
            return False, MSG["hour_cap"].format(x=_cat_name(cat), n=h)
        nd = await ai_worklog.count_since(eid, cat, _since_midnight())
        if nd >= d:
            return False, MSG["day_cap"].format(x=_cat_name(cat), n=d)
        q = own_quota(key)
        if q is not None and await ai_worklog.count_key_since(eid, str(key), 3600) > q:
            from poc_pharma.shared import action_risk
            return False, MSG["key_cap"].format(x=action_risk.name_of(str(key)), n=q)
    except Exception:  # noqa: BLE001
        return False, MSG["unknown"]
    return True, ""


def _since_midnight() -> float:
    now = datetime.now(UTC).astimezone()
    return max(60.0, (now - now.replace(hour=0, minute=0, second=0, microsecond=0)).total_seconds())


async def after_record(eid: int | None, cat: str, *, ok: bool) -> bool:
    """工作日志每记一件就看一眼：异常激增 / 连续失败 → 暂停这一类 + 告诉老板。返回这次有没有触发暂停。绝不抛。"""
    if not _on() or cat not in DEFAULTS or eid is None:
        return False
    try:
        from poc_pharma.shared import ai_worklog, governance
        row = governance.breaker(eid).get(cat) or {}
        if row.get("paused"):
            return False
        why = ""
        run = _env_int("BREAKER_FAIL_RUN", 5, 2)
        if not ok:
            last = await ai_worklog.recent_ok(eid, cat, run)
            if len(last) >= run and not any(last):
                why = MSG["fails"].format(n=run)
        if not why:
            nh = await ai_worklog.count_since(eid, cat, 3600)
            floor = _env_int("BREAKER_SURGE_MIN", 20)
            if nh >= floor:
                extra = nh - await _within_quota(eid, cat)      # 各动作自己名额以内的不算异常（Y-2）
                if extra >= floor:
                    week = await ai_worklog.count_since(eid, cat, 7 * 86400)
                    base = max(0.0, (week - nh) / (7 * 24 - 1))
                    if extra >= max(floor, base * float(os.getenv("BREAKER_SURGE_X", "5") or 5)):
                        why = MSG["surge"].format(n=nh)
        if not why:
            return False
        await pause(eid, cat, why, by_uid=None)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[auto_breaker] 熔断检查失败(忽略): {type(exc).__name__}")
        return False


async def pause(eid: int, cat: str, why: str, *, by_uid: int | None) -> None:
    from poc_pharma.shared import governance
    row = dict(governance.breaker(eid).get(cat) or {})
    row.update(paused=True, paused_reason=str(why)[:200], paused_at=datetime.now(UTC))
    await governance.set_breaker(int(eid), cat, row, by_uid=by_uid, event="org_auto_breaker_pause")
    await _tell_boss(int(eid), cat, why)


async def resume(eid: int, cat: str, *, by_uid: int | None) -> dict[str, Any]:
    from poc_pharma.shared import governance
    from poc_pharma.shared.governance import GovError
    if cat not in DEFAULTS:
        raise GovError(MSG["bad_cat"])
    row = dict(governance.breaker(eid).get(cat) or {})
    row.update(paused=False, paused_reason="", paused_at=None)
    await governance.set_breaker(int(eid), cat, row, by_uid=by_uid, event="org_auto_breaker_resume")
    try:
        from poc_pharma.shared import argus
        await argus.signal(int(eid), resolve_key=f"sys.auto_breaker:{cat}")
    except Exception:  # noqa: BLE001
        pass
    return status(int(eid))


async def set_caps(eid: int, cat: str, per_hour: Any, per_day: Any, *, by_uid: int | None) -> dict[str, Any]:
    """企业调上限（只能更小·None = 回平台默认）。"""
    from poc_pharma.shared import governance
    from poc_pharma.shared.governance import GovError
    if cat not in DEFAULTS:
        raise GovError(MSG["bad_cat"])
    ph, pd = platform_caps(cat)
    vals: list[int | None] = []
    for v, top in ((per_hour, ph), (per_day, pd)):
        if v in (None, ""):
            vals.append(None)
            continue
        if isinstance(v, bool) or (isinstance(v, float) and v != int(v)):
            raise GovError(MSG["bad_num"])
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise GovError(MSG["bad_num"]) from None
        if n < 0:
            raise GovError(MSG["bad_num"])
        if n > top:
            raise GovError(MSG["looser"])
        vals.append(None if n == top else n)
    row = dict(governance.breaker(eid).get(cat) or {})
    row.update(per_hour=vals[0], per_day=vals[1])
    await governance.set_breaker(int(eid), cat, row, by_uid=by_uid, event="org_auto_breaker_caps")
    return status(int(eid))


async def _tell_boss(eid: int, cat: str, why: str) -> None:
    text = (f"「{_cat_name(cat)}」这一类自动操作已暂停：{why}。AI 同事先不再自动做这类事，"
            "请到「员工与权限 → 自动化分级」看一眼，确认没问题后点「恢复」。")
    try:
        from poc_pharma.shared import argus
        if await argus.signal(eid, argus.Finding("sys.auto_breaker", f"sys.auto_breaker:{cat}", "medium",
                                                 "自动操作已暂停", text, target="员工与权限")):
            return
    except Exception:  # noqa: BLE001
        pass
    try:   # Argus 关着：通知中心只给老板
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(text, from_agent="argus", eid=eid, audience="boss", boss_private=True)
    except Exception:  # noqa: BLE001
        pass


def status(eid: int | None) -> dict[str, Any]:
    """「自动化分级」页的熔断一栏：每类上限 / 平台上限 / 是否暂停。"""
    from poc_pharma.shared import governance
    rows = governance.breaker(eid)
    out = []
    for cat in DEFAULTS:
        h, d = caps(eid, cat)
        ph, pd = platform_caps(cat)
        r = rows.get(cat) or {}
        at = r.get("paused_at")
        at_s = at.isoformat() if at is not None and hasattr(at, "isoformat") else (str(at) if at else "")
        out.append({"category": cat, "name": _cat_name(cat), "per_hour": h, "per_day": d, "platform_hour": ph,
                    "platform_day": pd, "paused": bool(r.get("paused")), "paused_reason": str(r.get("paused_reason") or ""),
                    "paused_at": at_s})
    return {"items": out, "enabled": _on()}


__all__ = ["DEFAULTS", "MSG", "OWN_QUOTA", "after_record", "caps", "check", "own_quota", "pause", "platform_caps",
           "resume", "set_caps", "status"]
