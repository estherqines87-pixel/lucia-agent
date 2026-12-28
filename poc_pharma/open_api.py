"""开放接口 `/v1`（客户机 main 上·版本号写进路径·回包结构稳定）。

企业自己的系统拿钥匙（shared/open_api_keys·「设置 → 开放接口」老板建）调这家企业**自己那套 Lucia**。
**每个接口都是现有函数的薄封装**——走它原来的同一个函数、同一套闸，开放接口只是又一个入口：

| 接口 | 原来的那条路 |
|---|---|
| POST /v1/ask | 对话中枢 /ask 同一条链路（dashboard_api._run_task → 同事 /ask：权限 / 风控 / 审批 / 价格红线 / 积分全在同事那边照旧） |
| POST /v1/kb/search | 同事检索知识库的同一个函数（kb_tool.search_knowledge_base·机密不回·受管制品打标） |
| POST /v1/doc/extract | 单据识别页同一个函数（doc_api.extract_and_save·存成待确认单据·注入中和·价格红线） |
| POST /v1/translate | 界面翻译同一个函数（auto_translate.translate_batch）/ 对话中枢「互译」同一条 /ask 链路 |
| POST /v1/content/check | 内容中心发布前检查同一个函数（publish_guard.check） |
| POST /v1/approvals | 审批单同一个入口（approval_gate.submit·只建不批·发起人 = 钥匙代表的账号） |
| POST /v1/price/lookup | Aria 查价同一个工具（sales tool_runner.run_tool("lookup_price")·受管制品 null·底价按角色裁） |
| GET /v1/biz/state | 业务全景（C1 shared/bizview.current_state·只读·只认老板 / 经理的账号） |

认人：钥匙代表哪个账号，就按那个账号的权限（rbac.can_use / capability_policy）。调同事用**系统会话**
`dash:{企业}:{账号}:sys:api{钥匙}x{会话}`（不进对话中枢 / 自动记忆 / 相处习惯）。外部传入的文字过注入防护 + 污染标记，
回包整份过价格红线（shared/open_api_safety）。积分照现有口径扣（积分不足 402）。每次调用留痕（不记原文）。

回包：成功 `{"ok": true, ...}`；失败 `{"ok": false, "error": {"code": "...", "message": "人话"}}` + 对应 HTTP 状态码
（401 钥匙不对 / 402 积分用尽或服务暂停 / 403 没开通 / 404 / 409 / 413 / 422 / 423 紧急锁定 / 429 超上限·带 Retry-After / 502 / 503）。
"""
from __future__ import annotations

import contextlib
import time
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.shared import open_api_keys as ok
from poc_pharma.shared import open_api_safety as safety

# 带文件的接口：路径 → (要的能力, 是不是一定建异步任务)。审计 attack ⚪8 / ：框架会在端点函数跑之前把整个 multipart 收
# 完（最多 90MB），原来钥匙要到端点里才认——开放接口关着、钥匙不对也照收不误。这里在收请求体**之前**先认一次钥匙（不占次
# 数；真正的认证、次数与留痕仍在端点里的 _run），顺带按长度头看暂存盘余量与排队上限。
_UPLOAD_ROUTES: dict[str, tuple[str, bool]] = {"/v1/doc/extract": ("doc.extract", False), "/v1/transcribe": ("transcribe", True)}


async def _before_body(request: Request) -> JSONResponse | None:
    spec = _UPLOAD_ROUTES.get(request.url.path)
    if spec is None or request.method != "POST":
        return None
    scope, always_job = spec
    try:
        ctx = await _auth(request, scope, count=False)
        cl = request.headers.get("content-length") or ""
        _room_or_refuse(ctx, int(cl) if cl.isdigit() else 0, queue=always_job)
    except ApiError as e:
        return _err(e)
    return None


class _KeyFirstRoute(APIRoute):
    """收请求体之前先认钥匙（只对 _UPLOAD_ROUTES 里的路径生效·其它接口逐字节同原来）。"""

    def get_route_handler(self) -> Callable[[Request], Any]:
        inner = super().get_route_handler()

        async def handler(request: Request) -> Any:
            deny = await _before_body(request)
            return deny if deny is not None else await inner(request)
        return handler


router = APIRouter(route_class=_KeyFirstRoute)
API_VERSION = "v1"
ASK_MAX = 8000
TRANSLATE_TEXT_MAX = 8000
DOC_MAX = 40 * 1024 * 1024
DOC_SYNC_MAX = 5 * 1024 * 1024
TRANSCRIBE_MAX = 90 * 1024 * 1024    # 单请求上限（过 Cloudflare 单请求 100MB）
AGENTS = {"nova": "orchestrator", "aria": "sales", "iris": "client", "atlas": "cockpit", "esther": "secretary",
          "ann": "concierge"}
# 对话中枢「互译」的同一句交代（frontend/src/LiquidChat.tsx TRANS_PREFIX·服务端这份与它逐字一致）
TRANS_PREFIX = {
    "en": "把下面内容在中文和英文之间互译（中文译成英文，英文译成中文），保留原意与格式，只输出译文：",
    "ms": "把下面内容在中文和马来语之间互译（中文译成马来语，马来语译成中文），保留原意与格式，只输出译文：",
}
ERR = {
    "no_points": "本企业积分已用尽，请到「我的积分」充值后再调用",
    "forbidden": "钥匙代表的账号没有这项权限（和在 Lucia 里操作时一样）",
    "not_done": "AI 同事这次没办成，请稍后重试",
    "too_big": "文件太大了",
    "use_async": "文件超过 5MB，请用异步方式（mode=async）提交",
    "empty": "内容是空的",
    "bad_agent": "agent 只能是 nova / aria / iris / atlas / esther / ann",
    "bad_lang": "目标语言只能是 en（英文）或 ms（马来语）",
    "self_approve": "钥匙代表的是老板本人——老板自己建的单等于自己批自己，请把钥匙绑到一个非老板的接口账号再建审批单",
    "approval_off": "审批暂时不可用，请稍后再试",
    "not_yours": "没有这张审批单（只能查这把钥匙自己建的单）",
    "biz_role": "业务全景只给老板和经理的账号用",
    "biz_off": "业务全景暂不可用（这台服务器还没装或没打开）",
    "biz_not_found": "没对上这个实体",
    "server": "服务暂时出错，请稍后再试",
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "", headers: dict[str, str] | None = None) -> None:
        self.status, self.code = status, code
        self.message = message or ERR.get(code, code)
        self.headers = headers or {}
        super().__init__(self.message)


def _err(e: ApiError) -> JSONResponse:
    return JSONResponse(status_code=e.status, headers=e.headers,
                        content={"ok": False, "error": {"code": e.code, "message": e.message}})


# ── 认钥匙 + 留痕（每个接口都经这里）──────────────────────────────────────────────
async def _auth(request: Request, scope: str, *, daily: bool = True, count: bool = True) -> dict[str, Any]:
    from poc_pharma.shared import abuse_guard
    raw = ok.key_from_header(request.headers.get("authorization"), request.headers.get("x-lucia-key"))
    ip = abuse_guard.edge_client_ip(request)        # 只在确实经过可信边缘时才认头里的来源地址（否则自填就能过 IP 白名单）
    try:
        got = await ok.authenticate(raw, ip=ip)
    except ok.KeyAuthError as e:
        if e.status == 401:
            abuse_guard.note_nowait("unauth_scan", ip=ip)   # 撞钥匙：与扫描同一个计数（超阈值临时封来源地址）
        raise ApiError(e.status, e.code, e.message) from None
    row, user = got["key"], got["user"]
    ctx = {"key": row, "user": user, "eid": int(row["enterprise_id"]), "key_id": row["key_id"], "ip": ip}
    if scope and not ok.has_scope(row, scope):
        await ok.log_call(ctx["eid"], ctx["key_id"], scope, 403, 0)
        raise ApiError(403, "scope", ok.MSG["scope"])
    if not count:
        return ctx
    try:
        await ok.check_rate(row, daily=daily)
    except ok.KeyAuthError as e:
        await ok.log_call(ctx["eid"], ctx["key_id"], scope or "me", 429, 0)
        raise ApiError(429, e.code, e.message, {"Retry-After": str(e.retry_after)}) from None
    return ctx


async def _run(request: Request, endpoint: str, scope: str, fn: Callable[[dict[str, Any]], Awaitable[Any]], *,
               billable: bool = False, daily: bool = True) -> Any:
    """认钥匙 → 跑 → 留痕（结果码 / 耗时 / 是否计费·不记原文）。所有失败一律稳定错误形状。"""
    try:
        ctx = await _auth(request, scope, daily=daily)
    except ApiError as e:
        return _err(e)
    t0 = time.monotonic()
    status, job = 200, ""
    try:
        out = await fn(ctx)
        if isinstance(out, JSONResponse):
            status = out.status_code
        elif isinstance(out, dict):
            job = str(out.get("job_id") or "")
            if out.get("status") == "queued":
                status = 202
                out = JSONResponse(status_code=202, content=out)
        return out
    except ApiError as e:
        status = e.status
        return _err(e)
    except Exception as exc:  # noqa: BLE001 - 任何意外只回人话（细节进日志）
        status = 500
        print(f"[open-api] {endpoint} 出错: {type(exc).__name__}")
        return _err(ApiError(500, "server"))
    finally:
        await ok.log_call(ctx["eid"], ctx["key_id"], endpoint, status, int((time.monotonic() - t0) * 1000),
                          billable=billable, job_id=job)


# ── 身份 / 计费上下文（与网页会话同一套 contextvar·按钥匙代表的账号）────────────────────────
@contextlib.contextmanager
def acting_as(user: dict[str, Any], chat_id: str) -> Iterator[None]:
    """这一段里的权限判定、计费归属都按钥匙代表的账号（operator = 他绑的飞书身份·web_uid = 账号·会话 = 接口系统会话）。"""
    from poc_pharma.shared import operator_context
    from poc_pharma.shared.kb_tool import current_chat_id
    toks: list[tuple[Any, Any]] = [
        (operator_context.current_operator, operator_context.current_operator.set(str(user.get("open_id") or ""))),
        (operator_context.current_web_uid, operator_context.current_web_uid.set(str(user.get("user_id") or ""))),
        (current_chat_id, current_chat_id.set(chat_id)),
    ]
    try:
        from poc_pharma.shared.runtime_flags import _current_eid
        toks.append((_current_eid, _current_eid.set(user.get("enterprise_id"))))
    except Exception:  # noqa: BLE001
        pass
    try:
        yield
    finally:
        for var, tok in reversed(toks):
            with contextlib.suppress(Exception):
                var.reset(tok)


async def can_use(user: dict[str, Any], tool: str) -> bool:
    """按钥匙代表的账号判这个工具能不能用（rbac.can_use·老板的能力勾选优先·停用一律不放）。"""
    from poc_pharma.shared import capability_policy, rbac
    with contextlib.suppress(Exception):
        await capability_policy.maybe_refresh()
    with acting_as(user, ""):
        return bool(rbac.can_use(tool))


async def _points(user: dict[str, Any]) -> None:
    from poc_pharma.dashboard_api import _points_ok
    if not await _points_ok(user):
        raise ApiError(402, "no_points")


def _chat(ctx: dict[str, Any], conv: str = "") -> str:
    # ctx["via"]="mcp"＝员工 AI 工具接入（mcp_server 进来的）→ 会话号带尾巴，积分明细单列「AI 工具接入」；开放接口没有这个键
    return ok.chat_id_for(ctx["eid"], int(ctx["user"]["user_id"]), ctx["key_id"], conv, via=str(ctx.get("via") or ""))


APPR_CHAT_TAIL = ".appr"


def _appr_chat(ctx: dict[str, Any]) -> str:
    """审批单挂的会话号：比 `/v1/ask` 能用到的会话号多一个尾巴（会话段只留字母数字，调用方造不出「.」）。
    （F2·attack ⚪7）：原来审批单挂在 `…x appr`，而 `/v1/ask` 带 conversation="appr" 得到的是同一个会话号——单子批准后，
    同一把钥匙把单子原文发给 /v1/ask 就会被当成「对话里批过的那句话」核销、交给同事去办（核销只按会话号 + 同句，不分单
    子种类），与「开放接口的单只记结论、不拿去让同事执行」不符。会话号错开后那条路对不上任何单。"""
    return _chat(ctx, "appr") + APPR_CHAT_TAIL


# ── 请求体（模型名带模块前缀·别和老接口重名）────────────────────────────────────────
class OpenApiAskBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    message: str = Field(default="", max_length=ASK_MAX)
    conversation: str = Field(default="", max_length=64)   # 同一个会话号 = 接着上一轮聊（只留字母数字·≤32）
    agent: str = ""                                         # 空 = Nova 分派；nova / aria / iris / atlas / esther / ann
    mode: str = "sync"                                      # sync = 等结果；async = 先回任务号（做完回调或查任务）
    callback_url: str = Field(default="", max_length=500)   # 只在 async 时用：只许 https 公网地址


class OpenApiKbSearchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    query: str = Field(default="", max_length=500)


class OpenApiTranslateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    texts: list[str] | None = None                          # 短文本批量（≤80 条·每条 ≤120 字·中文 → 目标语言）
    text: str | None = Field(default=None, max_length=TRANSLATE_TEXT_MAX)   # 一段长文本（中文与目标语言互译）
    to: str = "en"
    mode: str = "sync"                                      # 长文本可 async
    callback_url: str = Field(default="", max_length=500)


class OpenApiContentCheckBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = Field(default="", max_length=500)
    body: str = Field(default="", max_length=20000)
    hashtags: str = Field(default="", max_length=1000)
    captions: str = Field(default="", max_length=20000)
    lang: str = "zh"
    channels: list[str] = []
    review: bool = False                                    # true = 再请 AI 审查员看一遍（按积分）


class OpenApiApprovalBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = Field(default="", max_length=200)
    detail: str = Field(default="", max_length=2000)
    reason: str = Field(default="", max_length=200)
    amount: float | None = None
    currency: str = Field(default="", max_length=8)
    external_ref: str = Field(default="", max_length=64)
    callback_url: str = Field(default="", max_length=500)


class OpenApiHookBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    event: str = ""                                         # job.finished / approval.decided / inquiry.created
    url: str = Field(default="", max_length=500)            # 只许 https 公网地址


class OpenApiPriceBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    product_id: str = Field(default="", max_length=64)
    customer_id: str = Field(default="", max_length=64)


# ── 接口 ────────────────────────────────────────────────────────────────────────
@router.get("/v1/me")
async def v1_me(request: Request) -> Any:
    """这把钥匙是谁、能用什么、上限多少（接入调试用·不占每天次数）。"""
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        v = ok.view(ctx["key"])
        u = ctx["user"]
        return {"ok": True, "api_version": API_VERSION,
                "key": {k: v[k] for k in ("key_id", "name", "scopes", "per_min", "per_day", "expires_at")},
                "account": {"user_id": u["user_id"], "name": u.get("name") or "", "role": u.get("role")}}
    return await _run(request, "me", "", _do, daily=False)


async def ask_once(ctx: dict[str, Any], message: str, *, conv: str = "", agent: str = "",
                   plan_only: bool = False) -> dict[str, Any]:
    """问 AI 同事（同步）：对话中枢 /ask 同一条链路。异步任务（open_api_jobs）与 AI 工具接入（mcp_server）也调这一个函数。
    plan_only=True：对话中枢「先出方案」同一个开关（同事那边工具闸代码强制只放行查询 / 转派·只出草稿不动数据）。"""
    from poc_pharma import dashboard_api as d
    user = ctx["user"]
    msg = str(message or "").strip()
    if not msg:
        raise ApiError(422, "empty")
    a = str(agent or "").strip().lower()
    if a and a not in AGENTS:
        raise ApiError(422, "bad_agent")
    await _points(user)
    chat_id = _chat(ctx, conv)
    msg, neutralized = await safety.inbound(msg, ctx["eid"], chat_id)
    try:   # 这一轮显示不了确认卡 → 要确认的操作同事只说明、不执行（与条件触发派活同口径）
        from poc_pharma.sys_actions_api import note_client_cards
        await note_client_cards(chat_id, False)
    except Exception:  # noqa: BLE001
        pass
    res = await d._run_task(d._agent_url(AGENTS.get(a, "orchestrator")), msg, str(user.get("open_id") or ""),
                            chat_id, None, str(user["user_id"]), plan_only=bool(plan_only))
    reply = await safety.guard_text(str(res.get("reply") or ""))
    if not res.get("ok"):
        raise ApiError(502, "not_done", reply or ERR["not_done"])
    atts = []
    for a2 in list(res.get("attachments") or [])[:8]:
        if isinstance(a2, dict):
            atts.append({k: a2.get(k) for k in ("name", "mime", "size", "b64") if a2.get(k) is not None})
    out: dict[str, Any] = {"ok": True, "reply": reply, "conversation": ok.conv_of(conv), "attachments": atts}
    if neutralized:
        out["input_neutralized"] = True
    return out


def _is_async(mode: str) -> bool:
    m = str(mode or "sync").strip().lower()
    if m not in ("sync", "async"):
        raise ApiError(422, "bad_request", "mode 只能是 sync 或 async")
    return m == "async"


async def submit_job(ctx: dict[str, Any], kind: str, callback_url: str,
                     work: Callable[[str], Awaitable[dict[str, Any]]], *, raw: bytes | None = None,
                     serial: Callable[[], Any] | None = None) -> dict[str, Any]:
    """建异步任务（C5-3）：先回任务号（202），后台做；做完按回调地址发一次签名回调（可选）。"""
    from poc_pharma.shared import open_api_jobs as jobs
    cb = await callback_ok(ctx, callback_url)
    size = len(raw) if raw is not None else 0
    try:
        jobs.admit(ctx["key_id"], size)          # 排队上限 + 暂存盘余量（收不下就不建任务、不落盘）；占下的由任务收尾时还
    except jobs.JobError as e:
        raise _job_refused(e) from None
    jid = ""
    try:
        jid = await jobs.create(ctx["eid"], ctx["key_id"], kind, cb)
        if raw is not None:
            jobs.spool(jid, raw)
        jobs.spawn(ctx["eid"], ctx["key_id"], jid, lambda: work(jid), serial=serial, held=size)
    except BaseException:
        jobs.release(ctx["key_id"], size)
        if jid:                                   # 任务行建了但没跑起来（多半是落盘失败）：删暂存、标失败，不留一条永远排队的
            jobs._drop_spool(jid)
            with contextlib.suppress(Exception):
                await jobs._backend.update(jid, {"status": "failed", "error": jobs.MSG["crashed"]})
        raise
    return {"ok": True, "job_id": jid, "status": "queued", "poll": f"/v1/jobs/{jid}"}


def _job_refused(e: Any) -> ApiError:
    return ApiError(e.status, e.code, e.message, {"Retry-After": "60"} if e.status in (429, 503) else None)


def _room_or_refuse(ctx: dict[str, Any], nbytes: int, *, queue: bool) -> None:
    from poc_pharma.shared import open_api_jobs as jobs
    try:
        jobs.check_room(ctx["key_id"], nbytes, queue=queue)
    except jobs.JobError as e:
        raise _job_refused(e) from None


@router.post("/v1/ask")
async def v1_ask(body: OpenApiAskBody, request: Request) -> Any:
    """问 AI 同事：和在对话中枢里说一样（按钥匙代表的账号的权限；要确认卡的操作只说明不执行）。mode=async 先回任务号。"""
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        if _is_async(body.mode):
            if not str(body.message or "").strip():
                raise ApiError(422, "empty")
            await _points(ctx["user"])
            return await submit_job(ctx, "ask", body.callback_url, lambda _j: ask_once(
                ctx, body.message, conv=body.conversation, agent=body.agent))
        return await ask_once(ctx, body.message, conv=body.conversation, agent=body.agent)
    return await _run(request, "ask", "ask", _do, billable=True)


async def kb_search(ctx: dict[str, Any], query: str) -> dict[str, Any]:
    q = str(query or "").strip()
    if not q:
        raise ApiError(422, "empty")
    user = ctx["user"]
    if not await can_use(user, "search_knowledge_base"):
        raise ApiError(403, "forbidden")
    await _points(user)
    chat_id = _chat(ctx, "kb")
    q, _n = await safety.inbound(q, ctx["eid"], chat_id)
    from poc_pharma.shared import kb_tool
    with acting_as(user, chat_id):
        r = await kb_tool.search_knowledge_base(q)
    out: dict[str, Any] = {"ok": True, "hits": [{"source": h.get("source"), "text": h.get("text"),
                                                 "score": round(float(h.get("score") or 0), 4)}
                                                for h in (r.get("hits") or [])]}
    if r.get("topic_page"):
        out["topic_page"] = {"topic": r["topic_page"].get("topic"), "content": r["topic_page"].get("content")}
    if r.get("note"):
        out["note"] = r["note"]
    if r.get("is_prescription"):
        out["compliance_note"] = r.get("compliance_note") or ""
    guarded, _hit = await safety.guard_obj(out)
    return dict(guarded)


@router.post("/v1/kb/search")
async def v1_kb_search(body: OpenApiKbSearchBody, request: Request) -> Any:
    """在公司知识库里找资料（与同事检索同一个函数·标了机密的资料不会出现·最多 5 条）。"""
    return await _run(request, "kb.search", "kb.search", lambda c: kb_search(c, body.query), billable=True)


@router.get("/v1/doc/types")
async def v1_doc_types(request: Request) -> Any:
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        from poc_pharma.shared import doc_types as dt
        return {"ok": True, "types": dt.public_types()}
    return await _run(request, "doc.types", "doc.extract", _do, daily=False)


async def doc_precheck(ctx: dict[str, Any], name: str, raw: bytes, doc_type: str) -> None:
    """单据识别前的闸（与单据识别页同口径）：开关 / 账号权限 / 类型 / 大小 / 积分 / 查毒。"""
    from fastapi import HTTPException

    from poc_pharma import doc_api
    from poc_pharma.shared import doc_types as dt
    user = ctx["user"]
    try:
        doc_api._need(user)
    except HTTPException as e:
        raise ApiError(e.status_code, "forbidden", str(e.detail)) from None
    if not await can_use(user, "extract_document_fields"):
        raise ApiError(403, "forbidden")
    if doc_type not in dt.DOC_TYPES:
        raise ApiError(422, "bad_request", "单据类型不认识（先调 GET /v1/doc/types 看能用哪些）")
    if not raw:
        raise ApiError(422, "empty")
    if len(raw) > DOC_MAX:
        raise ApiError(413, "too_big", ERR["too_big"] + "（单据最大 40MB）")
    await _points(user)
    from poc_pharma.dashboard_api import _scan_or_422
    try:
        await _scan_or_422(name, raw, "doc", user)
    except HTTPException as e:
        raise ApiError(422, "file_blocked", str(e.detail)) from None


async def doc_extract(ctx: dict[str, Any], name: str, raw: bytes, doc_type: str, handwriting: bool) -> dict[str, Any]:
    """单据识别（同步做完）：与单据识别页同一个函数——存成「待确认」单据，标黄的字段本人核对确认后才入台账。"""
    from poc_pharma import doc_api
    user = ctx["user"]
    with acting_as(user, _chat(ctx, "doc")):
        r = await doc_api.extract_and_save(user, name, raw, doc_type, handwriting=bool(handwriting))
    if not r.get("ok"):
        raise ApiError(422, "not_recognized", str(r.get("message") or "没认出来"))
    out = {"ok": True, "record_id": r["id"], "doc_type": doc_type, "fields": r.get("brief") or [],
           "check": r.get("check", 0), "notes": r.get("notes") or [],
           "confirm_hint": "已存成一份待确认单据：标黄的字段要本人在 Lucia「单据识别」页核对确认后才会入台账。"}
    if r.get("injection"):
        out["input_neutralized"] = True
    guarded, _hit = await safety.guard_obj(out)
    return dict(guarded)


@router.post("/v1/doc/extract")
async def v1_doc_extract(request: Request, file: UploadFile = File(...), doc_type: str = Form(...),
                         handwriting: bool = Form(False), mode: str = Form("sync"),
                         callback_url: str = Form("")) -> Any:
    """单据识别：照片 / 扫描件 / PDF → 字段（存成待确认单据）。5MB 以内可同步回结果；更大的、或 mode=async → 任务号。"""
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        want_async = _is_async(mode)
        raw = await file.read(DOC_MAX + 1)
        name = str(file.filename or "单据")[:120]
        await doc_precheck(ctx, name, raw, doc_type)
        if len(raw) > DOC_SYNC_MAX and not want_async:
            raise ApiError(413, "use_async")
        if want_async:
            from poc_pharma.shared import open_api_jobs as jobs

            async def _work(jid: str) -> dict[str, Any]:
                with open(jobs.spool_path(jid), "rb") as fh:
                    data = fh.read()
                return await doc_extract(ctx, name, data, doc_type, handwriting)
            return await submit_job(ctx, "doc.extract", callback_url, _work, raw=raw)
        return await doc_extract(ctx, name, raw, doc_type, handwriting)
    return await _run(request, "doc.extract", "doc.extract", _do, billable=True)


async def translate(ctx: dict[str, Any], *, texts: list[str] | None, text: str | None, to: str) -> dict[str, Any]:
    user = ctx["user"]
    lang = str(to or "en").strip().lower()
    if lang not in ("en", "ms"):
        raise ApiError(422, "bad_lang")
    await _points(user)
    if texts:
        items = [str(x or "")[:120] for x in texts[:80]]
        chat_id = _chat(ctx, "tr")
        await safety.mark_untrusted(chat_id)
        from poc_pharma.shared import auto_translate
        with acting_as(user, chat_id):
            got = await auto_translate.translate_batch(items, lang)
        out = {"ok": True, "to": lang, "translations": [got.get(x, x) for x in items]}
        guarded, _hit = await safety.guard_obj(out)
        return dict(guarded)
    body = str(text or "").strip()
    if not body:
        raise ApiError(422, "empty")
    import secrets as _s
    r = await ask_once(ctx, f"{TRANS_PREFIX[lang]}\n{body}", conv="tr" + _s.token_hex(6), agent="nova")
    return {"ok": True, "to": lang, "translation": r["reply"]}


@router.post("/v1/translate")
async def v1_translate(body: OpenApiTranslateBody, request: Request) -> Any:
    """翻译：texts = 短文本批量（中文 → 英文 / 马来语·界面翻译同一个函数）；text = 一段长文本（中文与目标语言互译·对话中枢「互译」同一条链路·可 async）。"""
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        if body.text and not body.texts and _is_async(body.mode):
            if str(body.to or "en").strip().lower() not in ("en", "ms"):
                raise ApiError(422, "bad_lang")
            await _points(ctx["user"])
            return await submit_job(ctx, "translate", body.callback_url,
                                    lambda _j: translate(ctx, texts=None, text=body.text, to=body.to))
        return await translate(ctx, texts=body.texts, text=body.text, to=body.to)
    return await _run(request, "translate", "translate", _do, billable=True)


async def content_check(ctx: dict[str, Any], b: OpenApiContentCheckBody) -> dict[str, Any]:
    user = ctx["user"]
    if not await can_use(user, "submit_for_publish"):
        raise ApiError(403, "forbidden")
    texts = {k: v for k, v in (("title", b.title), ("body", b.body), ("hashtags", b.hashtags),
                               ("captions", b.captions)) if str(v or "").strip()}
    chat_id = _chat(ctx, "pub")
    await safety.mark_untrusted(chat_id)
    from poc_pharma.shared import publish_guard
    if b.review:
        await _points(user)
        with acting_as(user, chat_id):
            rep = await publish_guard.check(texts, b.lang or "zh", [str(c) for c in b.channels][:12], ctx["eid"],
                                            review=True)
    else:
        rep = await publish_guard.check(texts, b.lang or "zh", [str(c) for c in b.channels][:12], ctx["eid"],
                                        review=False)
    out = {"ok": True, "publishable": bool(rep.get("ok")), "blocked": rep.get("blocked") or [],
           "warnings": rep.get("warnings") or [], "review": rep.get("review") or {}, "body_hash": rep.get("body_hash")}
    guarded, _hit = await safety.guard_obj(out)
    return dict(guarded)


@router.post("/v1/content/check")
async def v1_content_check(body: OpenApiContentCheckBody, request: Request) -> Any:
    """发布前内容检查（内容中心同一个检查）：受管制品价格 / 内部用语 / 绝对化用语 / 密钥与系统内部名称。只查不改。"""
    return await _run(request, "content.check", "content.check", lambda c: content_check(c, body),
                      billable=bool(body.review))


def _status_word(st: str) -> str:
    s = str(st or "").upper()
    return {"PENDING": "pending", "APPROVED": "approved", "CONSUMED": "approved", "REJECTED": "rejected"}.get(
        s, s.lower() or "unknown")


async def approval_create(ctx: dict[str, Any], b: OpenApiApprovalBody) -> dict[str, Any]:
    import os
    user = ctx["user"]
    if (user.get("role") or "") == "boss":
        raise ApiError(403, "self_approve")
    if os.getenv("APPROVAL_GATE", "1") == "0":
        raise ApiError(503, "approval_off")
    title = str(b.title or "").strip()
    if not title:
        raise ApiError(422, "empty", "请写审批单的标题（title）")
    cb = ""
    if b.callback_url:
        cb = await callback_ok(ctx, b.callback_url)
    chat_id = _appr_chat(ctx)
    title, n1 = await safety.inbound(title, ctx["eid"], chat_id)
    detail, n2 = await safety.inbound(str(b.detail or ""), ctx["eid"], chat_id)
    reason, n3 = await safety.inbound(str(b.reason or ""), ctx["eid"], chat_id)
    lines = [f"【开放接口·{ctx['key'].get('name') or ctx['key_id']}】{title}"]
    if detail.strip():
        lines.append(detail.strip())
    if b.amount is not None:
        lines.append(f"金额：{b.amount:g}{(' ' + b.currency.strip().upper()) if b.currency.strip() else ''}")
    if b.external_ref.strip():
        lines.append(f"外部单号：{b.external_ref.strip()}")
    payload = {"via": "open_api", "key_id": ctx["key_id"], "external_ref": b.external_ref.strip()[:64]}
    if cb:
        payload["callback_url"] = cb
    from poc_pharma.shared import approval_gate
    with acting_as(user, chat_id):
        try:
            tid = await approval_gate.submit(chat_id, "open_api", "\n".join(lines),
                                             reason.strip() or "外部系统提交的审批", payload=payload,
                                             requester_uid=int(user["user_id"]))
        except approval_gate.NoEnterpriseError:
            raise ApiError(503, "approval_off") from None
    out = {"ok": True, "ticket_id": int(tid), "status": "pending"}
    if n1 or n2 or n3:
        out["input_neutralized"] = True
    return out


async def callback_ok(ctx: dict[str, Any], url: str) -> str:
    """回调地址：只许 https、解析后是公网地址（与简历在线链接同一套 SSRF 校验）、这把钥匙有回调签名密钥。空 = 不回调。"""
    u = str(url or "").strip()
    if not u:
        return ""
    from poc_pharma.shared import open_api_jobs as jobs
    if not ok.hook_secret_of(ctx["key"]):
        raise ApiError(422, "bad_callback", jobs.MSG["no_secret"])
    try:
        return await jobs.validate_callback(u)
    except jobs.JobError as e:
        raise ApiError(e.status, "bad_callback", e.message) from None


@router.post("/v1/approvals")
async def v1_approval_create(body: OpenApiApprovalBody, request: Request) -> Any:
    """建一张审批单（审批中心同一个入口）：发起人 = 钥匙代表的账号；只能建、不能批；结果按单号查。"""
    return await _run(request, "approval.create", "approval.create", lambda c: approval_create(c, body))


async def approval_get(ctx: dict[str, Any], ticket_id: int) -> dict[str, Any]:
    from poc_pharma.shared import approval_gate
    try:
        row = await approval_gate.get_request(int(ticket_id), eid=ctx["eid"])
    except Exception:  # noqa: BLE001
        raise ApiError(503, "approval_off") from None
    payload = row.get("payload") if row else None
    if isinstance(payload, str):
        import json
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    if (not row or str(row.get("agent") or "") != "open_api" or not isinstance(payload, dict)
            or payload.get("key_id") != ctx["key_id"]):
        raise ApiError(404, "not_yours")
    out = {"ok": True, "ticket_id": int(ticket_id), "status": _status_word(str(row.get("status") or "")),
           "decided_at": str(row.get("decided_at") or "") or None, "comment": str(row.get("comment") or ""),
           "external_ref": payload.get("external_ref") or ""}
    guarded, _hit = await safety.guard_obj(out)
    return dict(guarded)


@router.get("/v1/approvals/{ticket_id}")
async def v1_approval_get(ticket_id: int, request: Request) -> Any:
    """查一张这把钥匙建的审批单：pending / approved / rejected（查状态不占每天次数）。"""
    return await _run(request, "approval.get", "approval.create", lambda c: approval_get(c, ticket_id), daily=False)


_PRICE_FIELDS = ("factory_price", "wholesale_price", "retail_price", "vip_price", "agreement_price",
                 "applicable_price", "original_wholesale", "original_retail")
_PRICE_KEEP = (*_PRICE_FIELDS, "product_id", "applicable_tier", "price_source", "promo_until", "is_prescription",
               "compliance_note", "off_shelf", "factory_hidden", "error")


async def price_lookup(ctx: dict[str, Any], product_id: str, customer_id: str) -> dict[str, Any]:
    pid = str(product_id or "").strip()
    if not pid:
        raise ApiError(422, "empty", "请给产品编号（product_id）")
    user = ctx["user"]
    if not await can_use(user, "lookup_price"):
        raise ApiError(403, "forbidden")
    from poc_pharma.agents.sales import tool_runner as sales
    args: dict[str, Any] = {"product_id": pid}
    if str(customer_id or "").strip():
        args["customer_id"] = str(customer_id).strip()
    with acting_as(user, _chat(ctx, "price")):
        r = await sales.run_tool("lookup_price", args)
    if r.get("error") and not any(r.get(k) is not None for k in _PRICE_FIELDS):
        msg = str(r.get("error"))
        if "权限" in msg:
            raise ApiError(403, "forbidden", msg)
        return {"ok": True, "product_id": pid, "applicable_price": None, "error": msg}
    out: dict[str, Any] = {k: r.get(k) for k in _PRICE_KEEP if k in r}
    out["product_id"] = pid
    names = await safety.restricted()
    if names is None or r.get("is_prescription") or any(n and n == pid for n in names):
        # 价格红线：受管制品类 / 名单读不到（从严）——所有价格一律不出
        for k in _PRICE_FIELDS:
            if k in out:
                out[k] = None
        out["applicable_price"] = None
        out.setdefault("compliance_note", "这个产品现在不能报价（受管制品类，或系统暂时确认不了品类）。")
    guarded, _hit = await safety.guard_obj(out, names=names)
    return {"ok": True, **dict(guarded)}


@router.post("/v1/price/lookup")
async def v1_price_lookup(body: OpenApiPriceBody, request: Request) -> Any:
    """查价（Aria 查价同一个工具）：受管制品类一律不出价；底价只给老板 / 经理的账号。"""
    return await _run(request, "price.lookup", "price.lookup", lambda c: price_lookup(c, body.product_id,
                                                                                         body.customer_id))


async def transcribe_work(ctx: dict[str, Any], jid: str, name: str) -> dict[str, Any]:
    """音视频转写（后台）：与知识库音视频同一条本机转写链（kb_media.media_to_text_path·排在同一条串行队列里）。
    托管栈按用量扣积分的口径照 compute_billing（私有化恒不收·不碰库）；转写稿是外来内容 → 注入中和；回包过价格红线。"""
    import asyncio

    from poc_pharma import doc_api
    from poc_pharma.shared import compute_billing, kb_media, kb_vision
    from poc_pharma.shared import open_api_jobs as jobs
    eid = ctx["eid"]
    if not await compute_billing.allowed(eid):
        raise ApiError(402, "no_points")
    with acting_as(ctx["user"], _chat(ctx, "asr")):
        with kb_vision.meter() as used:
            text, notes = await asyncio.wait_for(kb_media.media_to_text_path(name, jobs.spool_path(jid)),
                                                 timeout=kb_media._task_deadline())
        await compute_billing.charge_kb_ai(eid, images=int(used.get("images") or 0),
                                           audio_minutes=float(used.get("audio_s") or 0) / 60.0)
    if not str(text or "").strip():
        raise ApiError(422, "not_recognized", "；".join(notes) or "转写没成功——文件可能损坏或格式不支持")
    text, inj = doc_api.neutralize(str(text), eid)
    out: dict[str, Any] = {"text": text, "notes": list(notes or [])}
    if inj:
        out["input_neutralized"] = True
    guarded, _hit = await safety.guard_obj(out)
    return dict(guarded)


@router.post("/v1/transcribe")
async def v1_transcribe(request: Request, file: UploadFile = File(...), callback_url: str = Form("")) -> Any:
    """音视频转写（异步·先回任务号）：本机转写（资料不出这台机器）。单个文件最大 90MB。"""
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        from poc_pharma.shared import compute_billing, kb_media
        name = str(file.filename or "录音")[:120]
        if not kb_media.media_kind(name):
            raise ApiError(422, "bad_request", "不是支持的音视频格式")
        raw = await file.read(TRANSCRIBE_MAX + 1)
        if not raw:
            raise ApiError(422, "empty")
        if len(raw) > TRANSCRIBE_MAX:
            raise ApiError(413, "too_big", ERR["too_big"] + "（音视频单个最大 90MB）")
        if not await compute_billing.allowed(ctx["eid"]):
            raise ApiError(402, "no_points")
        from fastapi import HTTPException

        from poc_pharma.dashboard_api import _scan_or_422
        try:
            await _scan_or_422(name, raw, "transcribe", ctx["user"])
        except HTTPException as e:
            raise ApiError(422, "file_blocked", str(e.detail)) from None
        return await submit_job(ctx, "transcribe", callback_url, lambda jid: transcribe_work(ctx, jid, name),
                                raw=raw, serial=kb_media._sem)
    return await _run(request, "transcribe", "transcribe", _do, billable=True)


@router.get("/v1/jobs/{job_id}")
async def v1_job_get(job_id: str, request: Request) -> Any:
    """查异步任务：queued / running / done（带 result）/ failed（带 error）。只认建它的那把钥匙；查状态不占每天次数。"""
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        from poc_pharma.shared import open_api_jobs as jobs
        try:
            v = await jobs.get_view(ctx["eid"], ctx["key_id"], job_id)
        except jobs.JobError as e:
            raise ApiError(e.status, "not_found", e.message) from None
        return {"ok": True, **v}
    return await _run(request, "jobs.get", "", _do, daily=False)


# ── 事件订阅（REST Hook·给自动化平台的触发器·C5-7）──────────────────────────────────
async def hook_subscribe(ctx: dict[str, Any], b: OpenApiHookBody) -> dict[str, Any]:
    from poc_pharma.shared import open_api_hooks as hooks
    if str(b.event or "").strip() not in hooks.EVENTS:
        raise ApiError(422, "bad_request", hooks.MSG["bad_event"])
    url = await callback_ok(ctx, b.url)
    if not url:
        raise ApiError(422, "bad_callback", "请给订阅地址（url·只许 https 公网地址）")
    try:
        out = await hooks.subscribe(ctx, b.event, url)
    except hooks.HookError as e:
        raise ApiError(e.status, e.code, e.message) from None
    return {"ok": True, **out}


@router.post("/v1/hooks")
async def v1_hook_subscribe(body: OpenApiHookBody, request: Request) -> Any:
    """订阅一个事件（REST Hook）：事件发生时按签名回调发到 url（与异步任务回调同一套签名与重试）。"""
    return await _run(request, "hooks.subscribe", "", lambda c: hook_subscribe(c, body))


@router.get("/v1/hooks")
async def v1_hook_list(request: Request) -> Any:
    """这把钥匙的订阅列表（查列表不占每天次数）。"""
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        from poc_pharma.shared import open_api_hooks as hooks
        return {"ok": True, "hooks": await hooks.list_hooks(ctx)}
    return await _run(request, "hooks.list", "", _do, daily=False)


@router.delete("/v1/hooks/{hook_id}")
async def v1_hook_unsubscribe(hook_id: str, request: Request) -> Any:
    """取消订阅（只认这把钥匙自己的订阅）。"""
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        from poc_pharma.shared import open_api_hooks as hooks
        try:
            await hooks.unsubscribe(ctx, hook_id)
        except hooks.HookError as e:
            raise ApiError(e.status, e.code, e.message) from None
        return {"ok": True, "hook_id": hook_id}
    return await _run(request, "hooks.unsubscribe", "", _do, daily=False)


@router.get("/v1/hooks/sample")
async def v1_hook_sample(request: Request, event: str = Query("", max_length=40)) -> Any:
    """某个事件的回调长什么样（自动化平台配置触发器时取样例用·固定示例数据·不读任何业务数据）。"""
    async def _do(ctx: dict[str, Any]) -> dict[str, Any]:
        from poc_pharma.shared import open_api_hooks as hooks
        try:
            return {"ok": True, "samples": [hooks.sample(event)]}
        except hooks.HookError as e:
            raise ApiError(e.status, "bad_request", e.message) from None
    return await _run(request, "hooks.sample", "", _do, daily=False)


def _bizview() -> Any:
    try:   # C1 另一路实现（没合入 / 装不上 = 暂不可用·接口回 503）
        import importlib
        return importlib.import_module("poc_pharma.shared.bizview")
    except Exception:  # noqa: BLE001
        return None


async def biz_state(ctx: dict[str, Any], *, kind: str, entity_id: int | None, hints: dict[str, Any]) -> dict[str, Any]:
    user = ctx["user"]
    if (user.get("role") or "") not in ("boss", "manager"):
        raise ApiError(403, "biz_role")
    bv = _bizview()
    try:
        if bv is None or not bv.enabled(ctx["eid"]):
            raise ApiError(503, "biz_off")
        eid = ctx["eid"]
        ent = entity_id
        resolved: dict[str, Any] = {}
        if ent is None:
            hints2 = {k: str(v)[:120] for k, v in hints.items() if v not in (None, "")}
            if not kind or not hints2:
                raise ApiError(422, "bad_request", "请给 entity_id，或 kind 加上编号 / 名称")
            resolved = await bv.resolve_entity(eid, kind, hints2) or {}
            ent = resolved.get("entity_id")
            if ent is None:
                cands = [{k: c.get(k) for k in ("entity_id", "kind", "label", "confidence") if k in c}
                         for c in list(resolved.get("candidates") or [])[:5] if isinstance(c, dict)]
                guarded, _h = await safety.guard_obj({"ok": False, "candidates": cands})
                raise ApiError(404, "biz_not_found", ERR["biz_not_found"] +
                               (f"（有 {len(cands)} 个相近的，请给 entity_id）" if cands else ""))
        state = await bv.current_state(eid, int(ent))
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - 全景模块出错：暂不可用（不当成「没有数据」）
        print(f"[open-api] 业务全景出错: {type(exc).__name__}")
        raise ApiError(503, "biz_off") from None
    out = {"ok": True, "entity_id": int(ent), "confidence": resolved.get("confidence"), "state": state or {}}
    guarded, _hit = await safety.guard_obj(out)
    return dict(guarded)


@router.get("/v1/biz/state")
async def v1_biz_state(request: Request, kind: str = Query(""), entity_id: int | None = Query(None),
                       id: str = Query("", max_length=120), name: str = Query("", max_length=120)) -> Any:
    """业务全景（只读）：一个客户 / 订单 / 项目在各系统里的当前状态与依据（按「底线 > 企业规矩」算出）。
    线索只收编号 / 名称（手机号 / 邮箱线索要按全景模块的指纹函数先做 HMAC——等那边定了再开·不收明文）。"""
    return await _run(request, "bizview.read", "bizview.read",
                      lambda c: biz_state(c, kind=kind, entity_id=entity_id, hints={"id": id, "name": name}))


__all__ = ["AGENTS", "API_VERSION", "ApiError", "acting_as", "ask_once", "can_use", "router"]
