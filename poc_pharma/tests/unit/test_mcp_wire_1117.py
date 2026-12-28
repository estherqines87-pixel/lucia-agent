# ruff: noqa: N802
"""两个 MCP 入口合用一层线路代码 + 三种钥匙按用途隔离。

- C5 员工 AI 工具接入（/mcp）与 C7 AI 买家前台（/agent/mcp）原来各写一份 JSON-RPC 回包、工具结果、协议协商，而且支持的
  协议版本不一样（C5 不认 、C7 不认）——同一个 AI 工具接两边协商出来的版本不同。现在版本表与这几个小函数只在
  shared/mcp_wire 一份。
- 钥匙按用途隔离：开放接口 lk_ / 员工个人接入令牌 lpt_ / AI 买家前台 sfk_——各自的解析只认自己的前缀与形状，
  拿一种钥匙去另一个入口一律认不出（不会因为同一家企业就互通）。
"""
from __future__ import annotations

import inspect

from poc_pharma import mcp_server
from poc_pharma.agents.concierge import storefront_mcp
from poc_pharma.shared import agent_storefront, mcp_tokens, mcp_wire, open_api_keys


def test_两个入口同一张协议版本表_新旧都认() -> None:
    assert mcp_server.PROTOCOLS is mcp_wire.PROTOCOLS and storefront_mcp.PROTOCOLS is mcp_wire.PROTOCOLS
    assert {"2025-11-25", "2024-11-05"} <= set(mcp_wire.PROTOCOLS)
    assert mcp_wire.negotiate("2024-11-05") == "2024-11-05" and mcp_wire.negotiate("1999-01-01") == mcp_wire.PROTOCOLS[0]
    for mod in (mcp_server, storefront_mcp):
        src = inspect.getsource(mod)
        assert "negotiate(" in src and "want if want in PROTOCOLS" not in src, mod.__name__


def test_工具结果两种包法_与原来一致() -> None:
    a = mcp_wire.tool_result({"x": 1}, is_error=True, indent=1, structured_on_error=False)     # C5 原样：出错不带结构化
    assert a["isError"] is True and "structuredContent" not in a and a["content"][0]["text"].startswith("{\n")
    b = mcp_wire.tool_result({"x": 1}, is_error=True)                                           # C7 原样：一律带
    assert b["structuredContent"] == {"x": 1} and b["content"][0]["text"] == '{"x": 1}'
    assert mcp_wire.rpc_error(3, -32601, "method not found") == {
        "jsonrpc": "2.0", "id": 3, "error": {"code": -32601, "message": "method not found"}}


def test_三种钥匙按前缀与形状隔离_互相认不出() -> None:
    body = "a" * 12 + "_" + "B" * 40
    lk, lpt, sfk = "lk_" + body, "lpt_" + body, agent_storefront.KEY_PREFIX + body
    assert open_api_keys.KEY_PREFIX == "lk_" and mcp_tokens.PREFIX == "lpt_" and agent_storefront.KEY_PREFIX == "sfk_"
    assert open_api_keys._KEY_RE.match(lk) and not open_api_keys._KEY_RE.match(lpt) and not open_api_keys._KEY_RE.match(sfk)
    assert mcp_tokens._RE.match(lpt) and not mcp_tokens._RE.match(lk) and not mcp_tokens._RE.match(sfk)
    sf_src = inspect.getsource(agent_storefront)
    assert "if not s.startswith(KEY_PREFIX)" in sf_src                                           # 买家前台只认 sfk_
