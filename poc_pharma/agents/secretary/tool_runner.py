"""小秘（秘书）工具运行器（照 client/Iris 模式）。

小秘 3 工具：转达团队 / 拉团队推送 / 列团队。均不碰业务数据本身，只做转达协调。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.agents.secretary.capabilities.team_relay import (
    check_my_updates,
    list_team,
    relay_in_group,
    relay_to_team,
)

# 查业务全景（认人、可见范围、价格红线全在 main·bizview_api）
from poc_pharma.shared.bizview_tool import BIZVIEW_LOOKUP_SCHEMA, bizview_lookup

# 深度研究：跨多篇资料综合带出处。
from poc_pharma.shared.deep_research import DEEP_RESEARCH_SCHEMA, deep_research_tool
from poc_pharma.shared.goal_tool import (
    GET_GOAL_SCHEMA,
    UPDATE_GOAL_SCHEMA,
    make_get_my_goal,
    make_update_my_goal,
)

# 查以前的对话（照 Claude 的 conversation_search / recent_chats·认人与范围全在 main）
from poc_pharma.shared.past_chats_tool import (
    RECENT_CHATS_SCHEMA,
    SEARCH_PAST_CHATS_SCHEMA,
    recent_chats,
    search_past_chats,
)
from poc_pharma.shared.sys_action_tool import (
    LUCIA_ACTION_SCHEMA,
    LUCIA_QUERY_SCHEMA,
    lucia_action,
    lucia_query,
)

# 团队资产管家（资产工具收归小秘一人）：攒(save)+复用(find)，同一个共享资产库。
from poc_pharma.shared.team_asset_tool import (
    FIND_ASSETS_SCHEMA,
    SAVE_ASSET_SCHEMA,
    find_team_assets,
    save_team_asset,
)
from poc_pharma.shared.web_lookup import WEB_LOOKUP_SCHEMA, web_lookup

SECRETARY_TOOLS: list[dict[str, Any]] = [
    {
        "name": "relay_in_group",
        "description": (
            "【办业务的首选】把老板交办的活拿到团队群协调：对口同事以自己身份把真实结果贴进群，你再回禀；"
            "没配团队群会退化成私下转达（回执 posted_to_group=false，别说已公开）。"
            "仅当老板要办业务（销售/报价/方案/合同/出图/客户/经营数据/库存/项目进度）时调用，绝不编数据。"
            "who 拿不准填 orchestrator（Nova 分诊）。不要用于：老板明说别进群（relay_to_team）、"
            "拉团队推来的消息（check_my_updates）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "要交办给团队的活（老板原话/意图）"},
                "who": {"type": "string",
                        "description": "派给谁：orchestrator(Nova·拿不准就填它分诊)/sales(Aria·报价方案合同出图)/client(Iris·客户跟进画像)/cockpit(Atlas·销售额库存经营数据)/concierge(Ann·对外客服)"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "relay_to_team",
        "description": (
            "私下把老板的需求转给团队某位同事拿结果，不在群里公开——仅当老板明说「别在群里问」或纯私事时才用，"
            "日常业务默认走 relay_in_group。转达带老板身份，同事按老板权限查真实数据后把回复带回；"
            "连不上或没接住会返回 error，如实告诉老板，绝不替同事编答案。"
            "who 不填=orchestrator 由 Nova 分诊（可填值见参数说明）。不要用于：拉团队推来的消息（check_my_updates）、"
            "介绍团队（list_team）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "要转达给团队的需求（老板原话/意图）"},
                "who": {"type": "string",
                        "description": "转给谁：orchestrator(Nova·默认分诊)/sales(Aria)/client(Iris)/cockpit(Atlas)/concierge(Ann)"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "check_my_updates",
        "description": (
            "拉取团队主动推给老板、还没读过的消息（如 Aria 出图或 PPT 完成、项目变紧急/阻塞、审批单批复结果、"
            "长期目标达成或卡住、运维提醒）。仅当老板问「有我的消息吗/团队找我没/干完没」时调用，无参数。"
            "取走即清、同一条不会再出现，所以返回的每一条都要挨条汇报、不要漏；返回空=暂时没有新消息"
            "（队列不可用时也是空，如实说「暂时没有新消息」即可）。不要用于：主动去问某件事的进度或让团队干活"
            "（relay_in_group/relay_to_team）、介绍团队（list_team）。"
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_team",
        "description": "列出 AI 同事花名册及各自职责（不含你自己）。老板问'团队有谁/都能干啥'时调用。清单只用于介绍与选人参考，不构成派发任务的许可。不要用于：真人员工名册（那在后台权限管理页）。",
        "input_schema": {"type": "object", "properties": {}},
    },
    # 团队资产管家（ay62 ：资产收归小秘一人管）。同一个共享资产库，攒/找都走小秘。
    SAVE_ASSET_SCHEMA,
    FIND_ASSETS_SCHEMA,
    DEEP_RESEARCH_SCHEMA,
    GET_GOAL_SCHEMA,      # 长期目标
    UPDATE_GOAL_SCHEMA,
    WEB_LOOKUP_SCHEMA,    # 联网查公开信息（天气/新闻/汇率…）
    LUCIA_QUERY_SCHEMA,   # 对话里控制系统：查看
    LUCIA_ACTION_SCHEMA,  # 对话里控制系统：操作（直接办/确认卡/本人办·main 决定）
    SEARCH_PAST_CHATS_SCHEMA,  # 查以前的对话：按关键词
    RECENT_CHATS_SCHEMA,       # 查以前的对话：最近几个
    BIZVIEW_LOOKUP_SCHEMA,     # 查业务全景
]

_TOOL_FUNCS = {
    "relay_in_group": relay_in_group,
    "relay_to_team": relay_to_team,
    "check_my_updates": check_my_updates,
    "list_team": list_team,
    "save_team_asset": save_team_asset,
    "find_team_assets": find_team_assets,
    "deep_research": deep_research_tool,
    "get_my_goal": make_get_my_goal("secretary"),   # 闭包锁 agent·冒充不了
    "update_my_goal": make_update_my_goal("secretary"),
    "web_lookup": web_lookup,
    "lucia_query": lucia_query,
    "lucia_action": lucia_action,
    "search_past_chats": search_past_chats,
    "recent_chats": recent_chats,
    "bizview_lookup": bizview_lookup,   # 查业务全景
}


async def run_tool(tool_name: str, tool_input: dict[str, Any], client: Any = None) -> dict[str, Any]:
    """分发执行小秘工具。异常统一返回 {error}（让 LLM 用人话转述，不炸穿）。"""
    func = _TOOL_FUNCS.get(tool_name)
    if func is None:
        return {"error": f"未知工具：{tool_name}"}
    # 与另外四位同事同一道权限闸（原来小秘的工具一个都不过 RBAC）
    from poc_pharma.shared import rbac
    denied = rbac.guard(tool_name)
    if denied is not None:
        return denied
    from poc_pharma.shared import tool_risk
    denied = tool_risk.guard(tool_name)
    if denied is not None:
        return denied
    # 「先出方案」：转话进群/转达团队本轮不执行
    from poc_pharma.shared import plan_mode

    planned = plan_mode.guard(tool_name)
    if planned:
        return planned
    try:   # 小秘不走 signals 采集=恒被判空闲——补活跃戳（goals 续跑判忙用）
        from poc_pharma.shared.signals import stamp_activity
        stamp_activity("secretary")
    except Exception:  # noqa: BLE001
        pass
    # 小秘原来不进 signals 采集（工具描述真会话验收时成了探测盲区）——与四 worker 同款记「执行结果」（质量+延迟·FF 关→no-op），
    # 厂商匿名统计/热点统计口径也补齐。
    import time as _time

    from poc_pharma.shared import signals
    _t0 = _time.monotonic()
    from poc_pharma.shared import progress
    progress.tool_begin("secretary", tool_name)   # 对话进度：开始用这项能力（完成/失败在 signals.record_tool_result·没人订阅=零开销）
    try:
        import inspect
        if tool_name in ("relay_in_group", "relay_to_team"):
            res = func(str(tool_input.get("message", "")), str(tool_input.get("who", "orchestrator")))
        elif tool_name in ("save_team_asset", "find_team_assets", "deep_research",
                           "get_my_goal", "update_my_goal", "web_lookup",
                           "lucia_query", "lucia_action", "search_past_chats", "recent_chats", "bizview_lookup"):
            res = func(**tool_input)  # 团队资产/深度研究：按 schema 参数透传
        else:
            res = func()
        result = await res if inspect.isawaitable(res) else res
    except Exception as exc:  # noqa: BLE001
        signals.record_tool_result("secretary", tool_name, exc=exc,
                                   latency_ms=int((_time.monotonic() - _t0) * 1000))
        print(f"[secretary] 工具 {tool_name} 执行失败: {type(exc).__name__}: {exc}")
        return {"error": f"工具「{tool_name}」执行出错（{type(exc).__name__}）"}
    signals.record_tool_result("secretary", tool_name, result,
                               latency_ms=int((_time.monotonic() - _t0) * 1000))
    return result
