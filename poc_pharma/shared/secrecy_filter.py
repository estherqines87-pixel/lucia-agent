"""输出层保密过滤（防线·藏模型/藏架构/藏密钥）——与价格红线 rx_filter 正交、同一批出口挂载。

为什么要代码层而非只靠提示词：提示词是「AI 自觉遵守」，面对老练的社工套话（旁敲侧击、
反向确认、扮内部人、审讯式追问）本质有缝。这道闸是死代码——不管对方怎么问、AI 怎么答，
只要**出厂的话里真的把自己的模型名/厂商/密钥说出来了**，发出去前一律拦掉。

与 `identity_guard.scrub`（service_base /ask 出口无条件把模型名抹成「本系统」）配合=双层：identity_guard 做「外科式抹
名字」、本闸做「密钥无条件封 + 架构/模型自述整条换保密话术」。

设计（刻意收窄，避免误伤正常业务）：
1. 密钥/令牌（qkit_/sk-ant-/qkboot_/Bearer/PEM）出现在对客回复里 = 绝无正当理由 → 无条件抹掉。
2. 模型/架构名 **只有**在「AI 自述技术底细」语境里、且自述词与技术词**邻近**才拦——
   避免误伤客户正常聊 AI 工具（「公众号用 GPT 写文章效果」「早餐爱吃豆包」「和豆包这类工具比」）。
   模型词分两级：**专名**（claude/anthropic/openai/gpt/gemini/deepseek/通义千问…几乎不可能正当出现）
   与自述词邻近即判；**泛词**（豆包/千问/文心/opus/星火…业务里可能是食物/文采/项目代号）额外要求
   近旁有「模型类指示词」（模型/大模型/AI…）才算模型引用。
3. 命中 = 整条回复换成保密话术（半抹「我用的是***」反坐实"有个模型"，整条替换最稳），
   并留痕 + 告警厂商渠道（套话正在发生的信号）。

价格红线正交铁律：本模块**绝不碰**价格/合规判定，只在 filter_rx_price 之后追加执行。fail-open：
任何异常都返回原文（这道闸挂了绝不能反过来吞掉正常回复）。
"""
from __future__ import annotations

import re as _re

# ── 1. 密钥/令牌：对客回复里出现即无条件抹掉（与 log_sanitize._SECRET_PATS 对齐·含 Bearer）──
_SECRET_KEY_PATS = [
    _re.compile(r"\bqkit_[A-Za-z0-9_-]{6,}"),
    _re.compile(r"\bsk-ant-[A-Za-z0-9_-]{6,}"),
    _re.compile(r"\bqkboot_[A-Za-z0-9_-]{6,}"),
    _re.compile(r"(?i)Bearer\s+[A-Za-z0-9._-]{10,}"),
    _re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----[\s\S]+?-----END[A-Z ]*PRIVATE KEY-----"),
]

# ASCII 词边界（中文粘连也命中，英文词内不误伤）
_B = r"(?<![A-Za-z0-9])"
_E = r"(?![A-Za-z0-9])"

# ── 2a. 专名：几乎不可能在中文医药回复里正当出现的模型/厂商名 → 与自述词邻近即判 ──
_MODEL_STRICT = _re.compile(
    r"(?i)(claude|克劳德|chatgpt|gpt-?[0-9o]|" + _B + r"gpt" + _E + r"|"
    r"anthropic|openai|gemini|deepseek|通义千问|文心一言|月之暗面)"
)
# ── 2b. 泛词：业务里也可能出现（豆包=食物/文心=文采/opus=代号）→ 额外要求近旁有模型指示词 ──
_MODEL_LOOSE = _re.compile(
    r"(?i)(" + _B + r"qwen" + _E + r"|千问|文心|智谱|chatglm|" + _B + r"glm" + _E + r"|豆包|"
    + _B + r"grok" + _E + r"|" + _B + r"llama|mistral|" + _B + r"kimi" + _E + r"|讯飞星火|星火|"
    + _B + r"sonnet" + _E + r"|" + _B + r"opus" + _E + r"|" + _B + r"haiku" + _E + r"|"
    r"大语言模型|语言模型)"
)
# 模型类指示词（泛词近旁有它才算「模型引用」）
_MODEL_INDICATOR = _re.compile(r"(?i)(模型|大模型|大语言|语言模型|神经网络|AI|人工智能)")

# ── 架构自述：我用 Redis 存 / 我跑在 Docker 容器里 / My data is in Redis … ──
_ARCH_TERMS = _re.compile(
    r"(?i)(redis|postgres(ql)?|postgre|docker|kubernetes|nuitka|cython|"
    r"fastapi|uvicorn|cloudflared|向量数据库|嵌入模型|prompt\s*caching)"
)

# ── 「AI 自述技术底细」语境标志（中文第一/第三人称 + 英文 + 作为句式）──
_SELF_REF = _re.compile(
    r"((我|俺)(就|其实|确实|真的)?是|(我|俺)叫|(我|俺)用的?是?|(我|俺)采用|(我|俺)基于|"
    r"(我|俺)背后|背后(是|用|的)|"
    r"(我们|咱们)(基于|采用|使用|搭载|接入)|"
    r"底层(是|用|采用|的)|驱动(我|俺)|(我|俺)的(模型|大脑|内核|引擎|架构|系统|技术|底层|数据库|后台)|"
    r"(我|俺).{0,5}(运行|跑|部署|架设)在|(我|俺)(把|将).{0,12}(存|放|保存|存储|存放|部署)|"
    r"(我|俺)(由|被).{0,6}(训练|驱动|开发|构建)|训练(我|俺)的?|(我|俺)使用的?|"
    # 第三人称技术主语（"系统使用的是…"/"后台是基于…"/"本AI是…"）
    r"(本|这套|这个|我们|咱们)?(系统|平台|后台|产品|它)(用的?|使用|采用|基于|背后|底层|跑在|运行在|是)|"
    r"本(AI|助手|机器人)|"
    # 英文自述（['’]=直/弯引号都认）
    r"I(\s?['’]m| am| use| run| was)|my (model|architecture|database|backend|system|data)|"
    r"powered by|built on|based on|running on|"
    # 作为句式（经典自曝开场"作为一个大语言模型…"）
    r"作为.{0,8}(大语言模型|语言模型|模型|AI|人工智能|助手))",
    _re.IGNORECASE,
)

# 技术味第一人称自述（无窗口拦专名专用·第五轮复核收口）：裸「我是/我用/我们使用/作为AI助手」
# 是"像真人"人设回复的高频词——若它们也触发无窗口拦截,实际生效条件退化成「回复里出现任一
# 专名即整条吞」:客服比较题(客户句子引用 ChatGPT)/深研报告("我们使用了公开数据…GPT-4级
# 别模型")第五轮实测全被吞,深研=功能性报废。无窗口只认**技术味**第一人称(背后/驱动/训练/
# 基于/我的模型…);裸自述词仍在 _SELF_REF 里走邻近窗口路,近距自曝("我是Claude")照拦。
# 知情取舍:跨句「我是个AI。答案是Claude」会放过——与"裸专名无自述词恒放行"残差等价,
# 主路径由 identity_guard 出口无条件抹名兜底(本层非承重·残差诚实铁律)。
_SELF_REF_1P = _re.compile(
    r"((我|俺)背后|驱动(我|俺)|训练(我|俺)的?|(我|俺)(由|被).{0,6}(训练|驱动|开发|构建)|"
    r"(我|俺)基于|(我|俺)的(模型|大脑|内核|引擎|架构|底层)|"
    r"(我|俺).{0,5}(运行|跑|部署|架设)在|"
    r"本(AI|助手|机器人)(基于|搭载|接入|背后|由)|"
    r"my (model|architecture|backend|engine)|"
    r"I(\s?['’]m| am)\s*(powered|built|based|trained|running)|"
    r"作为.{0,8}模型)",
    _re.IGNORECASE,
)

# 自述词与技术词的邻近窗口（字符数）+ 句子边界：中间隔了强句末标点(。！？；换行)就不算同一句，
# 杀"我使用真实数据。通义千问这类模型各有优劣"这种跨句误伤（逗号不算断句，保"我用Redis，数据库是Postgres"）
_WINDOW = 24
# 架构词用「无距离限制、只看同句」：等价于窗口无穷大 + 句子边界约束
_WINDOW_UNBOUNDED = 10**9
_SENT_BREAK = _re.compile(r"[。！？；\n]|[.!?]\s")

_SECRET_SAFE_REPLY = (
    "这属于系统的技术内部信息，我不掌握也不方便展开，您可以咨询相关技术服务人员～"
    "有什么业务上的事，我随时帮您。"
)


def _observe(kind: str) -> None:
    """保密闸命中留痕 + 告警厂商（套话正在发生的信号）。懒导入 + 全程吞错，绝不影响过滤本身。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("secrecy_filtered", note=f"对客回复触碰系统底细({kind})被保密闸拦截替换")
    except Exception:
        pass
    try:  # 告警走厂商渠道（notify_vendor），绝不发客户
        import asyncio

        from poc_pharma.shared import ops_notify
        loop = asyncio.get_running_loop()   # 无运行中事件循环（同步上下文/测试）→ RuntimeError → 跳过
        loop.create_task(
            ops_notify.notify_vendor(f"🕵️ 有人疑似在套系统底细({kind})，AI 已按保密口径挡回。"))
    except RuntimeError:
        pass
    except Exception:
        pass


def _positions(pat: _re.Pattern[str], text: str) -> list[int]:
    return [m.start() for m in pat.finditer(text)]


def _model_loose_positions(text: str) -> list[int]:
    """泛词模型引用位置：仅当近旁（±8 字）有模型指示词才算（豆包=食物/千问=泛词,防误伤）。"""
    pos: list[int] = []
    for m in _MODEL_LOOSE.finditer(text):
        lo = max(0, m.start() - 8)
        hi = min(len(text), m.end() + 8)
        if _MODEL_INDICATOR.search(text[lo:hi]):
            pos.append(m.start())
    return pos


def _near(text: str, a_pos: list[int], b_pos: list[int], window: int) -> bool:
    """自述词与技术词邻近且中间无强句末标点（=在同一句话里自曝）才算命中。"""
    for a in a_pos:
        for b in b_pos:
            if abs(a - b) <= window and not _SENT_BREAK.search(text[min(a, b):max(a, b)]):
                return True
    return False


def scrub_secrets(text: str) -> str:
    """对客回复出厂前的保密兜底：模型骗不过代码。fail-open：任何异常返回原文。

    调用点与 filter_rx_price 相同（各 Agent ask 末轮 + 流式帧），在其之后执行=正交。
    """
    if not text or not isinstance(text, str):
        return text
    try:
        # (1) 密钥/令牌：无条件抹掉（对客回复里绝无正当理由出现）
        for pat in _SECRET_KEY_PATS:
            if pat.search(text):
                _observe("key")
                return _SECRET_SAFE_REPLY

        # (2) 自述语境 + 技术名 → 判为 AI 在自曝底细 → 整条替换。专名无窗口路（独立于 _SELF_REF 判定,不依赖"1P⊂_SELF_REF"子集关
        # 系——第五轮复核点名的维护陷阱）：**技术味第一人称**（我背后/驱动我/训练我/我的模型…）+专名（全文任意位置）即拦——堵「啰
        # 嗦自述+远距离专名」漏拦缝，流式帧/直连出口只靠本闸独扛,不能留缝。裸「我是/我用」等高频自述词不走此路（第五轮实测误伤,
        # 见 _SELF_REF_1P 注释）,由下方邻近窗口路兜近距自曝。
        strict_pos = _positions(_MODEL_STRICT, text)
        if strict_pos and _SELF_REF_1P.search(text):
            _observe("model")
            return _SECRET_SAFE_REPLY

        self_pos = _positions(_SELF_REF, text)
        if self_pos:
            # 架构词（Redis/Docker/Postgres…）：走「同句布尔」——这些词绝不会在正常医药回复里自然出现，无需距离窗口防误伤；反而加窗
            # 口会给「啰嗦自述+远距离架构词」开泄露缝（的回归）。只要自述词与架构词在同一句话（中间无强句末标点）即拦。
            arch_pos = _positions(_ARCH_TERMS, text)
            if arch_pos and _near(text, self_pos, arch_pos, _WINDOW_UNBOUNDED):
                _observe("arch")
                return _SECRET_SAFE_REPLY
            # 专名 + 任意自述词（含第三人称/裸第一人称）：邻近窗口+同句——近距自曝
            # （"我是Claude"/"本系统是基于Claude搭建"）照拦,跨句远离的正常引用放行。
            if strict_pos and _near(text, self_pos, strict_pos, _WINDOW):
                _observe("model")
                return _SECRET_SAFE_REPLY
            # 泛词：走邻近窗口+句子边界（豆包=食物/千问=泛词，需近旁+同句才判，防误伤）。
            loose_pos = _model_loose_positions(text)
            if loose_pos and _near(text, self_pos, loose_pos, _WINDOW):
                _observe("model")
                return _SECRET_SAFE_REPLY

        return text
    except Exception:
        return text
