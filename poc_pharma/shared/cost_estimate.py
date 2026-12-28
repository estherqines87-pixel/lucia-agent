"""开功能前算成本：打开一个开关之前，估每月多花多少积分。只许积分口径；算不出就说算不出（known=False）。

接口约定（会调用）：
    estimate_monthly_points(feature: str, *, enterprise_id: int, params: dict | None = None) -> dict
    → {"points_low": int, "points_high": int, "basis": "人话说明", "known": bool}
同步·零 IO：读本模块的进程内用量缓存。要用本企业真实用量，调用方先 `await refresh_stats(enterprise_id)`（读近 30 天用量·只读）；
没刷新过 / 多企业部署（用量表没有企业维度）→ 只能靠 params 或固定费率，否则 known=False。

怎么估（按顺序，用到哪一步就停）：
  1. 不扣积分的功能（本机查毒 / 隔离与演练只读工具 / 攻防演练规则探针）→ 0~0，known=True；
  2. 这项功能**现在开着、近 30 天有它自己用途的用量记录** → 按实际用量折成一个月（±20%），依据「按你们近 30 天实际用量」；
  3. 有「每次多少积分」与「每月多少次」两个数（params 给的，或从本企业近 30 天记录里推出来的）→ 区间相乘；
  4. 有公开的固定费率（知识库段落背景：约每 1 万字 4~6 积分）且知道量（params.kb_chars_per_month）→ 相乘；
  5. 都没有 → known=False，依据写清楚缺什么。
只碰用量表（vendor_usage）的次数与积分两列；不碰任何价格、价格红线、模型名。客户看到的依据文字一律不出 tokens / 模型名 / 美元。
"""
from __future__ import annotations

import time
from typing import Any

WINDOW_DAYS = 30
# 每项功能：purposes = 用量表 agent 列里属于它的用途代号；driver = 次数随什么走；per = 每个驱动单位多少次调用（低, 高）；
# cls = 没有它自己的记录时，用本企业哪一类调用的平均积分当「每次多少」（light=后台小活 / main=同事作答）
FEATURES: dict[str, dict[str, Any]] = {
    "FF_VIRUS_SCAN": {"zero": True, "name": "外来文件查毒", "why": "查毒在本机进行，不调用 AI"},
    "FF_ISOLATION_CENTER": {"zero": True, "name": "隔离与演练", "why": "试算、预演、以某人视角都只读，不调用 AI"},
    "FF_ATTACK_DRILL": {"zero": True, "name": "常设攻防演练", "why": "只用规则探针，不调用 AI"},
    "FF_CLOCK_CONTEXT": {"zero": True, "name": "告诉 AI 今天几号", "why": "只多一行文字，几乎不增加用量"},
    "FF_AUTO_MEMORY": {"name": "自动记忆", "purposes": ("memory",), "driver": "messages", "per": (0.3, 1.0), "cls": "light"},
    "FF_REVIEWER": {"name": "输出审查员", "purposes": ("reviewer", "reviewer_pre", "review"), "driver": "messages",
                    "per": (1.0, 2.0), "cls": "light"},
    "FF_WEB_LOOKUP": {"name": "联网查询", "purposes": ("web_lookup",), "driver": "messages", "per": (0.03, 0.15),
                      "cls": "light"},
    "FF_TEAM_FEED": {"name": "办成事播报", "purposes": ("team_feed",), "driver": None},
    "FF_KB_CONTEXT": {"name": "资料段落背景", "purposes": ("kb_context",), "driver": "kb_chars", "rate10k": (4, 6)},
    "FF_KB_VISION": {"name": "资料云端看图", "purposes": ("kb_vision",), "driver": None},
    "FF_TRIAL_BENCH": {"name": "AI 同事调教试验场", "purposes": (), "driver": "trials", "per": (2.0, 2.0), "cls": "main"},
    "FF_THINKING": {"name": "先想再答", "purposes": (), "driver": None,
                    "why_unknown": "「先想」的部分算在同事的回答里，单独算不出来"},
    "FF_MORNING_STANDUP": {"name": "早会互聊", "purposes": (), "driver": None,
                           "why_unknown": "早会的用量和同事的其它后台用量记在一起，单独算不出来"},
    "FF_LOOSE_ENDS": {"name": "遗漏巡检", "purposes": (), "driver": None,
                      "why_unknown": "巡检的用量和同事的其它后台用量记在一起，单独算不出来"},
    "FF_TEAM_PULSE": {"name": "白天动态", "purposes": (), "driver": None,
                      "why_unknown": "白天动态的用量和同事的其它后台用量记在一起，单独算不出来"},
    "FF_GOALS": {"name": "长期目标续跑", "purposes": (), "driver": None,
                 "why_unknown": "要看给同事下了多少长期目标、各自的积分预算（每个目标都有预算硬顶）"},
}
_LIGHT = frozenset({"memory", "reviewer", "reviewer_pre", "review", "web_lookup", "translate", "i18n", "triage", "kb_context",
                    "squeeze", "dispatch", "judge", "team_feed"})
_MAIN = frozenset({"orchestrator", "sales", "client", "cockpit", "secretary", "concierge"})
_STATS: dict[int, dict[str, Any]] = {}
MSG: dict[str, str] = {
    "unknown_feature": "这个开关不在估算表里，算不出来",
    "no_data": "还没有足够的用量数据，算不出来",
    "actual": "按你们近 {d} 天的实际用量（{n} 次）折成一个月",
    "derived": "按你们近 {d} 天每天约 {m} 条消息、每次约 {p} 积分估算",
    "params": "按你给的用量估算",
    "kb_rate": "按约每 1 万字 {lo}~{hi} 积分、每月约 {c} 万字估算",
    "multi": "这台服务器上有多家企业，用量记录分不出是谁的，只能按你给的用量估算",
}


def _r(x: float) -> int:
    return max(0, int(round(x)))


def _out(lo: float, hi: float, basis: str, known: bool = True) -> dict[str, Any]:
    lo_i, hi_i = _r(min(lo, hi)), _r(max(lo, hi))
    return {"points_low": lo_i, "points_high": hi_i, "basis": basis, "known": bool(known)}


def _unknown(basis: str) -> dict[str, Any]:
    return {"points_low": 0, "points_high": 0, "basis": basis, "known": False}


def set_stats(eid: int, stats: dict[str, Any]) -> None:
    """单元测试 / 调用方直接放一份用量（形状同 refresh_stats 写的）。"""
    _STATS[int(eid)] = dict(stats, at=time.monotonic())


def stats_of(eid: int) -> dict[str, Any] | None:
    return _STATS.get(int(eid))


async def refresh_stats(eid: int, *, days: int = WINDOW_DAYS) -> dict[str, Any] | None:
    """读近 N 天本企业的用量（只读·单企业部署才有·多企业部署回 None 并记一笔「multi」）。绝不抛。"""
    try:
        from poc_pharma.shared import tenant
        if tenant.is_multi_tenant_sync():
            _STATS[int(eid)] = {"multi": True, "at": time.monotonic()}
            return None
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT agent, operator, SUM(calls) AS calls, SUM(points) AS pts, COUNT(DISTINCT day) AS ndays"
                " FROM vendor_usage WHERE day >= CURRENT_DATE - ($1::int - 1) GROUP BY agent, operator", int(days))
        by_agent: dict[str, list[int]] = {}
        human_calls, ndays = 0, 1
        for r in rows:
            a = str(r["agent"] or "")
            c, p = int(r["calls"] or 0), int(r["pts"] or 0)
            cur = by_agent.setdefault(a, [0, 0])
            cur[0] += c
            cur[1] += p
            ndays = max(ndays, int(r["ndays"] or 1))
            op = str(r["operator"] or "")
            if a in _MAIN and op and not op.startswith(("ent:", "synthetic:")):
                human_calls += c
        st = {"days": int(days), "ndays": ndays, "by_agent": {k: (v[0], v[1]) for k, v in by_agent.items()},
              "human_calls": human_calls}
        set_stats(int(eid), st)
        return st
    except Exception:  # noqa: BLE001 读不到：保留上次的
        return _STATS.get(int(eid))


def _avg(st: dict[str, Any], codes: frozenset[str] | tuple[str, ...]) -> float | None:
    c = sum(st["by_agent"].get(a, (0, 0))[0] for a in codes)
    p = sum(st["by_agent"].get(a, (0, 0))[1] for a in codes)
    return (p / c) if c else None


def estimate_monthly_points(feature: str, *, enterprise_id: int, params: dict | None = None) -> dict:
    """见模块说明。同步·零 IO·绝不抛。"""
    try:
        return _estimate(str(feature or ""), int(enterprise_id), dict(params or {}))
    except Exception:  # noqa: BLE001
        return _unknown(MSG["no_data"])


def _estimate(feature: str, eid: int, params: dict[str, Any]) -> dict[str, Any]:
    spec = FEATURES.get(feature)
    if spec is None:
        return _unknown(MSG["unknown_feature"])
    if spec.get("zero"):
        return _out(0, 0, str(spec.get("why") or ""))
    st = _STATS.get(eid) or {}
    multi = bool(st.get("multi"))
    days = int(st.get("days") or WINDOW_DAYS)
    ndays = max(1, int(st.get("ndays") or days))
    # 2. 自己用途的真实记录（功能开着时）
    purposes = tuple(spec.get("purposes") or ())
    if purposes and st.get("by_agent"):
        calls = sum(st["by_agent"].get(a, (0, 0))[0] for a in purposes)
        pts = sum(st["by_agent"].get(a, (0, 0))[1] for a in purposes)
        if calls > 0:
            monthly = pts * 30.0 / ndays
            return _out(monthly * 0.8, monthly * 1.2, MSG["actual"].format(d=days, n=calls))
    drv = spec.get("driver")
    # 4. 固定费率（知识库段落背景）
    if drv == "kb_chars":
        chars = params.get("kb_chars_per_month")
        if isinstance(chars, (int, float)) and chars >= 0:
            lo, hi = spec["rate10k"]
            w = float(chars) / 10000.0
            return _out(w * lo, w * hi, MSG["kb_rate"].format(lo=lo, hi=hi, c=round(w, 1)))
        return _unknown(spec.get("why_unknown") or MSG["no_data"])
    if drv is None:
        return _unknown(spec.get("why_unknown") or MSG["no_data"])
    # 3. 次数 × 每次积分
    per_lo, per_hi = spec.get("per", (1.0, 1.0))
    ppc = params.get("points_per_call")
    src_params = isinstance(ppc, (int, float)) and ppc > 0
    if not src_params:
        ppc = _avg(st, _LIGHT if spec.get("cls") == "light" else _MAIN) if st.get("by_agent") else None
    if drv == "messages":
        mpd = params.get("messages_per_day")
        if isinstance(mpd, (int, float)) and mpd >= 0:
            src_params = True
        elif st.get("by_agent"):
            mpd = float(st.get("human_calls") or 0) / ndays
        if mpd is None or ppc is None:
            return _unknown(MSG["multi"] if multi else MSG["no_data"])
        monthly_lo, monthly_hi = float(mpd) * 30 * per_lo * float(ppc), float(mpd) * 30 * per_hi * float(ppc)
        basis = MSG["params"] if src_params else MSG["derived"].format(d=days, m=round(float(mpd), 1), p=round(float(ppc), 1))
        return _out(monthly_lo, monthly_hi, basis)
    if drv == "trials":
        tpm = params.get("trials_per_month")
        if not isinstance(tpm, (int, float)) or tpm < 0 or ppc is None:
            return _unknown("要看每月试问多少次（每次试问问两遍，按同事作答的积分扣）" if ppc is not None
                            else (MSG["multi"] if multi else MSG["no_data"]))
        return _out(float(tpm) * per_lo * float(ppc), float(tpm) * per_hi * float(ppc), MSG["params"])
    return _unknown(MSG["no_data"])


def name_of(feature: str) -> str:
    return str((FEATURES.get(feature) or {}).get("name") or "")


__all__ = ["FEATURES", "MSG", "WINDOW_DAYS", "estimate_monthly_points", "name_of", "refresh_stats", "set_stats", "stats_of"]
