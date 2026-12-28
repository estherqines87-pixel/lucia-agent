"""LLM 客户端单一构造咽喉——默认中性 User-Agent（UA 疫苗）。

Cloudflare 新区默认开「Block AI bots」，名单含 Anthropic——客户实例经公网网关的大脑调用被**边缘 403**（"Your request
was blocked"），中央零日志、聊天全挂。客户网络里任何"拦 AI"的中间盒子都可能咬同一口。

疫苗＝把 SDK 默认 UA（"Anthropic/Python x.y"）换成中性产品标识，一处收口：
- 全仓 `from poc_pharma.shared.llm_client import AsyncAnthropic` 替代直接 import anthropic；
- 调用方传了自己的 default_headers 也不丢（合并，UA 只在未指定时兜底）；
- UA 可 env `QK_LLM_UA` 覆盖。

价格红线正交：只改 HTTP 头，不碰任何价格/权限/计费逻辑。
"""
from __future__ import annotations

import os
from functools import cached_property
from typing import Any

from anthropic import AsyncAnthropic as _AsyncAnthropic


class _CompatMessages:
    """messages 资源的薄包装（新旗舰升级准备）：create/stream 发出前按目标模型过`model_compat.adapt_kwargs`——现役 4.8 等模型
    原对象原样透传（请求体逐字节不变），只有新一代旗舰才改形状。其余属性（batches/count_tokens/with_raw_response…）一
    律转发原资源。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def create(self, **kwargs: Any) -> Any:
        from poc_pharma.shared import model_compat as mc
        kwargs = _purpose(self._inner, _narrow(kwargs))
        sent, forced = mc.adapt_kwargs(str(kwargs.get("model") or ""), kwargs)
        sent = _no_internal_headers(sent)
        try:
            resp = await self._inner.create(**sent)
        except Exception as exc:
            # 先想再答兜底（Claude 模式）：上游不认这份思考设置（400 且报错提到 thinking）→ 去掉思考重发一次。不带 thinking 的请求
            # （=开关关着 / 快模型小调用）永远走不到这里，行为不变。
            from poc_pharma.shared import thinking_mode as tm
            if not tm.is_thinking_rejection(exc, sent):
                raise
            tm.note_rejection(str(kwargs.get("model") or ""), exc)
            sent = tm.without_thinking(sent)
            resp = await self._inner.create(**sent)
        if forced is not None and not sent.get("stream") and mc.should_retry_forced(resp, forced):
            # 原来强制选工具、这次没调（auto 不保证）→ 记一笔（真烧了 token 照常入账）后重试一次
            _note_forced_miss(resp, forced)
            resp = await self._inner.create(**sent)
        return resp

    def stream(self, **kwargs: Any) -> Any:
        from poc_pharma.shared import model_compat as mc
        kwargs = _purpose(self._inner, _narrow(kwargs))
        sent, _forced = mc.adapt_kwargs(str(kwargs.get("model") or ""), kwargs)
        sent = _no_internal_headers(sent)
        return self._inner.stream(**sent)


def _narrow(kwargs: dict[str, Any]) -> dict[str, Any]:
    """专项小助手对话：工具清单只留助手挂的那几项（不是助手对话 → 原对象原样·请求体逐字节不变）。"""
    try:
        from poc_pharma.shared import custom_assistants
        return custom_assistants.narrow_request(kwargs)
    except Exception:  # noqa: BLE001 - 收窄失败不改请求（执行侧 rbac.guard 仍会按助手清单拒）
        return kwargs


def _purpose(inner: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """开放接口会话（dash:{企业}:{账号}:sys:api…）里的模型调用带用途头 `X-QK-Purpose: open_api`——客户机经中央网关时积分明细写
    「开放接口」。客户端自己已带用途头（翻译 / 审查员 / 知识库整理…）的不动；不是开放接口会话 → 原对象原样（请求逐字节
    不变）。只改备注、不改扣多少（网关不把它当免改写用途）。"""
    try:
        from poc_pharma.shared import usage_tracker
        purpose = usage_tracker.api_purpose()   # open_api / mcp_tools（D5·员工 AI 工具接入单列）/ 空
        if not purpose:
            return kwargs
        defaults = getattr(getattr(inner, "_client", None), "default_headers", {}) or {}
        extra = dict(kwargs.get("extra_headers") or {})
        if any(str(k).lower() == "x-qk-purpose" for k in [*defaults, *extra]):
            return kwargs
        extra["X-QK-Purpose"] = purpose
        return {**kwargs, "extra_headers": extra}
    except Exception:  # noqa: BLE001 - 头加不上绝不影响调用
        return kwargs


def _no_internal_headers(kwargs: dict[str, Any]) -> dict[str, Any]:
    """社区版直连模型厂商：X-QK-* 是给我方网关看的标记，发出前去掉。商业版 → 原对象原样。"""
    from poc_pharma.shared import edition
    if not edition.is_community() or not kwargs.get("extra_headers"):
        return kwargs
    kept = {k: v for k, v in dict(kwargs["extra_headers"]).items() if not str(k).lower().startswith("x-qk-")}
    out = {k: v for k, v in kwargs.items() if k != "extra_headers"}
    return {**out, "extra_headers": kept} if kept else out


def _note_forced_miss(resp: Any, forced: dict[str, Any]) -> None:
    """被丢弃的那次回复：留痕 + 用量照常入账（绝不抛）。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("llm_forced_tool_miss", want=str(forced.get("name") or forced.get("type")),
                     stop=str(getattr(resp, "stop_reason", "")))
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import usage_tracker
        # agent 列填真实同事（顾客可见面），「为什么单独入账」只进留痕
        usage_tracker.record(resp, usage_tracker.caller_agent(), reason="compat_retry")
    except Exception:  # noqa: BLE001
        pass


def neutral_ua() -> str:
    return (os.getenv("QK_LLM_UA", "").strip()
            or f"LuciaOS/{os.getenv('CLIENT_LATEST_VERSION', '1.0').strip() or '1.0'}")


class AsyncAnthropic(_AsyncAnthropic):
    """默认带中性 UA 的 AsyncAnthropic（其余行为与官方 SDK 完全一致）。"""

    def __init__(self, *, internal: bool = False, **kwargs) -> None:
        """internal=True：标记这是系统内部调用（健康探针/自测等，非真人对话）——网关据此**不把它记进服务方后台的对话日志**（否则探
        针每几秒一次会把真实对话刷没）。计费仍照常（token 真烧了）。"""
        headers = dict(kwargs.pop("default_headers", None) or {})
        headers.setdefault("User-Agent", neutral_ua())
        # CF 边缘加严(客户端半场)：实例配了 Access 服务令牌就带上——中央在 CF 控制台开强制后,不带令牌的请求在边缘即弹、到不了中
        # 央。未配 = 零变化。只在「本次调用的目标就是我方网关」时带（白名单·由出口函数按目标主机判定）：没配地址＝SDK 直连模型
        # 厂商、或地址指向别处，一律不带——否则通行证随每次调用泄给第三方（接下发链时查出的泄露面）。
        try:
            from poc_pharma.shared.central_headers import cf_access_headers
            _target = str(kwargs.get("base_url") or os.getenv("ANTHROPIC_BASE_URL") or "")
            for _k, _v in cf_access_headers(target_url=_target).items():
                headers.setdefault(_k, _v)
        except Exception:  # noqa: BLE001 - 头拼不上绝不影响 LLM 调用
            pass
        if internal:
            headers.setdefault("X-QK-Trace", "internal")
        from poc_pharma.shared import edition
        if edition.is_community():   # 用途 / 追踪头只给我方网关看；社区版直连模型厂商，不带
            headers = {k: v for k, v in headers.items() if not str(k).lower().startswith("x-qk-")}
        super().__init__(default_headers=headers, **kwargs)

    @cached_property
    def messages(self) -> Any:
        """同官方 SDK 的 messages 资源，外包一层模型请求体适配（见 _CompatMessages）。"""
        from anthropic.resources.messages import AsyncMessages
        return _CompatMessages(AsyncMessages(self))
