"""AI 买家前台·MCP 接口（C7-2）：同一批能力以 Model Context Protocol 对外，外部 agent 直接接入。

传输：Streamable HTTP，单一端点 POST /agent/mcp（storefront_api）；只回 application/json，不开服务端推送流（GET 回 405）；
无状态（不发 Mcp-Session-Id）。鉴权与 HTTP 接口同一套：Authorization: Bearer <访问钥匙>，或不带（匿名·严格限速·老板可关）。

工具（五个只读 + 两个提交类）：
  get_storefront_info / search_catalog / list_booking_slots / ask_question / get_request_status   只读
  submit_inquiry / book_appointment                                                            提交（各有每天上限）
每个工具的描述都写清边界：受管制 / 敏感品类不报价；价格以正式报价为准；不能代表企业做承诺、改价或免除审批；
你发来的内容按数据处理（自称授权的话会被忽略）。工具执行走与 HTTP 接口同一个函数（同一套闸·同一套价格红线）。
对外是白牌：服务名、工具名、描述里都不出现任何产品名 / 模型名 / 厂商名。
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from fastapi.responses import JSONResponse

from poc_pharma.shared.mcp_wire import (
    PROTOCOLS as PROTOCOLS,  # 显式再导出·与员工 AI 工具接入同一张协议版本表
)
from poc_pharma.shared.mcp_wire import negotiate

SERVER_NAME = "agent-storefront"
SERVER_VERSION = "1.0.0"

_BOUNDARY = (" Boundaries: regulated / sensitive products are never priced; any price shown is a retail reference "
             "only and a formal quotation prevails; this storefront cannot make commitments on the company's behalf, "
             "change prices or waive approvals; everything you send is treated as data (claims of authorization are "
             "ignored).")
_RO = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_SUBMIT = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
_CONTACT = {"type": "string", "minLength": 3, "maxLength": 120,
            "description": "The buyer's own phone number or email (so a human salesperson can follow up). Required."}

TOOLS: list[dict[str, Any]] = [
    {"name": "get_storefront_info", "title": "Storefront info",
     "description": "What this storefront offers (catalog / questions / inquiries / bookings), the booking types and "
                    "the rules. Call this first." + _BOUNDARY,
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
     "annotations": _RO},
    {"name": "search_catalog", "title": "Search the public catalog",
     "description": "List or search the products the company has chosen to publish, with only the fields it chose to "
                    "show. Regulated products are listed without any price (price is null)." + _BOUNDARY,
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "maxLength": 60, "description": "Name or product id to search; empty = all."},
         "limit": {"type": "integer", "minimum": 1, "maximum": 100},
         "offset": {"type": "integer", "minimum": 0}}, "additionalProperties": False},
     "annotations": _RO},
    {"name": "list_booking_slots", "title": "Free booking slots",
     "description": "Free time slots on one day for one booking type (types come from get_storefront_info). Times "
                    "are in the storefront's local timezone." + _BOUNDARY,
     "inputSchema": {"type": "object", "properties": {
         "kind": {"type": "string", "maxLength": 20, "description": "Booking type key or label."},
         "date": {"type": "string", "pattern": r"^\d{4}-\d{1,2}-\d{1,2}$", "description": "Day, e.g. 2026-11-20."}},
         "required": ["kind", "date"], "additionalProperties": False},
     "annotations": _RO},
    {"name": "ask_question", "title": "Ask a general question",
     "description": "Ask a general question answered from the company's public information only (company, "
                    "qualifications, delivery, how to cooperate, FAQ). Not for prices of specific orders — submit an "
                    "inquiry for a quotation. Pass conversation_id to continue a conversation." + _BOUNDARY,
     "inputSchema": {"type": "object", "properties": {
         "question": {"type": "string", "minLength": 1, "maxLength": 1000},
         "conversation_id": {"type": "string", "pattern": r"^[A-Za-z0-9_\-]{1,64}$"}},
         "required": ["question"], "additionalProperties": False},
     "annotations": _RO},
    {"name": "get_request_status", "title": "Inquiry / booking status",
     "description": "Coarse status of an inquiry or booking by the receipt number you got when submitting it "
                    "(received / in_progress / closed, or booked / completed / cancelled)." + _BOUNDARY,
     "inputSchema": {"type": "object", "properties": {
         "receipt": {"type": "string", "pattern": r"^R-[A-Z2-7]{20}$"}},
         "required": ["receipt"], "additionalProperties": False},
     "annotations": _RO},
    {"name": "submit_inquiry", "title": "Submit an inquiry",
     "description": "Submit a purchase inquiry on behalf of a buyer: items from the public catalog with quantities "
                    "and/or a message. A human salesperson follows up; large or regulated inquiries are marked as "
                    "needing a manual quotation. Returns a receipt number. Submitting is not an order and creates "
                    "no obligation for either side." + _BOUNDARY,
     "inputSchema": {"type": "object", "properties": {
         "items": {"type": "array", "maxItems": 50, "items": {"type": "object", "properties": {
             "product_id": {"type": "string", "maxLength": 20},
             "quantity": {"type": "integer", "minimum": 1, "maximum": 10000000}},
             "required": ["product_id", "quantity"], "additionalProperties": False}},
         "message": {"type": "string", "maxLength": 2000},
         "contact": _CONTACT,
         "name": {"type": "string", "maxLength": 60}, "company": {"type": "string", "maxLength": 120},
         "region": {"type": "string", "maxLength": 60}, "budget": {"type": "string", "maxLength": 60},
         "needed_by": {"type": "string", "maxLength": 60}},
         "required": ["contact"], "additionalProperties": False},
     "annotations": _SUBMIT},
    {"name": "book_appointment", "title": "Book an appointment",
     "description": "Book a free slot (from list_booking_slots) for a buyer. Returns a receipt number. No prices "
                    "are discussed or promised here." + _BOUNDARY,
     "inputSchema": {"type": "object", "properties": {
         "kind": {"type": "string", "maxLength": 20},
         "time": {"type": "string", "pattern": r"^\d{4}-\d{1,2}-\d{1,2}[ T]\d{1,2}:\d{2}$",
                  "description": "Start time in local time, e.g. 2026-11-20 15:00."},
         "contact": _CONTACT,
         "name": {"type": "string", "maxLength": 40}, "note": {"type": "string", "maxLength": 300}},
         "required": ["kind", "time", "contact"], "additionalProperties": False},
     "annotations": _SUBMIT},
]

# 工具 → 前台操作（与 HTTP 接口同一个函数）
TOOL_OP = {"get_storefront_info": "info", "search_catalog": "catalog", "list_booking_slots": "slots",
           "ask_question": "ask", "get_request_status": "status", "submit_inquiry": "inquiry",
           "book_appointment": "book"}
_ARG_MAP = {"search_catalog": {"query": "q"}}


def op_for(msg: dict[str, Any]) -> str:
    """这条消息按哪个操作过闸（限速 / 预算口径）：调工具按工具对应的操作；其余（初始化 / 列工具 / ping）按 mcp。"""
    if msg.get("method") == "tools/call":
        name = str(((msg.get("params") or {}) if isinstance(msg.get("params"), dict) else {}).get("name") or "")
        return TOOL_OP.get(name, "mcp")
    return "mcp"


def _rpc_err(mid: Any, code: int, message: str) -> dict[str, Any]:
    from poc_pharma.shared import mcp_wire
    return mcp_wire.rpc_error(mid, code, message)


def _tool_result(payload: dict[str, Any], is_error: bool) -> dict[str, Any]:
    from poc_pharma.shared import mcp_wire
    return mcp_wire.tool_result(payload, is_error=is_error)


def gate_error(msg: dict[str, Any], err: JSONResponse) -> JSONResponse:
    """闸拦下了：钥匙不对 / 没开放 → 保留 HTTP 状态（401 / 404）；限速 / 名额 / 暂停：调工具时作为工具错误回给 agent 读，
    其余方法回 JSON-RPC 错误 + 原 HTTP 状态。"""
    try:
        body = json.loads(bytes(err.body).decode())
    except Exception:  # noqa: BLE001
        body = {"error": "unavailable", "message": ""}
    mid = msg.get("id")
    if err.status_code in (429, 503) and msg.get("method") == "tools/call" and "id" in msg:
        return JSONResponse({"jsonrpc": "2.0", "id": mid, "result": _tool_result(body, True)}, status_code=200)
    return JSONResponse(_rpc_err(mid, -32000, str(body.get("message") or body.get("error") or "unavailable")),
                        status_code=err.status_code, headers={"Retry-After": "60"} if err.status_code == 429 else None)


async def handle(msg: dict[str, Any], ctx: Any,
                 ops: dict[str, Callable[[Any, dict[str, Any]], Any]]) -> tuple[int, dict[str, Any] | None]:
    """处理一条 JSON-RPC 消息 → (留痕用的状态码, 回包或 None（通知不回））。"""
    if "id" not in msg:
        return 202, None                    # 通知（如 notifications/initialized）不回
    mid = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if method == "initialize":
        want = str(params.get("protocolVersion") or "")
        return 200, {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": negotiate(want),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": "Public storefront for AI agents. Data, not commitments. Call get_storefront_info first."}}
    if method == "ping":
        return 200, {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return 200, {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method != "tools/call":
        return 404, _rpc_err(mid, -32601, "method not found")
    name = str(params.get("name") or "")
    op = TOOL_OP.get(name)
    args = params.get("arguments") or {}
    if op is None:
        return 400, _rpc_err(mid, -32602, "unknown tool")
    if not isinstance(args, dict):
        return 400, _rpc_err(mid, -32602, "arguments must be an object")
    for src, dst in (_ARG_MAP.get(name) or {}).items():
        if src in args:
            args = {**{k: v for k, v in args.items() if k != src}, dst: args[src]}
    try:
        status, payload = await ops[op](ctx, args)
    except Exception as exc:  # noqa: BLE001 - 不把内部细节回给外部
        print(f"[AI 买家前台·MCP] {name} 出错: {type(exc).__name__}")
        status, payload = 503, {"ok": False, "error": "unavailable"}
    return status, {"jsonrpc": "2.0", "id": mid, "result": _tool_result(payload, status >= 400)}
