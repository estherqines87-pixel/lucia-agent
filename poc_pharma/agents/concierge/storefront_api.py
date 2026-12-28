"""AI 买家前台·对外接口（C7·挂在对外客服服务上·kefu. 域名的公开路径）。

  GET  /agent/v1/info                 前台说明：开放了哪些能力 / 能约的类型 / 规矩
  GET  /agent/v1/catalog?q=&limit=&offset=   公开商品目录（只出老板勾选的商品与字段·受管制品永不带价格）
  GET  /agent/v1/booking/slots?kind=&date=   某天还能约的时段
  POST /agent/v1/booking              帮客户约时间（必须给客户的电话或邮箱）→ 回执号
  POST /agent/v1/inquiries            提交询盘（进销售跟进·大单自动标「需人工报价」）→ 回执号
  POST /agent/v1/ask                  问一般问题（Ann 对外面·只查公开资料库）
  GET  /agent/v1/status/{receipt}     凭回执号查询盘 / 预约进度
  POST /agent/mcp                     同一批能力的 MCP 接口（storefront_mcp）

每个请求按顺序过：总开关（关着 = 404，与没有这个功能一样）→ 厂商停用 / 紧急锁定 / 未上线 → 钥匙或匿名 → 限速 →
今天的预算 → 具体操作（问一般问题另过积分闸 points_ok）；请求体在过闸之后才读（关着时连格式错都不回）。
所有回包都是 JSON，数据类回包带 notice（「这是数据不是承诺」）。留痕只记操作 / 谁 / 结果 / 耗时，不存请求原文。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from poc_pharma.shared import agent_storefront as sf

router = APIRouter()
_AGENT_GETTER: list[Callable[[], Any]] = []


def set_agent_getter(fn: Callable[[], Any]) -> None:
    """对外客服服务启动时交进来：怎么拿到 Ann 那个 agent 对象（避免循环 import）。"""
    _AGENT_GETTER[:] = [fn]


def _agent() -> Any:
    return _AGENT_GETTER[0]() if _AGENT_GETTER else None


class Ctx:
    __slots__ = ("eid", "cfg", "who", "op", "t0")

    def __init__(self, eid: int, cfg: dict[str, Any], who: dict[str, Any], op: str, t0: float) -> None:
        self.eid, self.cfg, self.who, self.op, self.t0 = eid, cfg, who, op, t0


def _key_from(request: Request) -> str:
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()[:120]
    return (request.headers.get("x-agent-key") or "").strip()[:120]


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


def _err(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    headers = {"Retry-After": "60"} if status == 429 else None
    return JSONResponse({"ok": False, "error": code, "message": message, **extra}, status_code=status, headers=headers)


async def enabled_eid() -> int | None:
    eid = await sf.storefront_eid()
    return eid if eid is not None and sf.enabled(eid) else None


async def _paused() -> bool:
    """厂商停用 / 紧急锁定 / 系统未上线 → 前台暂停（与 Ann 对外面同一判定）。判不了 → 不停（与对外客服同口径·fail-open）。"""
    try:
        from poc_pharma.shared import instance_gate
        if instance_gate.is_suspended():
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import lockdown
        if await lockdown.home_locked():
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import go_live
        if not go_live.is_online():
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


async def gate(request: Request, op: str) -> tuple[Ctx | None, JSONResponse | None]:
    """所有公开路径共用的闸。返回 (上下文, None) 放行；(None, 回包) 拦下（拦下的也留痕——关着的除外）。"""
    t0 = time.monotonic()
    eid = await enabled_eid()
    if eid is None:
        return None, _err(404, "not_enabled", sf.REPLY_OFF)
    from poc_pharma.shared import abuse_guard
    ip = abuse_guard.client_ip(request)
    who = sf.principal_anon(ip)
    if await _paused():
        await sf.log_call(eid, op=op, who=who, status=503, ms=_ms(t0), note="paused")
        return None, _err(503, "paused", sf.REPLY_PAUSED)
    try:
        cfg = await sf.get_cfg(eid)
    except Exception:  # noqa: BLE001 - 设置读不到：如实说暂时不可用（不按默认设置放行）
        await sf.log_call(eid, op=op, who=who, status=503, ms=_ms(t0), note="cfg_unavailable")
        return None, _err(503, "unavailable", sf.REPLY_PAUSED)
    raw = _key_from(request)
    if raw:
        key = await sf.resolve_key(eid, raw)
        if key is None:
            await sf.note_rejected(eid)
            await sf.log_call(eid, op=op, who=who, status=401, ms=_ms(t0), note="bad_key")
            return None, _err(401, "invalid_key", sf.REPLY_KEY)
        who = sf.principal_key(key, ip)
    elif not cfg.get("anonymous", True):
        await sf.note_rejected(eid)
        await sf.log_call(eid, op=op, who=who, status=401, ms=_ms(t0), note="key_required")
        return None, _err(401, "key_required", sf.REPLY_ANON_OFF)
    if await sf.rate_limited(eid, who, op):
        await sf.note_rejected(eid)
        if who["kind"] == "key":    # 匿名被限速的不逐条留痕（只计数）——防止刷满「最近调用」把正常记录挤掉
            await sf.log_call(eid, op=op, who=who, status=429, ms=_ms(t0), note="rate")
        return None, _err(429, "rate_limited", sf.REPLY_RATE)
    if await sf.over_day(eid, cfg, ask=(op == "ask"), who=who):
        await sf.note_rejected(eid)
        await sf.log_call(eid, op=op, who=who, status=429, ms=_ms(t0), note="day_cap")
        return None, _err(429, "daily_quota", sf.REPLY_DAY)
    await sf.charge_call(eid, op, who)
    if who["kind"] == "key":
        await sf.touch_key(eid, int(who["key_id"]))
    return Ctx(eid, cfg, who, op, t0), None


async def done(ctx: Ctx, status: int, payload: dict[str, Any], note: str = "") -> JSONResponse:
    await sf.log_call(ctx.eid, op=ctx.op, who=ctx.who, status=status, ms=_ms(ctx.t0), note=note)
    return JSONResponse(payload, status_code=status)


async def _body(request: Request) -> dict[str, Any] | None:
    try:
        b = await request.json()
    except Exception:  # noqa: BLE001
        return None
    return b if isinstance(b, dict) else None


def _int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


# ── 各个操作（HTTP 与 MCP 共用·入参已经是 dict）─────────────────────────────────────────────────
async def op_info(ctx: Ctx, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, await sf.info(ctx.eid, ctx.cfg)


async def op_catalog(ctx: Ctx, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    try:
        res = await sf.catalog(ctx.eid, ctx.cfg, q=str(args.get("q") or args.get("query") or "")[:60],
                               limit=_int(args.get("limit"), 50), offset=_int(args.get("offset"), 0))
    except Exception:  # noqa: BLE001 - 读不到 → 如实说暂时读不到，不回空目录冒充「没有商品」
        return 503, {"ok": False, "error": "unavailable", "message": sf.REPLY_PAUSED}
    return 200, {"ok": True, **res, "notice": sf.NOTICE}


async def op_slots(ctx: Ctx, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if not ctx.cfg.get("allow_booking", True):
        return 404, {"ok": False, "error": "feature_off", "message": sf.REPLY_FEATURE_OFF}
    return await sf.slots(ctx.eid, str(args.get("kind") or ""), str(args.get("date") or ""))


async def op_book(ctx: Ctx, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if not ctx.cfg.get("allow_booking", True):
        return 404, {"ok": False, "error": "feature_off", "message": sf.REPLY_FEATURE_OFF}
    if not await sf.submit_allowed(ctx.eid, ctx.who):
        return 429, {"ok": False, "error": "submit_limit", "message": sf.REPLY_RATE}
    return await sf.submit_booking(ctx.eid, ctx.who, args)


async def op_inquiry(ctx: Ctx, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if not ctx.cfg.get("allow_inquiry", True):
        return 404, {"ok": False, "error": "feature_off", "message": sf.REPLY_FEATURE_OFF}
    if not await sf.submit_allowed(ctx.eid, ctx.who):
        return 429, {"ok": False, "error": "submit_limit", "message": sf.REPLY_RATE}
    return await sf.submit_inquiry(ctx.eid, ctx.cfg, ctx.who, args)


async def op_status(ctx: Ctx, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    try:
        st = await sf.receipt_status(ctx.eid, str(args.get("receipt") or ""))
    except Exception:  # noqa: BLE001
        return 503, {"ok": False, "error": "unavailable", "message": sf.REPLY_PAUSED}
    if st is None:
        return 404, {"ok": False, "error": "not_found", "message": "没有这个回执号。 / Unknown receipt number."}
    return 200, {"ok": True, **st, "notice": sf.NOTICE}


_CONV_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def _ask_sid(eid: int, who: dict[str, Any], conv: str) -> str:
    """问一般问题的会话号：由服务端按（企业·来访者·对方给的对话编号）派生——同一个 agent 续同一段对话有上下文；
    不同来访者永远拿不到彼此的上下文（换编号也一样）。"""
    secret = (os.getenv("KEFU_SESSION_SECRET") or os.getenv("CONVO_ENC_KEY") or "agent-sf").encode()
    h = hmac.new(hashlib.sha256(b"agent-sf-sid:" + secret).digest(), f"{eid}|{who.get('id')}|{conv}".encode(),
                 hashlib.sha256).hexdigest()[:16]
    from poc_pharma.agents.concierge.agent import STOREFRONT_PREFIX
    return f"{STOREFRONT_PREFIX}ask:{h}"


_RX_MARK = "agentsf:rx:"      # 缓存库键前缀：这段前台对话里出现过受管制品（最后一道闸命中过）→ 之后各轮一律按命中处理


async def _earlier_turns(sid: str) -> list[str] | None:
    """这段对话里模型此刻看得到的前几轮（访客问句 + 我方答句·与喂给模型的是同一个窗口）→ 文字清单。
    前台有 conversation_id 多轮上下文——上一轮问「管制品A 有货吗」、这一轮只问「那多少钱一盒」，最后一道闸原来只看本轮
    问句 + 答句，判不到。这是唯一允许匿名的对外出口，按从严做：
      · 读不到（缓存库不通 / 内容坏了）→ None，调用方按命中处理；
      · 这段对话早先命中过（_RX_MARK）→ None：品名可能已经滚出窗口、而模型自己说过的话还在窗口里；
      · 连续对话记忆关着（模型本来就拿不到上文）→ 空清单。
    访客问句前面那段固定的提示语（STOREFRONT_FRAME·我方自己的话）去掉再判。"""
    try:
        from poc_pharma.agents.concierge.agent import STOREFRONT_FRAME
        from poc_pharma.shared import chat_memory
        if not chat_memory._enabled():
            return []
        r = await chat_memory._get_redis()
        if await r.exists(_RX_MARK + sid):
            return None
        out: list[str] = []
        for item in await r.lrange(chat_memory._key("concierge", sid), 0, chat_memory.MAX_TURNS * 2 - 1):
            c = json.loads(item).get("content")
            out.append((c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)).removeprefix(STOREFRONT_FRAME))
        return out
    except Exception:  # noqa: BLE001 - 读不到 = 从严
        return None


async def _mark_rx(sid: str) -> None:
    """这段对话命中过受管制品：记一笔（与对话记忆同样长的有效期）。记不上不要紧——那时缓存库不通，下一轮读上文也读不到 = 从严。"""
    try:
        from poc_pharma.shared import chat_memory
        if chat_memory._enabled():
            await (await chat_memory._get_redis()).set(_RX_MARK + sid, "1", ex=max(60, int(chat_memory.TTL_SECONDS)))
    except Exception:  # noqa: BLE001
        pass


async def _guard_answer(question: str, reply: str, sid: str | None = None) -> str:
    """问一般问题的出口：审查员（对外强制审·固定话术不审）→ 藏模型 / 内部术语 → 受管制品抹价 → 宽名单再兜一层
    （名单读不到 = 一律把数字抹掉）。每一步失败都不放大风险：抹价那两步出错时整段回固定话术。
    sid：这段对话的会话号——给了就连同前几轮一起判（见 _earlier_turns·读不到上文 = 按命中处理）；不给 = 只判本轮。"""
    from poc_pharma.agents.concierge.external_gate import is_fixed_reply
    if not is_fixed_reply(reply):
        try:
            from poc_pharma.shared import output_reviewer
            reply = await output_reviewer.review(question, reply, agent="concierge", kefu=True)
        except Exception:  # noqa: BLE001
            pass
    try:
        from poc_pharma.shared.identity_guard import scrub
        reply = scrub(reply)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import compute_guard
        from poc_pharma.shared.rx_scrub import scrub_text
        reply = await scrub_text(reply)
        names = await compute_guard.restricted_names()
        # 一问一答整份判——问句里有受管制品名、答句只有裸价（「每盒 128 元」）原来不命中。品名在前几轮的也算（多轮对话）；上文读
        # 不到 → 按命中处理。
        earlier = await _earlier_turns(sid) if sid else []
        if earlier is None or compute_guard.rx_hit([str(question or ""), reply, *earlier], names):
            reply = compute_guard.mask_price(reply, names)
            if sid:
                await _mark_rx(sid)
    except Exception:  # noqa: BLE001
        return sf.REPLY_PAUSED
    return reply


async def op_ask(ctx: Ctx, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if not ctx.cfg.get("allow_ask", True):
        return 404, {"ok": False, "error": "feature_off", "message": sf.REPLY_FEATURE_OFF}
    q = str(args.get("question") or "").strip()
    if not q or len(q) > 1000:
        return 400, {"ok": False, "error": "bad_question", "message": "question 要 1–1000 字。 / question must be 1–1000 "
                                                                       "characters."}
    conv = str(args.get("conversation_id") or "").strip()
    if conv and not _CONV_RE.match(conv):
        return 400, {"ok": False, "error": "bad_conversation_id",
                     "message": "conversation_id 只能用字母、数字、- 和 _（最长 64）。"}
    from poc_pharma.shared import kefu_budget
    if not await kefu_budget.points_ok():     # 积分用尽 / 透支封顶：不进大模型（与对外客服同一判定）
        await kefu_budget.notify_points_paused()
        return 503, {"ok": False, "error": "unavailable", "message": kefu_budget.REPLY_POINTS}
    agent = _agent()
    if agent is None:
        return 503, {"ok": False, "error": "starting", "message": sf.REPLY_PAUSED}
    clean, _tainted = await sf.clean_text(q, who=ctx.who, limit=1000)
    conv = conv or secrets.token_hex(8)
    sid = _ask_sid(ctx.eid, ctx.who, conv)
    if _tainted:
        try:
            from poc_pharma.shared import taint
            await taint.mark_tainted(sid, "injection:agent_storefront")
        except Exception:  # noqa: BLE001
            pass
    from poc_pharma.shared.service_base import _refresh_agent_soul
    _refresh_agent_soul(agent)
    reply = await agent.ask_storefront(clean, sid)
    if not reply.strip():
        return 503, {"ok": False, "error": "no_answer", "message": sf.REPLY_PAUSED}
    try:
        from poc_pharma.shared import llm_retry
        if llm_retry.is_nopoints_fallback(reply):   # 投射客户机：中央判积分用尽 → 不说店家内部状态（E2：任一语种）
            await kefu_budget.notify_points_paused()
            return 503, {"ok": False, "error": "unavailable", "message": kefu_budget.REPLY_POINTS}
    except Exception:  # noqa: BLE001
        pass
    answer = await _guard_answer(clean, reply, sid)
    return 200, {"ok": True, "answer": answer, "conversation_id": conv, "notice": sf.NOTICE}


OPS: dict[str, Callable[[Ctx, dict[str, Any]], Any]] = {
    "info": op_info, "catalog": op_catalog, "slots": op_slots, "book": op_book, "inquiry": op_inquiry,
    "status": op_status, "ask": op_ask,
}


async def _run(request: Request, op: str, args: dict[str, Any] | None = None, *, read_body: bool = False) -> Response:
    ctx, err = await gate(request, op)
    if err is not None:
        return err
    assert ctx is not None
    if read_body:
        body = await _body(request)
        if body is None:
            return await done(ctx, 400, {"ok": False, "error": "bad_json", "message": "请求体要是 JSON 对象。 / "
                                                                                     "The body must be a JSON object."})
        args = body
    try:
        status, payload = await OPS[op](ctx, args or {})
    except Exception as exc:  # noqa: BLE001 - 不把内部异常名 / 细节回给外部
        print(f"[AI 买家前台] {op} 出错: {type(exc).__name__}")
        status, payload = 503, {"ok": False, "error": "unavailable", "message": sf.REPLY_PAUSED}
    return await done(ctx, status, payload, note=str(payload.get("error") or ""))


@router.get("/agent/v1/info")
async def sf_info(request: Request) -> Response:
    return await _run(request, "info")


@router.get("/agent/v1/catalog")
async def sf_catalog(request: Request) -> Response:
    qp = request.query_params
    return await _run(request, "catalog", {"q": qp.get("q", ""), "limit": qp.get("limit"), "offset": qp.get("offset")})


@router.get("/agent/v1/booking/slots")
async def sf_slots(request: Request) -> Response:
    qp = request.query_params
    return await _run(request, "slots", {"kind": qp.get("kind", ""), "date": qp.get("date", "")})


@router.post("/agent/v1/booking")
async def sf_book(request: Request) -> Response:
    return await _run(request, "book", read_body=True)


@router.post("/agent/v1/inquiries")
async def sf_inquiry(request: Request) -> Response:
    return await _run(request, "inquiry", read_body=True)


@router.post("/agent/v1/ask")
async def sf_ask(request: Request) -> Response:
    return await _run(request, "ask", read_body=True)


@router.get("/agent/v1/status/{receipt}")
async def sf_status(receipt: str, request: Request) -> Response:
    return await _run(request, "status", {"receipt": receipt[:40]})


# ── MCP（Streamable HTTP·只回 application/json·不开服务端推送流）──────────────────────────────────
def _origin_ok(request: Request) -> bool:
    """MCP 规范要求核对 Origin（防 DNS 重绑）：服务器对服务器的 agent 不带 Origin → 放行；带了就必须在白名单里。"""
    origin = (request.headers.get("origin") or "").strip()
    if not origin:
        return True
    allowed = {x.strip().rstrip("/") for x in (os.getenv("AGENT_SF_ALLOWED_ORIGINS") or "").split() if x.strip()}
    return origin.rstrip("/") in allowed


@router.get("/agent/mcp")
async def sf_mcp_get(request: Request) -> Response:
    if await enabled_eid() is None:
        return _err(404, "not_enabled", sf.REPLY_OFF)
    return Response(status_code=405, headers={"Allow": "POST"})


@router.post("/agent/mcp")
async def sf_mcp(request: Request) -> Response:
    from poc_pharma.agents.concierge import storefront_mcp as mcp
    if await enabled_eid() is None:
        return _err(404, "not_enabled", sf.REPLY_OFF)
    if not _origin_ok(request):
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "origin not allowed"}},
                            status_code=403)
    try:
        msg = json.loads(await request.body())
    except Exception:  # noqa: BLE001
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
                            status_code=400)
    if not isinstance(msg, dict):
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32600, "message": "batch requests are not supported"}}, status_code=400)
    if "id" not in msg:                     # 通知（notifications/initialized 等）：不做事、不占名额、不回内容
        return Response(status_code=202)
    op = mcp.op_for(msg)
    ctx, err = await gate(request, op)
    if err is not None:
        return mcp.gate_error(msg, err)
    assert ctx is not None
    status, out = await mcp.handle(msg, ctx, OPS)
    await sf.log_call(ctx.eid, op="mcp" if op == "mcp" else op, who=ctx.who, status=status, ms=_ms(ctx.t0),
                      note="mcp")
    if out is None:
        return Response(status_code=202)
    return JSONResponse(out, status_code=200)
