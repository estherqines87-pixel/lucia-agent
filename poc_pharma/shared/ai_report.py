"""AI 同事月度表现报告。

一个月一张表、按同事分行（Nova / Aria / Iris / Atlas / Ann / Esther；其余后台用量并成「后台与其它」）：
  · 办成的事 / 没办成 / 被安全规则拦下：匿名统计的工具结果计数（`flywheel_signals`·只有计数·没有原文）；
  · 转给真人：对外客服 Ann 把访客转给真人同事的次数（本模块计数表·新接点 `note_handoff`）；
  · 交审批：同事建的审批单（`audit_log` 的 approval_submitted）；
  · 被纠正：用户紧接着明确说「不对 / 错了 / 你搞错了」这类话的次数（本模块计数表·`note_user_turn`·只记次数、不存原话），
    加上输出质检改写 / 弃稿的次数（`audit_log` reviewer_revised / reviewer_discarded）；
  · 花了多少积分：本机用量表按同事汇总（私有化客户机本机不扣分 → 总数从中央拉，按同事只给次数）。
部署口径诚实：中央多租户（托管）里匿名统计与留痕不分企业 → 这几列标「这套部署下统计不到」，绝不拿别家的数冒充。
只出数字与同事名（积分口径·不出模型名 / 厂商 / tokens）；价格红线正交（不碰任何价格与产品）。绝不抛给调用方。
"""
from __future__ import annotations

import os
import re
from datetime import UTC, date
from typing import Any

MIGRATION_FILE = "0051_ai_report_counters.sql"
FLAG = "FF_AI_MONTHLY_REPORT"

DDL = """
CREATE TABLE IF NOT EXISTS ai_report_counters (
    month          CHAR(7)      NOT NULL,
    enterprise_id  INTEGER      NOT NULL DEFAULT 0,
    agent          VARCHAR(24)  NOT NULL,
    metric         VARCHAR(24)  NOT NULL,
    n              BIGINT       NOT NULL DEFAULT 0,
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (month, enterprise_id, agent, metric)
);
"""

AGENTS: dict[str, str] = {"orchestrator": "Nova", "sales": "Aria", "client": "Iris", "cockpit": "Atlas",
                          "concierge": "Ann", "secretary": "Esther"}
OTHER = "其它"
NOTE = ("被纠正＝用户明确说「不对 / 错了」的次数加输出质检改写的次数；转给真人＝对外客服把访客转给同事的次数。"
        "只统计次数，不保存任何对话原文。")
METRICS = ("handoff", "corrected")

# 「被纠正」：只认用户**明确否定上一条回答**的说法（句首或「你…错了」），不猜语气；中 / 英 / 马三语。
_CORRECT_RX = re.compile(
    r"^\s*(不对|错了|不是这样|不是的|搞错了|说错了|算错了|写错了|弄错了|有误|不准确|不正确)"
    r"|你(说|算|写|搞|弄|理解|记)错了"
    r"|^\s*(that'?s\s+(wrong|not\s+right|incorrect)|wrong[.!,\s]|incorrect[.!,\s]|you'?re\s+wrong|that\s+is\s+wrong)"
    r"|^\s*(salah|tak\s+betul|tidak\s+betul|bukan\s+begitu|silap)\b",
    re.IGNORECASE)

_READY = False
_TASKS: set[Any] = set()


def enabled_for(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return os.getenv(FLAG, "1") != "0"


def is_correction(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and len(t) <= 400 and bool(_CORRECT_RX.search(t))


def month_of(d: date | None = None) -> str:
    d = d or date.today()
    return f"{d.year:04d}-{d.month:02d}"


def valid_month(m: Any) -> bool:
    return isinstance(m, str) and bool(re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", m))


def month_range(m: str) -> tuple[date, date]:
    y, mo = int(m[:4]), int(m[5:7])
    start = date(y, mo, 1)
    end = date(y + (mo == 12), 1 if mo == 12 else mo + 1, 1)
    return start, end


def prev_month(m: str) -> str:
    y, mo = int(m[:4]), int(m[5:7])
    return f"{y - 1:04d}-12" if mo == 1 else f"{y:04d}-{mo - 1:02d}"


def _agent_key(agent: str) -> str:
    a = (agent or "").strip().lower()
    return a if a in AGENTS else OTHER


async def _ensure(conn: Any) -> None:
    global _READY
    if _READY:
        return
    from poc_pharma.shared import ddl_guard
    await ddl_guard.run(conn, DDL, label="AI 同事月报计数")
    _READY = True


async def _eid_of(chat_id: str | None) -> int | None:
    """对话中枢会话 dash:{企业}:… 直接认；其余（飞书 / 企微 / 客服）按单租户本机企业；多租户认不出 → None（不记）。"""
    m = re.match(r"^dash:(\d+):", str(chat_id or ""))
    if m:
        return int(m.group(1))
    try:
        from poc_pharma.shared import tenant
        if tenant.is_multi_tenant_sync():
            return None
        return await tenant.own_eid()
    except Exception:  # noqa: BLE001
        return None


async def bump(eid: int | None, agent: str, metric: str, n: int = 1) -> None:
    if eid is None or metric not in METRICS or n <= 0:
        return
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await _ensure(conn)
            await conn.execute(
                "INSERT INTO ai_report_counters(month, enterprise_id, agent, metric, n) VALUES($1,$2,$3,$4,$5) "
                "ON CONFLICT (month, enterprise_id, agent, metric) DO UPDATE SET "
                "n = ai_report_counters.n + EXCLUDED.n, updated_at = NOW()",
                month_of(), int(eid), _agent_key(agent), metric, int(n))
    except Exception as exc:  # noqa: BLE001 - 计数失败绝不影响对话
        print(f"[ai_report] 计数失败(忽略): {type(exc).__name__}")


def _spawn(coro: Any) -> None:
    try:
        import asyncio
        t = asyncio.get_running_loop().create_task(coro)
        _TASKS.add(t)
        t.add_done_callback(_TASKS.discard)
    except RuntimeError:
        coro.close()


def note_user_turn(agent: str, user_text: str, chat_id: str | None) -> None:
    """chat_memory.append 咽喉顺路调：用户这句话是不是在纠正上一条回答。只判、只记次数（原话不出这个函数）。"""
    if not is_correction(user_text):
        return
    try:   # 机器拼的会话（条件触发派活 / 试验场 / 转达 / 目标续跑）不是人在纠正，不记
        from poc_pharma.shared import auto_memory
        if auto_memory.is_machine_authored(chat_id):
            return
    except Exception:  # noqa: BLE001
        pass

    async def _go() -> None:
        eid = await _eid_of(chat_id)
        if eid is not None and enabled_for(eid):
            await bump(eid, agent, "corrected")
    _spawn(_go())


def note_handoff(agent: str = "concierge", eid: int | None = None) -> None:
    """对外客服把访客转给真人：记一次「转给真人」。"""
    async def _go() -> None:
        e = eid if eid is not None else await _eid_of(None)
        if e is not None and enabled_for(e):
            await bump(e, agent, "handoff")
    _spawn(_go())


# ───────────────────────── 出报告 ─────────────────────────
def _blank() -> dict[str, Any]:
    return {"done": 0, "failed": 0, "blocked": 0, "handoff": 0, "approvals": 0, "corrected": 0,
            "reviewer_fixed": 0, "points": 0, "calls": 0}


async def _rows(sql: str, *args: Any) -> list[Any]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        return list(await conn.fetch(sql, *args))


async def _central_points(m: str) -> int | None:
    """私有化客户机：从中央拉本企业这个月的扣分合计（/config/points?usage=N 的按天明细里挑本月）。拉不到 → None。"""
    from poc_pharma.shared import commerce_client as cc
    start, end = month_range(m)
    days = (date.today() - start).days + 1
    if days <= 0 or days > 90:
        return None
    code, data = await cc.call("GET", "/config/points", params={"usage": days})
    u = (data or {}).get("usage") if code == 200 and isinstance(data, dict) else None
    if not isinstance(u, dict) or not isinstance(u.get("daily"), list):
        return None
    tot = 0
    for d in u["daily"]:
        try:
            dd = date.fromisoformat(str(d.get("day")))
        except (TypeError, ValueError):
            continue
        if start <= dd < end:
            tot += int(d.get("points") or 0)
    return tot


async def build(eid: int, month: str) -> dict[str, Any]:
    """一个企业一个月的报告。每一路独立兜底：某一路读不到就标进 unavailable，不让整张表报错。"""
    from poc_pharma.shared import points as _pts
    from poc_pharma.shared import tenant
    start, end = month_range(month)
    multi = tenant.is_multi_tenant_sync()
    projected = _pts.is_projection_client()
    by: dict[str, dict[str, Any]] = {k: _blank() for k in list(AGENTS) + [OTHER]}
    unavailable: list[str] = []

    if multi:
        unavailable += ["done", "approvals", "reviewer_fixed"]
    else:
        try:
            for r in await _rows("SELECT agent, quality, SUM(count) AS c, SUM(risk_blocks + redline_blocks) AS b "
                                 "FROM flywheel_signals WHERE day >= $1 AND day < $2 GROUP BY agent, quality",
                                 start, end):
                a = by[_agent_key(r["agent"])]
                c = int(r["c"] or 0)
                if r["quality"] in ("ok", "retry"):
                    a["done"] += c
                elif r["quality"] == "blocked":
                    a["blocked"] += c
                else:
                    a["failed"] += c
        except Exception:  # noqa: BLE001
            unavailable.append("done")
        try:
            for r in await _rows("SELECT event, COALESCE(fields->>'agent','') AS agent, COUNT(*) AS c FROM audit_log "
                                 "WHERE ts >= $1 AND ts < $2 AND event IN ('approval_submitted','reviewer_revised',"
                                 "'reviewer_discarded') GROUP BY event, agent", start, end):
                a = by[_agent_key(r["agent"])]
                if r["event"] == "approval_submitted":
                    a["approvals"] += int(r["c"] or 0)
                else:
                    a["reviewer_fixed"] += int(r["c"] or 0)
        except Exception:  # noqa: BLE001
            unavailable += ["approvals", "reviewer_fixed"]
    try:
        for r in await _rows("SELECT agent, metric, n FROM ai_report_counters WHERE month=$1 AND enterprise_id=$2",
                             month, int(eid)):
            if r["metric"] in METRICS:
                by[_agent_key(r["agent"])][r["metric"]] += int(r["n"] or 0)
    except Exception:  # noqa: BLE001 - 表还没建（这个月还没人纠正过）＝0，不算读不到
        pass
    try:
        if multi:
            q = ("SELECT agent, SUM(points) AS p, SUM(calls) AS c FROM vendor_usage WHERE day >= $1 AND day < $2 "
                 "AND enterprise_id = $3 GROUP BY agent")
            usage = await _rows(q, start, end, int(eid))
        else:
            usage = await _rows("SELECT agent, SUM(points) AS p, SUM(calls) AS c FROM vendor_usage "
                                "WHERE day >= $1 AND day < $2 GROUP BY agent", start, end)
        for r in usage:
            a = by[_agent_key(r["agent"])]
            a["points"] += int(r["p"] or 0)
            a["calls"] += int(r["c"] or 0)
    except Exception:  # noqa: BLE001
        unavailable.append("points")
    total_points: int | None = sum(v["points"] for v in by.values())
    if projected:
        # 私有化客户机本机不扣分（中央网关是唯一计费权威）：总数从中央拉，按同事只给次数
        total_points = await _central_points(month)
        for v in by.values():
            v["points"] = None
        if total_points is None and "points" not in unavailable:
            unavailable.append("points_total")
    rows = []
    for k, v in by.items():
        if not any(x for x in v.values() if isinstance(x, int)):
            continue
        rows.append({"agent": k, "name": AGENTS.get(k, "后台与其它"), **v})
    tot = _blank()
    for v in by.values():
        for f in tot:
            if isinstance(v.get(f), int):
                tot[f] += int(v[f])
    tot["points"] = total_points
    out = {"month": month, "enterprise_id": int(eid), "agents": rows, "totals": tot,
           "unavailable": sorted(set(unavailable)), "per_agent_points": not projected,
           "note": NOTE}
    auto = await _automation(eid, start, end)
    if auto is not None:
        out["automation"] = auto
    return out


async def _automation(eid: int, start: date, end: date) -> dict[str, Any] | None:
    """这个月 AI 自动办了多少（AI 工作日志·只有计数与估算·写明估算）。没开 / 没有 / 读不到 → None（报告不多这一段）。"""
    try:
        from datetime import datetime, time

        from poc_pharma.shared import ai_worklog
        if not ai_worklog.enabled():
            return None
        rep = await ai_worklog.value_report(int(eid), since=datetime.combine(start, time.min, tzinfo=UTC),
                                            until=datetime.combine(end, time.min, tzinfo=UTC))
        return rep if (rep.get("done") or rep.get("failed")) else None
    except Exception:  # noqa: BLE001
        return None


def summary_text(rep: dict[str, Any]) -> str:
    """月初推给老板的一句话（只有数字·积分口径）。"""
    t = rep.get("totals") or {}
    pts = t.get("points")
    pts_txt = f"花了 {int(pts):,} 积分" if isinstance(pts, int) else "积分用量暂时统计不到"
    return (f"{rep.get('month')} AI 同事月报：办成 {int(t.get('done') or 0):,} 件，转给真人 {int(t.get('handoff') or 0):,} 次，"
            f"交审批 {int(t.get('approvals') or 0):,} 次，被纠正 {int(t.get('corrected') or 0) + int(t.get('reviewer_fixed') or 0):,} 次，"
            f"{pts_txt}。在「AI 同事月报」里看每位同事的明细。")


async def push_last_month(today: date | None = None) -> int:
    """每月 1 日起推上个月的报告给老板与经理（每企业每月只推一次·按通知去重）。返回推了几家。"""
    today = today or date.today()
    m = prev_month(month_of(today))
    from poc_pharma.shared import secretary_outbox, tenant
    eids: list[int] = []
    try:
        if tenant.is_multi_tenant_sync():
            eids = [int(r["enterprise_id"]) for r in await _rows(
                "SELECT enterprise_id FROM enterprises WHERE status='active'")]
        else:
            own = await tenant.own_eid()
            eids = [int(own)] if own else []
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for eid in eids:
        if not enabled_for(eid):
            continue
        try:
            r = await secretary_outbox._get_redis()
            if not await r.set(f"aireport:pushed:{eid}:{m}", "1", nx=True, ex=40 * 86400):
                continue
        except Exception:  # noqa: BLE001 - 去重键写不了就不推（宁可少一条也别每小时刷屏）
            continue
        rep = await build(eid, m)
        if not rep["agents"]:
            continue
        await secretary_outbox.notify_secretary(summary_text(rep), from_agent="team", eid=eid, audience="all",
                                                dedup=f"aireport:{m}")
        n += 1
    return n


async def loop() -> None:
    """main 生命周期里：每小时看一次，月初推上个月的报告（每企业每月一次）。"""
    import asyncio
    await asyncio.sleep(120)
    while True:
        try:
            if date.today().day <= 3:
                await push_last_month()
        except Exception as exc:  # noqa: BLE001
            print(f"[ai_report] 月报推送一轮失败(下轮再来): {type(exc).__name__}")
        await asyncio.sleep(3600)
