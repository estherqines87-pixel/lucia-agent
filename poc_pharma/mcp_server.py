"""员工自己的 AI 工具接入用的远程 MCP 入口。

员工在自己常用的、**支持 MCP 的 AI 工具**里添加一个远程 MCP 服务器：地址 `https://<这家企业的 Lucia>/mcp`，认证 `Bearer lpt_…`
（个人接入令牌·在「个人资料 → 设备与会话」里自己建 / 作废·shared/mcp_tokens）。传输 = 流式 HTTP 的无状态用法：
每个 JSON-RPC 请求一个 POST、回一个 JSON（不开服务端推送流·不发会话号）。

工具（全部按**令牌主人自己的权限**·走开放接口同一套薄封装·poc_pharma/open_api）：
- `ask_colleague` 问 AI 同事（对话中枢 /ask 同一条链路·要确认卡的操作只说明不执行）；
- `search_knowledge` 知识库检索（机密不回）；
- `my_todos` 我的待办与审批（轮到我批的 / 我提交还在等的·只给单号 / 类型 / 原因 / 时间，不带单子正文；在 AI 工具里不能批）；
- `business_view` 业务全景查询（只认老板 / 经理）；
- `draft` 起草（对话中枢「先出方案」同一个开关：同事那边工具闸代码强制只放行查询，只出草稿、不发送不改数据）。
全部过：权限（rbac / 能力勾选）/ 价格红线（回包整份过宽名单）/ 注入防护 + 污染标记 / 积分（用尽 → 工具报错）/ 留痕（open_api_calls·不记原文）；
会话一律系统会话口径（dash:{企业}:{账号}:sys:api{令牌}x{会话}·不进对话中枢 / 自动记忆 / 相处习惯）。
企业开关 `FF_MCP_SERVER`（出厂关）。对外文案只写「支持 MCP 的 AI 工具」，不写任何具体产品名或厂商名。
另：C7（AI 买家前台）也在做一个对外 MCP——两边各自独立，合并时统一底层（见交接第 9 节）。
"""
from __future__ import annotations

import json
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import _user_stepup, current_user
from poc_pharma.shared import mcp_tokens as mt
from poc_pharma.shared import open_api_keys as ok
from poc_pharma.shared.mcp_wire import (
    PROTOCOLS as PROTOCOLS,  # 显式再导出·与 AI 买家前台同一张协议版本表
)

router = APIRouter()

SERVER_INFO = {"name": "lucia", "title": "Lucia", "version": "1"}
INSTRUCTIONS = ("Lucia 是你们公司的 AI 员工团队。这些工具按你本人在 Lucia 里的权限办事：受管制品不报价、审批只能在 Lucia 里由人批、"
                "要动数据的操作只会给出草稿或说明。Lucia is your company's AI colleague team; tools act with your own Lucia permissions.")

TOOLS: list[dict[str, Any]] = [
    {"name": "ask_colleague", "title": "问 AI 同事 / Ask an AI colleague",
     "description": ("把一句话交给公司的 AI 同事去办，和在 Lucia 对话中枢里说一样（按你本人的权限；要确认的操作只会说明不会执行）。"
                     "Hand a request to your company's AI colleagues, same as the Lucia chat hub."),
     "inputSchema": {"type": "object", "properties": {
         "message": {"type": "string", "description": "要办的事 / the request"},
         "conversation": {"type": "string", "description": "同一个会话号接着上一轮聊（字母数字）/ reuse to continue"},
         "colleague": {"type": "string", "enum": ["nova", "aria", "iris", "atlas", "esther", "ann"],
                       "description": "指定同事（默认 Nova 自动分派）"}},
         "required": ["message"]}},
    {"name": "search_knowledge", "title": "知识库检索 / Search knowledge base",
     "description": "在公司知识库里找资料（标了机密的资料不会出现）。Search the company knowledge base (confidential files never appear).",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "description": "要找什么"}},
                     "required": ["query"]}},
    {"name": "my_todos", "title": "我的待办与审批 / My to-dos and approvals",
     "description": ("列出轮到我批的审批单、我提交还在等的审批单、派给我的询盘条数（只给单号、类型、原因、时间；在这里不能批，要到 Lucia 里处理）。"
                     "List approvals waiting for me and my own pending requests (approve them inside Lucia)."),
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "business_view", "title": "业务全景查询 / Business view",
     "description": ("查一个客户、订单或项目在各系统里的当前状态与依据（只读·只给老板和经理）。"
                     "Current state of a customer / order / project across systems (read-only; owner and manager only)."),
     "inputSchema": {"type": "object", "properties": {
         "kind": {"type": "string", "enum": ["customer", "product", "order", "project", "invoice", "payment", "contract"]},
         "id": {"type": "string", "description": "编号"}, "name": {"type": "string", "description": "名称"},
         "entity_id": {"type": "integer"}}}},
    {"name": "draft", "title": "起草 / Draft",
     "description": ("请 AI 同事起草一段消息、邮件或方案——只出草稿，不发送、不改任何数据（要真办请到 Lucia 里确认）。"
                     "Ask an AI colleague for a draft only: nothing is sent or changed."),
     "inputSchema": {"type": "object", "properties": {
         "kind": {"type": "string", "enum": ["message", "email", "proposal", "other"]},
         "instructions": {"type": "string", "description": "要起草什么、给谁、要点"}},
         "required": ["instructions"]}},
]
DRAFT_PREFIX = {"message": "请起草一条消息", "email": "请起草一封邮件", "proposal": "请起草一份方案", "other": "请起草"}
_DRAFT_RULE = "（只出草稿：不要发送、不要改任何数据、不要建单；草稿写完就停。）"


def _rpc(id_: Any, result: Any = None, error: dict[str, Any] | None = None) -> dict[str, Any]:
    from poc_pharma.shared import mcp_wire
    if error is not None:
        return {"jsonrpc": "2.0", "id": id_, "error": error}
    return mcp_wire.rpc_result(id_, result)


def _tool_text(obj: Any, *, is_error: bool = False) -> dict[str, Any]:
    from poc_pharma.shared import mcp_wire
    return mcp_wire.tool_result(obj, is_error=is_error, indent=1, structured_on_error=False)


def _origin_ok(request: Request) -> bool:
    """防 DNS 重绑定：带了 Origin 头就必须与本服务器同一个主机（AI 工具的服务端调用一般不带 Origin）。"""
    origin = request.headers.get("origin")
    if not origin:
        return True
    from urllib.parse import urlsplit
    return (urlsplit(origin).netloc or "").lower() == (request.headers.get("host") or "").lower()


async def my_todos(ctx: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import approval_gate
    user = ctx["user"]
    uid, boss = int(user["user_id"]), (user.get("role") == "boss")
    rows = await approval_gate.list_requests("PENDING", ctx["eid"])
    decide, mine = [], []
    for r in rows:
        item = {"ticket_id": int(r["ticket_id"]), "type": approval_gate.agent_label(str(r.get("agent") or "")),
                "reason": str(r.get("reason") or "")[:120], "created_at": str(r.get("created_at") or "")[:19]}
        if r.get("requester_uid") is not None and int(r["requester_uid"]) == uid:
            mine.append(item)
        elif boss or (r.get("assignee_uid") is not None and int(r["assignee_uid"]) == uid):
            decide.append(item)
    inquiries = None
    try:
        from poc_pharma.shared import inquiry_router
        inquiries = len(await inquiry_router.list_for(user, status="assigned"))
    except Exception:  # noqa: BLE001 - 询盘功能关着 / 读不到：不报条数（不当成 0）
        inquiries = None
    out = {"ok": True, "to_approve": decide[:30], "my_pending_requests": mine[:30], "assigned_inquiries": inquiries,
           "note": "审批要到 Lucia「审批中心」里处理，在 AI 工具里不能批。"}
    from poc_pharma.shared import open_api_safety as safety
    guarded, _hit = await safety.guard_obj(out)
    return dict(guarded)


async def call_tool(ctx: dict[str, Any], name: str, args: dict[str, Any]) -> dict[str, Any]:
    """一个工具调用 → 开放接口同一套函数。权限 / 价格红线 / 注入 / 积分都在那些函数里。"""
    from poc_pharma import open_api
    a = args if isinstance(args, dict) else {}
    if name == "ask_colleague":
        return await open_api.ask_once(ctx, str(a.get("message") or ""), conv=str(a.get("conversation") or ""),
                                       agent=str(a.get("colleague") or ""))
    if name == "search_knowledge":
        return await open_api.kb_search(ctx, str(a.get("query") or ""))
    if name == "my_todos":
        return await my_todos(ctx)
    if name == "business_view":
        eid_ = a.get("entity_id")
        return await open_api.biz_state(ctx, kind=str(a.get("kind") or ""),
                                        entity_id=int(eid_) if isinstance(eid_, int) else None,
                                        hints={"id": str(a.get("id") or ""), "name": str(a.get("name") or "")})
    if name == "draft":
        kind = str(a.get("kind") or "other")
        text = str(a.get("instructions") or "").strip()
        if not text:
            raise open_api.ApiError(422, "empty")
        r = await open_api.ask_once(ctx, f"{DRAFT_PREFIX.get(kind, DRAFT_PREFIX['other'])}{_DRAFT_RULE}\n{text}",
                                    conv="draft", plan_only=True)
        return {"ok": True, "draft": r.get("reply") or "", "note": "这只是草稿，没有发送、没有改任何数据。"}
    raise open_api.ApiError(404, "unknown_tool", "没有这个工具")


BILLABLE = frozenset({"ask_colleague", "search_knowledge", "draft"})


@router.post("/mcp")
async def mcp_endpoint(request: Request) -> Response:
    if not _origin_ok(request):
        return JSONResponse(status_code=403, content={"error": "origin not allowed"})
    from poc_pharma import open_api
    from poc_pharma.shared import abuse_guard
    raw = ok.key_from_header(request.headers.get("authorization"))
    try:
        got = await mt.authenticate(raw)
    except mt.TokenError as e:
        if e.status == 401:
            abuse_guard.note_nowait("unauth_scan", ip=abuse_guard.client_ip(request))
        return JSONResponse(status_code=e.status, content={"error": e.code, "message": e.message},
                            headers={"WWW-Authenticate": 'Bearer realm="lucia-mcp"'} if e.status == 401 else None)
    tok, user = got["token"], got["user"]
    eid, tid = int(tok["enterprise_id"]), str(tok["token_id"])
    ctx = {"key": {"key_id": tid, "name": tok.get("name") or "", "scopes": [], "hook_secret": "", **mt.limits()},
           "user": user, "eid": eid, "key_id": tid, "via": "mcp"}
    msg: Any = None
    try:
        msg = json.loads(await request.body() or b"null")
    except ValueError:
        return JSONResponse(status_code=400, content=_rpc(None, error={"code": -32700, "message": "Parse error"}))
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return JSONResponse(status_code=400, content=_rpc(msg.get("id") if isinstance(msg, dict) else None,
                                                           error={"code": -32600, "message": "Invalid Request"}))
    method, mid = msg["method"], msg.get("id")
    if "id" not in msg:                       # 通知（notifications/initialized 等）：不回内容
        return Response(status_code=202)
    params: dict[str, Any] = msg["params"] if isinstance(msg.get("params"), dict) else {}
    is_call = method == "tools/call"
    try:
        await ok.check_rate(ctx["key"], daily=is_call)
    except ok.KeyAuthError as e:
        await ok.log_call(eid, tid, "mcp." + method, 429, 0)
        return JSONResponse(status_code=429, headers={"Retry-After": str(e.retry_after)},
                            content=_rpc(mid, error={"code": -32000, "message": e.message}))
    if method == "initialize":
        want = str(params.get("protocolVersion") or "")
        from poc_pharma.shared import mcp_wire
        return JSONResponse(content=_rpc(mid, {"protocolVersion": mcp_wire.negotiate(want),
                                               "capabilities": {"tools": {"listChanged": False}},
                                               "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}))
    if method == "ping":
        return JSONResponse(content=_rpc(mid, {}))
    if method == "tools/list":
        return JSONResponse(content=_rpc(mid, {"tools": TOOLS}))
    if not is_call:
        return JSONResponse(content=_rpc(mid, error={"code": -32601, "message": "Method not found"}))
    name = str(params.get("name") or "")
    if name not in {t["name"] for t in TOOLS}:
        return JSONResponse(content=_rpc(mid, error={"code": -32602, "message": "Unknown tool"}))
    t0, status = time.monotonic(), 200
    try:
        res = _tool_text(await call_tool(ctx, name, params.get("arguments") or {}))
    except open_api.ApiError as e:
        status = e.status
        res = _tool_text(e.message, is_error=True)
    except Exception as exc:  # noqa: BLE001
        status = 500
        print(f"[mcp] 工具 {name} 出错: {type(exc).__name__}")
        res = _tool_text("服务暂时出错，请稍后再试", is_error=True)
    finally:
        await ok.log_call(eid, tid, "mcp." + name, status, int((time.monotonic() - t0) * 1000),
                          billable=name in BILLABLE)
    return JSONResponse(content=_rpc(mid, res))


@router.get("/mcp")
async def mcp_get() -> Response:
    """不开服务端推送流（无状态用法）：按规范回 405。"""
    return Response(status_code=405, headers={"Allow": "POST"})


@router.delete("/mcp")
async def mcp_delete() -> Response:
    return Response(status_code=405, headers={"Allow": "POST"})


# ── 「个人资料 → 设备与会话」里的接入令牌（本人建 / 作废·建要再验身）────────────────────────────
class McpTokenCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    expires_days: int | None = None


def _http(e: mt.TokenError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.message)


def _need_eid(user: dict[str, Any]) -> None:
    if user.get("enterprise_id") is None or user.get("user_id") is None or user.get("role") == "vendor":
        raise HTTPException(status_code=403, detail="请使用企业账号登录后再操作")


@router.get("/api/dashboard/me/mcp-tokens")
async def my_mcp_tokens(request: Request, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """我的接入令牌：开没开、服务器地址、令牌列表（不含任何明文）。"""
    _need_eid(user)
    why = mt.usable_here(user.get("enterprise_id"))
    scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    out: dict[str, Any] = {"enabled": not why, "reason": mt.MSG.get(why, "") if why else "",
                           "server_url": f"{scheme}://{request.url.netloc}/mcp" if request.url.netloc else "/mcp",
                           "limits": mt.limits(), "max": mt.MAX_PER_USER}
    try:
        out["tokens"] = await mt.list_mine(user)
    except Exception as exc:  # noqa: BLE001
        print(f"[mcp] 令牌列表读失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="暂时读不到接入令牌，请稍后再试") from None
    return out


@router.post("/api/dashboard/me/mcp-tokens")
async def my_mcp_token_create(body: McpTokenCreateBody, user: dict[str, Any] = Depends(_user_stepup)) -> dict[str, Any]:
    """建一个接入令牌（明文只在这次回包里出现一次·要再验身）。"""
    _need_eid(user)
    try:
        return await mt.create(user, name=body.name, expires_days=body.expires_days)
    except mt.TokenError as e:
        raise _http(e) from None


@router.post("/api/dashboard/me/mcp-tokens/{token_id}/revoke")
async def my_mcp_token_revoke(token_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """作废自己的令牌（立刻生效·不用再验身）。"""
    _need_eid(user)
    try:
        return {"ok": True, "item": await mt.revoke(user, token_id)}
    except mt.TokenError as e:
        raise _http(e) from None


__all__ = ["TOOLS", "call_tool", "my_todos", "router"]
