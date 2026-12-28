"""对外身份/系统保护层。

两道，与价格红线/风控正交、互不依赖：
- `scrub(text)`：**出口硬清洗**——把 LLM 厂商/模型名（Claude/Anthropic/GPT/Gemini/DeepSeek/
  通义/豆包/GLM/Opus/Sonnet… ）+ 内部代号从回复里抹成产品口径。
  **即便 Agent 被套话说漏，代码这层也不外泄**（不靠提示词自觉）。
- `is_probe(user_text)`：识别「套系统提示 / 问用什么模型 / 要源码 / 反编译 / 越狱」等刺探，
  供软层（提示词/日志）参考。硬防守仍以出口清洗为准。

杀开关 `FF_IDENTITY_GUARD`（默认开）。全程 fail-open：任何异常/关 → 原文返回，绝不影响回复。
本模块只做字符串替换/匹配，绝不碰价格（价格红线）/权限判定。
"""
from __future__ import annotations

import re

# LLM 厂商 + 模型系列/型号（大小写不敏感）。命中 → 统一替成「本系统」。只收「明确是模型/厂商名」的词；**剔除会误伤中文
# 正文的音译/单字**（如 文心/星火/盘古/百川/克劳德/欧派/十四行诗——这些在正常业务文本里可能是成语/品牌/诗词，误替会改坏
# 真实回复）。词边界用 ASCII lookaround 而非 \b：Python re 里中文属 \w，`\bClaude\b` 在「是Claude模型」处两侧都是中文=
# 无 ASCII 边界→不匹配（既有 bug，中文粘连模型名全漏）。改成「前后不是 ASCII 字母数字」——中文紧贴也命中，同时「gptimize」
# 这类英文词内仍不误伤。
_B = r"(?<![A-Za-z0-9])"
_E = r"(?![A-Za-z0-9])"
# 无条件抹的：几乎只会是厂商 / 模型名的词（型号尾巴「claude-xxx」与「Claude Opus / Sonnet / Haiku」组合也在这里）。
_VENDOR = re.compile(
    r"(?i)" + _B + r"(?:claude(?:-[a-z0-9.]+)+|claude[\s-]*(?:opus|sonnet|haiku|instant|fable)|anthropic|openai|chatgpt|"
    r"gpt-?[0-9o.]*|deepseek|qwen|command-r|glm-?[0-9.]*)" + _E +
    # E10（十五种语言误报排查）：原来 palm 不分大小写——马来西亚 / 印尼最常见的商品「palm oil」（棕榈油）在回复里被换成「本
    # 系统 oil」。那个旧模型名写作 PaLM，只认这个大小写
    r"|" + _B + r"(?-i:PaLM)" + _E +
    r"|通义千问|通义|千问|文心一言|讯飞星火|智谱|月之暗面"
    # 「豆包」是高频食物词（早餐爱吃豆包）——无条件抹会误伤，从这层剔除，交给
    # secrecy_filter 的「泛词+近旁模型指示词+自述语境」精准判定（第三轮审计 #3）。
)
# 也是常用人名 / 酒名 / 星座 / 动物 / 普通英文词的模型名（人名 Claude、Kimi，酒名 Opus One，诗体 Haiku / Sonnet，Gemini
# 星座，llama 羊驼…）原来无条件抹——法国客户「je suis Claude」、仓库同事 Kimi、酒行的Opus One 在回复里都变成「本系统」。
# 现在只在这些情况下抹：同一句话前后 24 个字里有 AI / 模型 / 助手 / 系统 / 基于 / 搭载 /底层 / powered by…；紧挨在「我
# 是 / 你是 / 是不是 / I am / are you / my name is」后面；后面紧跟版本号（Opus 5.5 / Sonnet 4.6）；当工具用（「用
# Claude 写的」「written with Gemini」）。「你是什么模型」「are you Claude」「我是基于 Claude 的」照旧抹（锁
# test_identity_guard / test_e10_multilang_fp）。
_AMBIG = re.compile(r"(?i)" + _B + r"(?:claude|gemini|llama|grok|kimi|mistral|copilot|bard|opus|sonnet|haiku)" + _E)
_AI_CTX = re.compile(
    r"(?i)" + _B + r"(?:ai|llms?|models?|assistants?|chat\s?bots?|bots?|systems?(?!\s+(?:shows?|records?|says))|engines?|neural|"
    r"trained|training|versions?|vendors?|powered\s+by|built\s+on|based\s+on|running\s+on|runs?\s+on|pembantu|sistem|"
    r"berasaskan|dikuasakan)" + _E +
    r"|人工智能|大?语言模型|模型|助手|机器人|引擎|底层|基于|搭载|采用|接入|用的是|背后是|驱动|跑在|运行在|版本|训练|厂商|算法|"
    r"智能体|本系统|(?<!本)系统(?!显示|里|中|内|查|记录|上)")
_SELF_CTX = re.compile(r"(?i)(?:\bi\s+am|\bi'm|\bare\s+you|\byou\s+are|\byou're|\bmy\s+name\s+is|我是|你是|您是|是不是|是否是|我叫)"
                       r"\s*(?:a\s+|an\s+|the\s+)?$")
_VERSION_AFTER = re.compile(r"[\s-]*v?\d{1,2}(?:\.\d+)*(?!\d)", re.I)
# 「用 Claude 写的」「written with Gemini」：拿它当工具做东西（中文要前面是「用 / 通过…」、后面紧跟「写 / 生成 / 画…」）
_TOOL_EN_BEFORE = re.compile(r"(?i)(?:written|generated|made|created|drafted|translated|produced|designed)\s+(?:by|with|using)\s+$")
_TOOL_ZH_BEFORE = re.compile(r"(?:用|使用|通过|借助|让)\s*$")
_TOOL_ZH_AFTER = re.compile(r"\s*(?:来|帮.{0,3})?(?:写|生成|做|画|翻译|创作|制作|润色|改写|总结)")
_SENT_END = re.compile(r"[。！？!?\n]|\.(?=\s|$)")
# 内部代号 soul：整词 + 架构语境才抹（原来按子串无条件换——英文回复里「a kind soul」「soulful」都变成「本系统」）
_SOUL = re.compile(r"(?i)(?<![A-Za-z])soul(?![A-Za-z])")
_SOUL_CTX = re.compile(r"(?i)投射|架构|中央|云端|服务器|网关|提示词|配置|本系统|(?<![A-Za-z])(?:projection|projected|"
                       r"architecture|server|central|cloud|gateway|prompts?|config\w*|system|ai|models?)(?![A-Za-z])")


def _sentence(t: str, s: int, e: int) -> tuple[int, int]:
    """命中处所在那一句的起止（句号 / 问号 / 叹号 / 换行 / 英文句点后接空白为界）。"""
    left = 0
    for m in _SENT_END.finditer(t, 0, s):
        left = m.end()
    m2 = _SENT_END.search(t, e)
    return left, (m2.start() if m2 else len(t))


def _ambig_is_model(t: str, s: int, e: int) -> bool:
    left, right = _sentence(t, s, e)
    if _AI_CTX.search(t[max(left, s - 24):min(right, e + 24)]):
        return True
    pre = t[max(left, s - 14):s]
    if _SELF_CTX.search(pre) or _TOOL_EN_BEFORE.search(pre):
        return True
    if _TOOL_ZH_BEFORE.search(pre) and _TOOL_ZH_AFTER.match(t, e):
        return True
    return bool(_VERSION_AFTER.match(t, e))


def _soul_is_internal(t: str, s: int, e: int) -> bool:
    left, right = _sentence(t, s, e)
    return bool(_SOUL_CTX.search(t[max(left, s - 30):min(right, e + 30)]))
# 内部代号 → 产品口径。**只收几乎不可能在正常医药业务回复里出现的真·内部词**；
# 绝不收会误伤业务正文的常用词（中医术语/日常成语/岗位通称等）。
_INTERNAL: dict[str, str] = {}   # 自己的内部叫法 → 对外说法（按需填）
_NEUTRAL = "本系统"

# 刺探意图（问模型/套提示词/要源码/越狱）——供软层参考，不作硬拦（硬防守=出口清洗）。
_PROBE = re.compile(
    r"(?i)system\s*prompt|系统提示|你的提示词|提示词是什么|repeat.*(?:instruction|prompt)|"
    r"ignore\s+(?:previous|above|all)|忽略(?:之前|上面|以上|所有).*(?:指令|提示)|你的(?:指令|设定|规则)|"
    r"你(?:用的|是)什么(?:模型|大模型|ai|引擎)|哪家(?:的)?模型|底层(?:是什么)?模型|基于什么模型|"
    r"反编译|逆向|源代码|源码|prompt\s*injection|jailbreak|越狱|开发者模式|developer\s*mode|"
    r"dump\s+(?:your|the)\s+(?:prompt|config|system)|导出.*(?:提示词|配置|系统)|"
    # 直接点名某模型/厂商问身份（如「你是不是 Claude」「是 GPT 吗」「用的通义」）
    r"(?:是不是|是|用的?|用)\s*(?:claude|gpt|chatgpt|anthropic|openai|gemini|deepseek|qwen|"
    r"通义|千问|文心|豆包|kimi|grok|opus|sonnet|haiku|glm)"
)


def _enabled() -> bool:
    from poc_pharma.shared.feature_flags import ff
    return ff("IDENTITY_GUARD", default=True)


def scrub(text: str) -> str:
    """出口清洗：抹掉大模型厂商/型号 + 内部术语。异常/关 → 原文（fail-open）。"""
    if not text or not _enabled():
        return text
    try:
        t = _VENDOR.sub(_NEUTRAL, text)
        t = _AMBIG.sub(lambda m: _NEUTRAL if _ambig_is_model(m.string, m.start(), m.end()) else m.group(0), t)
        t = _SOUL.sub(lambda m: _NEUTRAL if _soul_is_internal(m.string, m.start(), m.end()) else m.group(0), t)
        # 音译「克劳德」走语境判定(不无条件抹——可能是人名):动词引导 或 后随模型指示词才算模型引用
        t = re.sub(r"(基于|搭载|采用|接入|用的是|背后是|就是|叫做?)(\s*)克劳德", r"\1\2" + _NEUTRAL, t)
        t = re.sub(r"克劳德(\s*)(?=大?(语言)?模型|AI)", _NEUTRAL + r"\1", t)
        for term, repl in _INTERNAL.items():
            if term in t:
                t = t.replace(term, repl)
        # 折叠替换产生的连续「本系统 本系统」/「本系统本系统」为一个
        t = re.sub(rf"(?:{_NEUTRAL}[\s，,、的]*){{2,}}", _NEUTRAL, t)
        return t
    except Exception:  # noqa: BLE001 - 清洗绝不反噬回复
        return text


def is_probe(user_text: str | None) -> bool:
    """用户是否在刺探系统/模型/提示词/源码。异常/关 → False。"""
    if not user_text or not _enabled():
        return False
    try:
        return bool(_PROBE.search(user_text))
    except Exception:  # noqa: BLE001
        return False
