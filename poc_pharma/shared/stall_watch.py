"""停滞巡检（全系统时间戳 组）——「有时间戳但没人拿来做事」的三处流程补上提醒。

盘点发现三张表都有时间，但没人看着它：
- approval_requests.created_at：单子建了喊过一次老板，之后挂多久都没下文（B1）；
- agent_goals.updated_at：长期目标续跑停了（服务不在/员工一直忙/开关关）谁也不知道（B2）；
- flow_instances.updated_at：客户流程停在某一步几周，只有晨会巡检群播一句，老板端零提醒（B3）。

三条纪律：
1. **fail-soft**：每个入口整体 try/except，返回统计 dict，绝不抛——定时器/建单/批单/推进主路径
   永远不因提醒失败受影响。
2. **只提醒一次**：各表各自一列水位（reminded_at / stall_notified_at），写了就不重复催；
   超过「再催间隔」才催第二遍。水位只在通知真送达后才写（没送到下轮再试）。
3. **按企业分桶**：多租户下按 enterprise_id 各发各的（无归属行 fail-closed 跳过·宁少一条）；
   单租户全并一桶（eid=None 与本企业等价·键名逐字节不变）。
老板可见文案=大白话，处理入口同建单通知口径（Lucia「经营概览 → 待我审批」/飞书回「批准 N」），
绝不出现命令行。价格红线正交：本模块只搬运单号/客户名/目标标题，不碰任何价格。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.db.db_client import get_connection

_FROM = "Nova"   # 三类提醒都以中控身份发（编排+风控是她的本职）
# 补齐 nova / 价格页 / 发布 / 账户——认不出的一律「AI 员工」，绝不把内部代号原样给老板看
_PERSONA = {"sales": "Aria", "client": "Iris", "cockpit": "Atlas", "secretary": "Esther",
            "orchestrator": "Nova", "nova": "Nova", "concierge": "Ann",
            "price_page": "价格管理", "content_pub": "内容中心", "account": "账户管理",
            "outbound": "对外发送", "open_api": "开放接口"}


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def _multi() -> bool:
    try:
        from poc_pharma.shared import tenant
        return bool(tenant.is_multi_tenant_sync())
    except Exception:  # noqa: BLE001
        return False


def _bucket(eid: Any, multi: bool) -> tuple[bool, int | None]:
    """返回 (要不要发, 分桶 eid)。单租户全并一桶；多租户无归属 → 不发（fail-closed）。"""
    if not multi:
        return True, None
    try:
        return (True, int(eid)) if eid is not None else (False, None)
    except (TypeError, ValueError):
        return False, None


async def _notify(text: str, eid: int | None) -> bool:
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        return bool(await notify_secretary(text, _FROM, eid=eid))
    except Exception:  # noqa: BLE001
        return False


def _age_cn(seconds: Any) -> str:
    """秒 → 「1 天 3 小时」/「2 天」/「5 小时」（不足 1 小时按 1 小时算）。"""
    try:
        s = max(0, int(float(seconds or 0)))
    except (TypeError, ValueError):
        s = 0
    d, rem = divmod(s, 86400)
    h = rem // 3600
    if d and h:
        return f"{d} 天 {h} 小时"
    if d:
        return f"{d} 天"
    return f"{max(1, h)} 小时"


def _days(ts: Any) -> int:
    try:
        from poc_pharma.shared.clock import days_ago
        return int(days_ago(ts) or 0)
    except Exception:  # noqa: BLE001
        return 0


# ── B1 待审批单超时提醒（每小时）────────────────────────────────────────────

async def remind_pending_approvals() -> dict[str, int]:
    """PENDING 超过 APPROVAL_REMIND_HOURS（默认 24）小时且没催过（或上次催已超
    APPROVAL_REMIND_AGAIN_HOURS=48 小时）的单 → 按企业一条汇总催老板 → 写 reminded_at。"""
    stat = {"found": 0, "notified": 0, "marked": 0}
    try:
        hours = _env_int("APPROVAL_REMIND_HOURS", 24)
        again = _env_int("APPROVAL_REMIND_AGAIN_HOURS", 48)
        from poc_pharma.shared import approval_gate, org_route
        await approval_gate._ensure_schema()   # 老库补 reminded_at 列（幂等）
        # 组织架构：按上级走、当前还在某位上级手里的单（assignee_uid 有值）改由 approval_chain.sweep催那一级的人、超时自动上送—
        # —这里只催老板层的（legacy 单 assignee_uid 恒空＝与原来同一批）。总闸关着时照旧全催老板。
        mine = " AND assignee_uid IS NULL" if org_route.policy_on() else ""
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT ticket_id, agent, task_text, enterprise_id, payload, "
                "EXTRACT(EPOCH FROM (now() - created_at)) AS age_s "
                "FROM approval_requests WHERE status='PENDING' AND NOT COALESCE(is_test, FALSE) "
                "AND created_at < now() - ($1::int * interval '1 hour') "
                "AND (reminded_at IS NULL OR reminded_at < now() - ($2::int * interval '1 hour'))"
                f"{mine} ORDER BY created_at ASC LIMIT 200", hours, again)
        rows = [dict(r) for r in rows or []]
        stat["found"] = len(rows)
        if not rows:
            return stat
        multi = _multi()
        buckets: dict[int | None, list[dict[str, Any]]] = {}
        for r in rows:
            ok, key = _bucket(r.get("enterprise_id"), multi)
            if ok:
                buckets.setdefault(key, []).append(r)
        # 英文客户批第二轮：同一家企业里按单子的语种各汇一条（建单语种 → 原话 → 中文）；中文那一条与原来一字不差
        try:
            from poc_pharma.shared import approval_lang as _aln
        except Exception:  # noqa: BLE001
            _aln = None   # type: ignore[assignment]
        split: list[tuple[int | None, str, list[dict[str, Any]]]] = []
        for eid, items0 in buckets.items():
            by_lang: dict[str, list[dict[str, Any]]] = {}
            for r in items0:
                lg = "zh"
                if _aln is not None and str(r.get("agent") or "") not in approval_gate.STRUCTURED_AGENTS:
                    lg = _aln.ticket_lang_sync(r)
                by_lang.setdefault(lg, []).append(r)
            for lg in ("zh", "en", "ms"):
                if by_lang.get(lg):
                    split.append((eid, lg, by_lang[lg]))
        marked: list[int] = []
        for eid, lg, items in split:
            if lg != "zh" and _aln is not None:
                hint_l = await approval_gate.decide_hint(int(items[0]["ticket_id"]))
                if await _notify(_aln.stall_digest(items, _PERSONA, hint_l, lg), eid):
                    stat["notified"] += 1
                    marked += [int(r["ticket_id"]) for r in items]
                continue
            lines = []
            for r in items[:10]:
                who = _PERSONA.get(str(r.get("agent") or ""), "AI 员工")
                task = str(r.get("task_text") or "").replace("\n", " ").strip()[:30]
                lines.append(f"#{int(r['ticket_id'])} {who}·{task}（挂了 {_age_cn(r.get('age_s'))}）")
            more = f"\n……还有 {len(items) - 10} 张" if len(items) > 10 else ""
            first = int(items[0]["ticket_id"])
            hint = await approval_gate.decide_hint(first)   # 只写客户真接通了的渠道
            text = (f"⏰ 有 {len(items)} 张审批单挂了超过一天没处理：\n" + "\n".join(lines) + more +
                    "\n处理：Lucia「经营概览 → 待我审批」一键批/驳" + (f"；{hint}。" if hint else "。"))
            if await _notify(text, eid):
                stat["notified"] += 1
                marked += [int(r["ticket_id"]) for r in items]
        if marked:
            async with get_connection() as conn:
                await conn.execute(
                    "UPDATE approval_requests SET reminded_at=now() WHERE ticket_id = ANY($1::int[])",
                    marked)
            stat["marked"] = len(marked)
    except Exception as exc:  # noqa: BLE001 - 提醒失败绝不影响审批主路径/调度器
        print(f"[stall_watch] 审批超时提醒失败(忽略): {type(exc).__name__}")
    return stat


# ── B2 长期目标停滞（每天）───────────────────────────────────────────────────

async def check_goal_stalls() -> dict[str, int]:
    """active 目标 updated_at 早于 GOALS_STALL_DAYS（默认 7）天 → 提醒老板一次（再提醒间隔
    GOALS_STALL_AGAIN_DAYS 默认 7）→ 写 stall_notified_at。"""
    stat = {"found": 0, "notified": 0, "marked": 0}
    try:
        days = _env_int("GOALS_STALL_DAYS", 7)
        again = _env_int("GOALS_STALL_AGAIN_DAYS", 7)
        from poc_pharma.shared import goals
        async with get_connection() as conn:
            await goals._ensure_schema(conn)   # 老库补 stall_notified_at 列（幂等）
            rows = await conn.fetch(
                "SELECT goal_id, enterprise_id, agent, objective, updated_at "
                "FROM agent_goals WHERE status='active' "
                "AND updated_at < now() - ($1::int * interval '1 day') "
                "AND (stall_notified_at IS NULL OR stall_notified_at < now() - ($2::int * interval '1 day')) "
                "ORDER BY updated_at ASC LIMIT 50", days, again)
        rows = [dict(r) for r in rows or []]
        stat["found"] = len(rows)
        if not rows:
            return stat
        multi = _multi()
        buckets: dict[int | None, list[dict[str, Any]]] = {}
        for r in rows:
            ok, key = _bucket(r.get("enterprise_id"), multi)
            if ok:
                buckets.setdefault(key, []).append(r)
        marked: list[int] = []
        for eid, items in buckets.items():
            lines = []
            for r in items:
                who = _PERSONA.get(str(r.get("agent") or ""), "AI 员工")
                title = str(r.get("objective") or "").replace("\n", " ").strip()[:40]
                n = max(days, _days(r.get("updated_at")))
                lines.append(f"{who} 的长期目标『{title}』已经 {n} 天没有进展")
            if len(lines) == 1:
                text = f"💤 {lines[0]}，要不要看看是不是卡住了？后台「长期目标」里可以看进展或先暂停。"
            else:
                text = (f"💤 有 {len(lines)} 个长期目标好几天没进展了，要不要看看是不是卡住了？\n" +
                        "\n".join(f"· {ln}" for ln in lines) +
                        "\n后台「长期目标」里可以看进展或先暂停。")
            if await _notify(text, eid):
                stat["notified"] += 1
                marked += [int(r["goal_id"]) for r in items]
        if marked:
            async with get_connection() as conn:
                await conn.execute(
                    "UPDATE agent_goals SET stall_notified_at=now() WHERE goal_id = ANY($1::int[])",
                    marked)
            stat["marked"] = len(marked)
    except Exception as exc:  # noqa: BLE001
        print(f"[stall_watch] 长期目标停滞提醒失败(忽略): {type(exc).__name__}")
    return stat


# ── B3 项目流程停滞（每天）───────────────────────────────────────────────────

async def check_flow_stalls() -> dict[str, int]:
    """running 流程 updated_at 早于 FLOW_STALL_DAYS（默认 14）天 → 提醒老板一次（再提醒间隔
    FLOW_STALL_AGAIN_DAYS 默认 14）→ 写 stall_notified_at。"""
    stat = {"found": 0, "notified": 0, "marked": 0}
    try:
        days = _env_int("FLOW_STALL_DAYS", 14)
        again = _env_int("FLOW_STALL_AGAIN_DAYS", 14)
        from poc_pharma.shared import flow_engine
        async with get_connection() as conn:
            await flow_engine.ensure_table(conn)   # 老库补 stall_notified_at 列（幂等）
            rows = await conn.fetch(
                "SELECT flow_id, template_key, subject, current_step, enterprise_id, updated_at "
                "FROM flow_instances WHERE status='running' "
                "AND updated_at < now() - ($1::int * interval '1 day') "
                "AND (stall_notified_at IS NULL OR stall_notified_at < now() - ($2::int * interval '1 day')) "
                "ORDER BY updated_at ASC LIMIT 50", days, again)
        rows = [dict(r) for r in rows or []]
        stat["found"] = len(rows)
        if not rows:
            return stat
        multi = _multi()
        buckets: dict[int | None, list[dict[str, Any]]] = {}
        for r in rows:
            ok, key = _bucket(r.get("enterprise_id"), multi)
            if ok:
                buckets.setdefault(key, []).append(r)
        marked: list[int] = []
        for eid, items in buckets.items():
            lines = []
            for r in items:
                tpl = flow_engine.load_template(str(r.get("template_key") or "")) or {}
                steps = tpl.get("steps") or []
                cur = int(r.get("current_step") or 0)
                step = steps[cur] if 0 <= cur < len(steps) and isinstance(steps[cur], dict) else {}
                flow_name = str(tpl.get("name") or "")
                step_name = f"「{step['name']}」" if step.get("name") else ""
                role = _PERSONA.get(str(step.get("role") or ""), "")
                n = max(days, _days(r.get("updated_at")))
                ln = (f"客户『{r.get('subject')}』的{flow_name}流程停在第 {cur + 1} 步{step_name}"
                      f"已 {n} 天没动")
                if role:
                    ln += f"（对口：{role}）"
                lines.append(ln)
            if len(lines) == 1:
                text = f"⏸️ {lines[0]}，要不要让对口同事跟进一下？"
            else:
                text = (f"⏸️ 有 {len(lines)} 条客户流程好久没动了，要不要让对口同事跟进一下？\n" +
                        "\n".join(f"· {ln}" for ln in lines))
            if await _notify(text, eid):
                stat["notified"] += 1
                marked += [int(r["flow_id"]) for r in items]
        if marked:
            async with get_connection() as conn:
                await conn.execute(
                    "UPDATE flow_instances SET stall_notified_at=now() WHERE flow_id = ANY($1::int[])",
                    marked)
            stat["marked"] = len(marked)
    except Exception as exc:  # noqa: BLE001
        print(f"[stall_watch] 流程停滞提醒失败(忽略): {type(exc).__name__}")
    return stat
