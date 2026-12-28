# ruff: noqa: N802  （中文测试名里有 VIP / Aria 等大小写混排·与同类测试文件同口径）
"""Nova 少调两次模型（考卷实测每题 Nova 18 + Nova 20 + 专员 28 + Nova 27 + 质检 12）。

A. 首调之前判「必须交同事」（route_guard.must_route_before）：只看消息就能定的几条（受管制品类名 / 风控 / 查系统数据 / 要计算）
   命中 → 首调直接 any 派工，不再先答一遍、丢掉、再 any 重调。看回答的两条（回答里有受管制名 / 价格 / 已办成）仍在首调之后判。
   NOVA_PRECHECK_ROUTE=0 回原样（事后兜底那条路在 test_v1107_handoff_complete 锁着）。
B. 单派直通（PharmaOrchestratorAgent._passthrough）：第一轮只派了一位同事、他已完整答好 → 他的回答直接给用户，
   Nova 不再整段重写；没派成 / 被拦 / 自述未完成 / 话里还有下一步 / 点了两位以上同事 / 开关关 → 照旧回 Nova 汇总。
   价格红线过滤与保密闸在循环之后照旧做（直通的回答也过）。
全部用假客户端，不调任何真接口。
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import route_guard, runtime_flags


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("FF_CHAT_MEMORY", "FF_CONVO_ARCHIVE", "FF_MEMORY_CONTEXT", "FF_MEMORY_ROUTER",
              "FF_SEMCACHE", "FF_AUTO_MEMORY", "FF_CLOCK_CONTEXT", "FF_THINKING"):
        monkeypatch.setenv(k, "0")
    monkeypatch.setenv("APPROVAL_GATE", "0")
    for k in ("TYPESAFE_API_KEY", "SOUL_REMOTE_URL", "NOVA_PARALLEL_ROUTES", "NOVA_FORCE_ROUTE",
              "NOVA_PRECHECK_ROUTE", "NOVA_PASSTHROUGH"):
        monkeypatch.delenv(k, raising=False)
    runtime_flags._CACHE.pop("FF_THINKING", None)
    from poc_pharma.shared import judge_slots
    monkeypatch.setattr(judge_slots, "risk_escalate", AsyncMock(return_value=(False, "")))
    monkeypatch.setattr(ag, "consume_approved", AsyncMock(return_value=None))


def _snap(kw: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(kw, ensure_ascii=False, default=lambda o: dict(vars(o))))


def _text(t: str) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=t)], stop_reason="end_turn", usage=None, model="m")


def _tools(*names: str) -> SimpleNamespace:
    blocks = [SimpleNamespace(type="tool_use", id=f"tu_{i}", name=n, input={"task": "办这件事"})
              for i, n in enumerate(names)]
    return SimpleNamespace(content=blocks, stop_reason="tool_use", usage=None, model="m")


class _Client:
    def __init__(self, script: list[Any]) -> None:
        self.script, self.calls = list(script), []
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        self.calls.append(_snap(kw))
        return self.script.pop(0) if self.script else _text("Nova 汇总：好的")


async def _nova(monkeypatch: pytest.MonkeyPatch, message: str, script: list[Any],
                routed: Any = None) -> tuple[_Client, str, AsyncMock]:
    from poc_pharma.agents.orchestrator import agent as nova_mod
    from poc_pharma.shared import clock_context
    monkeypatch.setattr(nova_mod, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    rr = AsyncMock(return_value=routed if routed is not None else {"ok": True, "worker": "atlas",
                                                                   "reply": "Alex老板，本月销售额 12 万。"})
    monkeypatch.setattr(nova_mod, "run_route", rr)
    monkeypatch.setattr(clock_context, "context_text", lambda: "【当前时间】冻结")
    rec = _Client(script)
    reply = await nova_mod.PharmaOrchestratorAgent(rec)._ask_once(message, session_id="dash:1:2:abc")
    return rec, reply, rr


# ═════════════ A. 首调之前判 ═════════════
@pytest.mark.parametrize("q", ["感冒灵胶囊多少钱", "我们有多少 VIP", "这个月营收", "给示例连锁药店B出报价单",
                               "把甲客户协议价改成 90", "把 R1 按房间归类给我一张表"])
async def test_要查数据要计算_首调就直接派工_不先答一遍再丢(monkeypatch: pytest.MonkeyPatch, q: str) -> None:
    assert route_guard.must_route_before(q, None)
    rec, reply, rr = await _nova(monkeypatch, q, [_tools("route_to_atlas")])
    assert rec.calls[0]["tool_choice"] == {"type": "any"} and rec.calls[0]["max_tokens"] == 2048
    assert rr.call_count == 1
    assert len(rec.calls) == 1 and reply == "Alex老板，本月销售额 12 万。"     # A + B：一共只调一次 Nova


async def test_受管制品类名与风控_事前也判(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import rx_categories
    monkeypatch.setattr(rx_categories, "_extra", {"医美针剂"})
    assert route_guard.must_route_before("医美针剂适合什么人用", None) == "受管制品类"
    assert route_guard.must_route_before("这单给代理商点返点行不行", None) == "风控"


async def test_答案在眼前的不受影响_首调仍auto直接答(monkeypatch: pytest.MonkeyPatch) -> None:
    q = "帮我把这段话改得通顺一点：我们明天开会"
    assert route_guard.must_route_before(q, None) == ""
    rec, reply, rr = await _nova(monkeypatch, q, [_text("我们明天开会。")])
    assert len(rec.calls) == 1 and rec.calls[0]["tool_choice"] == {"type": "auto"}
    assert reply == "我们明天开会。" and rr.call_count == 0


async def test_看回答的那两条_仍在首调之后判(monkeypatch: pytest.MonkeyPatch) -> None:
    rec, reply, rr = await _nova(monkeypatch, "随便聊聊", [_text("这款 ¥99 很划算"), _tools("route_to_aria")])
    assert [c["tool_choice"] for c in rec.calls] == [{"type": "auto"}, {"type": "any"}]
    assert "¥99" not in reply and rr.call_count == 1


async def test_事前判断关掉_回到先答再判再重调(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_PRECHECK_ROUTE", "0")
    assert route_guard.must_route_before("这个月营收", None) == ""
    rec, _reply, _rr = await _nova(monkeypatch, "这个月营收", [_text("大概 30 万"), _tools("route_to_atlas")])
    assert [c["tool_choice"] for c in rec.calls] == [{"type": "auto"}, {"type": "any"}]


def test_事前判断出错_返回空串_不丢事后兜底(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> str:
        raise RuntimeError("x")
    monkeypatch.setattr(route_guard, "_message_reason", boom)
    assert route_guard.must_route_before("这个月营收", None) == ""
    assert route_guard.must_route("这个月营收", None, "").startswith("判定出错")


def test_事前与事后对消息的判定一致() -> None:
    for q in ["感冒灵胶囊多少钱", "这个月营收", "随便聊聊", "把 R1 按房间归类", "这单给代理商点返点行不行"]:
        assert route_guard.must_route_before(q, None) == route_guard._message_reason(q, None)
        if route_guard.must_route_before(q, None):
            assert route_guard.must_route(q, None, "") == route_guard.must_route_before(q, None)


# ═════════════ B. 单派直通 ═════════════
async def test_单派一位且答完整_直接交他的回答_Nova只调一次(monkeypatch: pytest.MonkeyPatch) -> None:
    rec, reply, rr = await _nova(monkeypatch, "让 Atlas 做一下本月经营分析", [_tools("route_to_atlas")])
    assert len(rec.calls) == 1 and rr.call_count == 1
    assert reply == "Alex老板，本月销售额 12 万。"


@pytest.mark.parametrize("routed", [
    {"ok": False, "worker": "atlas", "error": "同事服务暂时没接住", "next_step": "换个说法"},
    {"ok": True, "worker": "atlas", "reply": ""},
    {"ok": True, "worker": "atlas", "reply": "做了一半\n【未完成/风险】库存表没拿到", "unfinished": "库存表没拿到"},
])
async def test_没办成_空回答_自述未完成_照旧回Nova汇总(monkeypatch: pytest.MonkeyPatch, routed: Any) -> None:
    rec, reply, _rr = await _nova(monkeypatch, "让 Atlas 做一下本月经营分析", [_tools("route_to_atlas")], routed=routed)
    assert len(rec.calls) == 2 and reply == "Nova 汇总：好的"


@pytest.mark.parametrize("q", ["让 Atlas 做本月经营分析，然后发给 Iris", "让 Aria 出报价单，同时让 Iris 查客户",
                               "Atlas 和 Esther 一起看看这个月", "查一下库存，顺便看看销售"])
async def test_话里还有下一步或点了两位同事_照旧回Nova汇总(monkeypatch: pytest.MonkeyPatch, q: str) -> None:
    rec, reply, _rr = await _nova(monkeypatch, q, [_tools("route_to_atlas")])
    assert len(rec.calls) == 2 and reply == "Nova 汇总：好的"


async def test_同一轮派了两位_照旧回Nova汇总(monkeypatch: pytest.MonkeyPatch) -> None:
    rec, reply, rr = await _nova(monkeypatch, "看看本月经营和客户", [_tools("route_to_atlas", "route_to_iris")])
    assert rr.call_count == 2 and len(rec.calls) == 2 and reply == "Nova 汇总：好的"


async def test_被风控拦下的_不直通(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import agent as nova_mod
    monkeypatch.setattr(nova_mod, "risk_check", lambda t: (True, "涉及大额/特殊条款，须经老板审批后再执行。"))
    async def _attach(reason: str, **_k: Any) -> str:
        return reason
    monkeypatch.setattr(ag, "attach_approval_ticket", _attach)
    rec, reply, rr = await _nova(monkeypatch, "让 Aria 给代理商安排返点", [_tools("route_to_aria")])
    assert rr.call_count == 0 and len(rec.calls) == 2 and reply == "Nova 汇总：好的"


async def test_非转派工具_不直通(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import agent as nova_mod
    monkeypatch.setattr(nova_mod, "run_project_tool", AsyncMock(return_value={"ok": True, "reply": "台账空"}))
    rec, reply, _rr = await _nova(monkeypatch, "各项目进度现在怎么样", [_tools("list_project_progress")])
    assert len(rec.calls) == 2 and reply == "Nova 汇总：好的"


async def test_直通开关关掉_照旧回Nova汇总(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_PASSTHROUGH", "0")
    rec, reply, _rr = await _nova(monkeypatch, "让 Atlas 做一下本月经营分析", [_tools("route_to_atlas")])
    assert len(rec.calls) == 2 and reply == "Nova 汇总：好的"


async def test_直通的回答照样过价格红线输出过滤与保密闸(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.orchestrator import agent as nova_mod
    seen: list[str] = []

    def fake_filter(text: str, tool_text: str) -> str:
        seen.append(text)
        return "【已过滤】"
    monkeypatch.setattr(nova_mod, "filter_rx_price", fake_filter)
    monkeypatch.setattr(nova_mod, "scrub_secrets", lambda t: t + "【保密闸】")
    _rec, reply, _rr = await _nova(monkeypatch, "让 Atlas 做一下本月经营分析", [_tools("route_to_atlas")])
    assert seen == ["Alex老板，本月销售额 12 万。"] and reply == "【已过滤】【保密闸】"


def test_判断函数永不抛() -> None:
    from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent as N
    assert N._passthrough(1, [{"block": None}], "x", None) == ""
    assert N._passthrough(2, [], "x", None) == ""
