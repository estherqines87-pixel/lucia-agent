"""群聊同事感：寒暄回应 + 互聊群 chat_id 自动记录。

实测痛点：互聊群里说「大家早上好啊」没人理—— 风暴闸把所有不@消息全静默，安全但呆。本模块给「不@任何人」的群消息两条出
路：
- 寒暄/打招呼 → 4 个助理像同事一样各自简短回应（**纯模板零 LLM**，按人设×时段×日期
  轮换文案；错峰延迟几秒更像真人插话）。
- 业务消息 → 只由 Nova （总入口）接单派工，其余 3 个静默——有人接话又不四重复读。

风暴安全（与 防线正交，全部保留）：
- sender_type != user 的消息在上游就被丢——bot 的回应绝不会再触发 bot；
- 寒暄回应是固定模板，不进 LLM、不查库、不可能引用价格（价格红线无关路径）；
- 杀开关 FF_GROUP_FREECHAT（默认开）：群聊太吵时单独关，@点名路径不受影响。

互聊群 chat_id 自动记录到 Redis（feishu:agent_group:last）：晨会等定时互聊任务
零配置拿到群地址；env FEISHU_AGENT_GROUP_CHAT_ID 配了则以 env 为准。
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Kuala_Lumpur")

# 「在吗」类：单独应答（不是问好，是找人）
_AVAILABILITY = ("在吗", "在不在", "有人吗", "有人在吗", "在么")

# 寒暄关键词（去掉@占位符后，短消息含任一即视为打招呼）
_GREETING_WORDS = (
    "早上好", "早安", "大家早", "早呀", "早哇", "下午好", "晚上好", "中午好",
    "大家好", "你们好", "各位好", "你好", "哈喽", "嗨", "hello", "hi", "morning",
    "辛苦了", "辛苦啦", "周末愉快", "节日快乐", "新年好", "开工大吉", "下班啦",
)
_MAX_GREETING_LEN = 16  # 超过这个长度多半是正经业务，不当寒暄

# 人设 × 时段 模板（{0}=morning/afternoon/evening 不另插值，文案直接成句）
_REPLIES: dict[str, dict[str, tuple[str, ...]]] = {
    "orchestrator": {
        "morning": (
            "早上好！☀️ 我把今天的任务都理好了，大家有事随时喊我统筹～",
            "早！新的一天，团队都在岗，有任务尽管丢过来 💪",
            "早上好呀，今天也由我来给各位排兵布阵，放马过来～",
        ),
        "afternoon": (
            "下午好！需要协调什么任务跟我说一声就行～",
            "下午好，团队都在线，有事我来分派 👌",
        ),
        "evening": (
            "晚上好！还在加班的话，有任务我来安排，别一个人扛～",
            "晚上好，我和几位同事都在岗，随时待命 🌙",
        ),
        "availability": ("在的在的，我在统筹台守着呢，您说～",),
    },
    "sales": {
        "morning": (
            "早上好！☀️ 价格表我都备好了，今天要报价、查产品随时找我～",
            "早！新的一天冲业绩，有客户要报价吱一声 💪",
            "早上好呀～报价单、话术、PPT 我这边随时开工！",
        ),
        "afternoon": (
            "下午好！下午谈单的黄金时间，要出报价单跟我说～",
            "下午好，刚整理完产品资料，要查什么尽管问 📦",
        ),
        "evening": (
            "晚上好！白天没忙完的报价我来收个尾，您说哪单～",
            "晚上好～明天要用的报价单、方案，今晚就能给您备好 💼",
        ),
        "availability": ("在的在的！要查价还是出报价单？您吩咐～",),
    },
    "client": {
        "morning": (
            "早上好！☀️ 今天要回访的客户名单我心里有数，需要跟进哪家随时说～",
            "早呀！客户档案、跟进记录都在我这儿，有需要喊我 📋",
            "早上好～今天也把每位客户都照顾好 💪",
        ),
        "afternoon": (
            "下午好！要查客户档案或者记录沟通线索，随时找我～",
            "下午好，刚把跟进台账过了一遍，哪家客户要联系跟我说 📞",
        ),
        "evening": (
            "晚上好！今天聊过的客户记得让我登记一下，不漏跟进～",
            "晚上好～客户的事再晚也接得住，您说 🌙",
        ),
        "availability": ("在的在的，客户的事找我就对了～",),
    },
    "concierge": {
        "morning": (
            "早上好！☀️ 昨晚客服窗口一切平稳，今天有客户线索我第一时间同步～",
            "早！网页客服在岗中，外部客户的动静我盯着呢 📞",
        ),
        "afternoon": (
            "下午好！客服窗口正常接待中，有线索进台账我会喊人～",
        ),
        "evening": (
            "晚上好！今天的客户咨询我晚点汇总一版给大家 🌙",
        ),
        "availability": ("在的在的，客服窗口我守着呢，外部客户的事问我～",),
    },
    "cockpit": {
        "morning": (
            "早上好！☀️ 昨天的经营数据我已经过了一遍，要看哪块随时问～",
            "早！库存、销售数据都在我盘子里，要简报说一声 📊",
            "早上好呀，今天的经营要点我盯着，有异常第一时间报 👀",
        ),
        "afternoon": (
            "下午好！要看销售进度或库存情况，我马上给您拉数据～",
            "下午好，数据大盘一切正常，有要分析的尽管说 📈",
        ),
        "evening": (
            "晚上好！今天的经营数据晚点我汇总一版，明早给大家 📊",
            "晚上好～要看今天的销售战报吗？我这就能出 🌙",
        ),
        "availability": ("在的，数据随时能拉，您要看哪块？",),
    },
    "secretary": {
        "morning": (
            "早上好老板！☀️ 今天有什么要交办的，跟我说一声，我去协调团队～",
            "早！我在岗，要查什么、安排什么活，吩咐我就行 📝",
        ),
        "afternoon": (
            "下午好老板！要团队办什么事，交给我去协调～",
            "下午好，我盯着团队这边，有进展我随时汇报您 📋",
        ),
        "evening": (
            "晚上好老板！今天团队的进展我晚点汇总一版给您～",
            "晚上好～还有什么要安排的，我来协调团队 🌙",
        ),
        "availability": ("在的老板，有什么要交办的，我去协调团队～",),
    },
}

# 错峰延迟（秒）：像同事一个接一个插话，而不是四条消息同时炸出来
STAGGER_SECONDS: dict[str, float] = {
    "orchestrator": 0.5,
    "sales": 2.0,
    "client": 3.5,
    "cockpit": 5.0,
    "concierge": 6.5,
    "secretary": 1.0,
}

_MENTION_RE = re.compile(r"@_user_\d+")


def strip_mentions(text: str) -> str:
    """去掉飞书 @占位符与多余空白，留纯文本。"""
    return _MENTION_RE.sub("", text or "").strip()


def is_greeting(text: str) -> bool:
    """短消息 + 含寒暄词 = 打招呼。业务消息（长句/含数字价格疑问）一律不算。"""
    t = strip_mentions(text)
    if not t or len(t) > _MAX_GREETING_LEN:
        return False
    low = t.lower()
    return any(w in low for w in _GREETING_WORDS) or any(w in t for w in _AVAILABILITY)


# 人设称呼（寒暄点名识别用：「在吗 Aria」「Atlas 早」只该被点名的那位回）
_PERSONA_NAMES: dict[str, tuple[str, ...]] = {
    # 英文名为主(飞书侧统一英文)·中文旧称保留兼容：群里叫哪个都识别(不用@)
    "orchestrator": ("Nova", "nova", "小赵"),
    "sales": ("Aria", "aria", "小王"),
    "client": ("Iris", "iris", "小李"),
    "cockpit": ("Atlas", "atlas", "老周"),
    "concierge": ("Ann", "ann", "小安", "客服"),
    "secretary": ("Esther", "esther", "小秘", "秘书"),
}


def greeting_targets(text: str) -> list[str]:
    """寒暄里点了谁的名 → 路由名列表；没点名 → 空（大家都回）。

    演练：「在吗 Aria」四个人全跳出来「在的在的」——点名找人时只该被点的回。
    """
    t = strip_mentions(text)
    return [p for p, names in _PERSONA_NAMES.items() if any(n in t for n in names)]


def greeting_reply(route_name: str, text: str, now: datetime | None = None) -> str:
    """按人设×时段×日期出一条寒暄回应（确定性轮换，零 LLM 零查库）。"""
    persona = (route_name or "").split("-")[0]
    book = _REPLIES.get(persona) or _REPLIES["orchestrator"]
    t = strip_mentions(text)
    if any(w in t for w in _AVAILABILITY):
        variants = book["availability"]
    else:
        now = now or datetime.now(_TZ)
        bucket = "morning" if now.hour < 11 else ("afternoon" if now.hour < 18 else "evening")
        variants = book[bucket]
        idx = (now.timetuple().tm_yday + len(t)) % len(variants)
        return variants[idx]
    return variants[0]


# ── 群内对口路由：不@也由「对口的那位」出来，其余沉默 ──
# 设计：4 个 bot 各自收到同一条群消息，跑同一个纯函数 → 得到同一个答案 → 只有
# 对口 bot 继续处理（确定性，无竞态）。人与人聊业务时 bot 保持沉默，只有
# 「问句（在问 bot 事）」或「紧急词（该出来提醒）」才出声——像懂事的同事。

_DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "sales": ("价格", "报价", "多少钱", "产品", "商品", "话术", "合同", "组合方案",
              "PPT", "海报", "宣传图", "文号", "规格"),
    "client": ("客户", "跟进", "档案", "线索", "回访", "拜访", "联系人", "复购", "多少客户", "客户数", "VIP"),
    # 补市场调研族词——快路径不中→LLM 分拣的花名册里 cockpit 也没写调研→全被派给 Iris（客户管家）。对话实测：「这个月卖了多
    # 少钱啊」只命中 sales 的「多少钱」→ 派给 Aria → 她让老板去找 Atlas。
    "cockpit": ("库存", "销售额", "业绩", "营收", "报表", "经营", "订单", "积压", "卖了多少", "卖得", "这个月",
                "上个月", "本月", "营业额", "流水", "赚了",
                "客单价", "周报", "月报", "数据", "调研", "竞品", "机会池", "市场观察",
                "市场规模", "行业趋势"),
    # Ann 对内面：问客服/外部线索的事归 Ann （其飞书 app 配好后自动生效）
    "concierge": ("客服", "外部客户", "外部线索", "留资", "网页咨询"),
    # 项目进度台账归 Nova：群里问项目进度/立项，Nova 直接出来办
    "orchestrator": ("项目进度", "项目", "立项", "里程碑"),
}
_QUESTION_MARKERS = ("?", "？", "吗", "呢", "多少", "怎么", "如何", "帮我", "查", "看下",
                     "看一下", "出一下", "给我", "什么", "哪", "几", "能不能", "要不要",
                     # 补口语疑问词——「谁负责X」「这个谁跟」等高频问法原先漏判成陈述句→沉默
                     "谁", "啥", "咋", "为啥", "是不是", "有没有", "多久", "何时")
# 紧急/异常词：员工互相聊天提到这些，对口助理要主动出来提醒（不是答题，是插话提醒）
_URGENT_KEYWORDS = ("断货", "缺货", "客诉", "投诉", "退货", "召回", "不良反应", "过期",
                    "罚款", "查处", "事故", "紧急", "出问题", "出事")


def domain_hits(text: str) -> dict[str, int]:
    """各对口域关键词命中数（classify_domain 与 Nova 自己答的兜底 shared/route_guard 共用同一张表）。纯函数。"""
    t = strip_mentions(text)
    return {d: sum(1 for w in ws if w in t) for d, ws in _DOMAIN_KEYWORDS.items()}


def classify_domain(text: str) -> str | None:
    """按关键词命中数定对口域；无命中/平手 → None。纯函数，4 bot 算出同一结果。"""
    scores = domain_hits(text)
    best = max(scores.values())
    if best == 0:
        return None
    tops = [d for d, v in scores.items() if v == best]
    return tops[0] if len(tops) == 1 else None


def is_question(text: str) -> bool:
    t = strip_mentions(text)
    return any(m in t for m in _QUESTION_MARKERS)


def is_urgent(text: str) -> bool:
    t = strip_mentions(text)
    return any(w in t for w in _URGENT_KEYWORDS)


def decide_group_responder(text: str, last_agent: str | None) -> tuple[str | None, bool]:
    """不@的群消息该谁接？→ (路由名|None=全员沉默, 是否发ACK回执)。

    规则（确定性）：
    - 紧急词 → 对口域（无对口按 cockpit 数据口）主动出来提醒；不发 ACK（是插话不是接单）。
    - 问句 + 对口域 → 对口助理答；问句无对口 → 粘住上一位（10min 内聊过谁就还是谁），
      再没有 → Nova 总入口。
    - 短消息（≤10字，如「2」「它呢」）→ 粘住上一位（接着刚才的话茬）。
    - 其余 = 人和人聊天 → 全员沉默。
    """
    t = strip_mentions(text)
    domain = classify_domain(t)
    if is_urgent(t):
        return (domain or "cockpit", False)
    if is_question(t):
        if domain:
            return (domain, True)
        if last_agent:
            return (last_agent, True)
        return ("orchestrator", True)
    if len(t) <= 10 and last_agent:
        return (last_agent, True)
    return (None, True)


_LAST_AGENT_TTL = 600  # 会话粘性：10 分钟内的后续短问跟着上一位


async def set_last_agent(chat_id: str, route_name: str) -> None:
    """记下「这个群最近是谁在接话」（fail-open）。"""
    if not chat_id or not route_name:
        return
    try:
        r = await _get_redis()
        await r.set(f"colleague:last_agent:{chat_id}", route_name.split("-")[0],
                    ex=_LAST_AGENT_TTL)
    except Exception:
        pass


async def get_last_agent(chat_id: str) -> str | None:
    if not chat_id:
        return None
    try:
        r = await _get_redis()
        return await r.get(f"colleague:last_agent:{chat_id}") or None
    except Exception:
        return None


# ── 互聊群 chat_id 自动记录（晨会等定时互聊任务零配置）──

_redis: Any = None
_GROUP_KEY = "feishu:agent_group:last"


async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis  # 懒导入

        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
        )
    return _redis


async def remember_group(chat_id: str) -> None:
    """记下最近活跃的 Agent 群 chat_id（fail-open，绝不影响主链路）。"""
    if not chat_id:
        return
    try:
        r = await _get_redis()
        await r.set(_GROUP_KEY, chat_id)
    except Exception:
        pass


async def agent_group_chat_id() -> str:
    """互聊群地址：env 显式指定 → **AI 团队群真身**(qk:feishu:team_chat_id) → 最近活跃群兜底。

    bug③ 统一单键：原双键并行时晨会互聊按「最近有人说话的任意群」漂移（手工恢复还得清两个键）。统一后互聊固定进开箱自
    建的 AI 团队群；「最近活跃」只在团队群未建（老装机手工拉群时代）才兜底。经营汇报走 team_chat.report_chat_id 受控链，
    与此正交。"""
    env_id = os.getenv("FEISHU_AGENT_GROUP_CHAT_ID", "").strip()
    if env_id:
        return env_id
    try:
        from poc_pharma.feishu import team_chat
        tid = await team_chat.team_chat_id()
        if tid:
            return tid
    except Exception:  # noqa: BLE001
        pass
    try:
        r = await _get_redis()
        return str(await r.get(_GROUP_KEY) or "")
    except Exception:
        return ""


# ── 会话种类标记（价格补充批 #37：群聊里不让改价误触发）──────────
_KIND_KEY = "qk:chat_kind:"


async def mark_chat_kind(chat_id: str, kind: str) -> None:
    """main 收到飞书消息时记一笔「这个会话是群/私聊」（1 天过期·fail-open）。"""
    if not chat_id or not kind:
        return
    try:
        r = await _get_redis()
        await r.set(_KIND_KEY + chat_id, kind, ex=86400)
    except Exception:  # noqa: BLE001
        pass


_BOT_KEY = "feishu:chatbot:"
_BOT_TTL = 8 * 86400   # 审批单 7 天内可核销——回执最晚也在这之内发


async def mark_chat_bot(chat_id: str, route_name: str) -> None:
    """main 收到飞书消息时记一笔「这个会话是哪个机器人在接」（审批回执用会话所属机器人发·8 天过期·fail-open）。"""
    persona = str(route_name or "").split("-")[0]
    if not chat_id or not persona:
        return
    try:
        r = await _get_redis()
        await r.set(_BOT_KEY + chat_id, persona, ex=_BOT_TTL)
    except Exception:  # noqa: BLE001
        pass


async def chat_bot(chat_id: str) -> str:
    """会话所属机器人（orchestrator/sales/…）；没记过 / Redis 不可用 → ''（调用方用 Nova 兜底）。"""
    if not chat_id:
        return ""
    try:
        r = await _get_redis()
        v = await r.get(_BOT_KEY + chat_id)
        return (v.decode() if isinstance(v, (bytes, bytearray)) else str(v or "")).strip()
    except Exception:  # noqa: BLE001
        return ""


_EXT_KEY = "feishu:chatext:"
_EXT_TTL = 30 * 86400   # 外部群一般一直是外部群；30 天内有外部成员说过话就记着


async def mark_chat_external(chat_id: str) -> None:
    """main 收到外部成员（别家公司的人）在这个群里说话时记一笔「这是外部群」（审批回执不往外部群里贴·fail-open）。"""
    if not chat_id:
        return
    try:
        r = await _get_redis()
        await r.set(_EXT_KEY + chat_id, "1", ex=_EXT_TTL)
    except Exception:  # noqa: BLE001
        pass


async def chat_external(chat_id: str) -> bool:
    """这个会话记过「外部群」吗。没记过 / Redis 不可用 → False（调用方另有问飞书群信息的办法）。"""
    if not chat_id:
        return False
    try:
        r = await _get_redis()
        return bool(await r.get(_EXT_KEY + chat_id))
    except Exception:  # noqa: BLE001
        return False


async def chat_kind(chat_id: str) -> str:
    """'group' / 'p2p' / ''（没记过=不知道）。Redis 不可用 → ''。"""
    if not chat_id:
        return ""
    try:
        r = await _get_redis()
        v = await r.get(_KIND_KEY + chat_id)
        return (v.decode() if isinstance(v, (bytes, bytearray)) else str(v)) if v else ""
    except Exception:  # noqa: BLE001
        return ""
