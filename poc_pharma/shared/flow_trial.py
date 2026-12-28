"""自动化流程试跑：先用假单子把一个业务流程从头跑一遍，看每一步会怎么推进、会做什么——**一行真数据都不写**。也是将来「插件
沙箱」的底子：流程里的每个动作都要在动作登记表里登记过、而且都只能「模拟」，没登记的动作试跑直接拒绝。

怎么跑（不改流程引擎本身）：
- 模板就是流程引擎用的那份（`flow_engine.load_template`·poc_pharma/flows/*.yaml）；
- 自动判定的步骤调的就是引擎**真的判定函数**（`flow_engine.CHECKERS`：客户画像已建 / 协议已录 / 首单已落），只是把数据库换成一个
  按「假单子」现编的内存库（`TrialConn`·只认这三种查询；任何写语句直接抛错＝试跑碰不到真库）；
- 人工确认的步骤：试跑里可选「当作已确认、接着往下看」或「停在这一步」；
- 每一步列出**会做的事**（推进流程进度 / 同步飞书流程看板 / 超过 N 天没动提醒老板）——试跑只记录、一件都不做。
结果记一条演练记录（drill_runs·kind=flow）。不碰任何价格、价格红线逻辑（流程引擎本来就不含价格）。
"""
from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

SUBJECT = "试跑用假客户"
MSG: dict[str, str] = {
    "no_template": "没有这个流程模板",
    "unknown_action": "流程里有没登记的动作，试跑拒绝（插件沙箱只认登记过的动作）",
    "write_blocked": "试跑碰到了写数据的操作，已拦下",
}
WAIT_TEXT: dict[str, str] = {
    "customer_profile": "等：给这个客户建好客户画像", "customer_agreement": "等：录入这个客户的协议",
    "first_order": "等：这个客户下第一单",
}


class TrialError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message, self.status = message, status


class TrialConn:
    """按「假单子」现编的只读内存库：只认流程判定那三种查询；写语句一律抛错（试跑碰不到真库）。"""

    def __init__(self, facts: dict[str, bool]) -> None:
        self.facts = facts
        self.queries: list[str] = []
        now = datetime.now(UTC)
        self._row = {"updated_at": now, "created_at": now, "order_date": now}

    def _guard(self, sql: str) -> None:
        head = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
        if head not in ("SELECT", "WITH"):
            raise TrialError(MSG["write_blocked"], 500)
        self.queries.append(sql)

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        self._guard(sql)
        s = " ".join(sql.split())
        if "FROM customer_profiles" in s:
            return dict(self._row) if self.facts.get("customer_profile") else None
        if "FROM customer_agreements" in s:
            return dict(self._row) if self.facts.get("customer_agreement") else None
        if "FROM orders" in s:
            return dict(self._row) if self.facts.get("first_order") else None
        return None

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        row = await self.fetchrow(sql, *args)
        return [row] if row else []

    async def fetchval(self, sql: str, *args: Any) -> Any:
        row = await self.fetchrow(sql, *args)
        return next(iter(row.values())) if row else None

    async def execute(self, sql: str, *args: Any) -> str:
        self._guard(sql)
        return "SELECT 0"


# ── 动作登记表（插件沙箱的底子）：每个动作只有「模拟」——描述会做什么，不做 ─────────────────────────
Simulator = Callable[[dict[str, Any], dict[str, Any]], Awaitable[list[str]]]
ACTIONS: dict[str, Simulator] = {}


def register_action(name: str, simulate: Simulator) -> None:
    """登记一个流程动作（将来插件也只能经这里登记·只给模拟函数）。"""
    if not name or not name.replace("_", "").isalnum():
        raise ValueError("动作名不合法")
    ACTIONS[name] = simulate


async def _sim_progress(step: dict[str, Any], ctx: dict[str, Any]) -> list[str]:
    out = ["推进流程进度（试跑不写库）"]
    if ctx.get("feishu"):
        out.append("同步飞书流程看板（试跑不写）")
    return out


async def _sim_sla(step: dict[str, Any], ctx: dict[str, Any]) -> list[str]:
    days = step.get("sla_days")
    return [f"超过 {int(days)} 天没动会提醒老板"] if isinstance(days, int | float) and days else []


register_action("advance", _sim_progress)
register_action("sla_watch", _sim_sla)


def facts_from(scenario: dict[str, Any] | None) -> dict[str, bool]:
    sc = scenario or {}
    return {k: bool(sc.get(k, True)) for k in ("customer_profile", "customer_agreement", "first_order")}


async def run(template_key: str, scenario: dict[str, Any] | None = None, *, confirm_manual: bool = True,
              eid: int | None = None, by: str = "", record: bool = True) -> dict[str, Any]:
    from poc_pharma.shared import flow_engine
    tpl = flow_engine.load_template(str(template_key or ""))
    if not tpl:
        raise TrialError(MSG["no_template"], 404)
    for st in tpl["steps"]:
        for a in st.get("actions") or []:
            if a not in ACTIONS:
                raise TrialError(MSG["unknown_action"])
    facts = facts_from(scenario)
    conn = TrialConn(facts)
    ctx = {"feishu": bool(os.getenv("FEISHU_APP_ID")), "eid": eid}
    steps: list[dict[str, Any]] = []
    stopped_at: int | None = None
    for i, st in enumerate(tpl["steps"]):
        check = str(st.get("check", "manual"))
        checker = flow_engine.CHECKERS.get(check)
        will: list[str] = []
        for a in ["sla_watch", *list(st.get("actions") or [])]:
            will += await ACTIONS[a](st, ctx)
        if checker is None:
            status = "manual_ok" if confirm_manual else "manual_wait"
            evidence = "人工确认（试跑中视为已确认）" if confirm_manual else "需要人工确认（带说明推进）"
        else:
            ev = await checker(conn, SUBJECT, eid)
            status = "auto_ok" if ev else "auto_wait"
            evidence = ev or WAIT_TEXT.get(check, "等：系统里出现这一步的凭据")
        if status in ("auto_ok", "manual_ok"):
            will = (await ACTIONS["advance"](st, ctx)) + will
        steps.append({"index": i + 1, "key": st.get("key"), "name": st.get("name"), "role": st.get("role", ""),
                      "check": "manual" if checker is None else "auto", "status": status, "evidence": evidence,
                      "will_do": will, "hint": str(st.get("hint") or "")[:300]})
        if status in ("auto_wait", "manual_wait"):
            stopped_at = i + 1
            break
    done = stopped_at is None
    out = {"template": tpl["key"], "name": tpl.get("name", tpl["key"]), "total": len(tpl["steps"]), "facts": facts,
           "steps": steps, "done": done, "stopped_at": stopped_at, "queries": len(conn.queries), "writes": 0}
    if record:
        from poc_pharma.shared import drill_runs
        await drill_runs.record(eid, "flow", "passed" if done else "partial",
                                {"template": tpl["key"], "done": done, "stopped_at": stopped_at, "facts": facts}, by=by)
    return out


__all__ = ["ACTIONS", "MSG", "TrialConn", "TrialError", "facts_from", "register_action", "run"]
