"""模型请求体适配层（旗舰 4.8 → 5.5 升级准备）。

为什么要这一层：新一代旗舰（brain_tiers.MAX55）有几处接口跟现役 4.8 不一样，原样发会 400 或悄悄变样
（出处=官方 Opus 5.5 migration guide「What every request to Claude Opus 5.5 must satisfy」）：
1. 思考常开、关不掉：`thinking` 只认 adaptive，disabled / enabled+budget 都 400；思考 token 计入
   max_tokens（4.8 不发 thinking=不思考，原来按「只装回复」定的 max_tokens 会被思考吃掉→截断）。
2. effort 默认 medium（4.8 是 high）→ 显式给；短输出调用（max_tokens≤512）给 low 控延迟。
3. 强制选工具 tool_choice any/tool 一律 400 → 改 auto，并在最后一条 user 后**追加一条 role:system
   「本轮工具要求」**（官方做法）；这条消息**原地**追加进调用方的 messages，让同一轮后续请求的
   历史里一直带着它（思考块与对话前缀绑定，删掉=编辑历史）。
4. 非默认采样参数（temperature/top_p/top_k）400 → 删。
5. 思考块与对话前缀绑定（preserved thinking）：默认显式 `block_binding=drop_block`（前缀对不上=丢思考块降级，绝不 400），
   需 beta 头 thinking-binding-controls-2026-08-01。原来已知的前缀变动源（cached_system 里「当前时间」块精确到分钟，工
   具循环跨分钟时 system 会变）已挪走：每轮会变的块由 llm_cache.turn_request 合进本轮用户消息末尾、各同事本轮内 system
   只算一次；drop_block 照旧留着兜底（压缩换摘要、历史窗口滑动等）。

铁律：
- 只在目标模型是 MAX55 时改；其它模型**原对象原样返回**（4.8 请求体逐字节不变·锁 test_v1020_opus55*）。
- 唯一例外：messages 里已有本层追加的「本轮工具要求」消息（5.5 那一轮留下的、又降级发给别的模型）
  → 发往别的模型时剥掉它（Sonnet 4.6 / Haiku 4.5 不认 role:system，不剥就 400）。
- 网关侧：客户端适配过的请求带 `x-qk-compat: v55` 头；网关只在「改写成 5.5 且客户端没适配过」时补适配、
  「客户端为 5.5 适配过却被改写成别的模型」时撤回（无此头的现网流量一律原样）。
- 价格红线正交：本层只改请求形状，不碰价格/合规/权限；输出层 filter_rx_price / rx_scrub 照常兜底。
- 本文件不写任何模型专名字面量（出厂明文锁 test_brain_tiers），编号一律取 brain_tiers。
"""
from __future__ import annotations

import os
import re
from typing import Any

from poc_pharma.shared import brain_tiers as _bt

BETA_BINDING = "thinking-binding-controls-2026-08-01"
BETA_HEADER = _bt.PROVIDER_A + "-beta"     # 请求头名（专名从 brain_tiers 取·出厂明文零专名）
COMPAT_HEADER = "x-qk-compat"
COMPAT_VALUE = "v55"
STEER_MARK = "【系统·本轮工具要求】"

SHORT_MAX_TOKENS = 512          # 原 max_tokens ≤ 此值 = 短输出调用（分类/一句话）→ 走短档 effort
MAX_TOKENS_CAP = 16000          # 非流式上限（SDK 估时 >10 分钟会拒；16000 约 7.5 分钟）
_DEFAULT_HEADROOM = 8192        # 给思考留的余量
_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_BINDINGS = ("drop_block", "error")
# 不认 effort 的老型号（网关撤回适配时用；按编号片段判断，不写专名）
_NO_EFFORT = ("haiku-4", "sonnet-4-5", "sonnet-4-2", "sonnet-3", "opus-4-1", "opus-4-2", "-3-")
_TAG_V55 = _bt.MAX55.split("-", 1)[1]    # 「opus-5-5」：认 Bedrock 等带前缀的写法


# ── 判定 ──
def is_v55(model: Any) -> bool:
    """目标模型是否新一代旗舰（需 5.5 请求形状）。"""
    return _TAG_V55 in str(model or "").lower()


def supports_effort(model: Any) -> bool:
    s = str(model or "").lower()
    return not any(t in s for t in _NO_EFFORT)


# 认 adaptive 思考的最低版本（官方 Thinking & Effort 表：Opus / Sonnet 4.6 起、Haiku 5.5 起；更新的家族一律认）。
# 编号片段判断、不写专名；认不出版本（老命名「3-7-sonnet」等）→ 按不认处理（剥掉思考=与改前一样不思考）。
_ADAPTIVE_FROM = {"opus": (4, 6), "sonnet": (4, 6), "haiku": (5, 5)}
_ALWAYS_ADAPTIVE = ("fable", "mythos")
_FAMILY_VER = re.compile(r"(opus|sonnet|haiku)[-_. ]?(\d{1,2})(?:[-_.](\d{1,2}))?(?!\d)")


def supports_adaptive(model: Any) -> bool:
    """目标型号是否接受 thinking={"type": "adaptive"}（先想再答用）。"""
    s = str(model or "").lower()
    if any(t in s for t in _ALWAYS_ADAPTIVE):
        return True
    m = _FAMILY_VER.search(s)
    if not m:
        return False
    ver = (int(m.group(2)), int(m.group(3) or 0))
    return ver >= _ADAPTIVE_FROM[m.group(1)]


def fit_thinking(model: Any, body: dict[str, Any]) -> dict[str, Any]:
    """把「先想再答」的思考设置对齐到目标型号：不认 adaptive 的型号剥掉 adaptive 思考、不认 effort 的剥掉 effort。
    没东西要改 → **原对象原样返回**（不带思考的现网请求恒原样·锁 test_v1020_opus55*）。新旗舰不走这里（upgrade_body 管）。"""
    th = body.get("thinking")
    oc = body.get("output_config")
    drop_th = isinstance(th, dict) and th.get("type") == "adaptive" and not supports_adaptive(model)
    drop_eff = isinstance(oc, dict) and "effort" in oc and not supports_effort(model)
    if not (drop_th or drop_eff):
        return body
    out = dict(body)
    if drop_th:
        out.pop("thinking", None)
    if drop_eff:
        rest = {k: v for k, v in oc.items() if k != "effort"}   # type: ignore[union-attr]
        if rest:
            out["output_config"] = rest
        else:
            out.pop("output_config", None)
    return out


# ── 调参（全部有默认值；空串/非法值 = 默认）──
def _env_choice(name: str, allowed: tuple[str, ...], default: str) -> str:
    v = os.getenv(name, "").strip().lower()
    return v if v in allowed else default


def effort_for(max_tokens: Any) -> str:
    """按原 max_tokens 选 effort：短输出 → OPUS55_EFFORT_SHORT(low)；其余 → OPUS55_EFFORT(medium)。"""
    try:
        short = 0 < int(max_tokens) <= SHORT_MAX_TOKENS
    except (TypeError, ValueError):
        short = False
    if short:
        return _env_choice("OPUS55_EFFORT_SHORT", _EFFORTS, "low")
    return _env_choice("OPUS55_EFFORT", _EFFORTS, "medium")


def light_kwargs(model: Any, *, timeout: float | None = None) -> dict[str, Any]:
    """快活小调用（拆任务 / 压前情摘要 / 内容工厂 / Ann 对外网页面）的额外参数。

    这几处跟着服务方后台指派的模型走；指派成新一代旗舰时思考关不掉、upgrade_body 按 max_tokens 判会给 medium——
    又慢又贵、还可能拖过上游时限。目标是新旗舰 → 显式 effort low（upgrade_body 用 setdefault，不会覆盖）+ 可选单次超时；
    其它型号 → {}（请求体逐字节不变）。调用处 `**light_kwargs(model, timeout=…)` 展开。"""
    if not is_v55(model):
        return {}
    out: dict[str, Any] = {"output_config": {"effort": "low"}}
    if timeout:
        out["timeout"] = float(timeout)
    return out


def think_headroom() -> int:
    raw = os.getenv("OPUS55_THINK_HEADROOM", "").strip()
    try:
        return max(0, int(raw)) if raw else _DEFAULT_HEADROOM
    except ValueError:
        return _DEFAULT_HEADROOM


def block_binding() -> str:
    """恒为 drop_block（它是承重的）。

    思考块与对话前缀绑定：前缀一变（前情摘要换掉旧轮次、读取窗口滑动、本层原地追加「本轮工具要求」后又剥掉……）就对不上。
    drop_block = 对不上就丢掉旧思考块照常答；error = 直接 400；不发（off）= 按账号默认——开的账号默认就是强制（等于
    error）。所以生产里 OPUS55_BLOCK_BINDING 设成 off / error 一律不认、照旧drop_block。只有验收脚本为了看账号默认是否
    强制，会同时设 OPUS55_BINDING_DIAG=1 才放行。"""
    raw = os.getenv("OPUS55_BLOCK_BINDING", "").strip().lower()
    if os.getenv("OPUS55_BINDING_DIAG", "").strip() == "1":
        if raw in ("off", "0", "none", "unset"):
            return ""
        return raw if raw in _BINDINGS else "drop_block"
    return "drop_block"


def bump_max_tokens(mt: int) -> int:
    """原 max_tokens + 思考余量，封顶 MAX_TOKENS_CAP；原值已 ≥ 封顶则原样。"""
    if mt >= MAX_TOKENS_CAP:
        return mt
    return min(mt + think_headroom(), MAX_TOKENS_CAP)


# ── 「本轮工具要求」system 消息 ──
def steer_text(choice: dict[str, Any]) -> str:
    if choice.get("type") == "tool" and choice.get("name"):
        return (f"{STEER_MARK}本轮回复必须先调用工具「{choice['name']}」（这是系统流程要求），"
                "不要直接用文字作答。")
    return (f"{STEER_MARK}本轮回复必须先调用一个工具（从已提供的工具里选最合适的，这是系统流程要求），"
            "不要直接用文字作答。")


def is_steer(msg: Any) -> bool:
    return (isinstance(msg, dict) and msg.get("role") == "system"
            and isinstance(msg.get("content"), str) and msg["content"].startswith(STEER_MARK))


_TOOL_NAME = re.compile(r"「([^」]+)」")


def restore_choice(text: str) -> dict[str, Any]:
    """从「本轮工具要求」原文还原原来的强制选工具设置（网关撤回适配用）。"""
    m = _TOOL_NAME.search(text[len(STEER_MARK):] if text.startswith(STEER_MARK) else text)
    return {"type": "tool", "name": m.group(1)} if m else {"type": "any"}


def _role(msg: Any) -> str:
    if isinstance(msg, dict):
        return str(msg.get("role") or "")
    return str(getattr(msg, "role", "") or "")


# ── 升级：把一份 4.8 形状的请求体改成 5.5 形状（纯函数·只有 messages 可选原地追加）──
def upgrade_body(body: dict[str, Any], *, inplace_messages: bool
                 ) -> tuple[dict[str, Any], list[str], dict[str, Any] | None]:
    """返回 (新请求体, 需加的 beta 名, 原强制选工具设置或 None)。幂等：已是 5.5 形状的再跑一遍不重复加。"""
    out = dict(body)
    betas: list[str] = []
    # 1. 思考：只许 adaptive；默认带 block_binding
    th = out.get("thinking")
    adaptive = isinstance(th, dict) and th.get("type") == "adaptive"
    bb = block_binding()
    if adaptive or bb:
        new_th: dict[str, Any] = dict(th) if adaptive and isinstance(th, dict) else {"type": "adaptive"}
        if bb:
            new_th.setdefault("block_binding", {"prefix_mismatch_behavior": bb})
        if "block_binding" in new_th:
            betas.append(BETA_BINDING)
        out["thinking"] = new_th
    else:
        out.pop("thinking", None)          # 省略 = adaptive（官方等价写法）
    # 2. effort 显式给（按原 max_tokens 判断长短）
    oc = out.get("output_config")
    new_oc: dict[str, Any] = dict(oc) if isinstance(oc, dict) else {}
    new_oc.setdefault("effort", effort_for(body.get("max_tokens")))
    out["output_config"] = new_oc
    # 3. max_tokens 给思考留余量（幂等：网关见到客户端适配过的请求不会再跑这里）
    mt = body.get("max_tokens")
    if isinstance(mt, int) and not isinstance(mt, bool) and mt > 0:
        out["max_tokens"] = bump_max_tokens(mt)
    # 4. 非默认采样参数一律 400 → 删
    for k in ("temperature", "top_p", "top_k"):
        out.pop(k, None)
    # 5. 强制选工具 → auto + 本轮工具要求
    forced: dict[str, Any] | None = None
    tc = out.get("tool_choice")
    if isinstance(tc, dict) and tc.get("type") in ("any", "tool"):
        forced = dict(tc)
        new_tc: dict[str, Any] = {"type": "auto"}
        if "disable_parallel_tool_use" in tc:
            new_tc["disable_parallel_tool_use"] = tc["disable_parallel_tool_use"]
        out["tool_choice"] = new_tc
        msgs = out.get("messages")
        if isinstance(msgs, list) and msgs and not is_steer(msgs[-1]) and _role(msgs[-1]) == "user":
            steer = {"role": "system", "content": steer_text(forced)}
            if inplace_messages:
                msgs.append(steer)          # 原地：同一轮后续请求的历史里一直带着它
            else:
                out["messages"] = [*msgs, steer]
    return out, betas, forced


# ── 撤回：5.5 形状的请求体发往别的模型 ──
def sanitize_body(model: Any, body: dict[str, Any], *, full: bool) -> dict[str, Any]:
    """剥「本轮工具要求」消息（末条是它=原来是强制选工具→还原）；full=网关撤回：再去掉本层加的思考/effort。"""
    out = dict(body)
    msgs = out.get("messages")
    if isinstance(msgs, list) and any(is_steer(m) for m in msgs):
        if is_steer(msgs[-1]):
            tc = out.get("tool_choice")
            if tc is None or (isinstance(tc, dict) and tc.get("type") == "auto"):
                restored = restore_choice(str(msgs[-1]["content"]))
                if isinstance(tc, dict) and "disable_parallel_tool_use" in tc:
                    restored["disable_parallel_tool_use"] = tc["disable_parallel_tool_use"]
                out["tool_choice"] = restored
        out["messages"] = [m for m in msgs if not is_steer(m)]
    if full:
        th = out.get("thinking")
        if isinstance(th, dict) and "block_binding" in th:
            out.pop("thinking")            # 只有本层会发带 block_binding 的思考设置
        oc = out.get("output_config")
        if isinstance(oc, dict) and "effort" in oc and not supports_effort(model):
            rest = {k: v for k, v in oc.items() if k != "effort"}
            if rest:
                out["output_config"] = rest
            else:
                out.pop("output_config")
    return out


def merge_beta(existing: str | None, add: list[str], remove: tuple[str, ...] = ()) -> str | None:
    """合并 anthropic-beta 头（逗号分隔·去重·保序）。结果为空 → None。"""
    items = [s.strip() for s in str(existing or "").split(",") if s.strip()]
    for b in add:
        if b not in items:
            items.append(b)
    items = [s for s in items if s not in remove]
    return ",".join(items) if items else None


# ── SDK 入口（llm_client.AsyncAnthropic.messages 调它）──
def adapt_kwargs(model: Any, kwargs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """返回 (发给 SDK 的 kwargs, 原强制选工具设置或 None)。非 5.5 且无本层残留 → 原对象原样返回。"""
    if is_v55(model):
        out, betas, forced = upgrade_body(kwargs, inplace_messages=True)
        eh = dict(kwargs.get("extra_headers") or {})
        merged = merge_beta(eh.get(BETA_HEADER), betas)
        if merged:
            eh[BETA_HEADER] = merged
        eh[COMPAT_HEADER] = COMPAT_VALUE
        out["extra_headers"] = eh
        return out, forced
    msgs = kwargs.get("messages")
    if isinstance(msgs, list) and any(is_steer(m) for m in msgs):
        return fit_thinking(model, sanitize_body(model, kwargs, full=False)), None
    return fit_thinking(model, kwargs), None


# ── 网关入口（gateway /v1/messages 改写模型之后调它）──
def adapt_gateway(model: Any, body: dict[str, Any], beta: str | None, adapted_by_client: bool
                  ) -> tuple[dict[str, Any], str | None]:
    """返回 (转发的请求体, 转发的 anthropic-beta 头)。无适配头的非 5.5 流量 → 原样。"""
    if is_v55(model):
        if adapted_by_client:
            return body, beta
        out, betas, _ = upgrade_body(body, inplace_messages=False)
        return out, merge_beta(beta, betas)
    if adapted_by_client:
        return (fit_thinking(model, sanitize_body(model, body, full=True)),
                merge_beta(beta, [], remove=(BETA_BINDING,)))
    return fit_thinking(model, body), beta


# ── 响应侧 ──
def tool_called(resp: Any, forced: dict[str, Any]) -> bool:
    names = [getattr(b, "name", None) for b in (getattr(resp, "content", None) or [])
             if getattr(b, "type", None) == "tool_use"]
    if forced.get("type") == "tool":
        return forced.get("name") in names
    return bool(names)


def should_retry_forced(resp: Any, forced: dict[str, Any] | None) -> bool:
    """原来强制选工具、这次却没调（或调错）→ 重试一次（官方建议：auto 不保证调用，要查、没调就重试）。
    拒答/截断/流式对象不重试。"""
    if not forced:
        return False
    stop = getattr(resp, "stop_reason", None)
    if stop not in ("end_turn", "stop_sequence", "tool_use"):
        return False
    return not tool_called(resp, forced)


def first_block(resp: Any) -> Any:
    """回复里第一个非思考块——替代 content[0] 的按位置读法（5.5 回复开头可能是思考块）。
    4.8 无思考块时恰好就是 content[0]（行为不变）；全是思考块 → 退回 content[0]；
    空 content → 与原写法一样抛 IndexError（调用方原有的异常处理照旧生效）。"""
    content = getattr(resp, "content", None)
    if isinstance(content, (list, tuple)):
        for b in content:
            if getattr(b, "type", None) not in ("thinking", "redacted_thinking"):
                return b
    return content[0]  # type: ignore[index]  # 与原 response.content[0] 同语义
