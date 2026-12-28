"""对外客服服务：网页聊天 + /chat API。

刻意不用 service_base：对外服务的边界要求「内部能力一概不挂」——没有知识包、没有
Agent 互聊总线、没有调度器、没有内部工具，只有一个聊天入口。攻击面最小化。

计费：原来的「付费 ¥10000 开通」与月度许可证门已取消，对外客服对所有企业开放、用了按积分扣。仍然拦的只有：厂商停用（
instance_gate.is_suspended）/ 紧急锁定 /积分用尽·透支封顶（自托管看本机 points_state·投射客户机由中央网关 402）/ 每日
预算与会话上限（kefu_budget）/限流 / 滥用封禁 / 内部入口令牌；价格红线、风控、注入防护、审查员、出口抹价一个不动。
"""

from __future__ import annotations

import os
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from poc_pharma.agents.concierge.agent import PharmaConciergeAgent
from poc_pharma.shared.llm_client import AsyncAnthropic

_agent_box: dict[str, Any] = {}

# 固定话术按访客这句话的语种出中 / 英 / 马（原来只有中文，马来西亚客户看不懂）
_RATE_LIMITED_T = {"zh": "您发送太快啦，请稍等片刻再试～",
                   "en": "You're sending messages a bit fast — please wait a moment and try again.",
                   "ms": "Anda menghantar mesej terlalu cepat — sila tunggu sebentar dan cuba lagi."}
_RATE_LIMITED = _RATE_LIMITED_T["zh"]
_GATE_REPLY_T = {   # Jev 判垃圾/辱骂时的固定回复（不进大模型）
    "zh": "您好～这里是客服窗口，请直接说说您想了解的产品或需要的帮助，我会尽快回复。",
    "en": "Hi! This is our customer service chat — just tell us what product or help you need and we'll reply shortly.",
    "ms": "Hai! Ini ialah saluran khidmat pelanggan kami — sila beritahu produk atau bantuan yang anda perlukan, "
          "kami akan membalas secepat mungkin."}
_GATE_REPLY = _GATE_REPLY_T["zh"]
# 被临时封禁时在中间件里拦（还没读请求体、判不了语种）→ 三语并列
_BANNED_REPLY = ("访问过于频繁，请稍后再试 / Too many requests — please try again later. / "
                 "Terlalu banyak permintaan — sila cuba sebentar lagi.")
# 对内面（同事身份）积分用尽：与其它同事 /ask 同一句（service_base）
_POINTS_EXHAUSTED_INTERNAL = "本企业 AI 额度（积分）已用尽，请到「我的积分」充值或输入激活码后继续使用。"
# 网页 /chat 的停用 / 启动中三语（原来只有中文·中文=原句一字不改）。停用话术厂商可自定义——自定义的原样给（翻不了）；没
# 自定义的（默认那句）按访客语种出。「未开通」「未激活或到期」两套话术随付费开通门 / 月度许可门一起删（对外客服不再单独
# 收费）。
_SUSPENDED_T = {
    "en": "The service is paused at the moment. Please contact the service provider.",
    "ms": "Perkhidmatan ini dihentikan buat sementara. Sila hubungi penyedia perkhidmatan.",
}
_STARTING_T = {
    "zh": "服务启动中，请稍后再试。",
    "en": "The service is starting up — please try again shortly.",
    "ms": "Perkhidmatan sedang dimulakan — sila cuba sebentar lagi.",
}


def _suspended_reply(lang: str) -> str:
    """停用话术（按访客语种）：厂商自定义的停用话术原样给；默认那句按语种出。"""
    from poc_pharma.shared import instance_gate
    msg = instance_gate.suspend_message()
    if msg == instance_gate._DEFAULT_MSG and lang in _SUSPENDED_T:
        return _SUSPENDED_T[lang]
    return msg


# ── 对外 /chat 限流（公网客服=直打 LLM 的成本面，之前零节流）──
# 滑动窗口、进程内即可（单实例部署；预算熔断 llm_budget 仍是最终闸）。env 可调。
_RL_WINDOW = float(os.getenv("CHAT_RL_WINDOW", "60"))        # 窗口秒数
_RL_MAX = int(os.getenv("CHAT_RL_MAX", "20"))                # 每 IP 每窗口上限
_RL_GLOBAL_MAX = int(os.getenv("CHAT_RL_GLOBAL_MAX", "120"))  # 全局每窗口上限（兜成本）
_rl_by_ip: dict[str, deque[float]] = defaultdict(deque)
_rl_global: deque[float] = deque()


def _client_ip(request: Request) -> str:
    # 经 cloudflared 隧道来的真实源 IP 在 cf-connecting-ip；直连用 socket 对端
    return request.headers.get("cf-connecting-ip") or (
        request.client.host if request.client else "unknown"
    )


def rate_limited(ip: str, now: float | None = None) -> bool:
    """True=该拒。每 IP + 全局双窗口；放行才计数（被拒不占额度）。"""
    t = time.monotonic() if now is None else now
    q = _rl_by_ip[ip]
    while q and t - q[0] > _RL_WINDOW:
        q.popleft()
    while _rl_global and t - _rl_global[0] > _RL_WINDOW:
        _rl_global.popleft()
    if len(q) >= _RL_MAX or len(_rl_global) >= _RL_GLOBAL_MAX:
        if not q:  # 该 IP 自己没超、是全局闸拒的 → 别给它留空 deque 占内存
            _rl_by_ip.pop(ip, None)
        return True
    q.append(t)
    _rl_global.append(t)
    if len(_rl_by_ip) > 10000:  # 防 IP 字典无界增长（公网扫段）：清掉已过窗的
        for k in [k for k, v in _rl_by_ip.items() if not v or t - v[-1] > _RL_WINDOW]:
            _rl_by_ip.pop(k, None)
    return False


def _serving() -> bool:
    """对外客服这一刻接不接客（计费只按积分）：只看厂商停用（vendor 远程停用 / 封禁时翻的实例总闸）。

    原来这里是两道付费门——「付费 ¥10000 开通」（CONCIERGE_ACTIVATED / 服务方后台一键激活）和月度许可证（
    instance_gate.license_ok 的签名 license / 时间锁）——对外客服对所有企业开放，用了按积分扣。停用 / 封禁是身份与安全、
    不是付费档位，照旧拦。整实例的许可门（登录 / 飞书 / 企微等看的instance_gate.is_active）不在这次范围，没动。"""
    from poc_pharma.shared import instance_gate
    return not instance_gate.is_suspended()


def _public_points_reply(reply: str) -> str | None:
    """投射客户机积分用尽：中央网关 402 → llm_retry 回的是给员工看的充值话术（「企业的 AI 积分已用尽…请联系管理员充值」）。对
    外客服 对所有企业开放，这句会直接落到店家的客户眼前——换成对外固定话术（不说积分 / 欠费）。不是这句 → None。"""
    try:
        from poc_pharma.shared import kefu_budget, llm_retry
        if llm_retry.is_nopoints_fallback(reply or ""):   # E2：任一语种（英文 / 马来语访客收到的是对应译文）
            return kefu_budget.REPLY_POINTS
    except Exception:  # noqa: BLE001
        pass
    return None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from poc_pharma.shared.llm_fallback import wrap_with_fallback
    from poc_pharma.shared.observability import init_sentry, setup_logging

    setup_logging()
    init_sentry()
    client = wrap_with_fallback(AsyncAnthropic(
        api_key=os.getenv("ANTHROPIC_API_KEY", "sk-mock-for-poc"), timeout=90.0, max_retries=2
    ))
    _agent_box["agent"] = PharmaConciergeAgent(client)

    # 4A 软停门：定期拉 vendor 远程停用标志（Ann 自有 lifespan、不走 service_base，单独挂一个轻循环）
    import asyncio as _aio

    async def _gate_refresh_loop() -> None:
        from poc_pharma.shared import instance_gate, runtime_flags
        while True:
            try:
                await instance_gate.refresh()
            except Exception as e:  # noqa: BLE001 - 刷新失败保留旧值，不影响服务
                print(f"[Concierge] 软停门刷新异常(忽略): {type(e).__name__}")
            # 智能判断引擎开关逐项验证查出：Ann 进程从没同步老板后台开关（FF_JEV / FF_JEV_KEFU / _KB /_INJECTION 等）——老板在面板关
            # 掉「垃圾消息过滤」，网页客服里照样在调。别的服务都在service_base / main 的刷新循环里同步；Ann 自建 lifespan 漏了这一
            # 步。失败保留旧值。
            try:
                await _aio.wait_for(runtime_flags.refresh(), timeout=15)
            except Exception as e:  # noqa: BLE001
                print(f"[Concierge] 开关同步异常(忽略): {type(e).__name__}")
            await _aio.sleep(60)

    _gate_task = _aio.create_task(_gate_refresh_loop())

    # 计费真值拉取：Ann 自建 lifespan、不走 service_base → 原不拉计费真值，客户端上其本地分析/出图计费恒占位。补一个轻循环
    # （首次拉到前 60s 快重试·拉到后 1h·中央 env 有值自动跳过）。
    async def _billing_pull_loop() -> None:
        from poc_pharma.shared import points
        ok = False
        while True:
            try:
                ok = await points.refresh_billing_from_central()
            except Exception:  # noqa: BLE001
                ok = False
            await _aio.sleep(3600 if ok else 60)
    _billing_task = _aio.create_task(_billing_pull_loop())


    print("[Concierge] 对外 AI 客服 Ann 就绪")
    yield
    _gate_task.cancel()
    _billing_task.cancel()
    _agent_box.clear()


app = FastAPI(title="AI 客服", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
# 请求体上限（复审·公网 OOM 防护）：公网 /chat 正文小→256KB 预检拦在缓冲进 RAM 前；对内 /ask（main 转发·带多模态图/文件
# base64）单独放 42MB，避免误伤发图给 Ann 。
from poc_pharma.shared.body_limit import (  # noqa: E402
    CONCIERGE_ASK_BODY_BYTES,
    CONCIERGE_BODY_BYTES,
    add_body_limit,
)

add_body_limit(app, default_bytes=CONCIERGE_BODY_BYTES,
               upload_bytes=CONCIERGE_ASK_BODY_BYTES, upload_prefixes=("/ask",))


# 安全响应头（巡检 S2：kefu. 对外域名零安全头——主站 main 早有，客服服务漏了·CF 边缘不补头）。同 main 口径：只给
# frame-ancestors/base-uri/form-action/object-src，不写 default-src（页面内联脚本与接口地址可配，写死会误伤）。默认禁止
# 被别的网站嵌入（防套进钓鱼页）；客户要把客服挂件嵌进自家官网时，设 KEFU_FRAME_ANCESTORS="https://客户官网域名"（空格
# 分隔多个）即放行这些来源，此时不再发 X-Frame-Options。
def _kefu_sec_headers() -> dict[str, str]:
    anc = os.getenv("KEFU_FRAME_ANCESTORS", "").strip()
    frame = anc if anc else "'none'"
    h = {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Content-Security-Policy": f"frame-ancestors {frame}; base-uri 'self'; form-action 'self'; object-src 'none'",
    }
    if not anc:
        h["X-Frame-Options"] = "DENY"
    return h


@app.middleware("http")
async def _security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    resp = await call_next(request)
    for k, v in _kefu_sec_headers().items():
        resp.headers.setdefault(k, v)
    resp.headers["Server"] = "qk"
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https" \
            or request.headers.get("cf-visitor", "").find("https") >= 0:
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return resp


@app.middleware("http")
async def _guard_internal_ask(request: Request, call_next):  # type: ignore[no-untyped-def]
    """对内飞书面 /ask 只走内网（main/晨会经 docker 内网调 concierge:8000），绝不该经公网暴露。公网经 cloudflared 隧道来的请
    求必带 cf-connecting-ip；内部 docker 调用没有。据此在 body 缓冲前拒掉「经公网打 /ask」——堵住 42MB 无鉴权 body 的
    DoS 向量（中央+客户通用，不依赖隧道后台路径规则）。/chat（对外客服）不受影响。FF_CONCIERGE_ASK_PUBLIC=1 可豁免（应
    急）。"""
    if (request.method == "POST" and request.url.path.startswith(("/ask", "/channel/ask"))
            and request.headers.get("cf-connecting-ip")
            and os.getenv("FF_CONCIERGE_ASK_PUBLIC", "0") != "1"):
        return JSONResponse({"detail": "not found"}, status_code=404)
    # 对内 /ask 与通道面 /channel/ask 只认带内部服务令牌的调用（main 自动带）；判定只看请求头。
    if request.method == "POST" and request.url.path.startswith(("/ask", "/channel/ask")):
        from poc_pharma.shared import internal_auth
        if not await internal_auth.check(request.headers):
            return JSONResponse({"detail": "forbidden"}, status_code=403)
    return await call_next(request)


@app.middleware("http")
async def _abuse_ban(request: Request, call_next):  # type: ignore[no-untyped-def]
    """安全巡检 S3：被临时封禁的来源（套话/注入超阈值）直接 429，到点自动解封；内部调用永不封。"""
    try:
        from poc_pharma.shared import abuse_guard
        if await abuse_guard.is_banned(ip=abuse_guard.client_ip(request)):
            return JSONResponse({"reply": _BANNED_REPLY, "detail": _BANNED_REPLY}, status_code=429)
    except Exception:  # noqa: BLE001 防护绝不反噬主链路
        pass
    return await call_next(request)


class ChatRequest(BaseModel):
    message: str = Field(max_length=2000)
    session_id: str | None = Field(default=None, max_length=64)


@app.get("/health")
async def health() -> dict[str, Any]:
    # 不再回 licensed / activated / fee_cny（付费开通门与月度许可门已取消）
    return {"status": "ok", "agent": "concierge"}


@app.post("/chat")
async def chat(req: ChatRequest, request: Request) -> JSONResponse:
    from poc_pharma.shared.reply_lang import lang_of, pick
    lang = lang_of(req.message)
    # 只认请求自带的标记（令牌头+无转发头+内网对端），不看内容
    from poc_pharma.shared import abuse_guard as _ag
    _ag.mark_selftest(await _ag.selftest_request(request))
    if rate_limited(_client_ip(request)):  # 限流先于一切（被刷时连停用判定都省）
        return JSONResponse({"reply": pick(_RATE_LIMITED_T, lang)}, status_code=429)
    if not _serving():                      # 厂商停用 / 封禁 → 停（不再有付费开通门与月度许可门）
        return JSONResponse({"reply": _suspended_reply(lang), "suspended": True}, status_code=402)
    # Argus 紧急锁定：对外客服暂停（固定话术·不进大模型）
    from poc_pharma.shared import lockdown
    if await lockdown.home_locked():
        return JSONResponse({"reply": pick(lockdown.PUBLIC_PAUSED, lang), "paused": True})
    agent = _agent_box.get("agent")
    if agent is None:
        return JSONResponse({"reply": pick(_STARTING_T, lang)}, status_code=503)
    # 公网 session_id 只认服务端自己签发的形状（pub:<随机>.<HMAC>）；访客自报的 dash:{eid}:x /任意串一律不认 → 换一个新号回
    # 给页面（本轮照常作答，只是没有旧对话记忆）。回包永远带 session_id。
    from poc_pharma.shared import kefu_session
    sid, _kept = kefu_session.accept(req.session_id)
    # 不带会话号的访客每次都是新号——找真人 / 留资 / 返点 / 大单的上报除了按会话，还要按来源 IP 与全局节流。这一请求里记下来
    # 源 IP（contextvar·只活在这个请求里），external_gate 的上报门据此判；请求结束即清。
    from poc_pharma.agents.concierge import external_gate
    _origin = external_gate.set_web_origin(_client_ip(request))
    try:
        return await _chat_answer(req, request, agent, sid, lang)
    finally:
        external_gate.reset_web_origin(_origin)


async def _chat_answer(req: ChatRequest, request: Request, agent: Any, sid: str, lang: str) -> JSONResponse:
    """/chat 过了限流 / 停用门 / 锁定 / 会话号之后的作答部分（积分 → 预算 → 注入 → 找真人 → 垃圾前置 → Ann → 出口）。"""
    from poc_pharma.shared import kefu_budget
    from poc_pharma.shared.reply_lang import pick
    # 计费只按积分：对外客服不再单独收费、用了按积分扣——积分用尽且缓冲已过 / 欠过透支上限就不再进大模型。自托管看本机
    # points_state；投射客户机交中央网关（402·本地库是幽灵钱包不拿来拦人）。原来 /chat 没有这一道（/ask 有
    # _blocked_by_points、海外公开通道有 _own_points_ok），自托管时积分耗尽后网页访客照样在烧。
    if not await kefu_budget.points_ok():
        await kefu_budget.notify_points_paused()
        return JSONResponse({"reply": kefu_budget.REPLY_POINTS, "points": False, "session_id": sid})
    # 每日预算 / 每会话每小时上限——在判断引擎与大模型之前判，超了固定话术不进大模型
    try:
        _hit = await kefu_budget.check(sid)
    except Exception:  # noqa: BLE001 预算判定本身出错 → 不拦（计数层另有进程内兜底）
        _hit = ""
    if _hit:
        return JSONResponse({"reply": kefu_budget.REPLY_DAY if _hit == "day" else kefu_budget.REPLY_SESSION,
                             "budget": _hit, "session_id": sid})
    try:
        await kefu_budget.charge_call(sid)
    except Exception:  # noqa: BLE001
        pass
    from poc_pharma.shared.service_base import _refresh_agent_soul
    _refresh_agent_soul(agent)   # 复核①：Ann 不走 service_base 工厂，两端点自己接软重载
    # 注入防护（防线4·对外客服=最大注入面）：扫描+告警；FF 开且判恶意→中和后再喂 LLM
    # （不把注入原文当指令；正常问句里夹带的注入片段被替换成占位，问句本身仍照答）。价格红线正交。
    msg = req.message
    try:
        from poc_pharma.shared import injection_guard
        from poc_pharma.shared.feature_flags import ff
        verdict = await injection_guard.inspect(msg, source="concierge")
        if verdict.risk != "none":   # 安全巡检 S3：对外客服被套话/注入 → 按来源 IP 计数（超阈值临时封）
            from poc_pharma.shared import abuse_guard
            await abuse_guard.note("ann_probe", ip=abuse_guard.client_ip(request), source="concierge")
        if verdict.blocked() and ff("INJECTION_GUARD") and injection_guard.enforce_for("concierge"):
            msg = injection_guard.neutralize(msg)
    except Exception:  # noqa: BLE001 防护绝不反噬主链路
        pass
    # 明确要找真人（中 / 英 / 马·确定性）：不进模型，通知同事 + 记线索（原来 /chat 只在回包里带个 handoff 标记，页面不认、
    # 也没人被通知——客户喊了「人工」等于白喊）。
    from poc_pharma.agents.concierge import external_gate
    if external_gate.wants_human(req.message):
        await _notify_handoff(sid, req.message)
        _omni_web(sid, req.message, "handoff")
        return JSONResponse({"reply": external_gate.handoff_text(lang), "handoff": True,
                             "session_id": sid})
    # Jev 前置：公网上每条广告/刷屏/辱骂原来都烧一次大模型——有把握判定垃圾/辱骂 → 礼貌固定回复、不进 Ann；真客户想找真人 →
    # 通知同事 + 回复里给人工联系方式。拿不准/没接/出错 → 照常进 Ann（绝不误拦真客户）。
    handoff = False
    try:
        from poc_pharma.shared.judge_slots import kefu_gate
        _g = await kefu_gate(msg)
        if _g.get("gate") in ("spam", "abuse"):
            try:
                from poc_pharma.shared.observability import log_decision
                log_decision("kefu_gate", kind=str(_g.get("gate")))
            except Exception:  # noqa: BLE001
                pass
            return JSONResponse({"reply": pick(_GATE_REPLY_T, lang), "gated": True,
                                 "session_id": sid})
        handoff = _g.get("wants_human") is True
    except Exception:  # noqa: BLE001 判断层非承重
        handoff = False
    reply = await agent.ask(msg, session_id=sid)
    _pr = _public_points_reply(reply)
    if _pr is not None:                     # 投射客户机：中央判积分用尽（本机不知道）→ 对访客说固定话术、告诉老板一次
        await kefu_budget.notify_points_paused()
        return JSONResponse({"reply": _pr, "points": False, "session_id": sid})
    # 输出审查员：Ann 对外客服**强制审**——发给客户前多一轮质检；fail-open。固定话术（欢迎语 / 返点·大单 / 名额用完 / 未上线）
    # 不审：原样就是定稿，审一次=白花一次大模型；审查员这次调用的用量计入对外客服当日预算（kefu=True）。
    from poc_pharma.agents.concierge.external_gate import is_fixed_reply
    if not is_fixed_reply(reply):
        try:
            from poc_pharma.shared import output_reviewer
            reply = await output_reviewer.review(msg, reply, agent="concierge", kefu=True)
        except Exception:  # noqa: BLE001
            pass
    # 出口安全层（藏模型防扒）：对外客户面尤其要防套话——抹掉大模型厂商/型号 + 内部术语。
    try:
        from poc_pharma.shared.identity_guard import scrub
        _scrubbed = scrub(reply)
        if _scrubbed != reply:   # 出口兜底真的抹了东西=这一问在套底层身份 → 也算一次套话
            from poc_pharma.shared import abuse_guard
            await abuse_guard.note("ann_probe", ip=abuse_guard.client_ip(request), source="concierge_out")
        reply = _scrubbed
    except Exception:  # noqa: BLE001
        pass
    # 受管制品名 + 价格同现 → 抹价（防御纵深·与海外通道出口同一口径；承重门仍是 Ann 内的 filter_rx_price）
    reply = await _rx_scrub(reply)
    if handoff:
        await _notify_handoff(sid, req.message)
        reply = f"{reply}\n\n{external_gate.handoff_text(lang)}"
    _omni_web(sid, req.message, "handoff" if handoff else "ai_replied")
    return JSONResponse({"reply": reply, "handoff": handoff, "session_id": sid})


def _omni_web(sid: str, message: str, outcome: str) -> None:
    """网页客服一轮 → 业务视图记一条往来——**只对留过联系方式的访客**（匿名访客的每句话不进时间线）；确定性摘要·不放原话；同一
    会话 30 分钟一条。丢后台、绝不影响回答；地基不在 / 关着 / 认不出企业 → 什么也不做。"""
    try:
        from poc_pharma.shared import omni_link
        if not omni_link.on():
            return

        async def _run() -> None:
            eid = await omni_link.request_eid()
            if eid is None or not await omni_link.known(eid, "kefu_web", sid):
                return
            await omni_link.interaction(eid, channel="kefu_web", uid=sid, direction="in", kinds=["text"],
                                        text=message, chars=len((message or "").strip()), outcome=outcome,
                                        origin="concierge")
            from poc_pharma.shared import biz_facts  # C11-3：只抽访客说的话（Ann 的回复不进）
            await biz_facts.enqueue(eid, channel="kefu_web", uid=sid, text=message)
        omni_link.spawn(_run())
    except Exception:  # noqa: BLE001 - 接业务视图绝不反噬对外客服
        pass


async def _rx_scrub(text: str) -> str:
    if not text:
        return text
    try:
        from poc_pharma.shared.rx_scrub import scrub_text
        return await scrub_text(text)
    except Exception:  # noqa: BLE001 - 承重门在上游，这里是纵深
        return text


async def _notify_handoff(sid: str, message: str) -> None:
    """网页客服访客要找真人：复用海外通道那一套（打码身份 + 外部数据标注 + 记线索 + 同会话一小时一次）；
    网页来源另按来源 IP 与全局节流（换会话号刷不出通知风暴·见 external_gate.gate_verdict）。绝不抛。"""
    try:
        from poc_pharma.agents.concierge import external_gate
        await external_gate.notify_handoff(
            source="网页客服", who=f"访客{external_gate.mask_session(sid)}", text=message,
            session_id=sid, contact=external_gate.extract_contact(message) or "（未留·网页访客）")
    except Exception:  # noqa: BLE001
        pass


class AskRequest(BaseModel):
    message: str = Field(max_length=4000)
    chat_id: str | None = Field(default=None, max_length=128)
    content: list | None = None  # 兼容 main 的统一调用契约（对内面不用多模态,忽略）


@app.post("/ask")
async def ask_internal(req: AskRequest) -> JSONResponse:
    """对内面：飞书群里的 Ann 走这里——汇报客服情况/同步线索。与 /chat（对外客户）prompt/工具/记忆全分离；停用门同样生效（厂商
    停用 / 封禁整体停）。"""
    from poc_pharma.shared import instance_gate
    if not _serving():                      # 不再有付费开通门与月度许可门，只剩停用 / 封禁
        return JSONResponse({"reply": instance_gate.suspend_message()}, status_code=402)
    # 计费归户：钉住本轮会话号——用量按 dash:{企业} 扣到那家企业（usage_tracker._dash_eid）。原来对内面不设它：中央多租户直
    # 连时操作人与会话号双空 → 走后台任务分支、多租户一分不扣（「也得算」只接了记账没归户）。本端点只认带内部服务令牌的调用
    # （_guard_internal_ask），会话号来自 main，可信。
    from poc_pharma.shared.kb_tool import current_chat_id
    current_chat_id.set(req.chat_id or "")
    # 积分硬停闸（与其它同事 /ask 同一口径 service_base._blocked_by_points·fail-open·投射客户机交中央网关）
    from poc_pharma.shared.service_base import _blocked_by_points
    if await _blocked_by_points("", req.chat_id or ""):
        return JSONResponse({"reply": _POINTS_EXHAUSTED_INTERNAL})
    agent = _agent_box.get("agent")
    if agent is None:
        return JSONResponse({"reply": "服务启动中，请稍后再试。"}, status_code=503)
    from poc_pharma.shared.service_base import _refresh_agent_soul
    _refresh_agent_soul(agent)   # 复核①：Ann 不走 service_base 工厂，两端点自己接软重载
    reply = await agent.ask_internal(req.message, session_id=req.chat_id)
    # Ann 对内面同样强制审：同一张嘴，两面同一质检标准；fail-open 不反噬。
    try:
        from poc_pharma.shared import output_reviewer
        reply = await output_reviewer.review(req.message, reply, agent="concierge")
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse({"reply": reply})


class ChannelAskRequest(BaseModel):
    message: str = Field(max_length=4000)
    session_id: str = Field(min_length=1, max_length=64)


@app.post("/channel/ask")
async def channel_ask(req: ChannelAskRequest, request: Request) -> JSONResponse:
    """海外 IM 对外通道（WhatsApp/Messenger/Instagram/Telegram 公共模式）专用的对外面入口。

    main 的 channels 层已做完：平台验签/去重/按发送方刷量屏蔽/通道全局限流/注入拦截/垃圾前置；出口的
    审查员/藏模型/抹价也在那边做。这里只做与 /chat 同一套的「停用门 + 积分 + 预算 + 对外面作答」——
    同一个 agent.ask（只有查产品/对客资料库/留资/认老客四个工具，价格红线 filter_rx_price 在 _ask_once 末尾）。
    不走 /chat 的原因：/chat 按来源 IP 限流，main 转发过来全是同一个容器 IP，会把所有海外客户算成一个人。
    只走内网：带 cf-connecting-ip（=经公网隧道来）一律 404（同 /ask 的护栏）。"""
    if request.headers.get("cf-connecting-ip") and os.getenv("FF_CONCIERGE_ASK_PUBLIC", "0") != "1":
        return JSONResponse({"detail": "not found"}, status_code=404)
    # 只认 channels 层服务端生成的会话号形状（<通道>:<16 位哈希>），内部前缀/任意串一律 400
    from poc_pharma.shared import kefu_budget, kefu_session
    if not kefu_session.is_channel_sid(req.session_id):
        return JSONResponse({"reply": "", "detail": "bad session_id"}, status_code=400)
    if not _serving():                      # 只剩停用 / 封禁（付费开通门与月度许可门已取消）
        return JSONResponse({"reply": "", "suspended": True}, status_code=402)
    # Argus 紧急锁定：海外公开通道的对外面同样暂停
    from poc_pharma.shared import lockdown
    if await lockdown.home_locked():
        from poc_pharma.shared.reply_lang import lang_of, pick
        return JSONResponse({"reply": pick(lockdown.PUBLIC_PAUSED, lang_of(req.message)), "paused": True})
    agent = _agent_box.get("agent")
    if agent is None:
        return JSONResponse({"reply": ""}, status_code=503)
    # 积分闸（纵深：main 的 channels 层进来前已按同一判定拦过一次）——用尽 → 402 不进大模型
    if not await kefu_budget.points_ok():
        return JSONResponse({"reply": "", "points": False}, status_code=402)
    # 海外通道的对外面同样吃每日预算 / 每会话每小时上限
    try:
        _hit = await kefu_budget.check(req.session_id)
    except Exception:  # noqa: BLE001
        _hit = ""
    if _hit:
        return JSONResponse({"reply": kefu_budget.REPLY_DAY if _hit == "day" else kefu_budget.REPLY_SESSION,
                             "budget": _hit})
    try:
        await kefu_budget.charge_call(req.session_id)
    except Exception:  # noqa: BLE001
        pass
    from poc_pharma.shared.service_base import _refresh_agent_soul
    _refresh_agent_soul(agent)
    reply = await agent.ask(req.message, session_id=req.session_id)
    _pr = _public_points_reply(reply)
    if _pr is not None:                     # 投射客户机积分用尽：对外访客不看店家内部状态（固定话术不过审查员）
        return JSONResponse({"reply": _pr, "points": False})
    return JSONResponse({"reply": reply})


# AI 买家前台：别人的 AI agent 来查公开商品 / 约时间 / 留询盘 / 问一般问题 / 查进度（含 MCP）。总开关
# FF_AGENT_STOREFRONT 出厂关——关着时这几条路径一律 404，与没有这个功能一样（逻辑在 shared/agent_storefront）。
from poc_pharma.agents.concierge import storefront_api as _storefront_api  # noqa: E402

_storefront_api.set_agent_getter(lambda: _agent_box.get("agent"))
app.router.routes.extend(_storefront_api.router.routes)   # 不用 include_router（fastapi 0.137 静默不挂）

_PAGE = (Path(__file__).parent / "web" / "index.html").read_text(encoding="utf-8")


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return _PAGE
