"""Claude 模式第一阶段·先想再答（FF_THINKING·shared/thinking_mode）锁。

锁的事：
1. 开关：出厂默认开、可按企业关；关 = 六位同事 + Argus 每一次「生成回答」调用的参数与改前逐字节相同。
2. 开：只多 thinking adaptive / 放宽 max_tokens / 单次调用超时三样，其余（model/system/tools/tool_choice/messages）不变。
3. 强制选工具（Aria 首调 any；Atlas 销售意图首调指定 analyze_sales）照旧强制，同一工具循环每次请求同一份思考设置。（
   Nova 首调 auto·上限按汇总轮 2048——，强制派工兜底见 test_v1107_handoff_complete。）
4. 工具循环里 assistant 的思考块（含签名）原样回传；最终文字不含思考；流式只推正文、思考增量不外推。
5. 型号不认 adaptive（老 Haiku）→ 发出前剥掉；非 Anthropic → 不带思考、回答上限不放宽 / 降级时回 4096。
6. 上游 400 说不认思考 → 去掉思考重发一次（create 与流式两条路）；别的错误原样抛。
7. 快模型小调用（审查员等）不带思考；thinking_mode 只被同事的 agent.py 与咽喉层引用。
8. 计费：思考 token 在 usage.output_tokens 里，扣分按它算（不扣除思考部分）。
9. 考卷脚本：只认企业 17 / 老板 20；不加 --yes 只估算、不联网。
全部用假客户端 / 假 HTTP 传输，不调任何真接口。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import anthropic
import httpx
import pytest

from poc_pharma.shared import brain_tiers as bt
from poc_pharma.shared import model_compat as mc
from poc_pharma.shared import runtime_flags, thinking_mode


@pytest.fixture(autouse=True)
def _nova_legacy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认「首调前判必须交同事」+「单派答完直接交」（锁在 test_v1108_nova_fewer_calls）；本文件锁的是 Nova 汇总轮 / 事后兜底
    那条路（多步派工与开关关掉时仍走它）→ 这里固定走老路。"""
    monkeypatch.setenv("NOVA_PASSTHROUGH", "0")
    monkeypatch.setenv("NOVA_PRECHECK_ROUTE", "0")   # 「首调 auto / 强制」两种请求体都在本文件参数化锁着

ROOT = Path(__file__).resolve().parents[3]
ADAPTIVE = {"type": "adaptive"}


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("AGENT_MAX_TOKENS", "THINKING_EFFORT", "THINKING_CALL_TIMEOUT", "THINKING_LEAD_DEADLINE",
              "THINKING_WORKER_DEADLINE", "ANTHROPIC_BASE_URL", "AGENT_MODEL", "OPUS55_BLOCK_BINDING"):
        monkeypatch.delenv(k, raising=False)
    runtime_flags._CACHE.pop("FF_THINKING", None)
    for key in [k for k in runtime_flags._ECACHE if k[1] == "FF_THINKING"]:
        runtime_flags._ECACHE.pop(key, None)
    runtime_flags.set_request_eid(None)


def _on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_THINKING", "1")


def _off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_THINKING", "0")


# ═════════════ 1. 开关与参数 ═════════════
def test_出厂默认开_可按企业关(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FF_THINKING", raising=False)
    assert "FF_THINKING" in runtime_flags.TOGGLEABLE and "FF_THINKING" in runtime_flags._DEFAULT_ON
    assert thinking_mode.enabled() is True
    runtime_flags._ECACHE[(17, "FF_THINKING")] = False
    runtime_flags.set_request_eid(17)
    assert thinking_mode.enabled() is False                       # 企业 17 关了只管企业 17
    runtime_flags.set_request_eid(1)
    assert thinking_mode.enabled() is True


def test_关_只回原max_tokens_截止时间沿用原默认(monkeypatch: pytest.MonkeyPatch) -> None:
    _off(monkeypatch)
    for base in (1024, 1200, 2048, 4096):
        assert thinking_mode.request_kwargs(base, model=bt.MAX) == {"max_tokens": base}
    assert thinking_mode.reply_deadline() is None and thinking_mode.reply_deadline(lead=True) is None


def test_开_三样参数_截止时间_env可调与封顶(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    kw = thinking_mode.request_kwargs(1024, model=bt.MAX)
    assert kw == {"max_tokens": 16000, "thinking": ADAPTIVE, "timeout": 120.0}
    assert thinking_mode.reply_deadline(lead=True) == 140.0 and thinking_mode.reply_deadline() == 110.0
    monkeypatch.setenv("AGENT_MAX_TOKENS", "999999")
    assert thinking_mode.request_kwargs(2048, model=bt.MAX)["max_tokens"] == 21000     # 非流式拒发线以下
    monkeypatch.setenv("AGENT_MAX_TOKENS", "500")
    assert thinking_mode.request_kwargs(2048, model=bt.MAX)["max_tokens"] == 2048      # 不低于原值
    monkeypatch.setenv("AGENT_MAX_TOKENS", "坏值")
    assert thinking_mode.request_kwargs(2048, model=bt.MAX)["max_tokens"] == 16000
    monkeypatch.setenv("THINKING_CALL_TIMEOUT", "5")
    assert thinking_mode.request_kwargs(2048, model=bt.MAX)["timeout"] == 30.0
    monkeypatch.setenv("THINKING_LEAD_DEADLINE", "9999")
    assert thinking_mode.reply_deadline(lead=True) == 290.0                            # 低于对话中枢转发 300 秒


def test_开_effort只在显式设了且型号认时才带(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    assert "output_config" not in thinking_mode.request_kwargs(2048, model=bt.MAX)    # 不设 = 型号默认
    monkeypatch.setenv("THINKING_EFFORT", "medium")
    assert thinking_mode.request_kwargs(2048, model=bt.MAX)["output_config"] == {"effort": "medium"}
    assert "output_config" not in thinking_mode.request_kwargs(2048, model=bt.LITE)   # 老 Haiku 不认 effort
    monkeypatch.setenv("THINKING_EFFORT", "turbo")
    assert "output_config" not in thinking_mode.request_kwargs(2048, model=bt.MAX)


@pytest.mark.parametrize("model", ["deepseek-chat", "qwen-max", "gpt-5", "gemini-2.5-pro"])
def test_非Anthropic模型_开着也原样(monkeypatch: pytest.MonkeyPatch, model: str) -> None:
    _on(monkeypatch)
    assert thinking_mode.request_kwargs(2048, model=model) == {"max_tokens": 2048}


def test_开关层坏了_回到改前(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*a: Any, **k: Any) -> bool:
        raise RuntimeError("x")
    monkeypatch.setattr(runtime_flags, "is_on", _boom)
    assert thinking_mode.enabled() is False
    assert thinking_mode.request_kwargs(1024, model=bt.MAX) == {"max_tokens": 1024}


# ═════════════ 2. 型号对齐（model_compat）═════════════
@pytest.mark.parametrize("model,ok", [
    (bt.MAX, True), (bt.MAX55, True), (bt.STD, True), (bt.STD5, True), (bt.LITE, False),
    ("x-opus-4-6", True), ("x-opus-4-5-20251101", False), ("x-opus-4-1-20250805", False),
    ("x-sonnet-4-5", False), ("x-haiku-5-5", True), ("x-fable-5-1", True), ("x-3-7-sonnet-20250219", False),
    ("deepseek-chat", False), ("", False),
])
def test_认不认adaptive(model: str, ok: bool) -> None:
    assert mc.supports_adaptive(model) is ok


def test_不认adaptive的型号_发出前剥掉思考_其余不动() -> None:
    kw = {"model": bt.LITE, "max_tokens": 16000, "thinking": ADAPTIVE, "tool_choice": {"type": "any"},
          "messages": [{"role": "user", "content": "hi"}]}
    out, forced = mc.adapt_kwargs(bt.LITE, kw)
    assert "thinking" not in out and out["tool_choice"] == {"type": "any"} and forced is None
    assert {k: v for k, v in kw.items() if k != "thinking"} == out
    kw2 = {**kw, "model": bt.MAX}
    out2, _ = mc.adapt_kwargs(bt.MAX, kw2)
    assert out2 is kw2                                              # 认的型号：原对象原样
    kw3 = {"model": bt.LITE, "max_tokens": 9, "output_config": {"effort": "low"}}
    assert "output_config" not in mc.adapt_kwargs(bt.LITE, kw3)[0]


def test_网关改写成老型号_也剥掉思考_不带思考的现网流量原样() -> None:
    body = {"model": bt.LITE, "max_tokens": 16000, "thinking": ADAPTIVE, "messages": []}
    out, beta = mc.adapt_gateway(bt.LITE, body, None, False)
    assert "thinking" not in out and beta is None
    plain = {"model": bt.LITE, "max_tokens": 1024, "messages": []}
    assert mc.adapt_gateway(bt.LITE, plain, None, False)[0] is plain


def test_新旗舰_先想再答的设置保留并照旧加绑定() -> None:
    body = {"model": bt.MAX55, "max_tokens": 16000, "thinking": ADAPTIVE, "tool_choice": {"type": "any"},
            "messages": [{"role": "user", "content": "让 Aria 查库存"}]}
    out, forced = mc.adapt_kwargs(bt.MAX55, body)
    assert out["thinking"]["type"] == "adaptive" and "block_binding" in out["thinking"]
    assert out["tool_choice"] == {"type": "auto"} and forced == {"type": "any"}
    assert out["max_tokens"] == 16000


# ═════════════ 3. 每位同事：关=逐字节原样 / 开=只多三样 ═════════════
def _snap(kw: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(kw, ensure_ascii=False, default=lambda o: dict(vars(o))))


def _resp(blocks: list[Any], stop: str) -> SimpleNamespace:
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=None, model="m")


def _tool(name: str, tid: str = "tu_1") -> SimpleNamespace:
    return _resp([SimpleNamespace(type="thinking", thinking="", signature="sig-a"),
                  SimpleNamespace(type="tool_use", id=tid, name=name, input={})], "tool_use")


def _text(t: str) -> SimpleNamespace:
    return _resp([SimpleNamespace(type="thinking", thinking="内部推演：单价 128 元", signature="sig-b"),
                  SimpleNamespace(type="text", text=t)], "end_turn")


class Rec:
    """假模型客户端：按脚本回响应、记下每次调用的参数快照（没有 stream → 流式路径回落普通 create）。"""

    def __init__(self, script: list[Any]) -> None:
        self.script, self.calls = list(script), []
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        self.calls.append(_snap(kw))
        return self.script.pop(0) if self.script else _text("好的")


async def _nova(rec: Rec, mp: pytest.MonkeyPatch) -> str:
    from poc_pharma.agents.orchestrator import agent as m
    from poc_pharma.shared import clock_context, judge_slots
    mp.setattr(m, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    mp.setattr(m, "run_route", AsyncMock(return_value={"ok": True, "reply": "Aria：库存充足"}))
    mp.setattr(judge_slots, "risk_escalate", AsyncMock(return_value=(False, "")))
    mp.setattr(clock_context, "context_text", lambda: "【当前时间】冻结")
    return await m.PharmaOrchestratorAgent(rec, model=bt.MAX)._ask_once("让 Aria 看看库存", session_id="dash:1:t")


async def _aria(rec: Rec, mp: pytest.MonkeyPatch) -> str:
    from poc_pharma.agents.sales import agent as m
    mp.setattr(m, "run_tool", AsyncMock(return_value={"ok": True}))
    mp.setattr(m, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    return await m.PharmaSalesAgent(rec, model=bt.MAX).ask("帮我想一句开场白")


async def _iris(rec: Rec, mp: pytest.MonkeyPatch) -> str:
    from poc_pharma.agents.client import agent as m
    mp.setattr(m, "run_tool", AsyncMock(return_value={"ok": True}))
    return await m.PharmaClientAgent(rec, model=bt.MAX).ask("老客户最近怎么样")


async def _atlas(rec: Rec, mp: pytest.MonkeyPatch) -> str:
    from poc_pharma.agents.cockpit import agent as m
    mp.setattr(m, "run_tool", AsyncMock(return_value={"ok": True}))
    return await m.PharmaCockpitAgent(rec, model=bt.MAX).ask("帮我做个库存分析")


async def _atlas_sales(rec: Rec, mp: pytest.MonkeyPatch) -> str:
    from poc_pharma.agents.cockpit import agent as m
    mp.setattr(m, "run_tool", AsyncMock(return_value={"ok": True}))
    return await m.PharmaCockpitAgent(rec, model=bt.MAX).ask("这个月销售额多少？")


async def _esther(rec: Rec, mp: pytest.MonkeyPatch) -> str:
    from poc_pharma.agents.secretary import agent as m
    mp.setattr(m, "run_tool", AsyncMock(return_value={"ok": True}))
    return await m.PharmaSecretaryAgent(rec, model=bt.MAX).ask("团队最近有什么进展")


async def _ann_in(rec: Rec, mp: pytest.MonkeyPatch) -> str:
    from poc_pharma.agents.concierge import agent as m
    from poc_pharma.agents.concierge import internal_face
    mp.setattr(internal_face, "get_service_brief", AsyncMock(return_value={"今日咨询": 3}))
    return await m.PharmaConciergeAgent(rec, model=bt.MAX).ask_internal("客服今天怎么样")


async def _argus(rec: Rec, mp: pytest.MonkeyPatch) -> str:
    from poc_pharma.agents.argus import agent as m
    from poc_pharma.agents.argus import tools as at
    mp.setenv("AGENT_MODEL", bt.MAX)   # Argus 走默认主脑；本组断言按 4.8 请求体比对
    mp.setattr(m, "_points_ok", AsyncMock(return_value=True))
    mp.setattr(m, "load_system_prompt", AsyncMock(return_value="你是安全值守。"))
    mp.setattr(at, "staff_names", AsyncMock(return_value={}))
    mp.setattr(at, "run_tool", AsyncMock(return_value='{"ok": 1}'))
    mp.setattr(m, "_audit", lambda *a, **k: None)
    res = await m.ask("最近安全吗", user={"user_id": 1, "role": "boss", "enterprise_id": 5},
                      channel="dashboard", client=rec)
    return str(res["answer"])


_BASE = {"model", "system", "tools", "messages"}
# (名字, 跑法, 首个工具名, 改前每次调用的键集与 max_tokens)
CASES: list[tuple[str, Any, str, list[tuple[set[str], int]]]] = [
    # Nova 首调 auto + 2048（原 any + 1024·NOVA_FORCE_ROUTE=1 回原样）
    ("nova", _nova, "route_to_aria", [(_BASE | {"max_tokens", "tool_choice"}, 2048), (_BASE | {"max_tokens"}, 2048)]),
    ("aria", _aria, "query_product", [(_BASE | {"max_tokens", "tool_choice"}, 2048), (_BASE | {"max_tokens"}, 2048)]),
    ("iris", _iris, "analyze_customers", [(_BASE | {"max_tokens"}, 2048), (_BASE | {"max_tokens"}, 2048)]),
    ("atlas", _atlas, "analyze_inventory", [(_BASE | {"max_tokens"}, 4096), (_BASE | {"max_tokens"}, 4096)]),
    ("atlas_sales", _atlas_sales, "analyze_sales",
     [(_BASE | {"max_tokens", "tool_choice"}, 4096), (_BASE | {"max_tokens"}, 4096)]),
    ("esther", _esther, "check_my_updates", [(_BASE | {"max_tokens"}, 2048), (_BASE | {"max_tokens"}, 2048)]),
    ("ann_internal", _ann_in, "get_service_brief", [(_BASE | {"max_tokens"}, 1200), (_BASE | {"max_tokens"}, 1200)]),
    ("argus", _argus, "security_overview", [(_BASE | {"max_tokens"}, 1024), (_BASE | {"max_tokens"}, 1024)]),
]


async def _run(case: Any, mp: pytest.MonkeyPatch) -> tuple[Rec, str]:
    _name, fn, tool, _exp = case
    rec = Rec([_tool(tool), _text("已经看过了。")])
    reply = await fn(rec, mp)
    return rec, reply


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
async def test_关_每次生成回答的调用参数与改前一致(monkeypatch: pytest.MonkeyPatch, case: Any) -> None:
    _off(monkeypatch)
    rec, _ = await _run(case, monkeypatch)
    exp = case[3]
    assert len(rec.calls) == len(exp)
    for call, (keys, mt) in zip(rec.calls, exp, strict=True):
        assert set(call) == keys, f"{case[0]} 多/少了参数：{set(call) ^ keys}"
        assert call["max_tokens"] == mt and call["model"] == bt.MAX
    if case[0] == "aria":
        assert rec.calls[0]["tool_choice"] == {"type": "any"}
    if case[0] == "nova":   # 首调不再强制派工（auto）；该派没派由 route_guard 兜底重调
        assert rec.calls[0]["tool_choice"] == {"type": "auto"}
    if case[0] == "atlas_sales":
        assert rec.calls[0]["tool_choice"] == {"type": "tool", "name": "analyze_sales"}


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
async def test_开_只多思考三样_其余参数与关时完全相同(monkeypatch: pytest.MonkeyPatch, case: Any) -> None:
    _off(monkeypatch)
    off_rec, off_reply = await _run(case, monkeypatch)
    _on(monkeypatch)
    on_rec, on_reply = await _run(case, monkeypatch)
    assert len(on_rec.calls) == len(off_rec.calls)
    for off, on in zip(off_rec.calls, on_rec.calls, strict=True):
        assert on["thinking"] == ADAPTIVE and on["timeout"] == 120.0 and on["max_tokens"] == 16000
        strip = {k: v for k, v in on.items() if k not in ("thinking", "timeout", "max_tokens")}
        assert strip == {k: v for k, v in off.items() if k != "max_tokens"}   # 强制选工具等原样保留
    assert on_reply == off_reply
    assert "128" not in on_reply and "内部推演" not in on_reply          # 最终文字不含思考块
    if case[0] == "argus":
        assert on_rec.calls[1]["messages"][-2]["content"][0]["signature"] == "sig-a"   # 思考块原样回传


async def test_Ann对外网页面_开着也一字不动(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.concierge import agent as m
    _on(monkeypatch)
    rec = Rec([_resp([SimpleNamespace(type="text", text="您好")], "end_turn")])
    await m.PharmaConciergeAgent(rec, model=bt.MAX)._ask_once("你们卖什么", session_id="kefu:1")
    assert len(rec.calls) == 1 and set(rec.calls[0]) == _BASE | {"max_tokens"}
    assert rec.calls[0]["max_tokens"] == 1500 and "thinking" not in rec.calls[0]


# ═════════════ 4. 真 SDK 序列化：Nova 两轮（假 HTTP 上游）═════════════
class Upstream:
    def __init__(self, script: list[dict[str, Any]]) -> None:
        self.calls: list[bytes] = []
        self.script = list(script)

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req.content)
        body = json.loads(req.content)
        nxt = self.script.pop(0)
        return httpx.Response(200, json={
            "id": f"msg_{len(self.calls)}", "type": "message", "role": "assistant", "model": body["model"],
            "content": nxt["content"], "stop_reason": nxt["stop_reason"], "stop_sequence": None,
            "usage": {"input_tokens": 11, "output_tokens": 300}})

    def body(self, i: int) -> dict[str, Any]:
        return json.loads(self.calls[i])


_UP_SCRIPT = [
    {"stop_reason": "tool_use", "content": [
        {"type": "thinking", "thinking": "", "signature": "sig-round-1"},
        {"type": "tool_use", "id": "tu_1", "name": "route_to_aria", "input": {"task": "查库存"}}]},
    {"stop_reason": "end_turn", "content": [
        {"type": "thinking", "thinking": "这里是推演：一层 126、二层 48", "signature": "sig-round-2"},
        {"type": "text", "text": "已查：库存充足"}]},
]


def _client(up: Upstream) -> Any:
    from poc_pharma.shared.llm_client import AsyncAnthropic
    return AsyncAnthropic(api_key="sk-test", base_url="http://up.test",
                          http_client=httpx.AsyncClient(transport=httpx.MockTransport(up.handler)))


async def test_真SDK_nova开着_强制首调带思考_思考块原样回传_只追加(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch)
    up = Upstream(list(_UP_SCRIPT))
    reply = await _nova(_client(up), monkeypatch)            # type: ignore[arg-type]
    b0, b1 = up.body(0), up.body(1)
    # Nova 首调 auto（原 any）——思考设置照旧同一回合不变
    assert b0["tool_choice"] == {"type": "auto"} and b0["thinking"] == ADAPTIVE and b0["max_tokens"] == 16000
    assert b1["thinking"] == b0["thinking"] and "tool_choice" not in b1          # 同一回合同一份思考设置
    assert "timeout" not in b0                                                  # 超时是请求选项、不进请求体
    assert b1["messages"][:len(b0["messages"])] == b0["messages"]               # 只追加
    assistant = b1["messages"][len(b0["messages"])]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig-round-1"}
    assert reply == "已查：库存充足" and "126" not in reply


async def test_真SDK_nova关着_请求体与改前一致(monkeypatch: pytest.MonkeyPatch) -> None:
    _off(monkeypatch)
    up = Upstream(list(_UP_SCRIPT))
    await _nova(_client(up), monkeypatch)                    # type: ignore[arg-type]
    b0, b1 = up.body(0), up.body(1)
    assert "thinking" not in b0 and "thinking" not in b1 and "output_config" not in b0
    assert b0["max_tokens"] == 2048 and b1["max_tokens"] == 2048   # 首调可能就是最终回答 → 按汇总轮（原 1024）


# ═════════════ 5. 流式：思考增量绝不外推 ═════════════
class _Stream:
    def __init__(self, events: list[Any], final: Any) -> None:
        self.events, self.final = events, final

    async def __aenter__(self) -> _Stream:
        return self

    async def __aexit__(self, *a: Any) -> bool:
        return False

    def __aiter__(self) -> Any:
        async def _gen() -> Any:
            for e in self.events:
                yield e
        return _gen()

    async def get_final_message(self) -> Any:
        return self.final


def _delta(kind: str, **kw: Any) -> SimpleNamespace:
    return SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type=kind, **kw))


async def test_流式_只推正文_思考增量不外推() -> None:
    from poc_pharma.shared.streaming import StreamGuard, create_maybe_stream
    final = _text("好的，已经查到了。")
    events = [_delta("thinking_delta", thinking="推演：单价 ¥128。\n"), _delta("signature_delta", signature="s"),
              _delta("text_delta", text="好的，已经查到了。\n")]
    got: dict[str, Any] = {}

    class _Msgs:
        def stream(self, **kw: Any) -> _Stream:
            got.update(kw)
            return _Stream(events, final)

    snaps: list[str] = []

    async def _on_snap(s: str) -> None:
        snaps.append(s)
    guard = StreamGuard(_on_snap)
    res = await create_maybe_stream(SimpleNamespace(messages=_Msgs()), guard, model=bt.MAX, max_tokens=16000,
                                    thinking=ADAPTIVE, messages=[])
    assert res is final and got["thinking"] == ADAPTIVE
    assert snaps and all("128" not in s and "推演" not in s for s in snaps)
    assert "好的" in snaps[-1]


# ═════════════ 6. 400 兜底：不认思考 → 去掉思考重发一次 ═════════════
def _bad(msg: str) -> anthropic.BadRequestError:
    req = httpx.Request("POST", "http://x/v1/messages")
    return anthropic.BadRequestError(msg, response=httpx.Response(400, request=req), body={"error": {"message": msg}})


class _Inner:
    def __init__(self, first_exc: Exception | None) -> None:
        self.first_exc, self.calls = first_exc, []

    async def create(self, **kw: Any) -> Any:
        self.calls.append(dict(kw))
        if self.first_exc is not None and len(self.calls) == 1:
            raise self.first_exc
        return _text("好")


async def test_400说不认思考_去掉思考重发一次_留痕(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import llm_client
    logged: list[str] = []
    monkeypatch.setattr(thinking_mode, "note_rejection", lambda model, exc: logged.append(model))
    inner = _Inner(_bad("thinking may not be enabled when tool_choice forces tool use"))
    kw = {"model": bt.MAX, "max_tokens": 16000, "thinking": ADAPTIVE, "tool_choice": {"type": "any"}, "messages": []}
    await llm_client._CompatMessages(inner).create(**kw)
    assert len(inner.calls) == 2 and "thinking" not in inner.calls[1]
    assert inner.calls[1]["tool_choice"] == {"type": "any"} and logged == [bt.MAX]


@pytest.mark.parametrize("exc,with_thinking", [
    (_bad("max_tokens: too large"), True),          # 别的 400 → 原样抛
    (_bad("thinking is not supported"), False),     # 请求本来没带思考 → 不是我们的事，原样抛
])
async def test_其它错误_原样抛_不重发(exc: Exception, with_thinking: bool) -> None:
    from poc_pharma.shared import llm_client
    inner = _Inner(exc)
    kw: dict[str, Any] = {"model": bt.MAX, "max_tokens": 16000, "messages": []}
    if with_thinking:
        kw["thinking"] = ADAPTIVE
    with pytest.raises(anthropic.BadRequestError):
        await llm_client._CompatMessages(inner).create(**kw)
    assert len(inner.calls) == 1


async def test_流式开流就被拒_去掉思考走普通create() -> None:
    from poc_pharma.shared.streaming import StreamGuard, create_maybe_stream

    class _Msgs:
        def __init__(self) -> None:
            self.created: list[dict[str, Any]] = []

        def stream(self, **kw: Any) -> Any:
            raise _bad("thinking.type: adaptive is not supported")

        async def create(self, **kw: Any) -> Any:
            self.created.append(kw)
            return _text("好")

    async def _noop(s: str) -> None:
        return None
    msgs = _Msgs()
    await create_maybe_stream(SimpleNamespace(messages=msgs), StreamGuard(_noop), model=bt.MAX,
                              max_tokens=16000, thinking=ADAPTIVE, messages=[])
    assert len(msgs.created) == 1 and "thinking" not in msgs.created[0]


# ═════════════ 7. 非 Anthropic 适配器 ═════════════
def test_适配器_思考块不转给别家() -> None:
    from poc_pharma.shared import llm_openai_adapter as ad
    out = ad._to_openai_messages(None, [
        {"role": "user", "content": "查库存"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "推演 128", "signature": "s"},
            SimpleNamespace(type="redacted_thinking", data="xx"),
            {"type": "text", "text": "我去查"},
            {"type": "tool_use", "id": "t1", "name": "q", "input": {}}]}])
    dumped = json.dumps(out, ensure_ascii=False)
    assert "推演" not in dumped and "redacted" not in dumped and "signature" not in dumped
    assert out[1]["content"] == "我去查" and out[1]["tool_calls"][0]["id"] == "t1"


@pytest.mark.parametrize("thinking,expect_mt", [(ADAPTIVE, 4096), (None, 16000)])
async def test_适配器_先想再答请求降级到别家_不带思考_上限退回4096(monkeypatch: pytest.MonkeyPatch,
                                                         thinking: Any, expect_mt: int) -> None:
    from poc_pharma.shared import llm_openai_adapter as ad
    sent: dict[str, Any] = {}

    async def _create(**kw: Any) -> Any:
        sent.update(kw)
        msg = SimpleNamespace(content="好", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=None)
    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    monkeypatch.setattr(ad, "_client_for", lambda provider: fake)
    kw: dict[str, Any] = {"model": "deepseek-chat", "max_tokens": 16000, "messages": [{"role": "user", "content": "hi"}]}
    if thinking:
        kw["thinking"] = thinking
        kw["timeout"] = 120.0
    await ad.create(**kw)
    assert "thinking" not in sent and "timeout" not in sent and sent["max_tokens"] == expect_mt


# ═════════════ 8. 快模型小调用不带思考 ═════════════
async def test_审查员_开着也不带思考(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import output_reviewer as orv
    _on(monkeypatch)
    rec = Rec([_resp([SimpleNamespace(type="text", text="原文")], "end_turn")])
    monkeypatch.setattr(orv, "_client", rec)
    await orv._call("问题", "回复")
    assert rec.calls and "thinking" not in rec.calls[0] and rec.calls[0]["max_tokens"] == 4096


def test_thinking_mode只被同事作答与咽喉层引用() -> None:
    """快模型小调用（审查员/语义缓存/自动记忆/翻译/判断引擎…）绝不经这里：引用方是固定白名单。"""
    allow = {"agents/orchestrator/agent.py", "agents/sales/agent.py", "agents/client/agent.py",
             "agents/cockpit/agent.py", "agents/secretary/agent.py", "agents/concierge/agent.py",
             "agents/argus/agent.py", "shared/llm_client.py", "shared/streaming.py", "shared/thinking_mode.py"}
    import ast
    pkg = ROOT / "poc_pharma"
    users = set()
    for p in pkg.rglob("*.py"):
        rel = p.relative_to(pkg).as_posix()
        if rel.startswith("tests/"):
            continue
        src = p.read_text(encoding="utf-8")
        if "thinking_mode" not in src:
            continue
        for node in ast.walk(ast.parse(src)):
            names = ([a.name for a in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else [])
            mod = (node.module or "") if isinstance(node, ast.ImportFrom) else ""
            if any(n.split(".")[-1] == "thinking_mode" for n in names) or mod.endswith("thinking_mode"):
                users.add(rel)
    assert users <= allow, f"白名单外引用了 thinking_mode：{users - allow}"
    assert allow - {"shared/thinking_mode.py"} <= users


# ═════════════ 9. 计费：思考 token 在 output_tokens 里 ═════════════
def test_计费按含思考的output_tokens扣分(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import points, usage_tracker
    seen: list[tuple[Any, ...]] = []

    def _pfu(model: str, in_t: int, out_t: int, cache_r: int = 0, cache_w: int = 0) -> int:
        seen.append((model, in_t, out_t))
        return 1
    monkeypatch.setattr(points, "points_for_usage", _pfu)

    def _spawn(coro: Any) -> None:
        coro.close()
    monkeypatch.setattr(usage_tracker, "_spawn", _spawn)
    resp = SimpleNamespace(model=bt.MAX, usage=SimpleNamespace(
        input_tokens=25, output_tokens=348, cache_read_input_tokens=0, cache_creation_input_tokens=0,
        output_tokens_details=SimpleNamespace(thinking_tokens=312)))
    usage_tracker.record(resp, "orchestrator")
    assert seen == [(bt.MAX, 25, 348)]                  # 348 = 含 312 思考 token 的总数，不扣除
