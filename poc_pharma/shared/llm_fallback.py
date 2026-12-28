"""LLM 降级备用 + 熔断（第五章 韧性）。

透明包装 AsyncAnthropic：`messages.create` 在「过载/5xx/超时/限流」时自动换备用模型重试
（Anthropic 内部降级，数据不出境、零新依赖、合规安全）；配熔断器，依赖持续挂掉时快速失败。
其它属性一律转发真实 client（鸭子类型，4 Agent 调用方完全无感）。

只在单一构造点 service_base 注入 → 所有 Agent + 需 client 的能力(话术/经营建议)统一获益；
用 mock client 直接构造 Agent 的单测不经此路径，零影响。

env：LLM_FALLBACK_MODELS（逗号分隔，默认 claude-sonnet-4-6，主模型挂了也别掉太狠）、LLM_CB_FAILS、LLM_CB_RESET。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import anthropic

from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared import metrics
from poc_pharma.shared.circuit_breaker import AsyncCircuitBreaker, CircuitOpenError
from poc_pharma.shared.observability import log_decision

_DEFAULT_FALLBACKS = [m.strip() for m in (os.getenv("LLM_FALLBACK_MODELS") or _bt.STD).split(",") if m.strip()]


_BRAIN_ALERT_TASKS: set = set()


def _maybe_brain_alert(exc: Exception) -> None:
    """账户级故障(断粮/key 失效)→厂商暗线告警(节流 30min)。

    客户机上同样生效——alert_notify 只发厂商渠道,客户无感;网关哨兵覆盖客户流量,
    这里补的是「本机 Agent 直连官方」那条路,双保险。绝不反噬调用主链路。"""
    try:
        low = str(exc).lower()
        # 告警借 Nova 私信送达（演示时也可能被看到）：标题与正文都不带上游平台原文、美元和技术词
        if "credit balance" in low or "purchase credits" in low:
            kind, title = "billing", "🔴 AI 算力账户余额不足（AI 将失灵）——请立即充值"
            detail = "AI 调用被拒：算力账户余额不足。充值后请在厂商台「中央大脑余额」点「充值后对基准」同步一次。"
        elif getattr(exc, "status_code", None) == 401 or "authentication_error" in low:
            kind, title = "auth", "🔴 AI 算力账户鉴权失败（钥匙失效）"
            detail = "AI 调用被拒：算力账户的钥匙无效或已被停用，请换一把新钥匙。"
        else:
            return
        import asyncio as _a

        from poc_pharma.shared import alert_notify
        t = _a.get_running_loop().create_task(
            alert_notify.alert(title, detail, key=f"brain_{kind}", throttle_sec=1800))
        _BRAIN_ALERT_TASKS.add(t)
        t.add_done_callback(_BRAIN_ALERT_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


def _is_retryable(exc: Exception) -> bool:
    """该错误换个模型/重试有戏吗？连接/超时、5xx、529 过载、429 限流 → 是；400 等 4xx → 否。

    供应商无关：Anthropic 与 OpenAI 兼容(DeepSeek/千问/GPT/Gemini/GLM/豆包/Grok)的连接/超时
    错误类名都含 Connection/Timeout、status_code 各家通用 → 任一供应商挂了都能降级到下一个(默认 Claude)。
    """
    if isinstance(exc, (anthropic.APIConnectionError, anthropic.APITimeoutError)):
        return True
    try:   # 中央「用量异常刹车」：换模型也走同一网关同样被限——不降级白打
        from poc_pharma.shared import usage_brake_client
        if usage_brake_client.is_brake_error(exc):
            return False
    except Exception:  # noqa: BLE001
        pass
    name = type(exc).__name__
    if "Connection" in name or "Timeout" in name:
        return True
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status == 429 or status == 529 or status >= 500
    return False


def _refused_try_next(resp: Any, model_id: Any, has_next: bool, primary: Any) -> bool:
    """新一代旗舰的安全分类器会以 HTTP 200 + stop_reason="refusal" 拒答（无异常、content 为空或半截）。
    只对新旗舰生效（现役 4.8 行为一字不变）：还有备用模型 → 留痕+用量照常入账，返回 True 让上层换下一个
    （客户端自己重试=官方 pattern 3；不用服务端 fallbacks 参数：其顶层 usage 只算最后一次尝试，计费会漏）。"""
    try:
        from poc_pharma.shared import model_compat
        if not (has_next and getattr(resp, "stop_reason", None) == "refusal"
                and model_compat.is_v55(model_id)):
            return False
        cat = getattr(getattr(resp, "stop_details", None), "category", None)
        print(f"[llm-fallback] 模型 {model_id} 拒答(category={cat})，换下一个备用")
        log_decision("llm_refusal_fallback", primary=primary, used=model_id, category=str(cat))
        metrics.inc_llm(model_id, "refusal")
        try:
            from poc_pharma.shared import usage_tracker
            # 被丢弃的这次也照常入账（token 真烧了）；agent 列填真实同事、拒答只进留痕
            usage_tracker.record(resp, usage_tracker.caller_agent(), reason="refusal")
        except Exception:  # noqa: BLE001
            pass
        return True
    except Exception:  # noqa: BLE001 - 判定失败=按原样返回这次回复
        return False


async def _dispatch(real_client: Any, model_id: str, kwargs: dict[str, Any]) -> Any:
    """按 model 的 provider 分流：Anthropic 走原生(行为不变)；其余走 OpenAI 兼容适配器。"""
    from poc_pharma.shared import model_registry
    if model_registry.is_openai_compatible(model_id):
        from poc_pharma.shared import llm_openai_adapter
        return await llm_openai_adapter.create(**{**kwargs, "model": model_id})
    return await real_client.messages.create(**{**kwargs, "model": model_id})


class _MessagesProxy:
    def __init__(self, real_client: Any, fallback_models: list[str], breaker: AsyncCircuitBreaker) -> None:
        self._real = real_client
        self._fb = fallback_models
        self._breaker = breaker

    async def create(self, **kwargs: Any) -> Any:
        if not self._breaker.allow():  # 熔断打开 → 快速失败，调用方走兜底
            raise CircuitOpenError(f"LLM 熔断打开({self._breaker.name})，暂走兜底")
        # 成本护栏（全局清单#4）：本月预算用尽 → 调用前熔断，绝不静默烧钱。
        # 预算未配置(LLM_BUDGET_MONTHLY_USD<=0)时 allow_call 恒 True、零开销。
        from poc_pharma.shared import llm_budget
        if not await llm_budget.allow_call():
            raise llm_budget.BudgetExceededError("本月 LLM 预算已用尽，调用熔断（走安全兜底）")
        primary = kwargs.get("model")
        models = [primary] + [m for m in self._fb if m and m != primary]
        last_exc: Exception | None = None
        for i, m in enumerate(models):
            try:
                resp = await _dispatch(self._real, m, kwargs)   # 按 provider 分流(Anthropic/OpenAI兼容)
                await llm_budget.record(m, getattr(resp, "usage", None))  # 记账(永不抛)
                if _refused_try_next(resp, m, i < len(models) - 1, primary):
                    continue   # 新旗舰安全分类器拒答（HTTP 200 + stop_reason=refusal）→ 换备用模型重答
                metrics.inc_llm(m, "ok" if i == 0 else "fallback")
                if i > 0:
                    print(f"[llm-fallback] 主模型 {primary} 失败，已降级到 {m} 成功")
                    log_decision("llm_fallback", primary=primary, used=m)
                self._breaker.record_success()
                return resp
            except CircuitOpenError:
                raise
            except Exception as exc:
                last_exc = exc
                if not _is_retryable(exc):
                    _maybe_brain_alert(exc)   # 账户级故障(断粮/坏key)→厂商即时告警
                    raise  # 400 等非依赖故障：不计入熔断、不换模型，原样抛
                print(f"[llm-fallback] 模型 {m} 失败({type(exc).__name__})，换下一个备用")
                # api()：换模型前退避+抖动——429/529 时主备同账号大概率同样过载，零间隔连打+多请求同步重试=雪崩放大。指数退避(0.5,1,2..)
                # ×随机抖动错峰。
                if i < len(models) - 1:
                    import random as _rnd
                    await asyncio.sleep(min(4.0, 0.5 * (2 ** i)) * (0.5 + _rnd.random()))
        # 所有模型都挂（依赖确实有问题）→ 计一次熔断失败，抛最后的错给上层兜底
        self._breaker.record_failure()
        metrics.inc_llm(primary or "?", "fail")
        log_decision("llm_all_models_failed", primary=primary,
                     error=type(last_exc).__name__ if last_exc else "unknown")
        assert last_exc is not None
        raise last_exc


    def stream(self, **kwargs: Any) -> Any:
        """流式版：预算闸+熔断照查，流结束按 usage 记账。

        刻意不做模型降级链——流式中途换模型帧序会乱；流式失败由上层 reply_with_retry
        第二次尝试走 create（完整降级链）兜底，韧性不降级。
        """
        proxy = self

        class _GuardedStream:
            def __init__(self) -> None:
                self._mgr: Any = None
                self._stream: Any = None
                self._model = str(kwargs.get("model", "?"))

            async def __aenter__(self) -> Any:
                if not proxy._breaker.allow():
                    raise CircuitOpenError(f"LLM 熔断打开({proxy._breaker.name})，暂走兜底")
                from poc_pharma.shared import llm_budget
                if not await llm_budget.allow_call():
                    raise llm_budget.BudgetExceededError("本月 LLM 预算已用尽，调用熔断（走安全兜底）")
                self._mgr = proxy._real.messages.stream(**kwargs)
                self._stream = await self._mgr.__aenter__()
                return self._stream

            async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
                try:
                    if exc_type is None and self._stream is not None:
                        from poc_pharma.shared import llm_budget
                        msg = await self._stream.get_final_message()  # SDK 幂等（累积快照）
                        await llm_budget.record(self._model, getattr(msg, "usage", None))
                        metrics.inc_llm(self._model, "ok")
                        proxy._breaker.record_success()
                    elif exc is not None and _is_retryable(exc):
                        proxy._breaker.record_failure()
                        metrics.inc_llm(self._model, "fail")
                except Exception:
                    pass  # 记账/计数永不影响主流程
                if self._mgr is not None:
                    return await self._mgr.__aexit__(exc_type, exc, tb)
                return False

        return _GuardedStream()


class FallbackAnthropic:
    """AsyncAnthropic 的透明降级包装。messages.create 走降级+熔断，其余转发真实 client。"""

    def __init__(self, real_client: Any, fallback_models: list[str] | None = None,
                 breaker: AsyncCircuitBreaker | None = None) -> None:
        object.__setattr__(self, "_real", real_client)
        br = breaker or AsyncCircuitBreaker(
            _bt.PROVIDER_A,
            fail_threshold=int(os.getenv("LLM_CB_FAILS", "5")),
            reset_timeout=float(os.getenv("LLM_CB_RESET", "30")),
        )
        object.__setattr__(self, "_breaker", br)
        fbs = _DEFAULT_FALLBACKS if fallback_models is None else fallback_models
        object.__setattr__(self, "messages", _MessagesProxy(real_client, fbs, br))

    def __getattr__(self, name: str) -> Any:
        # 只有常规查找失败才到这（messages/_real/_breaker 已显式设过）→ 转发真实 client
        return getattr(object.__getattribute__(self, "_real"), name)


def wrap_with_fallback(real_client: Any, fallback_models: list[str] | None = None) -> Any:
    """没配降级链就原样返回（零行为变化）；配了就包一层透明降级。"""
    fbs = _DEFAULT_FALLBACKS if fallback_models is None else fallback_models
    if not fbs:
        return real_client
    return FallbackAnthropic(real_client, fbs)
