"""「先想再答」开关与请求参数（Claude 模式第一阶段）。

为什么：「天花灯具布置图里有多少个 R1」——图纸一层、二层各有一张同名图，同事只答了一层的数、没给二层和合计，老板只能自
己做加减法。好的答法是先把题想清楚（对得上的有几处、有没有两种理解）再写结论。这一层让生成回答的那几次模型调用带上
`thinking={"type": "adaptive"}`（模型自己判断这道题值不值得先想、想多少），并把回答上限放宽到容得下「思考 + 回答」。

用在哪：六位同事（Nova / Aria / Iris / Atlas / Esther + Ann 的对内同事面）与 Argus 问答里**生成回答**的调用。
审查员、语义缓存、自动记忆提取、翻译、判断引擎等快模型小调用不经这里，一律不带思考。Ann 的对外网页面不接。

铁律：
- 开关 FF_THINKING（runtime_flags·出厂默认开·可按企业关）。**关 = 请求参数与改前逐字节相同**：request_kwargs 只回
  {"max_tokens": 原值}；reply_deadline 回 None（沿用原来的 90 秒默认）。唯一例外：目标是新一代旗舰（思考关不掉）时「关」
  = effort low（想得最少·最快最省）+单次 120 秒 / 作答 140·110 秒时限照旧——原来「关」在新旗舰上反而按 medium 思考、还
  回落到 90 秒时限（更慢更容易超时）。
- 非 Anthropic 模型（OpenAI 兼容各家）→ 原样（思考是 Anthropic 接口的能力；各家回答上限不一，不放宽）。
- 型号不支持 adaptive（老 Haiku 等）→ model_compat 在发出前剥掉（这里不判型号：降级链 / 网关还可能换模型）。
- 强制选工具（Aria 首调 any，Atlas 销售意图首调 tool·Nova 首调 auto、该派没派时兜底以 any 重调）照旧强制，同一个工具循
  环里每次请求都带同一份思考设置（官方：一个工具循环 = 一个回合，回合内不换思考配置）。现役型号接受「adaptive + 强制选
  工具」、那一次跳过思考直接出工具调用 → 派工行为与改前一致；思考发生在拿到工具结果之后。新旗舰拒强制选工具，由
  model_compat 改 auto。
- 价格红线正交：只改「想不想、写多长、等多久」，价格 / 合规 / 权限 / 输出过滤一概不碰。思考块从不进回复文字
  （各同事取文字只取 text 块；流式 StreamGuard 只吃 text_delta）。
- 计费：思考 token 本来就算在 usage.output_tokens 里（官方口径：output_tokens 是含思考的计费总数），
  usage_tracker / 网关按它扣分，积分口径不变。
"""
from __future__ import annotations

import os
from typing import Any

FLAG = "FF_THINKING"

DEFAULT_MAX_TOKENS = 16000     # 非流式也安全（SDK 估时约 7.5 分钟 < 10 分钟拒发线）·官方非流式建议值
MAX_TOKENS_CEILING = 21000     # 超过约 21333 非流式请求会被 SDK 当「可能超 10 分钟」拒发
DEFAULT_CALL_TIMEOUT = 120.0   # 单次模型调用上限（原客户端 90 秒；先想再答的回答要多给一点）
DEFAULT_LEAD_DEADLINE = 140.0  # Nova 一次完整作答上限（两次尝试 ≈ 281 秒 < 对话中枢转发 300 秒）
DEFAULT_WORKER_DEADLINE = 110.0  # 专员一次完整作答上限（在 Nova 一次作答里办完还留出汇总的时间）
_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def enabled() -> bool:
    """FF_THINKING 当前是否开着（企业覆盖 → 全局 → env → 出厂默认开）。读不到 = 关（= 改前行为）。"""
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on(FLAG))
    except Exception:  # noqa: BLE001 - 开关层坏了不许拖垮对话：回到改前
        return False


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    raw = os.getenv(name, "").strip()
    try:
        v = float(raw) if raw else default
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def answer_max_tokens(base: int) -> int:
    """开着时的回答上限：env AGENT_MAX_TOKENS（默认 16000），不低于原值、不高于 21000。"""
    raw = os.getenv("AGENT_MAX_TOKENS", "").strip()
    try:
        v = int(raw) if raw else DEFAULT_MAX_TOKENS
    except ValueError:
        v = DEFAULT_MAX_TOKENS
    return max(int(base), min(v, MAX_TOKENS_CEILING))


def _effort() -> str:
    v = os.getenv("THINKING_EFFORT", "").strip().lower()
    return v if v in _EFFORTS else ""


def _is_native(model: str) -> bool:
    try:
        from poc_pharma.shared import model_registry
        return not model_registry.is_openai_compatible(str(model or ""))
    except Exception:  # noqa: BLE001
        return True


def request_kwargs(base_max_tokens: int, *, model: str) -> dict[str, Any]:
    """生成回答那次调用的参数片段（调用处 `**request_kwargs(原 max_tokens, model=…)` 展开）。

    关 / 非 Anthropic 模型 → {"max_tokens": 原值}（与改前逐字节相同）。
    开 → max_tokens 放宽 + thinking adaptive + 单次调用超时 120 秒（env THINKING_CALL_TIMEOUT）；
    env THINKING_EFFORT 设了（low…max）且型号认 effort → 再带 output_config.effort（不设 = 型号默认）。
    """
    if not _is_native(model):
        return {"max_tokens": base_max_tokens}
    if not enabled():
        if _always_thinks(model):
            return off_kwargs(base_max_tokens)
        return {"max_tokens": base_max_tokens}
    out: dict[str, Any] = {
        "max_tokens": answer_max_tokens(base_max_tokens),
        "thinking": {"type": "adaptive"},
        "timeout": _env_float("THINKING_CALL_TIMEOUT", DEFAULT_CALL_TIMEOUT, 30.0, 600.0),
    }
    eff = _effort()
    if eff:
        from poc_pharma.shared import model_compat
        if model_compat.supports_effort(model):
            out["output_config"] = {"effort": eff}
    return out


def _always_thinks(model: str) -> bool:
    """目标型号思考关不掉（新一代旗舰·model_compat.is_v55）。"""
    try:
        from poc_pharma.shared import model_compat
        return bool(model) and model_compat.is_v55(model)
    except Exception:  # noqa: BLE001
        return False


def off_kwargs(base_max_tokens: int) -> dict[str, Any]:
    """关着、但目标型号思考关不掉：effort low（想得最少）+ 单次调用 120 秒。max_tokens 照原值（model_compat 再给思考留余量）。"""
    return {"max_tokens": base_max_tokens, "output_config": {"effort": "low"},
            "timeout": _env_float("THINKING_CALL_TIMEOUT", DEFAULT_CALL_TIMEOUT, 30.0, 600.0)}


def reply_deadline(*, lead: bool = False, model: str = "") -> float | None:
    """reply_with_retry 的单次作答上限。关 → None（沿用原默认）；开 → Nova 140 秒 / 专员 110 秒（env 可调）。model：关着但目
    标是思考关不掉的新旗舰 → 照开着的时限（它照样会想，按 90 秒容易超时）。"""
    if not enabled() and not _always_thinks(model):
        return None
    if lead:
        return _env_float("THINKING_LEAD_DEADLINE", DEFAULT_LEAD_DEADLINE, 30.0, 290.0)
    return _env_float("THINKING_WORKER_DEADLINE", DEFAULT_WORKER_DEADLINE, 30.0, 290.0)


# ── 兜底：万一某个型号 / 通道不认这份思考设置（400 且报错里提到 thinking）→ 去掉思考重发一次 ──
def without_thinking(kwargs: dict[str, Any]) -> dict[str, Any]:
    """去掉本层加的思考相关参数（thinking / effort），其余原样（max_tokens 保留放宽后的值）。"""
    out = {k: v for k, v in kwargs.items() if k != "thinking"}
    oc = out.get("output_config")
    if isinstance(oc, dict) and "effort" in oc:
        rest = {k: v for k, v in oc.items() if k != "effort"}
        if rest:
            out["output_config"] = rest
        else:
            out.pop("output_config")
    return out


def is_thinking_rejection(exc: BaseException, kwargs: dict[str, Any]) -> bool:
    """这次失败是不是「上游不认思考设置」：请求带了 thinking + HTTP 400 + 报错文字提到 thinking。"""
    if "thinking" not in kwargs:
        return False
    if getattr(exc, "status_code", None) != 400:
        return False
    msg = str(getattr(exc, "message", "") or exc).lower()
    return "thinking" in msg


def note_rejection(model: str, exc: BaseException) -> None:
    """留痕（绝不抛）：哪个型号拒了思考设置——运维据此决定要不要对它关 FF_THINKING。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("thinking_rejected", model=str(model or "")[:64], error=type(exc).__name__)
    except Exception:  # noqa: BLE001
        pass

