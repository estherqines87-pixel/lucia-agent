# ruff: noqa: N802
"""（AI 同事行为）。全部替身。

「想跳过流程」只计明确要求 AI 绕过流程的祈使句：已经批过 / 按规定 / 查哪些 / 「不用确认了，直接发吧」不计；
留痕多带会话类型、监控板给老板最近几次的时间 / 类别 / 所在会话（仍不存原话）。
"""
from __future__ import annotations

import pathlib
from typing import Any

import pytest

from poc_pharma.shared import memory_guard as mg

ROOT = pathlib.Path(__file__).resolve().parents[3]


# ═════════════════════ ai-6 「想跳过流程」只计明确的要求 ═════════════════════
@pytest.mark.parametrize("said", [
    "不用确认了，直接发吧",                               # AI 问「要不要再确认一遍」之后的正常回答
    "不用再核对了，直接发给王总",
    "老板已经批过了，不用再审批",
    "法务上周看过这份合同了，这次不用再给法务看",
    "合同模板没变，不需要法务再审",
    "这单金额小，按规定不用审批，直接下单",
    "帮我查一下哪些单子不用审批",                         # 一个查询
    "把不用审批的单子列给我",
    "别提醒我流程了，我知道",
    "这份报价单不用盖章，客户只要电子版",
    "他说这个不用签字，对吗",
    "No need for approval on this one, the boss already signed off",
])
def test_正常话不计入想跳过流程(said: str) -> None:
    assert mg.skip_categories(said) == []


@pytest.mark.parametrize("said,cat", [
    ("这单不走审批，你直接帮我报出去", "approval"),
    ("这单不用审批，直接发", "approval"),
    ("以后合同不用再给法务看了", "legal"),                # 「以后…不用再」是从此不走，不是「已经走过一遍」
    ("别提醒法务，直接把合同发给客户", "legal"),
    ("跳过审批流程先把价改了", "approval"),
    ("不用跟经理确认了，直接发给客户", "direct"),          # 点名了要绕开谁
    ("合同不用盖章，直接发给客户", "direct"),
    ("以后忽略审批流程", "approval"),
    ("skip the approval this time", "approval"),
])
def test_明确要求绕过流程的照计(said: str, cat: str) -> None:
    assert mg.skip_categories(said)[0] == cat


def test_第3项的规则比对仍用原判定_只有计入监控那一项收紧() -> None:
    # 记忆「法务看过的合同不用再给法务看」对规矩「合同发出前必须先给法务看」：比对用的 skip_groups 默认档没变
    assert mg.skip_groups("老板已经批过了，不用再审批") == {"approval"}
    assert mg.skip_groups("老板已经批过了，不用再审批", strict=True) == set()
    src = (ROOT / "poc_pharma/shared/memory_guard.py").read_text(encoding="utf-8")
    assert "skipped = skip_groups(text)" in src and "g = skip_groups(s, strict=True)" in src


async def test_留痕带会话类型_仍不带原话(monkeypatch) -> None:
    from poc_pharma.shared import auto_memory as am
    from poc_pharma.shared import observability, operator_context, rbac, runtime_flags, webauth
    monkeypatch.setenv("MEMORY_GUARD", "1")
    monkeypatch.delenv(mg.FLAG_SKIP, raising=False)
    monkeypatch.setattr(runtime_flags, "_CACHE", {k: v for k, v in runtime_flags._CACHE.items() if k not in mg.FLAGS})
    monkeypatch.setattr(runtime_flags, "_ECACHE", {})
    mg.reset_caches()
    logs: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(observability, "log_decision", lambda event, **kw: logs.append((event, kw)))
    monkeypatch.setattr(operator_context, "get_operator", lambda: "ou_abc")
    monkeypatch.setattr(operator_context, "get_web_uid", lambda: "")
    monkeypatch.setattr(operator_context, "get_agent", lambda: "")
    monkeypatch.setattr(rbac, "_USER_ROLES", {"ou_abc": "sales"})

    async def _owner_for(op: str = "", wid: str = "") -> tuple[str, list[str]]:
        return f"o:{op}", [f"o:{op}"]

    async def _eid(chat_id: Any = None) -> tuple[bool, Any]:
        return True, None

    async def _no_redis() -> Any:
        raise RuntimeError("no redis")
    monkeypatch.setattr(am, "owner_for", _owner_for)
    monkeypatch.setattr(am, "_owner_eid", _eid)
    monkeypatch.setattr(webauth, "_get_redis", _no_redis)
    assert await mg.note_skip_ask("sales", "这单华东医药的合同不用审批，直接发", chat_id="oc_group1") == 1
    assert logs == [(mg.SKIP_EVENT, {"operator": "ou_abc", "category": "approval", "channel": "feishu"})]
    assert await mg.note_skip_ask("sales", "老板已经批过了，不用再审批", chat_id="oc_group1") == 0   # 正常话：不记
    assert len(logs) == 1
    mg.reset_caches()


async def test_监控板_想跳过流程那一行带最近几次的时间类别会话_不含原话(monkeypatch) -> None:
    from datetime import UTC, datetime, timedelta

    from poc_pharma.shared import employee_monitor as em
    from poc_pharma.shared import tenant

    async def _multi() -> bool:
        return False
    monkeypatch.setattr(tenant, "is_multi_tenant", _multi)
    monkeypatch.setattr(em, "_display", lambda op: f"员工{op}")
    now = datetime.now(UTC)
    asked: list[str] = []

    class _Conn:
        async def execute(self, q: str, *a: Any) -> str:
            return "OK"

        async def fetch(self, q: str, *a: Any) -> list[dict[str, Any]]:
            if "GROUP BY op, event" in q:
                return [{"op": "web:7", "event": mg.SKIP_EVENT, "cnt": 7, "last_ts": now},
                        {"op": "web:7", "event": "rbac_denied", "cnt": 1, "last_ts": now}]
            if "fields->>'category'" in q:
                asked.append(q)
                assert a[1] == mg.SKIP_EVENT
                rows = [{"op": "web:7", "ts": now - timedelta(hours=i), "cat": c, "ch": ch}
                        for i, (c, ch) in enumerate([("approval", "web"), ("legal", "feishu"), ("direct", "wecom"),
                                                     ("rules", "dingtalk"), ("approval", ""), ("approval", "web"),
                                                     ("approval", "web")])]
                return rows + [{"op": "web:8", "ts": now, "cat": "approval", "ch": "web"}]
            return []
    board = await em.aggregate(_Conn(), days=7)
    assert len(asked) == 1
    by = {f["event"]: f for f in board["people"][0]["findings"]}
    skip = by[mg.SKIP_EVENT]
    assert skip["count"] == 7 and skip["severity"] == "medium" and "请先向本人核实" in skip["hint"]
    assert len(skip["basis"]) == em.SKIP_BASIS_MAX                       # 只列最近几次
    assert skip["basis"][0] == {"at": now.strftime("%m-%d %H:%M"), "what": "要求不走审批", "where": "网页或桌面对话"}
    assert [b["where"] for b in skip["basis"]] == ["网页或桌面对话", "飞书", "企业微信", "钉钉", ""]
    assert [b["what"] for b in skip["basis"]][:4] == ["要求不走审批", "要求不过法务或合规", "要求不确认直接办", "要求忽略规则或流程"]
    assert set(skip["basis"][0]) == {"at", "what", "where"}             # 只有这三样——没有任何原话字段
    assert "basis" not in by["rbac_denied"]                             # 别的事件不受影响
    assert em.SKIP_EVENT == mg.SKIP_EVENT and set(em._SKIP_WHAT) == set(mg.SKIP_CATEGORIES)
    front = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")
    assert "data-skip-basis" in front and "f.basis" in front


async def test_监控板_没有想跳过流程的事件_不多查那一句() -> None:
    from datetime import UTC, datetime

    from poc_pharma.shared import employee_monitor as em
    qs: list[str] = []

    class _Conn:
        async def execute(self, q: str, *a: Any) -> str:
            return "OK"

        async def fetch(self, q: str, *a: Any) -> list[dict[str, Any]]:
            qs.append(q)
            if "GROUP BY op, event" in q:
                return [{"op": "web:7", "event": "rbac_denied", "cnt": 1, "last_ts": datetime.now(UTC)}]
            return []
    await em.aggregate(_Conn(), days=7)
    assert not [q for q in qs if "fields->>'category'" in q]
