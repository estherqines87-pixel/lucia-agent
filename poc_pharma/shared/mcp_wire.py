"""MCP 线路层的共用部分（员工 AI 工具接入 /mcp 与 C7 AI 买家前台 /agent/mcp 合用）。

原来两边各写一份：JSON-RPC 回包、工具结果包装、协议版本协商——而且**支持的协议版本两边不一样**（C5 不认最新的 、C7 不认
老的），同一个 AI 工具接两边协商出来的版本不同。现在版本表与这几个小函数只在这里一份；各自的工具清单、权限、限速、留痕
照旧在各自模块。只许标准库（C7 跑在对外客服进程、C5 跑在主服务，两边都导入它）。
"""
from __future__ import annotations

import json
from typing import Any

# 支持的协议版本（新 → 旧）：客户端要的在表里就用它，否则回最新那个（规范：服务端回一个自己支持的版本）
PROTOCOLS: tuple[str, ...] = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def negotiate(want: Any) -> str:
    w = str(want or "")
    return w if w in PROTOCOLS else PROTOCOLS[0]


def rpc_result(id_: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def rpc_error(id_: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": int(code), "message": str(message)}}


def tool_result(payload: Any, *, is_error: bool = False, indent: int | None = None,
                structured_on_error: bool = True) -> dict[str, Any]:
    """工具调用结果：文字一份（给只认文字的客户端）+ structuredContent（payload 是 dict 时）。
    indent：文字是否缩进（C5 给人看的工具结果缩进 1）；structured_on_error=False：出错时不带 structuredContent（C5 原样）。"""
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=indent)
    res: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}
    if isinstance(payload, dict) and (structured_on_error or not is_error):
        res["structuredContent"] = payload
    return res
