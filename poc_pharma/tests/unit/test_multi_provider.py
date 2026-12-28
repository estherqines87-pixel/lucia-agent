"""多供应商接入测试：OpenAI 兼容适配器双向翻译 + 注册表按 key 点亮 + 分流。

价格红线正交：本层只做协议翻译/路由，不碰价格。可靠性：任一供应商挂→降级到 Claude(_is_retryable 通用)。
"""
from __future__ import annotations

from types import SimpleNamespace

from poc_pharma.shared import llm_fallback
from poc_pharma.shared import llm_openai_adapter as ad
from poc_pharma.shared import model_registry as reg


def _oai_resp(content=None, tool_calls=None, finish="stop", prompt=100, completion=20, cached=0):
    ptd = SimpleNamespace(cached_tokens=cached)
    usage = SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, prompt_tokens_details=ptd)
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)],
                           usage=usage, model="deepseek-chat")


def _fake_client(resp, captured):
    class _Comp:
        async def create(self, **kw):
            captured.update(kw)
            return resp
    return SimpleNamespace(chat=SimpleNamespace(completions=_Comp()))


# ── 注册表：provider 判定 + 按 key 点亮 + 新模型在池 ──
def test_registry_providers_and_key_gating(monkeypatch):
    assert reg.provider_of("opus") == "anthropic"
    assert reg.provider_of("deepseek-chat") == "deepseek"
    assert reg.provider_of("glm-4.6") == "zhipu"
    assert reg.provider_of("doubao-pro-32k") == "doubao"
    assert reg.provider_of("grok-4") == "xai"
    assert reg.provider_of("gemini-2.5-pro") == "google"
    assert reg.is_openai_compatible("deepseek-chat") and not reg.is_openai_compatible("claude-opus-4-8")
    # Anthropic 始终可用；DeepSeek 配了 key 才可用
    assert reg.is_assignable("opus")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert not reg.is_assignable("deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-x")
    assert reg.is_assignable("deepseek") and reg.model_id_of("deepseek") == "deepseek-chat"
    # 全市场模型都在池里
    keys = {m["key"] for m in reg.catalog()}
    assert {"glm", "doubao", "grok", "gemini", "chatgpt", "qwen", "deepseek"} <= keys
    # 成本表认得新家族
    assert reg.cost_per_mtok("glm-4.6")[0] > 0 and reg.cost_per_mtok("grok-4")[1] > 0
    assert reg.cost_per_mtok("doubao-pro-32k")[1] > 0


# ── 请求翻译：Anthropic → OpenAI ──
def test_request_translation_messages_tools():
    tu = ad._ToolUseBlock("call_9", "lookup_price", {"pid": "P1"})
    msgs = [
        {"role": "user", "content": "报价"},
        {"role": "assistant", "content": [ad._TextBlock("我查下"), tu]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_9", "content": "¥12"}]},
    ]
    out = ad._to_openai_messages([{"type": "text", "text": "你是助手", "cache_control": {"type": "ephemeral"}}], msgs)
    assert out[0] == {"role": "system", "content": "你是助手"}          # cache_control 抹掉
    assert out[1] == {"role": "user", "content": "报价"}
    am = out[2]
    assert am["role"] == "assistant" and am["tool_calls"][0]["id"] == "call_9"
    assert am["tool_calls"][0]["function"]["name"] == "lookup_price"
    tm = out[3]
    assert tm["role"] == "tool" and tm["tool_call_id"] == "call_9" and "¥12" in tm["content"]
    # tools + tool_choice 翻译
    tools = ad._to_openai_tools([{"name": "q", "description": "d", "input_schema": {"type": "object"}}])
    assert tools[0]["type"] == "function" and tools[0]["function"]["name"] == "q"
    assert ad._to_openai_tool_choice({"type": "any"}) == "required"
    assert ad._to_openai_tool_choice({"type": "auto"}) == "auto"
    assert ad._to_openai_tool_choice({"type": "tool", "name": "q"})["function"]["name"] == "q"


# ── 端到端：create() 翻译请求 + 调用 + 翻译响应回 Anthropic 形状 ──
async def test_adapter_text_response(monkeypatch):
    cap: dict = {}
    monkeypatch.setattr(ad, "_client_for", lambda p: _fake_client(_oai_resp(content="你好"), cap))
    resp = await ad.create(
        model="deepseek-chat", max_tokens=100,
        system="你是助手",
        tools=[{"name": "query_product", "description": "查", "input_schema": {"type": "object"}}],
        tool_choice={"type": "any"},
        messages=[{"role": "user", "content": "在吗"}])
    assert cap["model"] == "deepseek-chat" and cap["tool_choice"] == "required"
    assert cap["messages"][0]["role"] == "system"
    assert resp.content[0].type == "text" and resp.content[0].text == "你好"
    assert resp.stop_reason == "end_turn" and resp.usage.output_tokens == 20
    assert resp.model == "deepseek-chat"          # 用请求 model_id(保证成本归家族)


async def test_adapter_tool_use_response(monkeypatch):
    tc = SimpleNamespace(id="call_1", function=SimpleNamespace(name="query_product", arguments='{"q":"维C"}'))
    monkeypatch.setattr(ad, "_client_for",
                        lambda p: _fake_client(_oai_resp(tool_calls=[tc], finish="tool_calls", cached=30), {}))
    resp = await ad.create(model="deepseek-chat", max_tokens=100,
                          messages=[{"role": "user", "content": "查维C"}])
    assert resp.stop_reason == "tool_use"
    blk = [b for b in resp.content if b.type == "tool_use"][0]
    assert blk.name == "query_product" and blk.input == {"q": "维C"} and blk.id == "call_1"
    assert resp.usage.cache_read_input_tokens == 30 and resp.usage.input_tokens == 70  # 100-30 缓存


# ── 分流：非 Anthropic 走适配器、Anthropic 走原生 ──
async def test_fallback_dispatch_routing(monkeypatch):
    called: dict = {}

    async def fake_adapter_create(**kw):
        called["adapter_model"] = kw["model"]
        return SimpleNamespace(usage=None)

    monkeypatch.setattr(ad, "create", fake_adapter_create)

    class _RealMsgs:
        async def create(self, **kw):
            called["real_model"] = kw["model"]
            return SimpleNamespace(usage=None)

    real = SimpleNamespace(messages=_RealMsgs())
    await llm_fallback._dispatch(real, "deepseek-chat", {"messages": []})
    assert called.get("adapter_model") == "deepseek-chat" and "real_model" not in called
    await llm_fallback._dispatch(real, "claude-opus-4-8", {"messages": []})
    assert called.get("real_model") == "claude-opus-4-8"


# ── 降级判定通用：OpenAI 风格错误也能触发降级到 Claude ──
class ConnectionFakeError(Exception):
    """类名含 Connection → 被通用降级判定识别（模拟任一供应商连接错）。"""


class _StatusError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"status {status}")
        self.status_code = status


def test_is_retryable_provider_agnostic():
    assert llm_fallback._is_retryable(ConnectionFakeError())   # 连接错(任一家)→可降级到 Claude
    assert llm_fallback._is_retryable(_StatusError(529))         # 过载
    assert llm_fallback._is_retryable(_StatusError(503))         # 5xx
    assert not llm_fallback._is_retryable(_StatusError(400))     # 400 不降级
