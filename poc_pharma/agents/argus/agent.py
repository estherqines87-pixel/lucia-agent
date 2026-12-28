"""Argus 问答（客户版第 7 位同事·只对老板）：大模型 + 只读工具（agents/argus/tools.py）。

Dashboard 安全值守页的对话框与 Argus 飞书机器人私聊走**同一个** `ask()`：同一套工具、同一个提示词、同一个计费归属。
  · 在 main 进程里跑（不起新容器）；模型与其它同事同一个（AGENT_MODEL·brain_tiers），经同一个客户端构造咽喉；
    用量经 log_cache_usage 单一咽喉入账，会话号 dash:{企业}:argus → 按企业扣积分，积分明细用途「安全值守」
    （客户机经网关：请求头 X-QK-Purpose: argus，网关只认白名单值）。
  · 不进对话历史、自动记忆、语义缓存、匿名统计：不调 chat_memory / auto_memory / semantic cache / signals，system 也不
    经 cached_system（那里会拼记忆块），只放本模块的提示词与渠道；当前时间与其它同事同一个出口（llm_cache.turn_request
    ·memory=False 只给时间、不碰任何记忆），附在本轮问题末尾。
  · 送大模型前去标识（员工姓名 → 员工#编号、电话 / 证件号 / 邮箱 / 令牌 → 占位），回答生成后本机补回姓名。
  · 回答出口：抹敏感串 → rx_scrub（价格红线文本侧·防御纵深）→ scrub_secrets → 补回姓名。
  · 每次提问、每次工具调用写 log_decision（谁、渠道、工具、问题的哈希）——不记问题原文、不记回答。
  · 唯一的动作 propose_action：网页里出确认卡（argus_actions_api.propose），飞书里发一次性确认（lockdown.feishu_propose）。
"""
from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from poc_pharma.agents.argus import tools

USAGE_AGENT = "argus"
MAX_TURNS = 5
_PROMPT_PATH = Path(__file__).parent / "prompts" / "argus_system.txt"
_PROMPT_KEY = "agents/argus/prompts/argus_system.txt"
_FALLBACK = "我这边暂时查不了，稍后再问。巡查照常在跑，有问题会第一时间告诉你。"
_TOO_LONG = "查得有点久，先到这里。换个具体点的问法再问我一次。"
_EMPTY = "想问什么？比如：系统现在安全吗、最近有没有异常登录、数据都去了哪里。"
_UNAVAILABLE = "我这边暂时连不上服务，问答先停一下；巡查照常在跑，有问题会第一时间告诉你。"
_NO_POINTS = "积分不够了，我这边的问答先停一下（巡查不受影响、照常在跑）。充值后就能接着问。"
_UNLOCK_PAGE = "解除锁定只能在安全值守页上点「解除锁定」按钮（会再验一次身份），我这里不发解锁的确认卡。"
_UNSIGNED_FEISHU = "飞书这边还没开加密推送，锁定 / 踢人请到网页版安全值守页确认。"


async def load_system_prompt() -> str | None:
    """提示词：本地有（中央/开发机）读文件；客户机已剥离 → 经配置下发拉进内存（同步网络调用 → 放进线程，
    不卡 main 的事件循环）。拿不到 → None：与其它同事一样不带提示词就不答（不静默换成一段最小提示词）。"""
    try:
        import asyncio

        from poc_pharma.jinnang.jinnang_loader import load_static_prompt
        txt = await asyncio.to_thread(load_static_prompt, _PROMPT_PATH, _PROMPT_KEY)
        return str(txt or "").strip() or None
    except Exception:  # noqa: BLE001
        return None


async def warm_prompt() -> None:
    """main 启动后预热一次（投射的提示词进内存缓存·之后的问答不必再等网络）。绝不抛。"""
    await load_system_prompt()


async def _points_ok(eid: Any) -> bool:
    """中央托管企业：调用前看积分状态，硬停就不调（客户机经网关时由网关 402 管，这里不重复判）。"""
    try:
        from poc_pharma.shared import tenant
        if not await tenant.is_multi_tenant() or eid is None:
            return True
        from poc_pharma.shared import points
        return bool((await points.points_state(int(eid))).get("ok", True))
    except Exception:  # noqa: BLE001 - 判不了不拦（与其它同事口径一致·真没分时网关 / 扣分处会拦）
        return True


def _client() -> Any:
    from poc_pharma.shared.llm_client import AsyncAnthropic
    # 网关据这个头把这次的积分明细用途写成「安全值守」（只认白名单值·不影响扣多少）
    return AsyncAnthropic(timeout=60.0, max_retries=1, default_headers={"X-QK-Purpose": "argus"})


def _model() -> str:
    from poc_pharma.shared import brain_tiers
    return brain_tiers.agent_model()


@contextlib.contextmanager
def _billing_scope(eid: Any) -> Iterator[None]:
    """本次问答：无操作人、同事代号=argus、会话号=dash:{企业}:argus（用量按企业扣）。退出时全部还原。"""
    from poc_pharma.shared import operator_context as oc
    from poc_pharma.shared.kb_tool import current_chat_id
    cid = f"dash:{int(eid)}:argus" if eid is not None else ""
    toks = [(oc.current_operator, oc.current_operator.set("")),
            (oc.current_web_uid, oc.current_web_uid.set("")),
            (oc.current_agent, oc.current_agent.set(USAGE_AGENT)),
            (current_chat_id, current_chat_id.set(cid))]
    try:
        from poc_pharma.shared.model_registry import current_model
        toks.append((current_model, current_model.set("")))
    except Exception:  # noqa: BLE001
        pass
    try:
        yield
    finally:
        for var, tok in reversed(toks):
            try:
                var.reset(tok)
            except Exception:  # noqa: BLE001
                pass


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


def qhash(q: str) -> str:
    return hashlib.sha256((q or "").encode("utf-8")).hexdigest()[:12]


def _first_text(resp: Any) -> str:
    for block in getattr(resp, "content", None) or []:
        if getattr(block, "type", None) == "text":
            return str(getattr(block, "text", "") or "")
    return ""


async def finalize(answer: str, names: dict[int, str]) -> str:
    """回答出口（顺序固定）：抹敏感串 → 价格红线文本侧清洗 → 保密闸 → 本机补回姓名。"""
    out = tools.scrub_text(answer or "")
    try:
        from poc_pharma.shared import rx_scrub
        out = await rx_scrub.scrub_text(out)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.secrecy_filter import scrub_secrets
        out = scrub_secrets(out)
    except Exception:  # noqa: BLE001
        pass
    return tools.restore_names(out.strip(), names) or _FALLBACK


def resolve_staff(ref: str, names: dict[int, str]) -> int | None:
    """「员工#编号」（大模型看到的写法）或完整名字 / 账号 → uid；认不出或重名 → None（宁可不认，不踢错人）。"""
    import re
    m = re.fullmatch(r"\s*员工\s*[#＃]\s*(\d{1,9})\s*", ref or "")
    if m:
        uid = int(m.group(1))
        return uid if uid in names else None
    want = (ref or "").strip()
    if not want:
        return None
    hits = [u for u, nm in names.items() if nm == want]
    return hits[0] if len(hits) == 1 else None


async def _propose(user: dict[str, Any], channel: str, args: dict[str, Any], names: dict[int, str],
                   cards: list[dict[str, Any]], extra: list[str]) -> str:
    """唯一的动作：只出确认卡 / 一次性确认，从不执行。返回给大模型看的结果（JSON 文本）。"""
    import json
    action = str(args.get("action") or "")
    if action == "unlock":            # 解锁只能从页面按钮发起，模型不提议解锁卡
        return json.dumps({"结果": _UNLOCK_PAGE}, ensure_ascii=False)
    if action not in ("lock", "kick_person"):
        return '{"错误": "不认识的操作"}'
    params: dict[str, Any] = {}
    if action == "kick_person":
        uid = resolve_staff(str(args.get("employee") or "")[:40], names)
        if uid is None:
            return json.dumps({"结果": "没认出是哪位员工，请说完整的名字或账号。"}, ensure_ascii=False)
        params = {"target_uid": uid}
    act = "kick" if action == "kick_person" else action
    _audit("argus_propose", channel=channel[:16], uid=user.get("user_id"), action=act)
    if channel == "feishu":
        try:   # 这条飞书消息没签名（没配 Encrypt Key）→ 飞书里只能发起，确认一律去网页
            from poc_pharma.shared import argus_bot
            signed = argus_bot.feishu_signed()
        except Exception:  # noqa: BLE001
            signed = False
        if not signed:
            return json.dumps({"结果": _UNSIGNED_FEISHU}, ensure_ascii=False)
        try:
            from poc_pharma.shared import lockdown
            txt = await lockdown.feishu_propose(user, act, params)
        except Exception:  # noqa: BLE001
            return json.dumps({"结果": "确认消息没发出去，请到网页版的安全值守页操作。"}, ensure_ascii=False)
        extra.append(str(txt or ""))
        return json.dumps({"结果": "已在这条消息后面附上确认方式，老板确认后才生效。"}, ensure_ascii=False)
    try:
        from poc_pharma import argus_actions_api
        res = await argus_actions_api.propose(user, act, params, source="agent")
    except Exception:  # noqa: BLE001
        return json.dumps({"结果": "确认卡没弹出来，请在安全值守页上直接点按钮。"}, ensure_ascii=False)
    if res.get("card"):
        cards.append(res["card"])
        return json.dumps({"结果": "已弹出确认卡，老板点确认（会再验一次身份）才生效。"}, ensure_ascii=False)
    return json.dumps({"结果": str(res.get("error") or "这件事现在办不了")}, ensure_ascii=False)


async def ask(question: str, *, user: dict[str, Any], channel: str, client: Any = None) -> dict[str, Any]:
    """老板问一句 → {"answer": 中文回答, "cards": [确认卡]}。channel ∈ dashboard / feishu。绝不抛。
    调用方必须已确认 user 是在职老板（argus_api 用 _boss_only；飞书由 argus_bot.boss_user 认人）。"""
    q = (question or "").strip()[:500]
    if not q:
        return {"answer": _EMPTY, "cards": []}
    if str(user.get("role") or "") != "boss":
        return {"answer": "我只为老板服务。", "cards": []}
    eid = user.get("enterprise_id")
    _audit("argus_ask", channel=channel[:16], uid=user.get("user_id"), qh=qhash(q))
    if not await _points_ok(eid):
        return {"answer": _NO_POINTS, "cards": []}
    sp = await load_system_prompt()
    if not sp:
        return {"answer": _UNAVAILABLE, "cards": []}
    names = await tools.staff_names(eid)
    q_llm = tools.scrub_text(tools.redact_names(q, names))
    system: list[dict[str, Any]] = [
        {"type": "text", "text": sp, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": f"【渠道】{'飞书私聊' if channel == 'feishu' else '网页'}"}]
    messages: list[dict[str, Any]] = [{"role": "user", "content": q_llm}]
    # 当前时间：与其它同事同一个出口——memory=False 不碰任何记忆块；clock_always=True 与原来一样不看时间开关
    from poc_pharma.shared.llm_cache import turn_request
    system, messages = turn_request(system, messages, memory=False, clock_always=True)
    cards: list[dict[str, Any]] = []
    extra: list[str] = []
    answer = ""
    try:
        cli = client or _client()
        with _billing_scope(eid):
            from poc_pharma.shared import thinking_mode
            _m = _model()
            for _turn in range(MAX_TURNS):
                # 先想再答（FF_THINKING·关着=原参数逐字节不变）：每轮同一份思考设置；单次调用超时随之放到 120 秒
                resp = await cli.messages.create(model=_m, system=system,
                                                 tools=tools.ARGUS_TOOLS, messages=messages,
                                                 **thinking_mode.request_kwargs(1024, model=_m))
                try:
                    from poc_pharma.shared.llm_cache import log_cache_usage
                    log_cache_usage(resp, USAGE_AGENT)
                except Exception:  # noqa: BLE001
                    pass
                if getattr(resp, "stop_reason", "") != "tool_use":
                    answer = _first_text(resp)
                    break
                messages.append({"role": "assistant", "content": resp.content})
                results: list[dict[str, Any]] = []
                for block in resp.content or []:
                    if getattr(block, "type", None) != "tool_use":
                        continue
                    name = str(getattr(block, "name", "") or "")
                    _audit("argus_tool", channel=channel[:16], uid=user.get("user_id"), tool=name[:40])
                    args = dict(getattr(block, "input", None) or {})
                    # 对话进度：Argus 不走 signals 咽喉 → 在这里成对发（没人订阅=零开销·只发固定标签）
                    from poc_pharma.shared import progress
                    progress.tool_begin(USAGE_AGENT, name)
                    if name == "propose_action":
                        out = await _propose(user, channel, args, names, cards, extra)
                    elif name in tools.READ_ONLY_TOOLS:
                        out = await tools.run_tool(name, args, eid=eid, names=names)
                    else:
                        out = '{"错误": "没有这个工具"}'
                    progress.tool_end(USAGE_AGENT, name, '"错误"' not in str(out)[:200])
                    results.append({"type": "tool_result", "tool_use_id": getattr(block, "id", ""), "content": out})
                messages.append({"role": "user", "content": results})
            else:
                answer = answer or _TOO_LONG
    except Exception as exc:  # noqa: BLE001
        print(f"[argus] 问答失败(降级): {type(exc).__name__}")
        answer = _FALLBACK
    final = await finalize(answer or _FALLBACK, names)
    if extra:
        final = final + "\n\n" + "\n".join(x for x in extra if x)
    return {"answer": final, "cards": cards}


__all__ = ["USAGE_AGENT", "ask", "finalize", "load_system_prompt", "qhash", "warm_prompt"]
