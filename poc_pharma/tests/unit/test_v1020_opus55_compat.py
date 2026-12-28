"""新旗舰（brain_tiers.MAX55）升级准备·请求体适配锁（充值前不调真接口）。

锁三件事（全部用假 HTTP 传输截获 SDK 真正发出的请求体，不调任何真接口）：
1. 现役 4.8：经 llm_client（含降级包装）发出的请求体与官方 SDK 原样发出的**逐字节一致**，且不多带任何头。
2. 新旗舰：请求体符合官方 Opus 5.5 迁移指南「每个请求必须满足」——思考只许 adaptive（disabled/budget 被替换）、
   effort 显式给、强制选工具改 auto + 本轮工具要求 system 消息、非默认采样参数删除、max_tokens 留思考余量、
   block_binding=drop_block + 对应 beta 头。
3. 工具循环的历史是「只追加」：第二轮请求的 messages 前缀与第一轮逐字节一致，思考块（含签名）原样回传。
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import anthropic
import httpx
import pytest

from poc_pharma.shared import brain_tiers as bt
from poc_pharma.shared import model_compat as mc
from poc_pharma.shared.llm_client import AsyncAnthropic as CompatClient
from poc_pharma.shared.llm_fallback import FallbackAnthropic


@pytest.fixture(autouse=True)
def _nova_legacy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认「首调前判必须交同事」+「单派答完直接交」（锁在 test_v1108_nova_fewer_calls）；本文件锁的是 Nova 汇总轮 / 事后兜底
    那条路（多步派工与开关关掉时仍走它）→ 这里固定走老路。"""
    monkeypatch.setenv("NOVA_PASSTHROUGH", "0")
    monkeypatch.setenv("NOVA_PRECHECK_ROUTE", "0")   # 「首调 auto / 强制」两种请求体都在本文件参数化锁着

M48, M55 = bt.MAX, bt.MAX55
TOOLS = [{"name": "route_to_aria", "description": "派给 Aria",
          "input_schema": {"type": "object", "properties": {"task": {"type": "string"}}}},
         {"name": "analyze_sales", "description": "销售分析",
          "input_schema": {"type": "object", "properties": {}}}]
SYSTEM = [{"type": "text", "text": "你是中控。", "cache_control": {"type": "ephemeral"}},
          {"type": "text", "text": "【当前时间】现在是 2026-10-21 周三 10:00。"}]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("ANTHROPIC_BASE_URL", "OPUS55_EFFORT", "OPUS55_EFFORT_SHORT",
              "OPUS55_THINK_HEADROOM", "OPUS55_BLOCK_BINDING", "OPUS55_BINDING_DIAG"):
        monkeypatch.delenv(k, raising=False)


# ── 假上游：截获请求，按脚本回响应 ──
class Upstream:
    def __init__(self, script: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[tuple[dict[str, str], bytes]] = []
        self.script = list(script or [])

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((dict(req.headers), req.content))
        body = json.loads(req.content)
        nxt = self.script.pop(0) if self.script else {"stop_reason": "end_turn",
                                                       "content": [{"type": "text", "text": "好的"}]}
        content = list(nxt["content"])
        if mc.is_v55(body.get("model")) and nxt.get("think", True):
            content = [{"type": "thinking", "thinking": "", "signature": "sig-55"}] + content
        return httpx.Response(200, json={
            "id": f"msg_{len(self.calls)}", "type": "message", "role": "assistant",
            "model": body.get("model"), "content": content, "stop_reason": nxt["stop_reason"],
            "stop_sequence": None, "usage": {"input_tokens": 11, "output_tokens": 7}})

    def body(self, i: int) -> dict[str, Any]:
        return json.loads(self.calls[i][1])


def _http(up: Upstream) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(up.handler))


def _compat(up: Upstream) -> CompatClient:
    return CompatClient(api_key="sk-test", base_url="http://up.test", http_client=_http(up))


def _raw(up: Upstream) -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(api_key="sk-test", base_url="http://up.test", http_client=_http(up))


TOOL_USE = {"stop_reason": "tool_use",
            "content": [{"type": "tool_use", "id": "tu_1", "name": "route_to_aria", "input": {"task": "查库存"}}]}


# 现役各 Agent 真实调用形状（取自 orchestrator/sales/cockpit/client/concierge/secretary/辅助调用）
SHAPES: list[dict[str, Any]] = [
    dict(max_tokens=1024, system=SYSTEM, tools=TOOLS, tool_choice={"type": "any"},
         messages=[{"role": "user", "content": "让 Aria 查一下库存"}]),                       # Nova 首轮
    dict(max_tokens=4096, system=SYSTEM, tools=TOOLS,
         tool_choice={"type": "tool", "name": "analyze_sales"},
         messages=[{"role": "user", "content": "本月销售"}]),                                  # Atlas 强制首轮
    dict(max_tokens=2048, system=SYSTEM, tools=TOOLS,
         messages=[{"role": "user", "content": "老客户回访"},
                   {"role": "assistant", "content": "好的"},
                   {"role": "user", "content": "再看看 C00082"}]),                            # worker 带历史
    dict(max_tokens=300, system="判定取代关系", messages=[{"role": "user", "content": "新旧资料"}]),  # 辅助短调用
    dict(max_tokens=8, temperature=0, system="分诊", messages=[{"role": "user", "content": "在吗"}]),  # 分诊
    dict(max_tokens=1500, system=SYSTEM, tools=TOOLS,
         messages=[{"role": "user", "content": [
             {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBOR"}},
             {"type": "text", "text": "看图"}]}]),                                             # 多模态
]


# ═════════════ 1. 现役 4.8：逐字节不变 ═════════════
@pytest.mark.parametrize("model", [M48, bt.STD, bt.LITE, bt.STD5, "deepseek-chat", ""])
@pytest.mark.parametrize("shape", range(len(SHAPES)))
def test_非新旗舰_adapt_kwargs_原对象原样返回(model: str, shape: int) -> None:
    kw = {"model": model, **SHAPES[shape]}
    out, forced = mc.adapt_kwargs(model, kw)
    assert out is kw and forced is None


@pytest.mark.parametrize("shape", range(len(SHAPES)))
async def test_48_经llm_client与降级包装发出的请求体_与官方SDK逐字节一致(shape: int) -> None:
    raw_up, cmp_up, fb_up = Upstream(), Upstream(), Upstream()
    kw = {"model": M48, **SHAPES[shape]}
    await _raw(raw_up).messages.create(**json.loads(json.dumps(kw)))
    await _compat(cmp_up).messages.create(**json.loads(json.dumps(kw)))
    await FallbackAnthropic(_compat(fb_up), [bt.STD]).messages.create(**json.loads(json.dumps(kw)))
    assert cmp_up.calls[0][1] == raw_up.calls[0][1]          # 请求体逐字节
    assert fb_up.calls[0][1] == raw_up.calls[0][1]
    for h, _ in (cmp_up.calls[0], fb_up.calls[0]):
        assert "anthropic-beta" not in h and mc.COMPAT_HEADER not in h


async def test_48_stream路径_原样透传() -> None:
    got: dict[str, Any] = {}

    class _Inner:
        def stream(self, **kw: Any) -> str:
            got.update(kw)
            return "S"

    from poc_pharma.shared.llm_client import _CompatMessages
    kw = {"model": M48, **SHAPES[2]}
    assert _CompatMessages(_Inner()).stream(**kw) == "S"
    assert got == kw


# ═════════════ 2. 新旗舰：请求体符合官方规范 ═════════════
async def test_55_首轮请求体_符合官方规范() -> None:
    up = Upstream([TOOL_USE])
    kw = {"model": M55, **json.loads(json.dumps(SHAPES[0]))}
    await _compat(up).messages.create(**kw)
    h, b = up.calls[0][0], up.body(0)
    assert b["model"] == M55
    assert b["thinking"] == {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}
    assert mc.BETA_BINDING in h["anthropic-beta"] and h[mc.COMPAT_HEADER] == mc.COMPAT_VALUE
    assert b["output_config"] == {"effort": "medium"}
    assert b["max_tokens"] == 1024 + 8192
    assert b["tool_choice"] == {"type": "auto"}                 # any 会 400
    assert b["messages"][-1]["role"] == "system" and mc.is_steer(b["messages"][-1])
    assert b["messages"][-2] == {"role": "user", "content": "让 Aria 查一下库存"}
    for k in ("temperature", "top_p", "top_k"):
        assert k not in b
    assert b["system"] == SHAPES[0]["system"] and b["tools"] == TOOLS   # 不碰 system/tools（缓存前缀）


async def test_55_强制指定工具_要求消息点名该工具() -> None:
    up = Upstream([{"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "tu_1", "name": "analyze_sales", "input": {}}]}])
    await _compat(up).messages.create(model=M55, **json.loads(json.dumps(SHAPES[1])))
    b = up.body(0)
    assert b["tool_choice"] == {"type": "auto"}
    assert "「analyze_sales」" in b["messages"][-1]["content"]
    assert len(up.calls) == 1                                    # 调对了 → 不重试


async def test_55_短输出调用_effort低档且max_tokens留余量_采样参数删除() -> None:
    up = Upstream()
    await _compat(up).messages.create(model=M55, **json.loads(json.dumps(SHAPES[4])))
    b = up.body(0)
    assert b["output_config"] == {"effort": "low"}
    assert b["max_tokens"] == 8 + 8192
    assert "temperature" not in b
    assert "tool_choice" not in b and not any(mc.is_steer(m) for m in b["messages"])


@pytest.mark.parametrize("th", [{"type": "disabled"}, {"type": "enabled", "budget_tokens": 2048}])
def test_55_思考关闭或预算写法_一律换成adaptive(th: dict[str, Any]) -> None:
    out, _ = mc.adapt_kwargs(M55, {"model": M55, "max_tokens": 4000, "thinking": th,
                                   "messages": [{"role": "user", "content": "x"}]})
    assert out["thinking"]["type"] == "adaptive" and "budget_tokens" not in out["thinking"]


def test_55_block_binding关闭_只有验收诊断开关同时在才认(monkeypatch: pytest.MonkeyPatch) -> None:
    """drop_block 是承重的——生产里 OPUS55_BLOCK_BINDING=off / error 一律不认（锁在 test_v1113_audit_ai_forced）；验收脚本同时
    设 OPUS55_BINDING_DIAG=1 时才按原样「不发思考字段也不发 beta 头」（看账号默认是否强制）。"""
    monkeypatch.setenv("OPUS55_BLOCK_BINDING", "off")
    monkeypatch.setenv("OPUS55_BINDING_DIAG", "1")
    out, _ = mc.adapt_kwargs(M55, {"model": M55, "max_tokens": 4000, "thinking": {"type": "disabled"},
                                   "messages": [{"role": "user", "content": "x"}]})
    assert "thinking" not in out                                  # 省略 = adaptive
    assert "anthropic-beta" not in out["extra_headers"]
    assert out["extra_headers"][mc.COMPAT_HEADER] == mc.COMPAT_VALUE


def test_55_调参env与封顶(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPUS55_EFFORT", "HIGH")
    monkeypatch.setenv("OPUS55_EFFORT_SHORT", "bogus")             # 非法 → 默认 low
    assert mc.effort_for(2048) == "high" and mc.effort_for(300) == "low"
    assert mc.bump_max_tokens(12000) == mc.MAX_TOKENS_CAP          # 封顶
    assert mc.bump_max_tokens(20000) == 20000                      # 原值已超封顶 → 原样
    monkeypatch.setenv("OPUS55_THINK_HEADROOM", "0")
    assert mc.bump_max_tokens(1024) == 1024


def test_55_升级幂等_再跑一遍不重复加要求消息() -> None:
    kw = {"model": M55, **json.loads(json.dumps(SHAPES[0]))}
    once, _, _ = mc.upgrade_body(kw, inplace_messages=False)
    twice, _, _ = mc.upgrade_body(once, inplace_messages=False)
    assert sum(mc.is_steer(m) for m in twice["messages"]) == 1
    assert twice["thinking"] == once["thinking"] and twice["tool_choice"] == once["tool_choice"]


def test_55_调用方extra_headers里已有beta_合并去重() -> None:
    kw = {"model": M55, "max_tokens": 100, "messages": [{"role": "user", "content": "x"}],
          "extra_headers": {"anthropic-beta": f"foo-1,{mc.BETA_BINDING}", "x-a": "1"}}
    out, _ = mc.adapt_kwargs(M55, kw)
    assert out["extra_headers"]["anthropic-beta"] == f"foo-1,{mc.BETA_BINDING}"
    assert out["extra_headers"]["x-a"] == "1"
    assert kw["extra_headers"] == {"anthropic-beta": f"foo-1,{mc.BETA_BINDING}", "x-a": "1"}  # 不改原 dict


# ═════════════ 3. 工具循环历史只追加 ═════════════
async def test_55_两轮工具循环_历史前缀逐字节一致_思考块原样回传() -> None:
    up = Upstream([TOOL_USE, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "完成"}]}])
    client = _compat(up)
    messages: list[dict[str, Any]] = [{"role": "user", "content": "让 Aria 查一下库存"}]
    r1 = await client.messages.create(model=M55, max_tokens=1024, system=SYSTEM, tools=TOOLS,
                                      tool_choice={"type": "any"}, messages=messages)
    messages.append({"role": "assistant", "content": r1.content})        # 与各 Agent 循环同写法
    messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1",
                                                  "content": "{\"ok\": true}"}]})
    r2 = await client.messages.create(model=M55, max_tokens=2048, system=SYSTEM, tools=TOOLS,
                                      messages=messages)
    b1, b2 = up.body(0), up.body(1)
    n = len(b1["messages"])
    assert b2["messages"][:n] == b1["messages"]                 # 前缀不变（要求消息留在历史里）
    assert b2["messages"][n]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig-55"}
    assert b2["system"] == b1["system"] and b2["tools"] == b1["tools"]
    assert sum(mc.is_steer(m) for m in b2["messages"]) == 1
    assert [blk.type for blk in r2.content] == ["thinking", "text"]


# ═════════════ 4. 强制选工具没调 → 重试一次 ═════════════
@pytest.mark.parametrize("first,retried", [
    ({"stop_reason": "end_turn", "content": [{"type": "text", "text": "我直接答"}]}, True),
    ({"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "t", "name": "route_to_aria", "input": {}}]}, False),
    ({"stop_reason": "refusal", "content": []}, False),
    ({"stop_reason": "max_tokens", "content": [{"type": "text", "text": "截"}]}, False),
])
async def test_55_强制选工具_没调才重试一次(first: dict[str, Any], retried: bool,
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import usage_tracker
    from poc_pharma.shared.operator_context import current_agent
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(usage_tracker, "record", lambda resp, agent, **kw: seen.append((agent, str(kw.get("reason")))))
    tok = current_agent.set("orchestrator")                      # 像 service_base 入口那样标出是哪位同事在用
    try:
        up = Upstream([first, TOOL_USE])
        await _compat(up).messages.create(model=M55, **json.loads(json.dumps(SHAPES[0])))
    finally:
        current_agent.reset(tok)
    assert len(up.calls) == (2 if retried else 1)
    if retried:
        assert up.calls[0][1] == up.calls[1][1]                    # 重试=同一份请求体（不叠要求消息）
        # 丢弃的那次照常入账：agent 列=真实同事（顾客可见面）、「为什么」只进 reason 留痕
        assert seen == [("orchestrator", "compat_retry")]
    else:
        assert seen == []


async def test_55_指定工具调错了_也重试() -> None:
    wrong = {"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "t", "name": "route_to_aria", "input": {}}]}
    up = Upstream([wrong, wrong])
    await _compat(up).messages.create(model=M55, **json.loads(json.dumps(SHAPES[1])))
    assert len(up.calls) == 2


# ═════════════ 5. 降级备用与拒答 ═════════════
async def test_55_过载降级到备用_备用请求体不带新旗舰形状(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    calls: list[tuple[dict[str, str], bytes]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((dict(req.headers), req.content))
        body = json.loads(req.content)
        if mc.is_v55(body["model"]):
            return httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error",
                                                                       "message": "Overloaded"}})
        return httpx.Response(200, json={"id": "m", "type": "message", "role": "assistant",
                                         "model": body["model"], "stop_reason": "tool_use",
                                         "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
                                         "content": TOOL_USE["content"]})

    real = CompatClient(api_key="sk", base_url="http://up.test", max_retries=0,
                        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    msgs = [{"role": "user", "content": "让 Aria 查一下库存"}]
    kw = {**json.loads(json.dumps(SHAPES[0])), "messages": msgs}
    await FallbackAnthropic(real, [bt.STD]).messages.create(model=M55, **kw)
    fb_h, fb_body = calls[-1][0], json.loads(calls[-1][1])
    assert fb_body["model"] == bt.STD
    assert fb_body["tool_choice"] == {"type": "any"}              # 原设置
    assert not any(mc.is_steer(m) for m in fb_body["messages"])   # 备用不认 role:system → 剥掉
    assert "thinking" not in fb_body and "output_config" not in fb_body
    assert fb_body["max_tokens"] == 1024
    assert "anthropic-beta" not in fb_h and mc.COMPAT_HEADER not in fb_h


async def test_55_拒答_换备用模型重答_且留痕(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import llm_fallback, usage_tracker
    from poc_pharma.shared.operator_context import current_agent
    events: list[str] = []
    monkeypatch.setattr(llm_fallback, "log_decision", lambda ev, **kw: events.append(ev))
    monkeypatch.setattr(usage_tracker, "record",
                        lambda resp, agent, **kw: events.append(f"usage:{agent}:{kw.get('reason')}"))
    up = Upstream([{"stop_reason": "refusal", "content": [], "think": False},
                   {"stop_reason": "end_turn", "content": [{"type": "text", "text": "备用答了"}]}])
    tok = current_agent.set("sales")
    try:
        resp = await FallbackAnthropic(_compat(up), [bt.STD]).messages.create(
            model=M55, max_tokens=500, messages=[{"role": "user", "content": "x"}])
    finally:
        current_agent.reset(tok)
    assert [up.body(i)["model"] for i in range(2)] == [M55, bt.STD]
    assert resp.content[0].text == "备用答了"
    # 拒答那次照常入账：agent 列=真实同事、拒答只进 reason（原来 "refusal" 直进老板「钱花在哪」）
    assert "llm_refusal_fallback" in events and "usage:sales:refusal" in events


async def test_48_拒答_行为不变_不换模型() -> None:
    up = Upstream([{"stop_reason": "refusal", "content": []}])
    resp = await FallbackAnthropic(_compat(up), [bt.STD]).messages.create(
        model=M48, max_tokens=500, messages=[{"role": "user", "content": "x"}])
    assert len(up.calls) == 1 and resp.stop_reason == "refusal"


# ═════════════ 6. 回复按块类型读 ═════════════
def test_first_block_跳过思考块_无思考块时等于content0() -> None:
    t = SimpleNamespace(type="text", text="正文")
    th = SimpleNamespace(type="thinking", thinking="")
    assert mc.first_block(SimpleNamespace(content=[th, t])) is t
    assert mc.first_block(SimpleNamespace(content=[t])) is t
    with pytest.raises(IndexError):
        mc.first_block(SimpleNamespace(content=[]))                # 与原 content[0] 同语义


# ═════════════ 7. Agent 级：Nova 两轮真循环（假上游） ═════════════
async def _run_nova(client: Any, model: str, monkeypatch: pytest.MonkeyPatch) -> str:
    from poc_pharma.agents.orchestrator import agent as nova_mod
    from poc_pharma.shared import clock_context, judge_slots
    monkeypatch.setattr(nova_mod, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    monkeypatch.setattr(nova_mod, "run_route", AsyncMock(return_value={"ok": True, "reply": "Aria：库存充足"}))
    monkeypatch.setattr(judge_slots, "risk_escalate", AsyncMock(return_value=(False, "")))
    monkeypatch.setattr(clock_context, "context_text", lambda: "【当前时间】冻结")
    nova = nova_mod.PharmaOrchestratorAgent(client, model=model)
    return await nova._ask_once("让 Aria 查一下维生素C片库存", session_id="dash:1:t:opus55")


@pytest.mark.parametrize("force", [False, True])     # Nova 首调 auto；NOVA_FORCE_ROUTE=1 回到强制派工
@pytest.mark.parametrize("wrapped", [False, True])   # True=生产同款：service_base 套降级包装
async def test_agent级_nova在新旗舰上_两轮请求合规且只追加(monkeypatch: pytest.MonkeyPatch,
                                              wrapped: bool, force: bool) -> None:
    if force:
        monkeypatch.setenv("NOVA_FORCE_ROUTE", "1")
    else:
        monkeypatch.delenv("NOVA_FORCE_ROUTE", raising=False)
    up = Upstream([TOOL_USE, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "已查：库存充足"}]}])
    client: Any = FallbackAnthropic(_compat(up), [bt.STD]) if wrapped else _compat(up)
    reply = await _run_nova(client, M55, monkeypatch)
    assert "库存充足" in reply
    b1, b2 = up.body(0), up.body(1)
    # 首调必派（any → 5.5 改 auto + 本轮工具要求）只在 NOVA_FORCE_ROUTE=1 时还有；默认首调就是 auto、不加要求
    assert b1["tool_choice"] == {"type": "auto"} and mc.is_steer(b1["messages"][-1]) is force
    assert "tool_choice" not in b2
    assert b2["messages"][:len(b1["messages"])] == b1["messages"]
    assert b2["system"] == b1["system"]


@pytest.mark.parametrize("force", [False, True])     # Nova 首调 auto·2048；NOVA_FORCE_ROUTE=1 回 any·1024
async def test_agent级_nova在48上_两轮请求体与官方SDK逐字节一致(monkeypatch: pytest.MonkeyPatch,
                                                  force: bool) -> None:
    if force:
        monkeypatch.setenv("NOVA_FORCE_ROUTE", "1")
    else:
        monkeypatch.delenv("NOVA_FORCE_ROUTE", raising=False)
    script = [TOOL_USE, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "已查：库存充足"}]}]
    raw_up, cmp_up = Upstream(list(script)), Upstream(list(script))
    r_raw = await _run_nova(_raw(raw_up), M48, monkeypatch)
    r_cmp = await _run_nova(_compat(cmp_up), M48, monkeypatch)
    assert r_raw == r_cmp
    assert [c[1] for c in cmp_up.calls] == [c[1] for c in raw_up.calls]
    exp = ({"type": "any"}, 1024) if force else ({"type": "auto"}, 2048)
    assert (cmp_up.body(0)["tool_choice"], cmp_up.body(0)["max_tokens"]) == exp
