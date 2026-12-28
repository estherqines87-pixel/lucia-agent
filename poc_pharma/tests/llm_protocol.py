"""LLM 请求协议不变量校验器。

的假模型服务器在每次被调用时校验请求体（tool_use/tool_result 配对、序列合法），让 1200+ 集成测试零成本兼职「上下文完整
性」回归。Lucia版：测试里 mock Anthropic client时调用 `validate_request(messages)`——任何 agent 循环的历史拼装 bug（孤
儿 tool_use、角色乱序、空内容）会在**无关测试**里当场炸出来，而不是等真实 400。

用法（推荐写进各测试的 FakeClient.messages.create）::

    from poc_pharma.tests.llm_protocol import validate_request
    class _Msgs:
        async def create(self, **kw):
            validate_request(kw.get("messages", []))
            return make_text_response("好的")

不 import 生产代码（纯 stdlib），永不出现在生产镜像。
"""
from __future__ import annotations

from typing import Any


def _blocks(content: Any) -> list[dict[str, Any]]:
    """content 归一化成块列表：str → [text 块]；list → 原样（元素允许对象或 dict）。"""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    out = []
    for b in content or []:
        if isinstance(b, dict):
            out.append(b)
        else:  # SDK 对象（tool_use block 等）——按属性读
            out.append({"type": getattr(b, "type", "?"), "id": getattr(b, "id", None),
                        "tool_use_id": getattr(b, "tool_use_id", None)})
    return out


def validate_request(messages: list[dict[str, Any]]) -> None:
    """校验发给 Claude 的 messages 数组的协议不变量。违反即 AssertionError（带定位）。

    不变量（Anthropic Messages API 硬约束 + 价格红线链路约定）：
      1. 首条 role 必须是 user；role 只能是 user/assistant。
      2. assistant 消息里的每个 tool_use，其后紧邻的 user 消息里必须有同 id 的 tool_result。
      3. tool_result 只允许出现在 user 消息中，且必须有前一条 assistant 的配对 tool_use。
      4. content 不得为空（空串/空列表都会 400）。
    """
    assert messages, "messages 不能为空"
    assert messages[0].get("role") == "user", f"首条必须是 user，实际 {messages[0].get('role')}"
    pending_tool_ids: set[str] = set()
    for i, m in enumerate(messages):
        role = m.get("role")
        assert role in ("user", "assistant"), f"messages[{i}] 非法 role={role}"
        raw = m.get("content")
        assert raw not in ("", [], None) and (not isinstance(raw, str) or raw.strip()), \
            f"messages[{i}] content 为空（API 会 400）"
        blocks = _blocks(raw)
        uses = {b.get("id") for b in blocks if b.get("type") == "tool_use"}
        results = {b.get("tool_use_id") for b in blocks if b.get("type") == "tool_result"}
        if role == "assistant":
            assert not results, f"messages[{i}] assistant 里出现 tool_result（只能在 user）"
            if pending_tool_ids:
                raise AssertionError(
                    f"messages[{i}] 前有未回填的 tool_use {pending_tool_ids}（孤儿调用会 400）")
            pending_tool_ids = {u for u in uses if u}
        else:
            assert not uses, f"messages[{i}] user 里出现 tool_use（只能在 assistant）"
            orphan = {r for r in results if r} - pending_tool_ids
            assert not orphan, f"messages[{i}] tool_result 无配对 tool_use：{orphan}"
            missing = pending_tool_ids - {r for r in results if r}
            assert not missing, f"messages[{i}] 漏回填 tool_result：{missing}"
            pending_tool_ids = set()
    assert not pending_tool_ids, f"末尾残留未回填的 tool_use：{pending_tool_ids}"


def render_model_visible(system: Any, messages: list[dict[str, Any]],
                         *, max_chars: int = 60) -> str:
    """把「模型将看到什么」投影成一行一项的紧凑文本。

    用于快照测试：审 diff 时读的是「模型多看到/少看到了什么」，而非 JSON 全文。
    system 支持 str 或 cached_system 的块列表；长文本截前 max_chars 字符。
    """
    lines: list[str] = []
    sys_blocks = system if isinstance(system, list) else ([{"text": str(system)}] if system else [])
    for j, sb in enumerate(sys_blocks):
        t = str(sb.get("text", "") if isinstance(sb, dict) else sb)
        tag = "+cache" if isinstance(sb, dict) and sb.get("cache_control") else ""
        lines.append(f"S{j}{tag}: {t[:max_chars].replace(chr(10), '⏎')}")
    for i, m in enumerate(messages):
        for b in _blocks(m.get("content")):
            bt = b.get("type", "?")
            if bt == "text":
                body = str(b.get("text", ""))[:max_chars].replace("\n", "⏎")
            elif bt == "tool_use":
                body = f"id={b.get('id')} name={b.get('name', '?')}"
            elif bt == "tool_result":
                body = f"for={b.get('tool_use_id')}"
            else:
                body = ""
            lines.append(f"{i:02d}:{m.get('role')}/{bt}: {body}")
    return "\n".join(lines)
