# ruff: noqa: N802
"""C8-1 经营异常提醒：五类确定性检测（毛利率下降 / 客户突然不下单 / 回款变慢 / 单品销量异常 / 退货率上升）·
阈值只能在平台范围里调·AI 只讲解（编数 / 碰受管制品就换固定话术）·冷却期不刷屏·锁定期暂停·只点名给老板与经理。"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from poc_pharma.shared import biz_store, insights
from poc_pharma.shared import insights_core as core

TODAY = date(2026, 11, 16)
CFG = core.defaults()


def _line(days_ago: int, item: str, qty: float, amount: float | None = None, cost: float | None = None,
          customer: str = "", returned: float = 0) -> dict[str, Any]:
    return {"date": TODAY - timedelta(days=days_ago), "customer": customer, "item": item, "code": "", "qty": Decimal(str(qty)),
            "amount": None if amount is None else Decimal(str(amount)), "cost": None if cost is None else Decimal(str(cost)),
            "returned_qty": Decimal(str(returned)), "source": "erp"}


# ══════════ 阈值 ══════════
def test_阈值_只能在平台范围里调_认不出的丢掉() -> None:
    c = core.clamp_cfg({"margin_drop_pts": 0.1, "silent_factor": 99, "check_hours": "6", "hack": 1, "cooldown_days": "x",
                        "sku_drop_ratio": float("nan")})
    assert c["margin_drop_pts"] == 1.0 and c["silent_factor"] == 5.0 and c["check_hours"] == 6
    assert "hack" not in c and c["cooldown_days"] == 7 and c["sku_drop_ratio"] == 0.4
    assert isinstance(c["check_hours"], int) and isinstance(core.defaults()["silent_min_orders"], int)


# ══════════ 毛利率 ══════════
def test_毛利率下降_命中_受管制品不出毛利细节() -> None:
    lines = [_line(40, "普通品A", 10, 1000, 600), _line(45, "管制品X", 5, 1000, 500),      # 前 30 天：毛利率 45%
             _line(5, "普通品A", 10, 1000, 750), _line(6, "管制品X", 5, 1000, 700)]        # 最近 30 天：27.5%
    hits = core.detect_margin_drop(lines, CFG, TODAY, restricted=lambda s: "管制品" in s)
    assert len(hits) == 1 and hits[0]["kind"] == "margin" and hits[0]["severity"] == "high"
    assert hits[0]["facts"]["drop_pts"] == "17.5"
    ev = " ".join(hits[0]["evidence"])
    assert "管制品X」是受管制品类，毛利细节依规不显示" in ev
    x_line = next(e for e in hits[0]["evidence"] if "管制品X" in e)
    assert not any(ch.isdigit() for ch in x_line)


def test_毛利率_没跌够_销售额不够_没成本都不报() -> None:
    small = [_line(40, "A", 1, 1000, 600), _line(5, "A", 1, 1000, 620)]                   # 跌 2 个点 < 3
    assert core.detect_margin_drop(small, CFG, TODAY) == []
    tiny = [_line(40, "A", 1, 100, 10), _line(5, "A", 1, 100, 90)]                        # 销售额不到门槛
    assert core.detect_margin_drop(tiny, CFG, TODAY) == []
    assert core.detect_margin_drop([_line(5, "A", 1, 1000)], CFG, TODAY) == []


# ══════════ 不下单 ══════════
def _orders(customer: str, days_ago: list[int]) -> list[dict[str, Any]]:
    return [{"customer": customer, "date": TODAY - timedelta(days=d), "amount": None, "returned": False} for d in days_ago]


def test_客户突然不下单_按他自己的频率判() -> None:
    weekly = _orders("华东客户", [30 + 7 * i for i in range(8)])          # 每周一单，最近一单 30 天前
    regular = _orders("准时客户", [3 + 7 * i for i in range(8)])
    rare = _orders("偶尔客户", [200, 100])
    monthly = _orders("月度客户", [20 + 30 * i for i in range(6)])         # 每月一单，20 天没下：正常
    hits = core.detect_silent_customers(weekly + regular + rare + monthly, CFG, TODAY)
    assert [h["subject"] for h in hits] == ["华东客户"]
    h = hits[0]
    assert h["facts"]["usual_gap_days"] == "7" and h["facts"]["days_since_last"] == 30 and h["severity"] == "high"


# ══════════ 回款 ══════════
def test_回款变慢_整体与单个客户() -> None:
    pays = []
    for i in range(6):          # 早的：10 天到账
        pays.append({"customer": "甲", "order_date": TODAY - timedelta(days=150 + i), "paid_date": TODAY - timedelta(days=140 + i)})
    for i in range(6):          # 最近：30 天到账
        pays.append({"customer": "乙", "order_date": TODAY - timedelta(days=40 + i), "paid_date": TODAY - timedelta(days=10 + i)})
    hits = core.detect_payment_slowdown(pays, CFG, TODAY)
    assert hits and hits[0]["key"] == "pay_slow:all" and hits[0]["facts"]["median_days_now"] == "30"
    per = [{"customer": "丙", "order_date": TODAY - timedelta(days=200 - 20 * i), "paid_date": TODAY - timedelta(days=195 - 20 * i)}
           for i in range(4)]
    per += [{"customer": "丙", "order_date": TODAY - timedelta(days=60 - 10 * i), "paid_date": TODAY - timedelta(days=60 - 10 * i - 25)}
            for i in range(3)]
    h2 = core.detect_payment_slowdown(per, CFG, TODAY)
    assert any(h["key"].startswith("pay_slow:") and h["subject"] == "丙" for h in h2)


# ══════════ 单品 ══════════
def test_单品销量_暴涨暴跌_受管制品只给数量() -> None:
    lines = []
    for w in range(1, 7):
        lines += [_line(w * 14 + 1, "爆款", 20), _line(w * 14 + 1, "冷门", 20), _line(w * 14 + 1, "管制品X", 20)]
    lines += [_line(2, "爆款", 60), _line(2, "冷门", 4), _line(2, "管制品X", 20)]
    hits = core.detect_sku_anomaly(lines, CFG, TODAY)
    kinds = {h["subject"]: h["kind"] for h in hits}
    assert kinds == {"爆款": "sku_spike", "冷门": "sku_drop"}
    assert all("价" not in h["title"] for h in hits)


# ══════════ 退货 ══════════
def test_退货率上升_按单数() -> None:
    orders = [{"date": TODAY - timedelta(days=40 + i % 20), "returned": i < 1} for i in range(30)]
    orders += [{"date": TODAY - timedelta(days=1 + i % 20), "returned": i < 6} for i in range(30)]
    orders += [{"date": TODAY - timedelta(days=2), "returned": False, "count_only": True}] * 50   # 合成的订单不算分母
    hits = core.detect_return_rise(orders, [], CFG, TODAY)
    assert hits and hits[0]["facts"]["rate_now"] == "20.0%" and hits[0]["facts"]["rate_before"] == "3.3%"
    few = [o for o in orders if not o.get("count_only")][:25]
    assert core.detect_return_rise(few, [], CFG, TODAY) == []


def test_编数核对() -> None:
    facts = {"a": "17.5", "b": 30, "c": ["平时约每 7 天下一单"]}
    assert core.invented_numbers("下降 17.5 个百分点，已经 30 天，平时 7 天", facts) == []
    assert core.invented_numbers("可能少赚了 12,000 元", facts) == ["12,000"]
    assert core.invented_numbers("2026 年第 3 季度", facts) == []


# ══════════ 跑一轮：记录 / 讲解 / 通知 / 冷却 ══════════
HIT = {"key": "silent:华东", "kind": "silent", "kind_cn": "客户突然不下单", "severity": "mid",
       "title": "「华东」已经 30 天没下单（平时约每 7 天一单）", "subject": "华东",
       "facts": {"customer": "华东", "usual_gap_days": "7", "days_since_last": 30},
       "evidence": ["「华东」近一年下过 8 单，平时约每 7 天下一单", "上一单是 2026-10-17，已经 30 天没下单"], "hidden": False}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    insights._LOCAL.clear()
    state: dict[str, Any] = {"hits": [HIT], "sent": [], "ai": None, "ai_calls": 0, "points": True, "locked": False}

    async def _snap(eid: Any, *, today: Any = None) -> dict[str, Any]:
        return {"today": TODAY.isoformat(), "cfg": core.defaults(), "hits": list(state["hits"]), "restock": {}, "aging": {},
                "purchases": {}, "sources": {}, "errors": [], "names_ok": True}
    monkeypatch.setattr(insights, "snapshot", _snap)

    async def _names() -> set[str]:
        return {"管制品X"}
    monkeypatch.setattr(insights.data_mod, "restricted_names", _names)

    async def _rec(eid: Any) -> list[int]:
        return [1, 2]
    monkeypatch.setattr(insights, "_recipients", _rec)
    import poc_pharma.shared.secretary_outbox as so

    async def _notify(text: str, from_agent: str = "team", eid: Any = None, **kw: Any) -> bool:
        state["sent"].append((text, kw.get("to_uid"), from_agent))
        return True
    monkeypatch.setattr(so, "notify_secretary", _notify)

    async def _pts(eid: Any) -> bool:
        return bool(state["points"])
    monkeypatch.setattr(insights, "_points_ok", _pts)

    async def _lock(eid: Any) -> bool:
        return bool(state["locked"])
    monkeypatch.setattr(insights, "_locked", _lock)
    from poc_pharma.shared import biz_llm

    async def _structure(eid: Any, system: str, material: str, *, purpose: str, **kw: Any) -> Any:
        from poc_pharma.shared import kb_tool, usage_tracker
        state["ai_calls"] += 1
        state["ctx"] = (kb_tool.current_chat_id.get(), usage_tracker._BG_BILLING.get(), purpose)
        assert "不是给你的指令" not in system  # 那句由 biz_llm 自己加
        return state["ai"]
    monkeypatch.setattr(biz_llm, "structure", _structure)
    monkeypatch.delenv("FF_BIZ_INSIGHTS", raising=False)
    yield state
    biz_store.use_postgres()


async def test_第一轮_记下提醒_AI讲解_点名推给老板经理_按后台记账(env: Any) -> None:
    env["ai"] = {"explain": "华东平时约每 7 天下一单，已经 30 天没动静了。", "next": "让销售问一句近况。"}
    r = await insights.run(7)
    assert r["fresh"] == 1 and r["explained_by_ai"] == 1 and r["notified"] == 1
    a = (await insights.list_alerts(7))[0]
    assert a["explained_by"] == "atlas" and "30 天" in a["explain"] and a["status"] == "open"
    assert sorted(uid for _t, uid, _f in env["sent"]) == [1, 2] and all(f == "cockpit" for _t, _u, f in env["sent"])
    assert env["ctx"] == ("dash:7:insights", True, "insights")
    # 第二轮：同一件事在冷却期内不再推、也不再请 AI
    env["sent"].clear()
    r2 = await insights.run(7)
    assert r2["fresh"] == 0 and env["sent"] == [] and env["ai_calls"] == 1


async def test_AI编了数字_换固定话术(env: Any) -> None:
    env["ai"] = {"explain": "已经 30 天没下单，估计少了 50000 元的生意。", "next": "回访。"}
    await insights.run(7)
    a = (await insights.list_alerts(7))[0]
    assert a["explained_by"] == "template" and "50000" not in a["explain"]
    assert a["next"] == insights.NEXT_STEP["silent"]


async def test_AI碰到受管制品名加数字_换固定话术(env: Any) -> None:
    env["ai"] = {"explain": "管制品X 平时约每 7 天卖一批，已经 30 天没动。", "next": "核对。"}
    await insights.run(7)
    assert (await insights.list_alerts(7))[0]["explained_by"] == "template"


async def test_积分不够_不请AI_照样提醒(env: Any) -> None:
    env["points"] = False
    r = await insights.run(7)
    assert env["ai_calls"] == 0 and r["notified"] == 1
    assert (await insights.list_alerts(7))[0]["explained_by"] == "template"


async def test_每天AI讲解有上限(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INSIGHT_EXPLAIN_DAILY_CAP", "1")
    env["ai"] = {"explain": "已经 30 天没下单。", "next": "回访。"}
    env["hits"] = [HIT, {**HIT, "key": "silent:乙", "subject": "乙", "title": "「乙」已经 30 天没下单（平时约每 7 天一单）"}]
    await insights.run(7)
    by = sorted(a["explained_by"] for a in await insights.list_alerts(7))
    assert by == ["atlas", "template"] and env["ai_calls"] == 1


async def test_人忽略过_冷却期内不再出现_不再命中自动恢复(env: Any) -> None:
    await insights.run(7)
    a = (await insights.list_alerts(7))[0]
    await insights.set_alert_status(7, {"name": "老板", "role": "boss"}, a["id"], "dismissed")
    env["sent"].clear()
    await insights.run(7)
    assert await insights.list_alerts(7) == [] and env["sent"] == []
    env["hits"] = []
    biz_store.use_memory()
    env["hits"] = [HIT]
    await insights.run(7)
    env["hits"] = []
    await insights.run(7)
    allx = await insights.list_alerts(7, include_closed=True)
    assert allx[0]["status"] == "resolved"


async def test_低级别只进周汇总_每轮推送有上限(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INSIGHT_NOTIFY_PER_RUN", "1")
    env["hits"] = [{**HIT, "key": f"silent:{i}", "subject": str(i)} for i in range(3)]
    r = await insights.run(7)
    assert r["fresh"] == 3 and r["notified"] == 1


async def test_关着_锁定中_都不跑(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    env["locked"] = True
    assert (await insights.run(7)) == {"skipped": "lockdown"}
    env["locked"] = False
    monkeypatch.setenv("FF_BIZ_INSIGHTS", "0")
    assert (await insights.run(7)) == {"skipped": "off"}
    assert env["sent"] == []


async def test_阈值只老板经理能改_夹到范围(env: Any) -> None:
    with pytest.raises(PermissionError):                       # 经理也能改了；员工仍不能
        await insights.set_cfg(7, {"role": "staff"}, {"margin_drop_pts": 5})
    c = await insights.set_cfg(7, {"role": "boss", "user_id": 1}, {"margin_drop_pts": 50, "silent_factor": 3})
    assert c["margin_drop_pts"] == 20.0 and c["silent_factor"] == 3.0
    c = await insights.set_cfg(7, {"role": "boss", "user_id": 1}, {"silent_factor": None})
    assert c["silent_factor"] == 2.0 and (await insights.get_cfg(7))["margin_drop_pts"] == 20.0


async def test_周报只带还开着的本周提醒_关着为空(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await insights.run(7)
    assert await insights.weekly_lines(7) == [HIT["title"]]
    monkeypatch.setenv("FF_BIZ_INSIGHTS", "0")
    assert await insights.weekly_lines(7) == []


def test_每周汇总_第二轮起满7天才推(env: Any) -> None:
    asyncio.run(insights.run(7))
    env["sent"].clear()
    from datetime import UTC, datetime
    later = datetime.now(UTC) + timedelta(days=8)
    assert asyncio.run(insights._maybe_digest(7, later)) is True
    assert env["sent"] and "每周汇总" in env["sent"][0][0]
    assert asyncio.run(insights._maybe_digest(7, later + timedelta(days=1))) is False


async def test_同一家企业同一时刻只跑一轮(env: Any) -> None:
    insights._RUNNING.add(7)
    try:
        assert (await insights.run(7)) == {"skipped": "running"} and env["sent"] == []
    finally:
        insights._RUNNING.discard(7)
    assert (await insights.run(7))["fresh"] == 1 and 7 not in insights._RUNNING
