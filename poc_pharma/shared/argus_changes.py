"""Argus · 安全设置被改动的检查（A）+ 审计记录完整性自检（追加 C）。

全部只读：
  · chg.flags       安全相关开关被关——面板开关读 `runtime_flags.flag_log`（谁 / 何时 / 旧值 / 新值）；
                    运维应急的两项（输出审查总闸、注入防护）是服务器配置，读本进程环境与上一轮比；
  · chg.roles       员工角色变了 / 新增老板或经理——`app_users` 角色快照与上一轮比；操作人取审计记录 `sys_action_confirmed`；
  · chg.capability  功能权限（按角色 / 按人）被改——`capability_policy` 表只读 SELECT（不调该模块任何函数）；
  · chk.audit_chain 每天一次重算审计哈希链（`observability.verify_chain`）。
给老板看的文字里只出现姓名与功能名，绝不出现账号、手机号、飞书编号这类原始标识。
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime
from typing import Any

from poc_pharma.shared import argus
from poc_pharma.shared.argus import Ctx, Finding

EVENT_TTL = 7 * 86400

# 面板上能关的安全开关 → (界面名, 关掉的严重程度)。联网查询关掉 = 数据往外走得更少（不是降低安全）→ 只记一笔（low）。
PANEL_FLAGS: dict[str, tuple[str, str]] = {
    "FF_REVIEWER": ("输出审查", "high"),
    "FF_RBAC": ("权限管控", "high"),
    "FF_REQUIRE_2FA_BOSS": ("要求管理人员开启二次验证", "high"),
    "FF_TRUSTED_DEVICES": ("要求使用受信任的设备", "high"),
    "FF_WEB_LOOKUP": ("联网查询", "low"),
}
# 服务器配置里的两项运维应急总闸（不在面板上·关了只能是改了服务器配置）
ENV_FLAGS: dict[str, str] = {"FF_OUTPUT_REVIEWER": "输出审查总闸", "FF_INJECTION_GUARD": "注入防护"}

ROLE_RANK = {"default": 0, "ops": 1, "sales": 1, "manager": 2, "boss": 3}
ROLE_CN = {"boss": "老板", "manager": "经理", "sales": "销售", "ops": "运营", "default": "只读"}

T_FLAG_OFF = "安全开关被关掉了"
T_ENV_OFF = "安全总闸被关掉了"
T_NEW_BOSS = "新增了老板账号"
T_ROLE_UP = "有员工的权限被调高了"
T_ROLE_DOWN = "有员工的权限被调低了"
T_CAP_OPEN = "员工的功能权限被放开了"
T_CAP_CLOSE = "员工的功能权限被收紧了"
T_CHAIN = "审计记录完整性自检没通过"


def _ts_text(v: Any) -> str:
    """时间 → 「11月05日 14:03」（本地时区）。"""
    try:
        if isinstance(v, datetime):
            dt = v
        elif isinstance(v, (int, float)):
            from poc_pharma.shared import clock
            dt = datetime.fromtimestamp(float(v), clock.tz())
        else:
            dt = datetime.fromisoformat(str(v))
        try:
            from poc_pharma.shared import clock
            if dt.tzinfo is not None:
                dt = dt.astimezone(clock.tz())
        except Exception:  # noqa: BLE001
            pass
        return dt.strftime("%m月%d日 %H:%M")
    except Exception:  # noqa: BLE001
        return "最近"


def _ts_key(v: Any) -> str:
    """去重键里的时间：只取数字（不带原始文字）。"""
    return re.sub(r"\D", "", str(v or ""))[:14] or "0"


async def _people(eid: int | None) -> list[dict[str, Any]]:
    """本企业账号（只取认人要用的列）。单租户 eid 可空 = 全部。"""
    from poc_pharma.db import db_client
    q = ("SELECT user_id, account, name, role, COALESCE(status,'active') AS status, "
         "COALESCE(feishu_open_id,'') AS oid, enterprise_id FROM app_users WHERE COALESCE(role,'') <> 'vendor'")
    args: list[Any] = []
    if eid is not None:
        q += " AND enterprise_id = $1"
        args.append(int(eid))
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(q, *args)
    return [dict(r) for r in rows or []]


def display_name(row: dict[str, Any] | None) -> str:
    """给老板看的称呼：姓名；没填姓名 → 「一位没填姓名的同事」。绝不回落到账号原文。"""
    if not row:
        return "未记录操作人"
    nm = str(row.get("name") or "").strip()
    if nm and not re.search(r"@|\d{6,}", nm):
        from poc_pharma.shared.argus_checks import staff_name
        return staff_name(nm)
    return "一位没填姓名的同事" if str(row.get("role") or "") != "boss" else "老板"


def actor_name(by: Any, people: list[dict[str, Any]]) -> str:
    """改动人标识（账号 / 飞书编号 / 网页账号号）→ 姓名；认不出 → 「未记录操作人」/「某个账号」。不出原文。"""
    s = str(by or "").strip()
    if not s:
        return "未记录操作人"
    for p in people:
        if s in (str(p.get("account") or ""), str(p.get("oid") or ""), str(p.get("user_id") or "")):
            return display_name(p)
    return "某个账号"


async def _people_safe(eid: int | None) -> list[dict[str, Any]]:
    try:
        return await _people(eid)
    except Exception:  # noqa: BLE001
        return []


# ── A·1 安全开关 ────────────────────────────────────────────────────────────────
def _env_on(name: str) -> bool:
    if name == "FF_OUTPUT_REVIEWER":
        return os.getenv("FF_OUTPUT_REVIEWER", "1") == "1"            # 与 output_reviewer 同判定
    raw = os.getenv(name, "").strip().lower()                          # 与 feature_flags.ff 同判定（默认开）
    return raw not in ("0", "false", "off", "no")


def _before_value(entry: dict[str, Any]) -> bool:
    """改动之前开着吗：之前没表过态（None）= 当时是默认值。"""
    old = entry.get("old")
    if old is None:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags._default_of(str(entry.get("name") or "")))
    return bool(old)


def _after_value(entry: dict[str, Any]) -> bool:
    """这条改动之后开关是开还是关：清除表态（None）= 回到默认值。"""
    new = entry.get("new")
    if new is None:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags._default_of(str(entry.get("name") or "")))
    return bool(new)


@argus.check("chg.flags", category="settings", every=300, label="安全开关")
async def check_flags(ctx: Ctx) -> list[Finding] | None:
    from poc_pharma.shared import runtime_flags
    people = await _people_safe(ctx.eid)
    out: list[Finding] = []
    # 面板开关：单租户写的是全局层（eid=None）；多租户只看本企业那一层（中央自家企业再加全局层）
    scopes: list[int | None] = [None] if not ctx.multi else [ctx.eid] + ([None] if ctx.instance else [])
    entries: list[dict[str, Any]] = []
    for sc in scopes:
        if ctx.multi and sc is None and not ctx.instance:
            continue
        try:
            entries.extend(await runtime_flags.flag_log(200, sc))
        except Exception:  # noqa: BLE001
            return None
    seen = str(await ctx.mem_get("chg.flags.seen", "") or "")
    first_run = not seen
    newest = seen
    open_off: dict[str, str] = dict(await ctx.mem_get("chg.flags.open", {}) or {})
    for e in sorted(entries, key=lambda x: str(x.get("ts") or "")):
        name = str(e.get("name") or "")
        ts = str(e.get("ts") or "")
        if name not in PANEL_FLAGS or not ts:
            continue
        newest = max(newest, ts)
        if seen and ts <= seen:
            continue
        if first_run:
            continue                       # 第一次只记水位，不翻旧账
        if _after_value(e) or not _before_value(e):
            continue                       # 改完是开着的 / 本来就是关的 → 不是「被关掉」
        label, sev = PANEL_FLAGS[name]
        who = actor_name(e.get("by"), people)
        key = f"chg.flag:{name}:{_ts_key(ts)}"
        out.append(Finding(code="chg.flags", key=key, severity=sev, title=T_FLAG_OFF,
                           detail=f"{who}在{_ts_text(ts)}关掉了「{label}」。如果不是您本人的决定，"
                                  "请到「员工与权限 › 权限开关」重新打开。",
                           params={"flag": label, "who": who}, ttl=EVENT_TTL))
        open_off[name] = key
    # 开关又打开了 → 当时那条「被关掉」标恢复
    for name, key in list(open_off.items()):
        try:
            on_now = runtime_flags.is_on_for(ctx.eid if ctx.multi else None, name)
        except Exception:  # noqa: BLE001
            continue
        if on_now and all(f.key != key for f in out):
            await argus.resolve(ctx, key)
            open_off.pop(name, None)
    await ctx.mem_set("chg.flags.open", open_off)
    await ctx.mem_set("chg.flags.seen", newest or datetime.now().isoformat(timespec="seconds"))
    # 服务器配置里的两项总闸：只有本机级（单租户 / 中央自家企业）才看；关着期间一直在、打开即恢复
    if ctx.instance:
        env_since: dict[str, Any] = dict(await ctx.mem_get("chg.env.since", {}) or {})
        for name, label in ENV_FLAGS.items():
            if _env_on(name):
                env_since.pop(name, None)
                continue
            since = env_since.setdefault(name, ctx.now)
            out.append(Finding(code="chg.flags", key=f"chg.flag:{name}:{_ts_key(int(float(since)))}",
                               severity="high", title=T_ENV_OFF,
                               detail=f"「{label}」在{_ts_text(float(since))}前后通过服务器配置被关掉了。"
                                      "请联系服务方确认是不是有意的。",
                               params={"flag": label, "who": "通过服务器配置修改"}))
        await ctx.mem_set("chg.env.since", env_since)
    return out


# ── A·2 角色 ──────────────────────────────────────────────────────────────────
async def _role_actors(ctx: Ctx, since: float) -> list[str]:
    """最近确认过「改员工角色 / 批准员工」的人（审计记录 sys_action_confirmed）。读不到 → []。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT fields->>'uid' AS uid FROM audit_log WHERE event = 'sys_action_confirmed' "
                "AND fields->>'action' IN ('approve_employee', 'set_employee_role') "
                "AND ts >= to_timestamp($1) ORDER BY ts DESC LIMIT 5", float(since))
        return [str(r["uid"]) for r in rows or [] if r["uid"]]
    except Exception:  # noqa: BLE001
        return []


@argus.check("chg.roles", category="settings", every=300, label="员工角色")
async def check_roles(ctx: Ctx) -> list[Finding] | None:
    try:
        people = await _people(ctx.eid if ctx.multi else None)
    except Exception:  # noqa: BLE001
        return None
    snap_now = {str(p["user_id"]): str(p.get("role") or "default") for p in people
                if str(p.get("status")) != "disabled"}
    prev = await ctx.mem_get("chg.roles.snap", None)
    last_t = float(await ctx.mem_get("chg.roles.t", 0) or 0)
    await ctx.mem_set("chg.roles.snap", snap_now)
    await ctx.mem_set("chg.roles.t", ctx.now)
    if not isinstance(prev, dict):
        return []                          # 第一次只记快照
    by_uid = {str(p["user_id"]): p for p in people}
    actors = await _role_actors(ctx, last_t or (ctx.now - 600))
    who = actor_name(actors[0], people) if actors else "未记录操作人"
    out: list[Finding] = []
    for uid, role in snap_now.items():
        old = prev.get(uid)
        if old == role:
            continue
        r_new, r_old = ROLE_RANK.get(role, 0), ROLE_RANK.get(str(old), -1) if old is not None else -1
        nm = display_name(by_uid.get(uid))
        key = f"chg.role:{uid}:{role}"
        if role == "boss":
            out.append(Finding(code="chg.roles", key=key, severity="high", title=T_NEW_BOSS,
                               detail=f"{nm}现在是老板账号（操作人：{who}）。老板能看全部数据、改全部设置——"
                                      "如果不是您安排的，请马上到「员工与权限」核实。",
                               params={"who": who, "name": nm, "role": ROLE_CN["boss"]}, ttl=EVENT_TTL))
        elif (old is None and role == "manager") or (old is not None and r_new > r_old):
            sev = "medium" if r_new >= 2 else "low"    # 调成经理 = 要留意；批准新人当销售 / 运营 = 只记一笔
            if old is None:
                det = f"新增了经理账号：{nm}（操作人：{who}）。"
            else:
                det = f"{nm}的角色从{ROLE_CN.get(str(old), '只读')}调成了{ROLE_CN.get(role, role)}（操作人：{who}）。"
            out.append(Finding(code="chg.roles", key=key, severity=sev, title=T_ROLE_UP, detail=det,
                               params={"who": who, "name": nm, "role": ROLE_CN.get(role, role)}, ttl=EVENT_TTL))
        elif old is not None and r_new < r_old:
            out.append(Finding(code="chg.roles", key=key, severity="low", title=T_ROLE_DOWN,
                               detail=f"{nm}的角色从{ROLE_CN.get(str(old), '只读')}调成了{ROLE_CN.get(role, role)}"
                                      f"（操作人：{who}）。",
                               params={"who": who, "name": nm, "role": ROLE_CN.get(role, role)}, ttl=EVENT_TTL))
    return out


# ── A·3 功能权限 ──────────────────────────────────────────────────────────────
@argus.check("chg.capability", category="settings", every=300, label="功能权限")
async def check_capability(ctx: Ctx) -> list[Finding] | None:
    from poc_pharma.db import db_client
    from poc_pharma.shared import capability_policy as cp  # 只读常量（界面名）——不调它的任何函数
    try:
        async with db_client.get_connection() as conn:
            args: list[Any] = []
            q = ("SELECT enterprise_id, subject, group_key, allowed, updated_by, updated_at "
                 "FROM capability_policy")
            if ctx.eid is not None:
                q += " WHERE enterprise_id = $1"
                args.append(int(ctx.eid))
            elif ctx.multi:
                return []
            rows = await conn.fetch(q + " ORDER BY updated_at", *args)
    except Exception as exc:  # noqa: BLE001
        if "does not exist" in str(exc) or type(exc).__name__ == "UndefinedTableError":
            return []                      # 从没设过 = 表都没建
        return None
    seen = str(await ctx.mem_get("chg.cap.seen", "") or "")
    newest = seen
    first_run = not seen
    people = await _people_safe(ctx.eid if ctx.multi else None)
    by_uid = {str(p["user_id"]): p for p in people}
    out: list[Finding] = []
    for r in rows or []:
        ts = r["updated_at"]
        tss = ts.isoformat() if isinstance(ts, datetime) else str(ts or "")
        newest = max(newest, tss)
        if first_run or (seen and tss <= seen):
            continue
        g = str(r["group_key"] or "")
        gname = cp.GROUPS.get(g, (g,))[0]
        kind, _, who_id = str(r["subject"] or "").partition(":")
        if kind == "role":
            subj = f"所有{cp.ROLE_CN.get(who_id, '员工')}"
        else:
            subj = display_name(by_uid.get(who_id))
        actor = actor_name(r["updated_by"], people)
        allowed = bool(r["allowed"])
        out.append(Finding(
            code="chg.capability",
            key=f"chg.cap:{hashlib.sha256(str(r['subject']).encode()).hexdigest()[:10]}:{g}:{_ts_key(tss)}",
            severity="medium" if allowed else "low", title=T_CAP_OPEN if allowed else T_CAP_CLOSE,
            detail=f"{actor}在{_ts_text(ts)}把{subj}的「{gname}」设成了{'能用' if allowed else '不能用'}。",
            params={"who": actor, "capability": gname}, ttl=EVENT_TTL))
    await ctx.mem_set("chg.cap.seen", newest or datetime.now().isoformat())
    return out


# ── C 审计记录完整性 ────────────────────────────────────────────────────────────
@argus.check("chk.audit_chain", category="settings", every=86400, scope="instance", label="审计记录完整性")
async def check_audit_chain(ctx: Ctx) -> list[Finding] | None:
    if os.getenv("AUDIT_DB", "1") == "0":
        return None                        # 没落库就没有链可验
    try:
        from poc_pharma.shared.observability import verify_chain
        res = await verify_chain(limit=5000)
    except Exception:  # noqa: BLE001
        return None
    await ctx.mem_set("chk.chain.last", {"ok": bool(res.get("ok")), "checked": int(res.get("checked") or 0),
                                         "at": ctx.now})
    if res.get("ok"):
        return []
    n = int(res.get("checked") or 0)
    return [Finding(code="chk.audit_chain", key="chk.chain", severity="high", title=T_CHAIN,
                    detail=f"重算最近 {n} 条操作记录时发现有记录被改动或删除的痕迹。"
                           "请联系服务方核查，在此之前不要清理服务器上的任何数据。",
                    params={"checked": n})]


__all__ = ["ENV_FLAGS", "PANEL_FLAGS", "actor_name", "check_audit_chain", "check_capability", "check_flags",
           "check_roles", "display_name"]
