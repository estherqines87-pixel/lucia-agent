"""OpenAI 兼容适配器：让所有非 Anthropic 模型(DeepSeek/千问/GPT/Gemini/GLM/豆包/Grok…)以 **Anthropic 的接口形状**被 5 个
Agent 调用（多供应商接入核心）。

为什么这么做：5 个 Agent 的 ask 循环全是按 Anthropic 响应结构写的（response.content 块 /
stop_reason / tool_use 块 / cached_system / tool_result）。这些模型又都提供 **OpenAI 兼容接口**。
所以本模块做双向翻译：
  - 入：Anthropic 风格 system(可含 cache_control 块)/messages(含 tool_use/tool_result 块)/tools
        → OpenAI 风格 messages / tools / tool_choice。
  - 出：OpenAI choices[0].message(+tool_calls) → Anthropic 风格响应对象(.content 块/.stop_reason/.usage)。
加一个新供应商 = model_registry 加一行(base_url+key_env)，本模块零改动。

价格红线正交：本模块只做协议翻译，绝不碰价格/合规逻辑（filter_rx_price 在更外层、与模型无关）。
可靠性：失败抛给上层 llm_fallback（会降级到 Claude 兜底）；绝不静默吞成空回复。
"""
from __future__ import annotations

import json
from typing import Any

from poc_pharma.shared import model_registry


# ── Anthropic 风格响应 shim（Agent 循环按属性访问：block.type/.text/.name/.input/.id）──
class _TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text or ""


class _ToolUseBlock:
    type = "tool_use"

    def __init__(self, id: str, name: str, input: dict[str, Any]) -> None:  # noqa: A002
        self.id = id
        self.name = name
        self.input = input or {}


class _Usage:
    def __init__(self, input_tokens: int, output_tokens: int, cache_read: int) -> None:
        self.input_tokens = int(input_tokens)
        self.output_tokens = int(output_tokens)
        self.cache_read_input_tokens = int(cache_read)
        self.cache_creation_input_tokens = 0


class _Response:
    def __init__(self, content: list[Any], stop_reason: str, usage: _Usage, model: str) -> None:
        self.content = content
        self.stop_reason = stop_reason
        self.usage = usage
        self.model = model


# ── 入：Anthropic → OpenAI ──
def _bget(b: Any, key: str, default: Any = None) -> Any:
    """块取值：兼容 dict（tool_result 等）与 shim 对象（response.content 回填进 messages）。"""
    if isinstance(b, dict):
        return b.get(key, default)
    return getattr(b, key, default)


def _system_text(system: Any) -> str:
    """system 可能是 str，或 cached_system() 的 [{type:text,text,...}] 块列表 → 抽成纯文本。"""
    if not system:
        return ""
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return "\n".join(str(_bget(b, "text", "")) for b in system if _bget(b, "type") == "text")
    return str(system)


def _content_str(c: Any) -> str:
    """tool_result 的 content 可能是 str 或块列表 → 拍平成字符串。"""
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(str(_bget(b, "text", b) if isinstance(b, dict) else b) for b in c)
    return str(c)


def _to_openai_messages(system: Any, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    sys_text = _system_text(system)
    if sys_text:
        out.append({"role": "system", "content": sys_text})
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        tool_msgs: list[dict[str, Any]] = []
        for b in (content or []):
            bt = _bget(b, "type")
            if bt == "text":
                text_parts.append(str(_bget(b, "text", "")))
            elif bt == "tool_use":
                tool_calls.append({
                    "id": str(_bget(b, "id", "")),
                    "type": "function",
                    "function": {
                        "name": str(_bget(b, "name", "")),
                        "arguments": json.dumps(_bget(b, "input", {}) or {}, ensure_ascii=False),
                    },
                })
            elif bt == "tool_result":
                tool_msgs.append({
                    "role": "tool",
                    "tool_call_id": str(_bget(b, "tool_use_id", "")),
                    "content": _content_str(_bget(b, "content", "")),
                })
            elif bt in ("thinking", "redacted_thinking"):
                continue   # 思考块（先想再答·FF_THINKING）是 Anthropic 专有、带签名，别家不认——一律不转
            # 其它块(image 等多模态)暂跳过——OpenAI 兼容多模态格式各家不一，后续按需加
        if role == "assistant":
            am: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts) or None}
            if tool_calls:
                am["tool_calls"] = tool_calls
            out.append(am)
        else:
            if text_parts:
                out.append({"role": "user", "content": "".join(text_parts)})
            out.extend(tool_msgs)   # tool 结果须紧跟带 tool_calls 的 assistant 之后（顺序天然保证）
    return out


def _to_openai_tools(tools: Any) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    return [{
        "type": "function",
        "function": {
            "name": t["name"],
            "description": t.get("description", ""),
            "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
        },
    } for t in tools]


def _to_openai_tool_choice(tc: Any) -> Any:
    """Anthropic tool_choice → OpenAI。{type:any}→required·{type:auto}→auto·{type:tool,name}→具体。"""
    if not tc:
        return None
    t = tc.get("type") if isinstance(tc, dict) else None
    if t == "any":
        return "required"
    if t == "tool" and tc.get("name"):
        return {"type": "function", "function": {"name": tc["name"]}}
    return "auto"


# ── 出：OpenAI → Anthropic ──
def _to_anthropic_response(resp: Any, model_id: str) -> _Response:
    choice = resp.choices[0]
    msg = choice.message
    blocks: list[Any] = []
    if getattr(msg, "content", None):
        blocks.append(_TextBlock(str(msg.content)))
    for tc in (getattr(msg, "tool_calls", None) or []):
        try:
            args = json.loads(tc.function.arguments or "{}")
        except (ValueError, TypeError):
            args = {}
        blocks.append(_ToolUseBlock(str(tc.id), str(tc.function.name), args))
    finish = getattr(choice, "finish_reason", "")
    stop = "tool_use" if getattr(msg, "tool_calls", None) else (
        "max_tokens" if finish == "length" else "end_turn")
    u = getattr(resp, "usage", None)
    prompt = int(getattr(u, "prompt_tokens", 0) or 0) if u else 0
    completion = int(getattr(u, "completion_tokens", 0) or 0) if u else 0
    cached = 0
    ptd = getattr(u, "prompt_tokens_details", None) if u else None
    if ptd is not None:
        cached = int(getattr(ptd, "cached_tokens", 0) or 0)
    if not cached and u is not None:
        # 计费：DeepSeek 原生口径是 prompt_cache_hit_tokens（不走 details）——漏读会把缓存命中按全价入成本，客户被多收数倍于承诺
        # 的计费口径。
        cached = int(getattr(u, "prompt_cache_hit_tokens", 0) or 0)
    usage = _Usage(max(0, prompt - cached), completion, cached)
    # model 用**请求的 model_id**（保证 usage_tracker 按正确家族算成本/积分）
    return _Response(blocks, stop, usage, model_id)


# ── 对外：单一入口（llm_fallback 分流到此）──
_CLIENTS: dict[str, Any] = {}   # 按 provider 缓存 AsyncOpenAI（复用连接池）
_FALLBACK_MAX_TOKENS = 4096     # 先想再答请求降级到别家时的回答上限（见 create）


def _client_for(provider: str) -> Any:
    from openai import AsyncOpenAI
    base_url = model_registry.provider_base_url(provider)
    api_key = model_registry.provider_api_key(provider)
    if not api_key:
        raise RuntimeError(f"供应商 {provider} 未配置 API key（无法调用其模型）")
    cache_key = f"{provider}|{base_url}"
    c = _CLIENTS.get(cache_key)
    if c is None:
        c = AsyncOpenAI(base_url=base_url or None, api_key=api_key, timeout=90.0, max_retries=2)
        _CLIENTS[cache_key] = c
    return c


async def create(**kwargs: Any) -> _Response:
    """以 Anthropic 接口形状调用 OpenAI 兼容模型，返回 Anthropic 风格响应。

    kwargs 同 Anthropic messages.create：model / max_tokens / system / tools / tool_choice / messages。
    """
    model_id = str(kwargs.get("model", ""))
    provider = model_registry.provider_of(model_id)
    client = _client_for(provider)
    oai_kwargs: dict[str, Any] = {
        "model": model_id,
        "messages": _to_openai_messages(kwargs.get("system"), kwargs.get("messages", [])),
    }
    if kwargs.get("max_tokens"):
        oai_kwargs["max_tokens"] = int(kwargs["max_tokens"])
        if kwargs.get("thinking") is not None:
            # 先想再答的请求（主模型那边放宽了回答上限）被降级到别家：thinking 参数本来就不转（下面只映射认识的键），
            # 回答上限退回 4096＝改前六位同事用过的最大值（各家上限不一，超了直接 400）。不带 thinking 的请求原样。
            oai_kwargs["max_tokens"] = min(oai_kwargs["max_tokens"], _FALLBACK_MAX_TOKENS)
    tools = _to_openai_tools(kwargs.get("tools"))
    if tools:
        oai_kwargs["tools"] = tools
        choice = _to_openai_tool_choice(kwargs.get("tool_choice"))
        if choice is not None:
            oai_kwargs["tool_choice"] = choice
    if kwargs.get("temperature") is not None:
        oai_kwargs["temperature"] = kwargs["temperature"]
    resp = await client.chat.completions.create(**oai_kwargs)
    return _to_anthropic_response(resp, model_id)
