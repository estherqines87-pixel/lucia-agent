"""秘书「小秘」的转达能力：把老板的需求转给飞书团队、拉团队推来的消息。

小秘不直接做业务，而是**转达 + 协调**：HTTP 调对应 Agent 的 /ask 拿回真实结果（带上发起人身份
operator + 网页身份 web_uid，团队才看得到经营数据、RBAC 才认得出是谁）。价格红线正交：转发经 /ask，处方药仍 0 价。

只给老板本人（不依赖 FF_RBAC·shared/caller_identity 按账号表认人）：
- check_my_updates：读走的是团队推给**老板**的消息队列（取走即清）——原来任何员工问一句「有我的消息吗」
  就能把老板的通知全部读走、老板那边再也收不到；
- relay_to_team / relay_in_group：以老板的名义派活、进群署名——原来员工也能借 Esther 以「老板交办」发群。
系统调用（定时任务/长期目标续跑/WorkBuddy 秘书接入）没有个人身份：转达照常；读队列只认 WorkBuddy 桥那一路。
"""
from __future__ import annotations

import os
from typing import Any

# 团队成员 /ask 地址（与 main/dashboard 同口径·env 可覆盖）
_URLS = {
    "orchestrator": os.getenv("ORCHESTRATOR_URL", "http://localhost:8104/ask"),
    "sales": os.getenv("SALES_URL", "http://sales:8000/ask"),
    "client": os.getenv("CLIENT_URL", "http://client:8000/ask"),
    "cockpit": os.getenv("COCKPIT_URL", "http://cockpit:8000/ask"),
    "concierge": os.getenv("CONCIERGE_URL", "http://concierge:8000/ask"),
}
# 中文名/昵称 → 内部 key（老板可能说"Atlas/Aria"）
_ALIASES = {
    "Nova": "orchestrator", "nova": "orchestrator", "中控": "orchestrator",
    "Aria": "sales", "aria": "sales", "销售": "sales",
    "Iris": "client", "iris": "client", "客户管家": "client",
    "Atlas": "cockpit", "atlas": "cockpit", "经营": "cockpit",
    "Ann": "concierge", "客服": "concierge",
}


# 内部 key → 群里显示的花名（贴群/开场白用）
_PERSONA_NAMES = {
    "orchestrator": "Nova", "sales": "Aria", "client": "Iris",
    "cockpit": "Atlas", "concierge": "Ann",
}


def _resolve(who: str | None) -> str:
    w = (who or "").strip().lower()
    if not w:
        return "orchestrator"
    if w in _URLS:
        return w
    return _ALIASES.get(who.strip(), _ALIASES.get(w, "orchestrator"))


def relay_chat_id(operator: str = "") -> str:
    """转达到团队用的会话键。

    原来写死 `secretary-relay`：全体员工经 Esther 转达的对话共用一条 Nova/专员记忆（7 天）与审批会话——
    谁经 Esther 批过，别人经 Esther 发的敏感请求就蹭同一个放行窗。现在按**发起会话**派生：
    `relay:{当前会话}`（Esther 这头的 chat_id·网页 dash:… / 飞书 oc_… / WorkBuddy）；没有会话按发起人
    `relay:{operator}`；两者都没有才回落旧键（行为不变）。超过审批单 chat_id 列宽（80）时用哈希尾收口。"""
    chat = ""
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        chat = current_chat_id.get() or ""
    except Exception:  # noqa: BLE001
        chat = ""
    base = chat or (operator or "").strip()
    if not base:
        return "secretary-relay"
    cid = f"relay:{base}"
    if len(cid) > 80:
        import hashlib
        cid = "relay:h" + hashlib.sha256(base.encode("utf-8")).hexdigest()[:24]
    return cid


async def _relay_http(message: str, key: str) -> dict[str, Any]:
    """HTTP 调对口 Agent /ask 拿真实结果（带发起人身份）。返回 {reply,member} 或 {error}。"""
    url = _URLS.get(key, _URLS["orchestrator"])
    try:
        from poc_pharma.shared.operator_context import get_operator, get_web_uid
        operator = get_operator() or ""   # 飞书 open_id 透传（经营数据/RBAC 按发起人身份）
        web_uid = get_web_uid() or ""     # 网页身份也要带上——原来丢了，老板没绑飞书时对口同事按「系统」办
    except Exception:  # noqa: BLE001
        operator, web_uid = "", ""
    try:
        import httpx

        from poc_pharma.shared import internal_auth
        async with httpx.AsyncClient(timeout=75, headers=await internal_auth.headers()) as c:   # T-09 内部服务令牌
            r = await c.post(url, json={"message": message, "operator": operator, "web_uid": web_uid,
                                        "chat_id": relay_chat_id(operator)})
        if r.status_code != 200:
            return {"error": f"团队没接住（HTTP {r.status_code}）"}
        return {"reply": (r.json() or {}).get("reply", ""), "member": key}
    except Exception as exc:  # noqa: BLE001 - 转发失败给上层友好兜底
        return {"error": f"连不上团队（{type(exc).__name__}）"}


# 不是老板本人时的回话（给模型转述·不出现内部代号）
NOT_BOSS_RELAY = ("转达团队、进群协调只替老板本人办。你可以直接找对口同事：报价方案找 Aria、客户跟进找 Iris、"
                  "经营数据找 Atlas，或者把需求直接发给 Nova 由他分派。")
NOT_BOSS_UPDATES = "团队推给老板的消息只有老板本人能查看；你想知道某件事的进度，可以直接问我或问对口同事。"


async def _relay_gate() -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
    """转达闸：老板本人或系统调用放行；其余一律拒。返回 (拒绝回执|None, 群里署名, 发起人账号行|None)。"""
    from poc_pharma.shared import caller_identity as ci
    kind, actor = await ci.caller()
    if kind == ci.STAFF:
        return {"error": NOT_BOSS_RELAY, "boss_only": True}, "", actor
    if kind == ci.BOSS:
        nm = str((actor or {}).get("name") or "").strip()
        return None, (f"{nm}（老板）" if nm else "老板"), actor
    return None, ("老板" if _is_workbuddy_bridge() else "后台任务"), None


def _group_allowed(actor: dict[str, Any] | None) -> bool:
    """能不能进 AI 团队群。团队群是本机飞书里的群：单租户恒 True（逐字节不变）。

    中央多租户：团队群是中央自家飞书里的——只给中央自家企业。发起会话不属于中央自家（别家的网页会话、
    经 Esther 转达的 relay:dash:{别家}:…、认不出来源的 relay:h…·口径同台账链接 workspace.session_is_home）
    或发起人账号属于别家 → False，退化成只转达拿结果（不贴群）。没配 CENTRAL_HOME_ENTERPRISE_ID →
    认得出账号的一律不进群（宁可少贴一次群，绝不把别家的交办贴进中央的群）。"""
    from poc_pharma.shared import tenant
    if not tenant.is_multi_tenant_sync():
        return True
    from poc_pharma.feishu import workspace
    if not workspace.links_allowed():
        return False
    return actor is None or tenant.is_home(actor.get("enterprise_id"))


def _is_workbuddy_bridge() -> bool:
    """WorkBuddy / 微信等秘书对接（main 用 SECRETARY_TOKEN 鉴过权转进来）——它本就是老板的工具。会话号按来源/发送人分开后是
    `workbuddy-secretary:<来源>[:<发送人>]`（原来按整串等于`workbuddy-secretary` 判，分开之后这条永远不成立）；老会话
    号不带来源的照认。"""
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        cid = current_chat_id.get() or ""
        return cid == "workbuddy-secretary" or cid.startswith("workbuddy-secretary:")
    except Exception:  # noqa: BLE001
        return False


async def relay_to_team(message: str, who: str = "orchestrator") -> dict[str, Any]:
    """把 message 转给团队某成员（默认 Nova 分诊），带发起人身份。返回 {reply} 或 {error}。只给老板本人。"""
    message = (message or "").strip()
    if not message:
        return {"error": "没有要转达的内容"}
    denied, _sign, _actor = await _relay_gate()
    if denied is not None:
        return denied
    return await _relay_http(message, _resolve(who))


async def relay_in_group(message: str, who: str = "orchestrator") -> dict[str, Any]:
    """群内协调：后台把活派给对口同事，并让 TA 用自己身份在群里贴出真实答案，再把答案返回给小秘
    去回禀老板。无互聊群配置 → 自动退化成 relay_to_team（只拿结果不贴群）。

    关键：对口 Agent 是被**后台调起**发的群言（同晨会），不是 bot 读 bot 的群消息——防风暴正交。
    中央多租户下不是中央自家（见 _group_allowed）→ 同样退化成纯转达，不进中央的团队群。
    """
    message = (message or "").strip()
    if not message:
        return {"error": "没有要转达的内容"}
    denied, sign, actor = await _relay_gate()
    if denied is not None:
        return denied
    key = _resolve(who)
    name = _PERSONA_NAMES.get(key, "团队")

    # 1) 拿互聊群地址；没有就退化成纯转达（开发环境/没建群时仍可用）中央多租户·不是中央自家：群是中央的 → 连地址都不取，直
    #    接按「没群」走纯转达
    chat_id = ""
    if _group_allowed(actor):
        try:
            from poc_pharma.feishu.colleague import agent_group_chat_id
            chat_id = await agent_group_chat_id()
        except Exception:  # noqa: BLE001
            chat_id = ""

    # 2) 小秘在群里开个场（让群里的"问—答"成段，看着像真协调）
    if chat_id:
        try:
            from poc_pharma.feishu.group_post import post_as_persona
            # 署真实发起人（原来一律写「老板交办」）
            await post_as_persona("secretary", chat_id, f"📋 {sign}交办：{message}\n{name}帮忙看下哈～")
        except Exception as exc:  # noqa: BLE001 - 开场白可有可无，失败不阻断
            print(f"[secretary] 群内开场失败(忽略): {type(exc).__name__}")

    # 3) 后台派活拿真实结果
    res = await _relay_http(message, key)
    if "error" in res:
        return res

    # 4) 对口同事用自己身份把答案贴进群（群里看着就是 TA 在回小秘）
    posted = False
    if chat_id and (res.get("reply") or "").strip():
        try:
            from poc_pharma.feishu.group_post import post_as_persona
            posted = await post_as_persona(key, chat_id, res["reply"])
        except Exception as exc:  # noqa: BLE001
            print(f"[secretary] 群内贴答案失败(忽略): {type(exc).__name__}")

    res["posted_to_group"] = posted
    res["member_name"] = name
    return res


async def check_my_updates() -> dict[str, Any]:
    """拉取团队主动推给老板的消息（出图完成/紧急阻塞/审批待办）。取走即清。

    只给老板本人：员工问「有我的消息吗」原来会把老板的通知全部读走并清空。没有个人身份的调用只认 WorkBuddy 秘书接入（
    它本就能直接拉同一个队列）；长期目标续跑等后台任务不许取走。多企业（中央）：按提问人所在企业那一桶取（别家员工问
    Esther 取不走别家的通知）；归属认不出 → 空。单租户 = 原队列原样。"""
    from poc_pharma.shared import caller_identity as ci
    from poc_pharma.shared import secretary_outbox, tenant
    kind, _actor = await ci.caller()
    allowed = kind == ci.BOSS or (kind == ci.SYSTEM and _is_workbuddy_bridge())
    if not allowed:
        return {"updates": [], "error": NOT_BOSS_UPDATES, "boss_only": True}
    eid = None
    if await tenant.is_multi_tenant():
        from poc_pharma.shared.kb_tool import current_chat_id
        from poc_pharma.shared.operator_context import get_operator
        eid = await tenant.current_eid(chat_id=current_chat_id.get("") or None,
                                       operator=get_operator() or None)
    return {"updates": await secretary_outbox.drain_team_updates(eid)}


def list_team() -> dict[str, Any]:
    """列出飞书团队成员及职责。职责文案一处定义在 shared/team_roster（审计 L·与网页分诊/Nova 路由描述/人设花名册同源·锁
    test_team_roster）。"""
    from poc_pharma.shared.team_roster import team_list
    return {"team": team_list()}
