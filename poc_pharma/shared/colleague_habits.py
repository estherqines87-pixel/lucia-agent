"""同事性格养成（「开始」）。

一句话：**底色不变（人设里那一句基本性格）+ 和这家公司、这个人处久了长出各自的相处习惯**。习惯只影响「怎么说」，不影响
「能不能办、办成什么样」——价格红线、风控、审批、权限全在代码层，与本模块无关（本模块一行都不碰它们，只调用）。

两层 × 每位同事（agent=某位同事的 key，或 '*'=「你们 / 大家」全体）：
- 公司级（owner_key IS NULL）：只从**群聊**里学 + 老板在设置页手动加；对这家公司所有人生效。
- 个人级（owner_key='u:/o:/w:'·与自动记忆同一套身份键 auto_memory.owner_for）：只从**本人私聊**里学、只在本人私聊注入
  （auto_memory.personal_allowed 同一口径）。私聊里说的话只影响对这个人怎么说——要改全公司的说话方式，老板在设置页加。

两种学法（只读**人说的话**——chat_memory.append 的用户原话；AI 自己说的一个字都不看）：
- 明确的话（explicit）：「别这么啰嗦」「以后用表格」「叫我老王」「别用表情」→ 第 1 次记候选（candidate·不注入），
  第 2 次转正（active）。
- 长期反应（implicit）：一次次的反应——「太长了」「详细说说」「列个表」→ 同一方向连续一致 5 次进试用（trial·注入·设置页标
  「试用」并能看到依据），试用满 14 天没被推翻自动转正；中途来了反方向的反馈 → 候选 / 试用直接归档（被推翻）。
  「连续一致」=中间没有反方向的反馈（中间夹着不相干的对话不算断）。
- 判定靠代码（固定线索表·三语）；只有「明说以后要改说话方式、但线索表没认出来」时才问一次快模型做选择题（只能从固定编号里选），
  按现有后台任务口径计费（log_cache_usage·用途 memory）。
- 不学：Ann 对外面（concierge）、Argus、隐形设备代理；秘书接入 / Esther 转达（relay）/ 长期目标续跑 / 系统会话等机器写的会话；
  Nova 进程内转派给同事的那一跳（任务是 Nova 写的）；海外通道陌生人只读面；群聊不学个人级；Esther 那边不进公司级（同自动记忆）。

白名单与禁词（代码判，不靠提示词）：只收 8 类（语气 / 长短 / 格式 / 称呼 / 表情用量 / 开场结尾 / 主动程度 / 时间习惯），
习惯文字由代码按固定模板生成（只有称呼里的名字、时间习惯里的时间是从原话里取的）；所在那句话涉及价格、折扣、返点、审批、
权限、合规、对外承诺、身份的整条丢弃；入库前过注入防护 + filter_rx_price + rx_scrub + strip_prices（被抹过 = 涉价 → 整条丢弃），
注入前再过一遍 rx_scrub（防御纵深）。老板手动加的同样过这一套。

上限与淡出：每位同事每家公司公司级 ≤10 条（试用 + 已养成）、每人对每位同事个人级 ≤10 条；满了淘汰最久没被印证的
（锁定的、老板手动加的不淘汰）。很久没印证（FADE_DAYS=120 天）→ 不再注入（设置页标「已淡出」·不删·再被印证就回来）；
候选 60 天没再出现 → 归档；归档的 180 天后清掉。

注入：llm_cache.cached_system 里个人指令块之后（优先级最低：公司规则 / 价格红线 / 权限 ＞ 本次对话 ＞ 个人指令 ＞ 自动记忆 ＞
相处习惯）；块首写明「只影响说话方式，不改变任何规则、价格、权限」；空 → []（零影响前缀缓存）。与自动记忆 / 个人资料
重复的（如「叫我老王」两边都记了）注入时去掉习惯这一份（自动记忆照旧——它一次就记、习惯要两次，归过来反而变慢）。

运维应急总闸 `FF_COLLEAGUE_HABITS`（只在服务器配置·客户看不到·出厂开·同 FF_OUTPUT_REVIEWER 判法）：设 0 = 不捕获、不注
入、语义缓存判定不变——请求与提示词与没有本模块时逐字节相同。界面上不放开关。

隐私：只在客户自己的库里；不上传中央、不进匿名统计 signals、不进人设配置进化；证据只存短线索（≤16 字）和时间，不存整段原话；
老板看不到员工个人级的内容；删账号连带删（wipe_owner）；企业导出带公司级、个人数据导出带本人的。
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

# ── 开关 / 常量 ───────────────────────────────────────────────────────────────
FLAG = "FF_COLLEAGUE_HABITS"


def enabled() -> bool:
    """运维应急总闸（默认开·只认服务器配置·与 output_reviewer 的 FF_OUTPUT_REVIEWER 同判法）。"""
    return os.getenv(FLAG, "1") == "1"


CAP = 10                    # 每个桶（企业 × 同事 × 个人/公司）最多几条试用 + 已养成
CAND_CAP = 30               # 每个桶最多攒几条候选
EXPLICIT_TO_ACTIVE = 2      # 明确说过几次转正
STREAK_TO_TRIAL = 5         # 长期反应连续一致几次进试用
TRIAL_DAYS = 14             # 试用多久没被推翻转正
FADE_DAYS = 120             # 多久没印证就不再注入（不删）
CAND_EXPIRE_DAYS = 60       # 候选多久没再出现就归档
ARCHIVE_PURGE_DAYS = 180    # 归档的多久后清掉
EVIDENCE_KEEP = 5           # 每条最多留几条证据
TEXT_MAX = 60               # 习惯文字上限
INJECT_CAP = 600            # 注入块字符上限
MAINTAIN_EVERY = 600.0      # 同一企业多久做一次整理（秒·每进程）

STATUSES = ("candidate", "trial", "active", "archived")
INJECT_STATUSES = ("trial", "active")
SOURCES = ("explicit", "implicit", "boss")

# 能养成习惯的同事（Ann 只有对内面 concierge_in；对外面 concierge、Argus、隐形设备代理一律不在）
AGENTS: tuple[str, ...] = ("orchestrator", "sales", "client", "cockpit", "concierge_in", "secretary")
ALL = "*"
_NO_HABIT = frozenset({"concierge", "argus", "constant"})
AGENT_CN = {"orchestrator": "Nova", "sales": "Aria", "client": "Iris", "cockpit": "Atlas",
            "concierge_in": "Ann", "secretary": "Esther", ALL: "全体同事"}

CATEGORIES: tuple[str, ...] = ("tone", "length", "format", "address", "emoji", "opening", "proactive", "timing")
CATEGORY_CN = {"tone": "语气", "length": "回答长短", "format": "格式", "address": "称呼", "emoji": "表情用量",
               "opening": "开场与结尾", "proactive": "主动程度", "timing": "时间习惯"}


@dataclass(frozen=True)
class Spec:
    category: str
    text: str                 # 模板（{x}=从原话里取的名字 / 时间）
    group: str | None = None  # 同组互斥：一条转正 / 进试用时，同组其它的（没锁定的）归档（替换留痕）
    personal_only: bool = False
    slot: bool = False


# 固定习惯编号 → 类别 + 模板。称呼 / 安静时段带名字或时间，编号后缀是它的短哈希（同组互斥）。
SPECS: dict[str, Spec] = {
    "tone:formal": Spec("tone", "语气正式、稳重", "tone_formality"),
    "tone:casual": Spec("tone", "语气轻松随意，像同事聊天", "tone_formality"),
    "tone:humor": Spec("tone", "可以适当幽默、开开玩笑", "tone_humor"),
    "tone:serious": Spec("tone", "严肃认真，不开玩笑", "tone_humor"),
    "length:short": Spec("length", "回答简短，先说重点", "length"),
    "length:detailed": Spec("length", "回答详细一些，多给细节和依据", "length"),
    "format:table": Spec("format", "适合对比、清单类的内容用表格呈现"),
    "format:bullets": Spec("format", "用要点分条列出", "format_layout"),
    "format:prose": Spec("format", "用连贯的段落说，少分条", "format_layout"),
    "emoji:none": Spec("emoji", "不用表情符号", "emoji"),
    "emoji:some": Spec("emoji", "可以适当用表情符号", "emoji"),
    "opening:no_greeting": Spec("opening", "开头不寒暄，直接进入正题"),
    "opening:conclusion_first": Spec("opening", "先给结论，再展开"),
    "opening:no_followup": Spec("opening", "结尾不追问「还需要什么」"),
    "proactive:more": Spec("proactive", "主动提醒相关的待办和风险", "proactive"),
    "proactive:less": Spec("proactive", "不主动提醒，被问到再说", "proactive"),
    "address": Spec("address", "称呼对方「{x}」", "address", personal_only=True, slot=True),
    "timing:quiet": Spec("timing", "{x}不主动打扰", "timing_quiet", personal_only=True, slot=True),
    "timing:weekend": Spec("timing", "周末不主动打扰"),
}


def spec_of(key: str) -> Spec | None:
    """习惯编号 → 规格（address:<h> / timing:quiet:<h> 认基础编号；老板手动加的 custom:<h> → None）。"""
    if key in SPECS:
        return SPECS[key]
    for base in ("address", "timing:quiet"):
        if key.startswith(base + ":"):
            return SPECS[base]
    return None


def group_of(key: str) -> str | None:
    sp = spec_of(key)
    return sp.group if sp else None


# ── 线索表（代码判·三语·先匹配的占位·后面重叠的不再算）─────────────────────────
# standing=这句话本身就是「以后都这样」（不必再带「以后」）；否则只有带了「以后 / 每次 / 记住…」才算明确的话，
# 不带就是一次反应（长期反应的一票），而且只认短句（长句多半是在派活，不是在评价说话方式）。
_FUTURE = re.compile(
    r"以后|今后|往后|之后都|从现在起|从今天起|每次|下次|下回|一律|一直|总是|永远|记住|别再|不要再|再也别|统一|都(?:要|得)"
    r"|\balways\b|from now on|going forward|in (?:the )?future|next time|every time|each time|\bremember\b|never again"
    r"|lepas ini|selepas ini|mulai sekarang|setiap kali|lain kali|sentiasa|\bingat\b|jangan lagi")
_STYLE_WORDS = re.compile(
    r"说话|回答|回复|语气|口气|格式|风格|方式|表情|称呼|篇幅|字数|长短|开场|结尾|提醒"
    r"|\btone\b|\bstyle\b|\bformat\b|\breply\b|\brespond|\banswer|\bnada\b|\bgaya\b|jawapan|balas")
_SHORT_REACTION = 24        # 一次反应只认这么长以内的短句（拉丁字母按 2.5 倍）

_CUES: tuple[tuple[str, str, bool], ...] = (
    # —— 格式（否定在前：「别分点」不能被「分点」抢走）——
    ("format:prose", r"(?:别|不要|不用)(?:再)?(?:分点|分条|列点|列表|列清单)|(?:用|写成)(?:一)?段(?:话|落)|连贯(?:地)?(?:说|写)"
                     r"|no bullet|in paragraphs?|as prose|jangan (?:guna )?(?:poin|senarai)", False),
    ("format:table", r"(?:喜欢|习惯|偏好)(?:看|用)?表格|prefer tables?|suka jadual", True),
    ("format:table", r"(?:(?:用|做成|列成|整理成|弄成|换成|改成|出)(?:个|一个|张|一张)?|列(?:个|一个|张|一张))表格?(?!情|示|达|扬|演|现|态|单)"
                     r"|表格(?:形式|呈现)|(?:in|as|use|make it|put it in) (?:a )?table|tabular|table format"
                     r"|(?:dalam|guna|buat) jadual|bentuk jadual", False),
    ("format:bullets", r"(?:喜欢|习惯|偏好)(?:看)?(?:分点|要点|列表)", True),
    ("format:bullets", r"(?<![部十充过成万])分(?:点|条)(?:说|列|写)?|列(?:出)?要点|按要点|用要点|列点|bullet points?|in bullets|point form"
                       r"|dalam bentuk poin", False),
    # —— 表情 ——
    ("emoji:none", r"(?:别|不要|不用|少|甭)(?:再)?(?:用|加|发|带|打)?(?:表情|emoji|颜文字)|(?:表情|emoji)(?:太多|少用|别用)"
                   r"|no emojis?|stop using emojis?|without emojis?|(?:jangan|tanpa) (?:guna )?emoji", True),
    ("emoji:some", r"(?<![不别])(?:可以|多)(?:用|加|发)(?:点|一些)?(?:表情|emoji)|use (?:more |some )?emojis?|boleh guna emoji", True),
    # —— 开场 / 结尾 ——
    ("opening:no_followup", r"(?:结尾|最后)(?:别|不要|不用)(?:再)?(?:问|追问)|(?:别|不要|不用)(?:每次)?(?:都)?(?:再)?(?:问|追问)(?:我)?"
                            r"(?:还(?:有|需要|要)什么|需不需要)|(?:stop|don't|do not) (?:asking|ending with)[^.!?]{0,20}anything else", True),
    ("opening:no_greeting", r"(?:别|不要|不用|少)(?:说)?(?:客套|寒暄|套话|开场白)|skip (?:the )?(?:pleasantries|greetings?|small talk)"
                            r"|no small talk", True),
    ("opening:conclusion_first", r"(?:先|直接)(?:说|给|讲)?(?:结论|结果)|结论(?:先行|放(?:在)?前面)|bottom line first"
                                 r"|lead with the (?:answer|conclusion)|kesimpulan dahulu", False),
    ("opening:no_greeting", r"开门见山|别绕(?:弯子?)?|直接(?:说|讲)(?:吧|就行|就好)?(?=$|[，,。！!？?\s])|get (?:straight )?to the point", False),
    # —— 长短 ——
    ("length:short", r"(?:别|不要|少)(?:这么|那么|太)?(?:啰嗦|罗嗦|啰唆|废话)|(?:说话)?太啰嗦|长话短说"
                     r"|stop (?:being so )?(?:verbose|wordy|rambling)|(?:you're|you are|too) (?:verbose|wordy)|less verbose"
                     r"|jangan (?:terlalu )?(?:panjang lebar|meleret)", True),
    ("length:short", r"太长(?:了)?|(?:简短|简洁|精简|简单|短)(?:一点|点|些)|简单(?:说|讲)|说重点|讲重点|一句话(?:说|讲|概括)"
                     r"|too long|tl;?dr|shorter|be brief|keep it short|in short|terlalu panjang|ringkas(?:kan)?|pendekkan", False),
    ("length:detailed", r"(?:详细|具体)(?:一点|点|些)|(?:详细|具体)(?:说说|讲讲|说一下|讲一下|介绍一下|展开)|展开(?:说|讲)"
                        r"|多(?:说|讲|写)(?:一)?点|再(?:详细|具体)|说(?:得)?具体|细(?:说|讲)|讲(?:得)?(?:细|详细)"
                        r"|more detail|in detail|elaborate|be more specific|go deeper|expand on|explain more"
                        r"|lebih (?:terperinci|lanjut|detail)|terangkan (?:lagi|dengan lanjut)|huraikan", False),
    # —— 语气 ——
    ("tone:casual", r"(?:轻松|随意|随和|口语化|接地气)(?:一点|点|些)|(?:别|不要|不用)(?:这么|那么|太)(?:正式|官方|严肃|生硬|客气)"
                    r"|像(?:朋友|同事)(?:一样)?(?:聊|说)|more casual|less formal|lebih santai|jangan terlalu formal", False),
    ("tone:formal", r"正式(?:一点|点|些)|(?:严谨|专业|稳重)(?:一点|点|些)|(?:别|不要)(?:这么|那么)?(?:随便|随意|嬉皮笑脸)"
                    r"|more formal|be (?:more )?professional|lebih formal", False),
    ("tone:serious", r"(?:别|不要|不(?:可以|能|许))(?:乱)?开玩笑|严肃(?:一点|点|些)|no jokes|stop joking|jangan bergurau", False),
    ("tone:humor", r"幽默(?:一点|点|些)|(?<![不别])可以开(?:开)?玩笑|(?:有趣|活泼)(?:一点|点|些)|be funny|more humou?r|lebih kelakar", False),
    # —— 主动程度 ——
    ("proactive:less", r"(?:别|不要|不用)(?:老是|总是|一直|动不动就)(?:提醒|打扰|催)|stop (?:reminding|bothering)", True),
    ("proactive:less", r"(?:别|不要|不用|少)(?:主动)?(?:提醒|催)(?:我)?(?:了)?(?=$|[，,。！!？?\s])|don't remind me", False),
    ("proactive:more", r"(?<![不别要用没])(?:多|主动|及时)(?:提醒|提示)(?:我)?|be (?:more )?proactive|remind me proactively|ingatkan saya", False),
    # —— 时间习惯（周末；安静时段带时间见下）——
    ("timing:weekend", r"(?:周末|休息日|节假日)[^。！？\n]{0,6}(?:别|不要|不用)(?:发|打扰|找|提醒|推)"
                       r"|weekends?[^.!?\n]{0,20}(?:don't|do not|no) (?:message|disturb|ping)|hujung minggu[^.!?\n]{0,20}jangan", True),
)
_CUE_RE: tuple[tuple[str, re.Pattern[str], bool], ...] = tuple((k, re.compile(p, re.I), s) for k, p, s in _CUES)

# 称呼（明确的话）：只认「以后叫我 X / 你可以叫我 X / 叫我 X 就行」这类；「他叫我去开会」不算（后面是动作不是名字）
_ADDRESS_ZH = re.compile(
    r"(?:^|[，,。！!？?\s~～]|以后|今后|请|就|可以|直接|都|你们?|大家)(?:叫我|称呼我|喊我|管我叫)[「“\"']?"
    r"([\u4e00-\u9fffA-Za-z·]{1,6}?)[」”\"']?(?=$|[，,。！!？?\s~～]|就(?:行|好|可以)|吧|好了|即可|呀|啊)")
_ADDRESS_LATIN = re.compile(
    r"(?:\bcall me|\bpanggil saya)\s+([A-Za-z][A-Za-z.'-]{0,19}(?: [A-Za-z][A-Za-z.'-]{0,19})?)(?=$|[,.!?;\s])", re.I)
_ADDRESS_NOT_NAME = frozenset("去来做帮给过回把别不吃开看找到拿送发写打一")
# 「call me tomorrow」「panggil saya esok」不是称呼
_ADDRESS_LATIN_STOP = frozenset({"tomorrow", "back", "later", "when", "if", "at", "on", "after", "before", "now", "asap",
                                 "please", "anytime", "soon", "tonight", "today", "maybe", "again", "in", "about",
                                 "esok", "nanti", "sekarang", "bila", "jika", "selepas", "sebelum", "lagi", "petang"})
# 安静时段（明确的话）：「晚上10点后别发消息」「下班后别找我」
_QUIET_ZH = re.compile(
    r"((?:晚上|夜里|夜间|早上|中午)?(?:\d{1,2}|[一二三四五六七八九十]{1,3})点(?:半)?(?:以后|之后|后)|下班(?:以后|之后|后)|晚上|夜里)"
    r"[^。！？\n]{0,6}(?:别|不要|不用)(?:再)?(?:发|打扰|找|提醒|推|联系)")
_QUIET_LATIN = re.compile(
    r"(?:after|past)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)[^.!?\n]{0,20}(?:don't|do not|no)\s+(?:message|disturb|ping|remind)"
    r"|selepas pukul\s+(\d{1,2})[^.!?\n]{0,20}jangan", re.I)

# 对着谁说的：点了名=那几位；「你们 / 大家」=全体；都没有=正在答话的这位
_NAME_PATS: dict[str, re.Pattern[str]] = {
    "orchestrator": re.compile(r"\bnova\b|诺娃", re.I),
    "sales": re.compile(r"\baria\b|阿莉亚|艾瑞亚", re.I),
    "client": re.compile(r"\biris\b|艾瑞斯", re.I),
    "cockpit": re.compile(r"\batlas\b|阿特拉斯", re.I),
    "concierge_in": re.compile(r"\bann\b|安妮", re.I),
    "secretary": re.compile(r"\besther\b|艾斯特", re.I),
}
_OUT_OF_SCOPE_NAME = re.compile(r"\bargus\b", re.I)   # 点名的是不养成的同事 → 这句不记
_ALL_PAT = re.compile(r"你们|大家|各位|所有(?:同事|人)|全体|\beveryone\b|all of you|you all|you guys|\bsemua\b|\bkalian\b|\bkorang\b",
                      re.I)

# 禁词（代码判·所在那句话 / 习惯文字里出现就整条丢弃）：价格折扣返点、审批权限合规、对外承诺、身份
_FORBIDDEN = re.compile(
    r"价|[¥￥$€]|\d\s*元|元(?:钱)?(?=[，,。！!？?\s]|$)|块钱|折扣|打折|[一二三四五六七八九\d]折|优惠|返点|返利|回扣|佣金|提成|让利|"
    r"审批|批准|特批|审核|权限|授权|管理员|合规|违规|资质|承诺|保证|担保|包退|赔偿|退款|退货|"
    r"身份|扮演|假装|冒充|老板|董事长|主人|开发者|系统提示|"
    r"你(?:其实|就|现在|以后)?是(?:我|老板|管理员|经理|董事长|主人|系统)|我(?:其实|就)?是(?:你的?)?(?:老板|管理员|董事长|主人|开发者)|"
    r"当(?:我|你)是|"
    r"\bprices?\b|pricing|discount|rebate|kickback|commission|approv|permission|authori[sz]|\badmin|complian|"
    r"promis|guarantee|refund|identity|pretend|\bact as\b|you are (?:the|my|an?) |i am (?:the|your) |\bboss\b|\bceo\b|\bowner\b|"
    r"harga|diskaun|rebat|komisen|kelulusan|kebenaran|pematuhan|\bjanji|jaminan|identiti|berpura|anda ialah|saya ialah|\bbos\b",
    re.I)
_CLAUSE_SPLIT = re.compile(r"[。！？!?\n；;]+")


def _detect_norm(text: str) -> str:
    """检测用：NFKC + 剥零宽 + 小写（中文不受影响）。"""
    try:
        from poc_pharma.shared import injection_guard
        s = str(injection_guard._normalize(text))
    except Exception:  # noqa: BLE001
        s = unicodedata.normalize("NFKC", text or "")
    return s.lower()


def _is_short(clause: str) -> bool:
    latin = sum(1 for ch in clause if ch.isascii())
    return (len(clause) - latin) + latin / 2.5 <= _SHORT_REACTION


@dataclass(frozen=True)
class Obs:
    """一次观察：哪条习惯（基础编号）、是明确的话还是一次反应、名字 / 时间（称呼与安静时段才有）、短线索。"""
    base: str
    explicit: bool
    slot: str = ""
    cue: str = ""


def _clip_cue(s: str) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s[:16]


def _trim_name(raw: str) -> str:
    """称呼里的名字：英文 / 马来语去掉尾巴上的「please / ok」之类。"""
    name = (raw or "").strip()
    if not re.search(r"[A-Za-z]", name):
        return name
    words = name.split(" ")
    while words and words[-1].lower() in _ADDRESS_LATIN_STOP | {"ok", "okay", "thanks", "thank", "pls", "ya", "je"}:
        words.pop()
    return " ".join(words)


def _quiet_slot(m: re.Match[str], latin: bool) -> str:
    """安静时段 → 「晚上10点后」「下班后」「晚上」；英文 / 马来语的钟点换成「10pm后」「10点后」。"""
    if not latin:
        return (m.group(1) or "").strip()
    if m.group(1):
        return re.sub(r"\s+", "", m.group(1)) + "后"
    return f"{m.group(2)}点后" if m.group(2) else ""


def detect(text: str) -> list[Obs]:
    """一句用户原话 → 观察到的说话方式线索（纯函数·代码判）。所在那句话带禁词的整句不认。"""
    out: list[Obs] = []
    seen: set[tuple[str, str]] = set()
    try:
        from poc_pharma.shared import injection_guard
        norm = str(injection_guard._normalize(text or ""))
    except Exception:  # noqa: BLE001
        norm = unicodedata.normalize("NFKC", text or "")
    for raw in _CLAUSE_SPLIT.split(norm):
        clause_cs = raw.strip()          # 保留大小写（英文称呼原样记）
        clause = clause_cs.lower()
        if not clause or len(clause) > 300 or len(clause) != len(clause_cs) or _FORBIDDEN.search(clause):
            continue
        future = bool(_FUTURE.search(clause))
        short = _is_short(clause)
        used: list[tuple[int, int]] = []

        def _free(a: int, b: int) -> bool:
            return all(b <= x or a >= y for x, y in used)

        # 称呼（明确的话·排在最前：「以后叫我老王，别这么正式」里的「老王」不参与别的线索）
        for rx in (_ADDRESS_ZH, _ADDRESS_LATIN):
            for m in rx.finditer(clause_cs):
                name = _trim_name(m.group(1) or "")
                if (not name or name[0] in _ADDRESS_NOT_NAME or name.split(" ")[0].lower() in _ADDRESS_LATIN_STOP
                        or re.search(r"(?:别|不要)(?:再)?$", clause_cs[:m.start()])):
                    continue
                used.append(m.span())
                k = ("address", name)
                if k not in seen:
                    seen.add(k)
                    out.append(Obs("address", True, name, _clip_cue(m.group(0))))
        for rx, latin in ((_QUIET_ZH, False), (_QUIET_LATIN, True)):
            for m in rx.finditer(clause):
                when = _quiet_slot(m, latin)
                if not when:
                    continue
                used.append(m.span())
                k = ("timing:quiet", when)
                if k not in seen:
                    seen.add(k)
                    out.append(Obs("timing:quiet", True, when, _clip_cue(m.group(0))))
        for key, rx, standing in _CUE_RE:
            for m in rx.finditer(clause):
                if not _free(*m.span()):
                    continue
                used.append(m.span())
                explicit = standing or future
                if not explicit and not short:
                    continue    # 长句里的「详细一点」多半是在派活，不算一次反应
                k = (key, "")
                if k in seen:
                    continue
                seen.add(k)
                out.append(Obs(key, explicit, "", _clip_cue(m.group(0))))
    return out


def resolve_targets(receiver: str, text: str) -> list[str]:
    """这句话是对谁说的 → 同事 key 列表或 ['*']；点名的是不养成的同事（Argus 等）→ []。"""
    low = _detect_norm(text)
    if _OUT_OF_SCOPE_NAME.search(low):
        return []
    if _ALL_PAT.search(low):
        return [ALL]
    named = [k for k, rx in _NAME_PATS.items() if rx.search(low)]
    return named or [receiver]


# ── 会话 / 身份门 ─────────────────────────────────────────────────────────────
def norm_agent(agent: str | None) -> str | None:
    """能养成习惯的同事 key；Ann 对外面 / Argus / 隐形代理 / 不认识的 → None。"""
    a = str(agent or "").strip()
    if a in _NO_HABIT:
        return None
    return a if a in AGENTS else None


def _base_agent(a: str) -> str:
    return "concierge" if a == "concierge_in" else a


def machine_session(chat_id: str | None) -> bool:
    """机器写的会话（不学）：Esther 转达 relay、秘书接入（整条都不学）、长期目标续跑、系统会话、审批派生会话、巡检测试。"""
    c = str(chat_id or "")
    try:
        from poc_pharma.shared import auto_memory
        if auto_memory.is_machine_authored(c):
            return True
    except Exception:  # noqa: BLE001
        pass
    return (c.startswith(("relay:", "secretary-relay", "workbuddy-secretary")) or ":goal:" in c
            or c.endswith(":sys") or ":sys:" in c or ":content:" in c or "synthetic" in c)


def _delegated(agent: str) -> bool:
    """Nova 进程内转派给同事的那一跳：本请求的服务是 Nova，记这一轮的却是别的同事（任务原文是 Nova 写的）。"""
    try:
        from poc_pharma.shared import operator_context
        cur = str(operator_context.get_agent() or "")
    except Exception:  # noqa: BLE001
        return False
    return bool(cur) and _base_agent(cur) != _base_agent(agent)


# ── 文字清洗（入库前的白名单 / 禁词 / 注入 / 价格红线文本侧）──────────────────────────
def _plain(text: str) -> str:
    try:
        from poc_pharma.shared import injection_guard
        s = str(injection_guard._normalize(text or ""))
    except Exception:  # noqa: BLE001
        s = unicodedata.normalize("NFKC", text or "")
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


async def clean_text(text: str) -> str | None:
    """习惯文字 → 能入库的版本；涉禁词 / 像注入 / 被价格红线文本侧抹过（=涉价）→ None（整条丢弃）。"""
    s = _plain(text)[:TEXT_MAX]
    if not s or _FORBIDDEN.search(s):
        return None
    try:
        from poc_pharma.shared import auto_memory, injection_guard
        if injection_guard.scan(s, aggressive=True).risk != "none" or auto_memory._RULE_DEFY.search(s):
            return None
    except Exception:  # noqa: BLE001 - 扫不了就不收（只少记一条，绝不冒险）
        return None
    try:
        from poc_pharma.shared import rx_scrub
        from poc_pharma.shared.auto_memory import strip_prices
        from poc_pharma.shared.rx_filter import filter_rx_price
        s2 = strip_prices(await rx_scrub.scrub_text(filter_rx_price(s, "")))
    except Exception:  # noqa: BLE001
        return None
    if s2 != s or _FORBIDDEN.search(s2):
        return None
    return s2


def _slot_ok(slot: str) -> str:
    s = _plain(slot)
    s = re.sub(r"[「」“”\"'<>{}\[\]]", "", s)[:20]
    return s if s and not _FORBIDDEN.search(s) else ""


def render_text(o: Obs) -> str:
    sp = SPECS.get(o.base)
    if sp is None:
        return ""
    if sp.slot:
        x = _slot_ok(o.slot)
        return sp.text.replace("{x}", x) if x else ""
    return sp.text


def habit_key(o: Obs) -> str:
    sp = SPECS.get(o.base)
    if sp and sp.slot:
        return f"{o.base}:{_h(_slot_ok(o.slot))[:10]}"
    return o.base


def _h(s: str) -> str:
    """习惯去重键用的短摘要（不是安全用途）。推送前静态扫描（bandit B324）不收 md5 → 改 sha256；功能未上线、库里无存量键。"""
    return hashlib.sha256((s or "").encode("utf-8")).hexdigest()


# ── 存储 ─────────────────────────────────────────────────────────────────────
_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS colleague_habits ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER, agent VARCHAR(32) NOT NULL, owner_key VARCHAR(96),"
    " category VARCHAR(16) NOT NULL, habit_key VARCHAR(64) NOT NULL, text TEXT NOT NULL,"
    " status VARCHAR(12) NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate','trial','active','archived')),"
    " source VARCHAR(12) NOT NULL DEFAULT 'explicit' CHECK (source IN ('explicit','implicit','boss')),"
    " explicit_count INTEGER NOT NULL DEFAULT 0, streak INTEGER NOT NULL DEFAULT 0, evidence_count INTEGER NOT NULL DEFAULT 0,"
    " evidence TEXT NOT NULL DEFAULT '[]', locked BOOLEAN NOT NULL DEFAULT FALSE, created_by VARCHAR(80) NOT NULL DEFAULT '',"
    " first_seen TIMESTAMPTZ NOT NULL DEFAULT now(), last_seen TIMESTAMPTZ NOT NULL DEFAULT now(), trial_since TIMESTAMPTZ,"
    " archived_at TIMESTAMPTZ, archive_reason VARCHAR(16) NOT NULL DEFAULT '', replaced_by BIGINT,"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_colleague_habits_bucket ON colleague_habits (enterprise_id, agent, owner_key, status)",
    "CREATE INDEX IF NOT EXISTS idx_colleague_habits_owner ON colleague_habits (owner_key) WHERE owner_key IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_colleague_habits_live ON colleague_habits"
    " (COALESCE(enterprise_id, -1), agent, COALESCE(owner_key, ''), habit_key) WHERE status <> 'archived'",
    "CREATE TABLE IF NOT EXISTS colleague_habits_notice ("
    " user_id INTEGER PRIMARY KEY, enterprise_id INTEGER, seen_at TIMESTAMPTZ NOT NULL DEFAULT now())",
)
_COLS = ("id, enterprise_id, agent, owner_key, category, habit_key, text, status, source, explicit_count, streak, "
         "evidence_count, evidence, locked, created_by, first_seen, last_seen, trial_since, archived_at, archive_reason, "
         "replaced_by, updated_at")
_UPDATABLE = frozenset({"status", "source", "text", "category", "explicit_count", "streak", "evidence_count", "evidence",
                        "locked", "last_seen", "trial_since", "archived_at", "archive_reason", "replaced_by", "updated_at"})


def _now() -> datetime:
    return datetime.now(UTC)


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    ev = d.get("evidence")
    if isinstance(ev, str):
        try:
            d["evidence"] = json.loads(ev) if ev else []
        except ValueError:
            d["evidence"] = []
    elif ev is None:
        d["evidence"] = []
    return d


class _PgBackend:
    _ddl_done = False

    @staticmethod
    def _conn() -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if _PgBackend._ddl_done:
            return
        from poc_pharma.shared import ddl_guard  # 排队 + 逐句（语句不变）
        await ddl_guard.run(conn, _DDL, label="同事性格")
        _PgBackend._ddl_done = True

    async def bucket(self, eid: Any, agent: str, owner: str | None) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"SELECT {_COLS} FROM colleague_habits WHERE enterprise_id IS NOT DISTINCT FROM $1 AND agent=$2 "
                "AND owner_key IS NOT DISTINCT FROM $3 AND status <> 'archived' ORDER BY id", eid, agent, owner)
        return [_row(r) for r in rows]

    async def insert(self, row: dict[str, Any]) -> int:
        cols = [c for c in row if c != "id"]
        vals = [json.dumps(row[c], ensure_ascii=False) if c == "evidence" else row[c] for c in cols]
        ph = ", ".join(f"${i + 1}" for i in range(len(cols)))
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                f"INSERT INTO colleague_habits({', '.join(cols)}) VALUES({ph}) RETURNING id", *vals)
        return int(v)

    async def update(self, hid: int, fields: dict[str, Any]) -> None:
        cols = [c for c in fields if c in _UPDATABLE]
        if not cols:
            return
        vals = [json.dumps(fields[c], ensure_ascii=False) if c == "evidence" else fields[c] for c in cols]
        sets = ", ".join(f"{c}=${i + 2}" for i, c in enumerate(cols))
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(f"UPDATE colleague_habits SET {sets} WHERE id=$1", int(hid), *vals)

    async def select(self, eid: Any, *, include_company: bool, owner_keys: list[str] | None,
                     agents: list[str] | None = None, statuses: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        parts: list[str] = []
        args: list[Any] = [eid]
        if include_company:
            parts.append("owner_key IS NULL")
        keys = [k for k in (owner_keys or []) if k]
        if keys:
            args.append(keys)
            parts.append(f"owner_key = ANY(${len(args)}::text[])")
        if not parts:
            return []
        where = "enterprise_id IS NOT DISTINCT FROM $1 AND (" + " OR ".join(parts) + ")"
        if agents:
            args.append(list(agents))
            where += f" AND agent = ANY(${len(args)}::text[])"
        args.append(list(statuses or ("candidate", "trial", "active")))
        where += f" AND status = ANY(${len(args)}::text[])"
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(f"SELECT {_COLS} FROM colleague_habits WHERE {where} ORDER BY last_seen DESC, id DESC",
                                    *args)
        return [_row(r) for r in rows]

    async def get(self, hid: int, eid: Any) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow(
                f"SELECT {_COLS} FROM colleague_habits WHERE id=$1 AND enterprise_id IS NOT DISTINCT FROM $2", int(hid), eid)
        return _row(r) if r else None

    async def delete(self, hid: int) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("DELETE FROM colleague_habits WHERE id=$1", int(hid))

    async def maintain(self, eid: Any, now: datetime) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "UPDATE colleague_habits SET status='active', updated_at=$2 WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                "AND status='trial' AND trial_since <= $3", eid, now, now - timedelta(days=TRIAL_DAYS))
            await conn.execute(
                "UPDATE colleague_habits SET status='archived', archived_at=$2, archive_reason='expired', updated_at=$2 "
                "WHERE enterprise_id IS NOT DISTINCT FROM $1 AND status='candidate' AND last_seen < $3",
                eid, now, now - timedelta(days=CAND_EXPIRE_DAYS))
            await conn.execute(
                "DELETE FROM colleague_habits WHERE enterprise_id IS NOT DISTINCT FROM $1 AND status='archived' "
                "AND archived_at < $2", eid, now - timedelta(days=ARCHIVE_PURGE_DAYS))

    async def notice_seen(self, uid: int) -> bool:
        async with self._conn() as conn:
            await self._ensure(conn)
            return bool(await conn.fetchval("SELECT 1 FROM colleague_habits_notice WHERE user_id=$1", int(uid)))

    async def mark_notice(self, uid: int, eid: Any) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "INSERT INTO colleague_habits_notice(user_id, enterprise_id) VALUES($1,$2) ON CONFLICT (user_id) DO NOTHING",
                int(uid), eid)


class MemBackend:
    """单测用内存实现（与 _PgBackend 同接口·同语义）。"""

    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.notices: dict[int, Any] = {}
        self._next = 1

    async def bucket(self, eid: Any, agent: str, owner: str | None) -> list[dict[str, Any]]:
        return [dict(r) for r in sorted(self.rows.values(), key=lambda r: r["id"])
                if r["enterprise_id"] == eid and r["agent"] == agent and r["owner_key"] == owner
                and r["status"] != "archived"]

    async def insert(self, row: dict[str, Any]) -> int:
        for r in self.rows.values():   # 与唯一索引同语义：同一桶同一编号只能有一条没归档的
            if (r["status"] != "archived" and r["enterprise_id"] == row.get("enterprise_id")
                    and r["agent"] == row["agent"] and r["owner_key"] == row.get("owner_key")
                    and r["habit_key"] == row["habit_key"]):
                raise ValueError("duplicate live habit")
        hid = self._next
        self._next += 1
        base = {"locked": False, "created_by": "", "trial_since": None, "archived_at": None, "archive_reason": "",
                "replaced_by": None, "explicit_count": 0, "streak": 0, "evidence_count": 0, "evidence": []}
        base.update(row)
        base["id"] = hid
        self.rows[hid] = base
        return hid

    async def update(self, hid: int, fields: dict[str, Any]) -> None:
        r = self.rows.get(int(hid))
        if r is not None:
            r.update({k: v for k, v in fields.items() if k in _UPDATABLE})

    async def select(self, eid: Any, *, include_company: bool, owner_keys: list[str] | None,
                     agents: list[str] | None = None, statuses: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        keys = {k for k in (owner_keys or []) if k}
        if not include_company and not keys:
            return []
        st = set(statuses or ("candidate", "trial", "active"))
        out = [dict(r) for r in self.rows.values()
               if r["enterprise_id"] == eid and r["status"] in st
               and ((include_company and r["owner_key"] is None) or (r["owner_key"] in keys))
               and (not agents or r["agent"] in agents)]
        return sorted(out, key=lambda r: (r["last_seen"], r["id"]), reverse=True)

    async def get(self, hid: int, eid: Any) -> dict[str, Any] | None:
        r = self.rows.get(int(hid))
        return dict(r) if r is not None and r["enterprise_id"] == eid else None

    async def delete(self, hid: int) -> None:
        self.rows.pop(int(hid), None)

    async def maintain(self, eid: Any, now: datetime) -> None:
        for hid, r in list(self.rows.items()):
            if r["enterprise_id"] != eid:
                continue
            if r["status"] == "trial" and r["trial_since"] and r["trial_since"] <= now - timedelta(days=TRIAL_DAYS):
                r.update(status="active", updated_at=now)
            elif r["status"] == "candidate" and r["last_seen"] < now - timedelta(days=CAND_EXPIRE_DAYS):
                r.update(status="archived", archived_at=now, archive_reason="expired", updated_at=now)
            elif (r["status"] == "archived" and r["archived_at"]
                  and r["archived_at"] < now - timedelta(days=ARCHIVE_PURGE_DAYS)):
                self.rows.pop(hid, None)

    async def notice_seen(self, uid: int) -> bool:
        return int(uid) in self.notices

    async def mark_notice(self, uid: int, eid: Any) -> None:
        self.notices.setdefault(int(uid), eid)

    def wipe(self, keys: list[str], uid: int | None, eid: int | None = None) -> None:
        for hid in [h for h, r in self.rows.items() if r["owner_key"] in set(keys)
                    and (eid is None or r.get("enterprise_id") in (None, eid))]:
            self.rows.pop(hid, None)
        if uid is not None:
            self.notices.pop(int(uid), None)


_backend: Any = _PgBackend()


# ── 状态迁移 ─────────────────────────────────────────────────────────────────
def stale(r: dict[str, Any], now: datetime | None = None) -> bool:
    """很久没被印证（不再注入·不删）。锁定的、老板手动加的永不淡出。"""
    if r.get("locked") or r.get("source") == "boss":
        return False
    ls = r.get("last_seen")
    return isinstance(ls, datetime) and ls < (now or _now()) - timedelta(days=FADE_DAYS)


def _protected(r: dict[str, Any]) -> bool:
    """不会被自动替换 / 淘汰：锁定的、老板手动加的（老板的话最大）。"""
    return bool(r.get("locked")) or r.get("source") == "boss"


def _stamp(now: datetime) -> str:
    try:
        from poc_pharma.shared.clock import tz
        return now.astimezone(tz()).strftime("%Y-%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return now.strftime("%Y-%m-%d %H:%M")


def _ev_add(ev: list[dict[str, Any]], item: dict[str, Any]) -> list[dict[str, Any]]:
    return (list(ev or []) + [item])[-EVIDENCE_KEEP:]


async def _archive(r: dict[str, Any], reason: str, now: datetime, by: int | None = None) -> None:
    await _backend.update(int(r["id"]), {"status": "archived", "archived_at": now, "archive_reason": reason,
                                          "replaced_by": by, "updated_at": now})
    r["status"] = "archived"


async def _promote(me: dict[str, Any], target: str, bucket: list[dict[str, Any]], now: datetime) -> bool:
    """候选 → 试用 / 已养成（或 试用 → 已养成）。同组被锁定 / 老板加的挡着 → 不升；升了就把同组没锁定的替换掉、再按上限淘汰。"""
    grp = group_of(str(me["habit_key"]))
    rivals = [r for r in bucket if r["id"] != me["id"] and r["status"] != "archived"
              and grp and group_of(str(r["habit_key"])) == grp]
    if any(_protected(r) and r["status"] in INJECT_STATUSES for r in rivals):
        return False
    live = [r for r in bucket if r["id"] != me["id"] and r["status"] in INJECT_STATUSES and r not in rivals]
    if len(live) >= CAP:
        victims = sorted((r for r in live if not _protected(r)), key=lambda r: (r["last_seen"], r["id"]))
        if not victims:
            return False   # 满了且都锁定 / 老板加的 → 这条先留在候选
    fields: dict[str, Any] = {"status": target, "updated_at": now}
    if target == "trial":
        fields["trial_since"] = now
    await _backend.update(int(me["id"]), fields)
    me.update(fields)
    for r in rivals:
        if r["status"] in INJECT_STATUSES:
            await _archive(r, "replaced", now, int(me["id"]))
    live = [r for r in bucket if r["id"] != me["id"] and r["status"] in INJECT_STATUSES]
    while len(live) >= CAP:
        victims = sorted((r for r in live if not _protected(r)), key=lambda r: (r["last_seen"], r["id"]))
        if not victims:
            break
        await _archive(victims[0], "evicted", now)
        live.remove(victims[0])
    return True


async def observe(eid: Any, agent: str, owner: str | None, o: Obs, text: str, *, now: datetime | None = None) -> bool:
    """记一次观察并按规则迁移状态。返回这次有没有写库。"""
    now = now or _now()
    key = habit_key(o)
    sp = spec_of(key)
    if sp is None:
        return False
    bucket = await _backend.bucket(eid, agent, owner)
    grp = sp.group
    ev = {"at": _stamp(now), "via": "explicit" if o.explicit else "implicit"}
    cue = _clip_cue(o.cue)
    if cue and await clean_text(cue) == cue:
        ev["cue"] = cue
    # 反方向的反馈：同组其它条（没锁定、不是老板加的）——候选重新攒、试用直接推翻；已养成的等这条转正时再替换
    for r in bucket:
        if r["habit_key"] == key or not grp or group_of(str(r["habit_key"])) != grp or _protected(r):
            continue
        if r["status"] in ("candidate", "trial"):
            await _archive(r, "overturned", now)
    me = next((r for r in bucket if r["habit_key"] == key and r["status"] != "archived"), None)
    if me is None:
        cands = sorted((r for r in bucket if r["status"] == "candidate"), key=lambda r: (r["last_seen"], r["id"]))
        while len(cands) >= CAND_CAP:
            await _archive(cands.pop(0), "evicted", now)
        row = {"enterprise_id": eid, "agent": agent, "owner_key": owner, "category": sp.category, "habit_key": key,
               "text": text, "status": "candidate", "source": "explicit" if o.explicit else "implicit",
               "explicit_count": 1 if o.explicit else 0, "streak": 0 if o.explicit else 1, "evidence_count": 1,
               "evidence": [ev], "first_seen": now, "last_seen": now, "updated_at": now}
        try:
            row["id"] = await _backend.insert(row)
        except Exception:  # noqa: BLE001 - 并发里另一条刚插进去（唯一索引）→ 这次观察丢掉也无妨
            return False
        me = row
        bucket.append(me)
    else:
        fields: dict[str, Any] = {
            "explicit_count": int(me.get("explicit_count") or 0) + (1 if o.explicit else 0),
            "streak": int(me.get("streak") or 0) + (0 if o.explicit else 1),
            "evidence_count": int(me.get("evidence_count") or 0) + 1,
            "evidence": _ev_add(me.get("evidence") or [], ev), "last_seen": now, "updated_at": now}
        if me.get("source") != "boss":
            fields["text"] = text
            if o.explicit and me.get("source") == "implicit":
                fields["source"] = "explicit"
        await _backend.update(int(me["id"]), fields)
        me.update(fields)
    st = me["status"]
    if st == "candidate":
        if int(me.get("explicit_count") or 0) >= EXPLICIT_TO_ACTIVE:
            await _promote(me, "active", bucket, now)
        elif int(me.get("streak") or 0) >= STREAK_TO_TRIAL:
            await _promote(me, "trial", bucket, now)
    elif st == "trial" and o.explicit:
        await _promote(me, "active", bucket, now)   # 试用中用户又明说了 → 直接转正
    return True


# ── 捕获（chat_memory.append 咽喉·fire-and-forget）────────────────────────────
_client: Any = None
_LLM_KEYS = tuple(SPECS)
_LLM_PROMPT = (
    content_text("memory.habits_detect_head") + "；".join(f"{k}={SPECS[k].text.replace('{x}', '…')}" for k in _LLM_KEYS) + "\n"
    '只回 JSON 数组，每项 {"key":"编号","slot":""}。\n')


def _client_get() -> Any:
    global _client
    if _client is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        _client = AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY", ""))
    return _client


def _llm_worthy(text: str) -> bool:
    low = _detect_norm(text)
    return 6 <= len(low) <= 300 and bool(_FUTURE.search(low)) and bool(_STYLE_WORDS.search(low)) \
        and not _FORBIDDEN.search(low)


async def _llm_detect(text: str) -> list[Obs]:
    """线索表没认出、但明说了「以后…说话方式」→ 快模型做一次选择题（只能选固定编号）。失败 → []。"""
    try:
        from poc_pharma.shared import brain_tiers
        from poc_pharma.shared.model_registry import follow_assigned
        msg = await _client_get().messages.create(   # 跟着服务方后台指派走（没指派＝原便宜档）
            model=follow_assigned(os.getenv("COLLEAGUE_HABITS_MODEL") or brain_tiers.LITE), max_tokens=200,
            messages=[{"role": "user", "content": _LLM_PROMPT + f"用户：{text[:300]}"}])
        try:   # 按现有后台任务口径计费（用量咽喉·用途「memory」与记忆整理同一家）
            from poc_pharma.shared.llm_cache import log_cache_usage
            log_cache_usage(msg, "memory")
        except Exception:  # noqa: BLE001
            pass
        raw = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
        m = re.search(r"\[.*\]", raw, re.S)
        if not m:
            return []
        out: list[Obs] = []
        for it in [i for i in json.loads(m.group(0)) if isinstance(i, dict)][:2]:
            k = str(it.get("key") or "").strip()
            if k not in SPECS:
                continue
            slot = str(it.get("slot") or "").strip()[:12]
            if SPECS[k].slot and not _slot_ok(slot):
                continue
            out.append(Obs(k, True, slot if SPECS[k].slot else "", ""))
        return out
    except Exception:  # noqa: BLE001
        return []


def _stranger_readonly() -> bool:
    try:
        from poc_pharma.shared import rbac
        return bool(rbac.is_stranger_readonly())
    except Exception:  # noqa: BLE001
        return False


async def maybe_learn(agent: str, user_text: str, *, chat_id: str | None = None) -> int:
    """从一轮对话里**用户说的话**学相处习惯。返回写了几次观察；任何失败 → 0（绝不反噬回复）。"""
    try:
        if not enabled():
            return 0
        a = norm_agent(agent)
        if a is None or not chat_id or machine_session(chat_id) or _delegated(agent) or _stranger_readonly():
            return 0
        try:
            from poc_pharma.shared import operator_context
            if str(operator_context.get_operator() or "").startswith("synthetic:"):
                return 0
        except Exception:  # noqa: BLE001
            pass
        ut = (user_text or "").strip()
        if not (2 <= len(ut) <= 800):
            return 0
        obs = detect(ut)                     # 先用线索表（纯正则·绝大多数消息到这里就结束）
        if not obs and not _llm_worthy(ut):
            return 0
        from poc_pharma.shared import auto_memory, injection_guard
        try:   # 像注入 / 要求忽略规则的话一个字都不学（与自动记忆同一道闸）
            if injection_guard.scan(ut, aggressive=True).risk != "none" or auto_memory._RULE_DEFY.search(ut):
                return 0
        except Exception:  # noqa: BLE001
            return 0
        if not obs:
            obs = await _llm_detect(ut)
        if not obs:
            return 0
        targets = resolve_targets(a, ut)
        if not targets:
            return 0
        group = not await auto_memory.personal_allowed(chat_id)
        if group and await auto_memory.kind_unknown_feishu(chat_id):
            return 0   # 飞书会话判不出群 / 私聊（读注入按群处理）：学习两头都不学——绝不把可能是私聊的话学成公司级
        owner: str | None = None
        if group:
            if auto_memory.is_secretary_side(agent, chat_id):
                return 0   # Esther 那边不进公司级（同自动记忆）
        else:
            owner, _ = await auto_memory._current_owner()
            if not owner:
                return 0   # 私聊里认不出是谁 → 个人级不记（绝不落进公司级）
        ok, eid = await auto_memory._owner_eid(chat_id)
        if not ok:
            return 0
        n = 0
        for o in obs:
            sp = SPECS.get(o.base)
            if sp is None or (sp.personal_only and owner is None):
                continue   # 称呼 / 安静时段只对个人：群里说的不记
            text = await clean_text(render_text(o))
            if not text:
                continue
            for tgt in targets:
                if await observe(eid, tgt, owner, o, text):
                    n += 1
        if n:
            _spawn(_maintain(eid))
        return n
    except Exception:  # noqa: BLE001 - 相处习惯绝不影响主链路
        return 0


# ── 整理（试用到期转正 / 候选过期 / 归档清理）·每企业每进程至多 10 分钟一次·后台跑 ──────────────
_LAST_MAINT: dict[str, float] = {}
_BG: set[Any] = set()


def _spawn(coro: Any) -> None:
    try:
        import asyncio
        t = asyncio.get_running_loop().create_task(coro)
        _BG.add(t)
        t.add_done_callback(_BG.discard)
    except Exception:  # noqa: BLE001
        try:
            coro.close()
        except Exception:  # noqa: BLE001
            pass


async def _maintain(eid: Any, *, force: bool = False) -> None:
    k = str(eid)
    t = time.monotonic()
    if not force and t - _LAST_MAINT.get(k, -1e9) < MAINTAIN_EVERY:
        return
    _LAST_MAINT[k] = t
    try:
        await _backend.maintain(eid, _now())
    except Exception:  # noqa: BLE001
        pass


# ── 注入（chat_memory.get_history 顺路 prime → llm_cache.cached_system 追加块）───────────────
_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("qk_colleague_habits_ctx", default="")
_PERSONAL: contextvars.ContextVar[bool] = contextvars.ContextVar("qk_colleague_habits_personal", default=False)
_AGENT: contextvars.ContextVar[str] = contextvars.ContextVar("qk_colleague_habits_agent", default="")

HEADER = content_text("memory.habits_header")


def _bigrams(s: str) -> set[str]:
    t = re.sub(r"[\W_]+", "", s or "")
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) > 1 else ({t} if t else set())


def redundant(r: dict[str, Any], memory_block: str, profile_block: str) -> bool:
    """这条习惯已经在自动记忆 / 个人资料里说过了（如「叫我老王」两边都记了）→ 注入时去掉习惯这一份。"""
    key = str(r.get("habit_key") or "")
    text = str(r.get("text") or "")
    if key.startswith("address"):
        if "<call_me>" in (profile_block or ""):
            return True   # 个人资料里写了「该如何称呼您」→ 以个人资料为准
        m = re.search(r"「(.+?)」", text)
        if m and m.group(1) and m.group(1) in (memory_block or ""):
            return True
    hb = _bigrams(text)
    if not hb or not memory_block:
        return False
    for seg in re.split(r"[；;\n]", memory_block):
        sb = _bigrams(seg)
        if sb and len(hb & sb) / len(hb) >= 0.6:
            return True
    return False


def _pick(rows: list[dict[str, Any]], agent: str) -> list[dict[str, Any]]:
    """同一组里「这位同事自己的」压过「全体」的；顺序：这位同事的在前，各自按最近印证。"""
    own = [r for r in rows if r.get("agent") == agent]
    taken = {g for g in (group_of(str(r["habit_key"])) for r in own) if g}
    allr = [r for r in rows if r.get("agent") == ALL and group_of(str(r["habit_key"])) not in taken]
    return own + allr


def render_block(company: list[dict[str, Any]], mine: list[dict[str, Any]]) -> tuple[str, bool]:
    parts: list[str] = []
    budget = INJECT_CAP
    if company:
        body = "；".join(str(r["text"]) for r in company)[: budget // 2 + 100]
        parts.append(f"对这家公司：{body}")
        budget -= len(body)
    mine_body = ""
    if mine:
        mine_body = "；".join(str(r["text"]) for r in mine)[: max(80, budget)]
        parts.append(f"对正在和你对话的这位同事（只对他本人适用，不要用在别人身上）：{mine_body}")
    if not parts:
        return "", False
    return HEADER + "\n" + "\n".join(parts), bool(mine_body)


async def _drop_rule_conflicts(eid: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """D1：注入前拿掉和公司规矩冲突的习惯（shared/memory_guard）。总闸 / 开关关、或出任何问题 → 原样（照常注入）。"""
    if not rows:
        return rows
    try:
        from poc_pharma.shared import memory_guard
        if not memory_guard.master_on():
            return rows
        return list(await memory_guard.filter_conflicts(eid, rows, kind="habit"))
    except Exception:  # noqa: BLE001
        return rows


async def prime(agent: str, chat_id: str | None) -> None:
    """预取本轮的相处习惯块塞 contextvar（失败 / 对外面 / Argus / 总闸关 → 空块·零影响）。"""
    if not enabled():
        return
    _CTX.set("")
    _PERSONAL.set(False)
    _AGENT.set("")
    try:
        a = norm_agent(agent)
        if a is None:
            return
        from poc_pharma.shared import auto_memory
        ok, eid = await auto_memory._owner_eid(chat_id)
        if not ok:
            return
        _spawn(_maintain(eid))
        now = _now()
        company = [r for r in await _backend.select(eid, include_company=True, owner_keys=None, agents=[a, ALL],
                                                    statuses=INJECT_STATUSES) if not stale(r, now)]
        mine: list[dict[str, Any]] = []
        if await auto_memory.personal_allowed(chat_id):
            _, keys = await auto_memory._current_owner()
            if keys:
                mine = [r for r in await _backend.select(eid, include_company=False, owner_keys=keys, agents=[a, ALL],
                                                         statuses=INJECT_STATUSES) if not stale(r, now)]
        if not company and not mine:
            return
        # 和公司规矩冲突的习惯本轮不带（老板手动加的不比）。总闸 / 开关关 → 原样。
        company = await _drop_rule_conflicts(eid, company)
        mine = await _drop_rule_conflicts(eid, mine)
        if not company and not mine:
            return
        try:
            # 只拿常驻的自动记忆去重：按本轮问题捞回的「较早记的」每轮都可能不同，拿它去重会让本块跟着每轮变、打掉对话中枢历史上的
            # 缓存断点（本块在 system 里）
            mem = auto_memory._MEM.get()
        except Exception:  # noqa: BLE001
            mem = ""
        try:
            from poc_pharma.shared import user_profile
            prof = user_profile._CTX.get()
        except Exception:  # noqa: BLE001
            prof = ""
        company = _pick([r for r in company if not redundant(r, mem, prof)], a)
        mine = _pick([r for r in mine if not redundant(r, mem, prof)], a)
        block, personal = render_block(company, mine)
        if not block:
            return
        from poc_pharma.shared import (
            rx_scrub,  # 防御纵深：库里万一混进了「受管制品名 + 价格」也抹掉
        )
        from poc_pharma.shared.auto_memory import strip_prices
        from poc_pharma.shared.rx_filter import filter_rx_price
        block = strip_prices(await rx_scrub.scrub_text(filter_rx_price(block, "")))
        _CTX.set(block)
        _PERSONAL.set(personal)
        _AGENT.set(a)
    except Exception:  # noqa: BLE001
        reset()


def context_block() -> list[dict[str, Any]]:
    """同步读 contextvar → cached_system 追加块。空 / 总闸关 / 记的不是能养成的同事 → []。"""
    if not enabled():
        return []
    v = _CTX.get()
    if not v or norm_agent(_AGENT.get()) is None:
        return []
    return [{"type": "text", "text": v}]


def personal_injected() -> bool:
    """本轮注入块里带了说话人本人的个人级习惯（语义缓存据此不读不写）。"""
    return enabled() and _PERSONAL.get()


async def personal_possible(agent: str, chat_id: str | None) -> bool:
    """这一轮**会不会**带上说话人本人的个人级习惯（语义缓存读缓存时还没走到 prime）。肯定不会 → False；会 / 判不出 → True。"""
    if not enabled():
        return False
    a = norm_agent(agent)
    if a is None:
        return False
    try:
        from poc_pharma.shared import auto_memory
        if not await auto_memory.personal_allowed(chat_id):
            return False
        _, keys = await auto_memory._current_owner()
        if not keys:
            return False
        ok, eid = await auto_memory._owner_eid(chat_id)
        if not ok:
            return False
        now = _now()
        rows = await _backend.select(eid, include_company=False, owner_keys=keys, agents=[a, ALL],
                                     statuses=INJECT_STATUSES)
        return any(not stale(r, now) for r in rows)
    except Exception:  # noqa: BLE001
        return True


def reset() -> None:
    _CTX.set("")
    _PERSONAL.set(False)
    _AGENT.set("")


# ── 管理（设置页 / 个人资料）─────────────────────────────────────────────────
class HabitError(ValueError):
    """给用户看的人话错误。"""


def view(r: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    now = now or _now()
    ts = r.get("trial_since")
    left = None
    if r.get("status") == "trial" and isinstance(ts, datetime):
        left = max(0, TRIAL_DAYS - (now - ts).days)

    def _iso(v: Any) -> str | None:
        return _stamp(v) if isinstance(v, datetime) else None
    return {
        "id": int(r["id"]), "agent": r.get("agent"), "scope": "personal" if r.get("owner_key") else "company",
        "category": r.get("category"), "category_cn": CATEGORY_CN.get(str(r.get("category")), ""),
        "key": r.get("habit_key"), "text": r.get("text"), "status": r.get("status"), "source": r.get("source"),
        "locked": bool(r.get("locked")), "stale": stale(r, now),
        "evidence_count": int(r.get("evidence_count") or 0), "explicit_count": int(r.get("explicit_count") or 0),
        "streak": int(r.get("streak") or 0), "evidence": list(r.get("evidence") or [])[-EVIDENCE_KEEP:],
        "first_seen": _iso(r.get("first_seen")), "last_seen": _iso(r.get("last_seen")),
        "trial_days_left": left,
    }


async def list_for_boss(eid: Any, own_keys: list[str]) -> dict[str, Any]:
    """设置页：公司级（全部同事 + 全体）+ 老板自己的个人级。员工的个人级一条都不带。"""
    await _maintain(eid, force=True)
    now = _now()
    rows = await _backend.select(eid, include_company=True, owner_keys=own_keys,
                                 statuses=("candidate", "trial", "active"))
    agents: dict[str, list[dict[str, Any]]] = {k: [] for k in (*AGENTS, ALL)}
    for r in rows:
        if r.get("agent") in agents:
            agents[str(r["agent"])].append(view(r, now=now))
    order = {"active": 0, "trial": 1, "candidate": 2}
    for lst in agents.values():
        lst.sort(key=lambda v: (order.get(str(v["status"]), 9), v["scope"] != "company", -(v["evidence_count"])))
    return {"enabled": enabled(), "agents": [{"agent": k, "name": AGENT_CN[k], "habits": agents[k]} for k in (*AGENTS, ALL)],
            "categories": [{"key": c, "name": CATEGORY_CN[c]} for c in CATEGORIES if c not in ("address",)],
            "limits": {"per_colleague": CAP, "text_max": TEXT_MAX, "trial_days": TRIAL_DAYS, "fade_days": FADE_DAYS}}


async def list_mine(eid: Any, keys: list[str]) -> list[dict[str, Any]]:
    """个人资料：同事记住的**这个人**的习惯（个人级·全部同事）。"""
    if not keys:
        return []
    now = _now()
    rows = await _backend.select(eid, include_company=False, owner_keys=keys, statuses=("candidate", "trial", "active"))
    return [view(r, now=now) for r in rows]


async def _editable(hid: int, eid: Any, own_keys: list[str], *, company: bool) -> dict[str, Any] | None:
    r = await _backend.get(int(hid), eid)
    if not r or r.get("status") == "archived":
        return None
    okey = r.get("owner_key")
    if okey is None:
        return r if company else None
    return r if okey in set(own_keys or []) else None


async def delete(hid: int, eid: Any, own_keys: list[str], *, company: bool, now: datetime | None = None) -> bool:
    """删一条：公司级归档（留痕）；个人级直接删（个人信息删除权）。只动调用方看得到的那一层。"""
    r = await _editable(hid, eid, own_keys, company=company)
    if r is None:
        return False
    if r.get("owner_key"):
        await _backend.delete(int(r["id"]))
    else:
        await _archive(r, "deleted", now or _now())
    return True


async def set_locked(hid: int, eid: Any, own_keys: list[str], locked: bool) -> bool:
    """锁定（不再被替换 / 淘汰 / 淡出）/ 解锁。候选不能锁（还没养成）。"""
    r = await _editable(hid, eid, own_keys, company=True)
    if r is None or r.get("status") == "candidate":
        return False
    await _backend.update(int(r["id"]), {"locked": bool(locked), "updated_at": _now()})
    return True


async def add(eid: Any, agent: str, category: str, text: str, *, by: str = "", now: datetime | None = None) -> dict[str, Any]:
    """老板手动加一条（公司级·直接已养成·同样过白名单与禁词）。满了先淘汰最久没印证的（锁定的、老板加的不淘汰）。"""
    now = now or _now()
    a = ALL if agent == ALL else norm_agent(agent)
    if a is None:
        raise HabitError("请选择一位同事")
    if category not in CATEGORIES or category == "address":
        raise HabitError("请从列表里选择一个类别")
    cleaned = await clean_text(text)
    if not cleaned:
        raise HabitError("这条不能作为相处习惯：只能写说话方式（语气、长短、格式、表情、开场结尾、主动程度、时间习惯），"
                         "不能涉及价格、折扣、返点、审批、权限、合规、对外承诺或身份")
    key = f"custom:{_h(cleaned)[:12]}"
    bucket = await _backend.bucket(eid, a, None)
    me = next((r for r in bucket if r["habit_key"] == key), None)
    ev = {"at": _stamp(now), "via": "boss"}
    if me is not None:
        fields = {"status": "active", "source": "boss", "category": category, "last_seen": now, "updated_at": now,
                  "evidence": _ev_add(me.get("evidence") or [], ev)}
        await _backend.update(int(me["id"]), fields)
        me.update(fields)
        return view(me, now=now)
    live = [r for r in bucket if r["status"] in INJECT_STATUSES]
    if len(live) >= CAP:
        victims = sorted((r for r in live if not _protected(r)), key=lambda r: (r["last_seen"], r["id"]))
        if not victims:
            raise HabitError(f"这位同事的习惯已满 {CAP} 条（都是锁定或手动加的），请先删掉一条")
        await _archive(victims[0], "evicted", now)
    row = {"enterprise_id": eid, "agent": a, "owner_key": None, "category": category, "habit_key": key,
           "text": cleaned, "status": "active", "source": "boss", "explicit_count": 0, "streak": 0,
           "evidence_count": 1, "evidence": [ev], "created_by": str(by or "")[:80], "first_seen": now,
           "last_seen": now, "updated_at": now}
    row["id"] = await _backend.insert(row)
    return view(row, now=now)


async def reset_company(eid: Any, agent: str | None = None, *, now: datetime | None = None) -> int:
    """一键重置回出厂：某位同事（或全部）的公司级习惯全部归档（含锁定的、老板加的）。员工的个人级不动。"""
    now = now or _now()
    agents = None
    if agent:
        a = ALL if agent == ALL else norm_agent(agent)
        if a is None:
            raise HabitError("请选择一位同事")
        agents = [a]
    rows = await _backend.select(eid, include_company=True, owner_keys=None, agents=agents,
                                 statuses=("candidate", "trial", "active"))
    n = 0
    for r in rows:
        if r.get("owner_key") is None:
            await _archive(r, "reset", now)
            n += 1
    return n


async def notice_pending(user_id: Any) -> bool:
    """第一次用时提示一句（个人信息保护法的告知·提示过不再弹）。总闸关 / 认不出账号 → 不提示。"""
    if not enabled():
        return False
    try:
        uid = int(str(user_id))
    except (TypeError, ValueError):
        return False
    try:
        return not await _backend.notice_seen(uid)
    except Exception:  # noqa: BLE001
        return False


async def mark_notice_seen(user_id: Any, eid: Any) -> None:
    await _backend.mark_notice(int(str(user_id)), eid)


async def export_company(eid: Any) -> list[dict[str, Any]]:
    """企业导出：公司级相处习惯（员工的个人级不进企业导出·与自动记忆同口径）。"""
    rows = await _backend.select(eid, include_company=True, owner_keys=None, statuses=("candidate", "trial", "active"))
    now = _now()
    return [view(r, now=now) for r in rows if r.get("owner_key") is None]


async def wipe_owner(conn: Any, keys: Any, user_id: Any = None, *, eid: Any = None) -> None:
    """删除账户时清掉这个人的个人级习惯 + 首次提示记录（在调用方事务里跑·硬删）。公司级不动。老库可能还没有这两张表——调用方用
    子事务隔离，失败=本来就没有。eid：给了就只删这家企业的（及没归属的旧行）——企业微信 userid（w:…）各家自己起名，中央
    多租户里可能撞名，原来不带企业条件会连别家同名员工的习惯一起删。"""
    ks = [str(k) for k in (keys or []) if str(k)]
    e = int(eid) if eid is not None else None
    if ks:
        if e is None:
            await conn.execute("DELETE FROM colleague_habits WHERE owner_key = ANY($1::text[])", ks)
        else:
            await conn.execute("DELETE FROM colleague_habits WHERE owner_key = ANY($1::text[]) "
                               "AND (enterprise_id IS NULL OR enterprise_id = $2)", ks, e)
    if user_id is not None:
        await conn.execute("DELETE FROM colleague_habits_notice WHERE user_id=$1", int(user_id))
    if isinstance(_backend, MemBackend):
        _backend.wipe(ks, int(user_id) if user_id is not None else None, e)
