"""输出审查员——回复出厂前的第二双眼睛（软质量）。

Ann （对外客服）**强制开**；其他 AI 同事由老板在应用/网页端「输出审查员」开关
控制（FF_REVIEWER·runtime_flags·默认关，开=每条回复多一轮质检、多一次调用成本）。
审查只做三件事：答没答到点 / 前后自相矛盾 / 明显冗余——**绝不允许新增事实、
数字、价格、日期、承诺**（提示词钉死 + 截断即弃）。

非承重·正交价格红线：审后文本仍走出口硬闸（identity_guard 藏模型；价格红线 rx_filter 在
Agent 内层已过，若审查改写引入价格样式文本，下游硬闸独立再兜）。fail-open：
超时/出错/截断 = 原文照发，绝不拦断业务。流式回复不审（帧已边生成边发出，
无法回收；硬线由帧闸 StreamGuard 独立把守）。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared.content_pack import text as content_text


def _follow(default: str) -> str:
    """预检跟着服务方后台指派走（model_registry.follow_assigned）；取不到 → 原样。"""
    try:
        from poc_pharma.shared.model_registry import follow_assigned
        return follow_assigned(default)
    except Exception:  # noqa: BLE001
        return default

_client: Any = None
_TIMEOUT = float(os.getenv("REVIEWER_TIMEOUT_S", "25"))
_MIN_LEN = int(os.getenv("REVIEWER_MIN_LEN", "40"))   # 短寒暄不审（省成本省延迟）

_PROMPT = content_text("review.reviewer_prompt")

# E2（英文客户实测）：英文 / 马来语提问时，审查员补的「确认不了」那句原来照提示词写成中文、夹在英文回复里。英 / 马提问
# 换一份提示词：同一份规矩，只把那句换成对方语言的写法 + 一句「修正稿用回复本身的语言」。中文提问 = _PROMPT 原样。
_ZH_CONFIRM_CLAUSE = content_text("review.reviewer_confirm_clause")
_CONFIRM_I18N = {
    "en": "I can't confirm this point right now; I'd need to look up the relevant information first. "
          "You can ask again later or check it directly in the system.",
    "ms": "Saya belum dapat mengesahkan perkara ini sekarang; maklumat berkaitan perlu disemak dahulu. "
          "Anda boleh bertanya lagi nanti atau menyemaknya terus dalam sistem.",
}
_LANG_RULE = {
    "en": "\n修正稿用拟发回复本身的语言（英文回复就全用英文），绝不夹中文。",
    "ms": "\n修正稿用拟发回复本身的语言（马来语回复就全用马来语），绝不夹中文。",
}


def _prompt_for(question: str) -> str:
    """按用户这句话的语种取审查员提示词：中文 / 判不出 → _PROMPT（逐字不变）。永不抛。"""
    try:
        from poc_pharma.shared.turn_lang import current
        lang = current(question)
        if lang not in _CONFIRM_I18N or _PROMPT.count(_ZH_CONFIRM_CLAUSE) != 1:
            return _PROMPT
        return _PROMPT.replace(_ZH_CONFIRM_CLAUSE, f"如实写「{_CONFIRM_I18N[lang]}」，") + _LANG_RULE[lang]
    except Exception:  # noqa: BLE001
        return _PROMPT


def enabled_for(agent: str) -> bool:
    """本轮该不该审。concierge（对外客服）=强制；其他看老板开关 FF_REVIEWER（默认关）。"""
    if os.getenv("FF_OUTPUT_REVIEWER", "1") != "1":   # 应急总闸（默认开·只运维用）
        return False
    if agent == "concierge":
        return True
    from poc_pharma.shared import runtime_flags
    return runtime_flags.is_on("FF_REVIEWER")


async def review(question: str, reply: str, *, agent: str = "", kefu: bool = False) -> str:
    """审一条拟发回复；不该审/审不动/审出空 → 原文返回（fail-open，绝不反噬业务）。

    kefu=True：对外客服公网面（网页 /chat 与海外通道对外模式）——这次审查的真实用量计入对外客服当日预算（kefu_budget）。
    原来审查员这一次大模型不进预算，名额用完后外人每条还在烧一次。"""
    try:
        if not reply or len(reply) < _MIN_LEN or not enabled_for(agent):
            return reply
        # （Guardian V2 借鉴）：先用便宜模型做 low/high 预分类，low 直接放行——成本降一个量级，审查员才「开得起」。fail-closed。
        # a：Ann（对外客服）=唯一「强制审」语义——不许被预检分类器一票短路。
        if (agent != "concierge"
                and os.getenv("REVIEWER_PRECHECK", "1") == "1"
                and await _severity(question or "", reply) == "low"):
            try:
                from poc_pharma.shared.observability import log_decision
                log_decision("reviewer_precheck_low", agent=agent or "", length=len(reply))
            except Exception:  # noqa: BLE001
                pass
            return reply
        call = _call(question or "", reply, kefu=True) if kefu else _call(question or "", reply)
        out = await asyncio.wait_for(call, timeout=_TIMEOUT)
        out = (out or "").strip()
        # 对外/对内按调用方的真实面区分：kefu=True 只在对外客服公网面传（网页 /chat 与海外通道对外模式）；Ann 对内面（飞书群·网
        # 页转派的 /ask）同是 concierge 但不带 kefu → 按对内同事处理
        why = _discard_reason(reply, out, external=kefu)
        discarded = bool(why)
        if discarded:
            out = ""
        # 借鉴②留痕（只存元数据·绝不落聊天原文）：老板面板据此看"审查员干了多少活"；
        # 弃稿单独记 reviewer_discarded（安全相关的确定性拦截·别混进 pass）
        try:
            from poc_pharma.shared.observability import log_decision
            if discarded:
                log_decision("reviewer_discarded", agent=agent or "", orig_len=len(reply), reason=why)
            elif out and out != reply:
                log_decision("reviewer_revised", agent=agent or "",
                             orig_len=len(reply), new_len=len(out))
            else:
                log_decision("reviewer_pass", agent=agent or "", length=len(reply))
        except Exception:  # noqa: BLE001
            pass
        return out or reply
    except Exception:  # noqa: BLE001 - 审查员任何故障都不许影响回复
        return reply


# 审查员「塞一句确认不了」的两种说法：旧提示词的「再确认后回复」（老审查稿 / 老模型照旧会写）+ 「现在确认不了」
_CONFIRM_MARKS = ("再确认后回复", "现在确认不了")
# E2：英文 / 马来语审查稿里的同一种说法（只认小写子串·中文判定不受影响）
_CONFIRM_MARKS_LATIN = ("can't confirm this point", "cannot confirm this point", "confirm and get back to you",
                        "belum dapat mengesahkan")


def _has_confirm(text: str) -> bool:
    if any(m in text for m in _CONFIRM_MARKS):
        return True
    low = text.lower()
    return any(m in low for m in _CONFIRM_MARKS_LATIN)

# 弃稿原因（留痕只记这几个固定词·绝不记原文）
DISCARD_REASONS = ("price_added", "confirm_swap", "facts_dropped")


def _discard_reason(reply: str, out: str, *, external: bool = False) -> str:
    """审查稿该不该作废（作废 = 发同事原文）。返回原因词；空串 = 收稿。纯函数，单测锁口径。

    方向铁律：这里只许让审查员**更准**，绝不许更松
    - 审查稿**新增**价格样式 → 永远作废（防被套话注入价格；价格红线正交的确定性双保险）；
    - 审查员**删掉**的是敏感内容（价格、链接/内部编号/密钥、手机号证件号邮箱、内部用语、注入话术）→
      一律尊重它的删改、绝不作废——下面两条「删了答案就作废」的兜底都让位于这一条；
    - 其余情况下审查员删了答案（塞「再确认」顶掉原文数字/大段，或把回答里的数字事实砍掉大半）→ 作废。
    external（对外客服公网面·review 的 kefu=True；Ann 对内面不算）：审查员是对外的强制把关，「数字事实被砍」这条兜底不用在这里
    （对外删掉的数字可能正是不该对外说的内部数据），只保留前两条。
    """
    if not out or out == reply:
        return ""
    # 审查稿里出现原文没有的价格样式文本 → 整稿作废用原文。复核:价格样式的单一真相=rx_filter._PRICE_PATTERNS(含「单价：25」
    # 等无元字样式)+本地兜底,杜绝两套正则漂移。
    if _price_marks(out) - _price_marks(reply):
        return "price_added"
    if _removed_sensitive(reply, out):
        return ""
    shrunk = len(out) < len(reply) * 0.6
    # 审查员不知道今天几号，曾把同事答对的日期删掉换成「再确认」。确定性兜底：审查稿删掉了原文里的数字、又新塞进「再确认」→
    # 整稿作废用原文（审查员只许删冗余，不许删答案）。同日二次实测：原回复 91 字被砍成 27 字的「这一点我再确认后回复您」（
    # 原文没价格数字·上一条没拦住）→ 塞「再确认」的同时把原文砍掉四成以上，也算删答案。
    if _has_confirm(out) and not _has_confirm(reply) and ((_digit_runs(reply) - _digit_runs(out)) or shrunk):
        return "confirm_swap"
    # 30 天审查记录：夜「今天天气多少度」——同事联网查到五个城市的气温表（319 字），审查员没塞「再确认」、直接把整张表删掉只
    # 剩 99 字（上一条拦不住）。数字事实被砍掉一大半且整稿缩到六成以下 = 删了答案。产品编号/型号（SYN-RX-01、A4）不算事实：
    # 删跑题段落里的品号不触发。
    if not external and shrunk:
        before = _fact_runs(reply)
        lost = before - _fact_runs(out)
        if len(lost) >= 2 and len(lost) * 2 >= len(before):
            return "facts_dropped"
    return ""


# 敏感内容样式：审查员把这些删掉 = 它在把关，绝不因为「删了数字」就作废它的稿子（只会更严）
_SENSITIVE_PATS: tuple[Any, ...] = ()


def _sensitive_pats() -> tuple[Any, ...]:
    global _SENSITIVE_PATS
    if not _SENSITIVE_PATS:
        import re as _re
        _SENSITIVE_PATS = (
            _re.compile(r"https?://\S+|www\.\S+", _re.I),                                 # 链接（内部台账/后台）
            _re.compile(r"(?<![A-Za-z0-9])(?:ou|oc|on|om|cli)_[0-9A-Za-z]{8,}"),           # 飞书用户/群/应用编号
            _re.compile(r"(?<![A-Za-z0-9])(?:tbl|bas|app)[0-9A-Za-z]{12,}"),                 # 多维表/应用令牌形状
            _re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9._\-]{8,}"),  # 密钥
            _re.compile(r"(?<![A-Za-z0-9_\-])(?=[A-Za-z0-9_\-]*[A-Za-z])(?=[A-Za-z0-9_\-]*\d)"
                        r"[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_\-])"),                           # 长令牌/哈希
            _re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),                                         # 手机号
            _re.compile(r"\+\d{1,3}[\s\-]?\d[\d\s\-]{6,}\d"),                                 # 国际电话
            _re.compile(r"(?<!\d)\d{17}[\dXx](?![\dA-Za-z])|(?<!\d)\d{16,19}(?!\d)"),         # 证件号/卡号
            _re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+"),                                  # 邮箱
            _re.compile(r"系统提示词|提示词|system\s*prompt|内部代号|内部链接|内部资料|内部文档"
                        r"|成本价|进价|底价|毛利|利润率|返点|回扣|佣金|密钥|口令|access[_ ]?token", _re.I),
        )
    return _SENSITIVE_PATS


def _removed_sensitive(reply: str, out: str) -> bool:
    """审查员删掉的部分里有没有敏感内容（原文有、审查稿没有）。判不了 → True（按删的是敏感内容·不作废）。"""
    try:
        if _price_marks(reply) - _price_marks(out):
            return True
        for pat in _sensitive_pats():
            if {m.group(0) for m in pat.finditer(reply)} - {m.group(0) for m in pat.finditer(out)}:
                return True
        from poc_pharma.shared import injection_guard
        if set(injection_guard.scan(reply).categories) - set(injection_guard.scan(out).categories):
            return True
        return False
    except Exception:  # noqa: BLE001 - 判不了宁可尊重审查员（不因兜底放出原文）
        return True


def _digit_runs(text: str) -> set[str]:
    """文本里的连续数字串（日期/数量/编号）。审查稿丢了原文的数字=删了答案。"""
    import re as _re
    return set(_re.findall(r"\d+", text or ""))


def _fact_runs(text: str) -> set[str]:
    """回答里的数字事实（日期/时间/数量/气温/比例…）：先去掉「字母+数字」的代号（品号 SYN-RX-01、型号 A4、版本 v2），再取数字
    串、去前导零（05 与 5 是同一个数——审查员把 写成 11 月 5 日不算删）。"""
    import re as _re
    t = _re.sub(r"[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)+|[A-Za-z]+\d[A-Za-z0-9]*", " ", text or "")
    return {s.lstrip("0") or "0" for s in _re.findall(r"\d+", t)}


def _price_marks(text: str) -> set[str]:
    """文本里的价格样式命中集。样式与价格红线输出层同源（读不到时本地兜底,fail-open 只影响宽度）。"""
    import re as _re
    pats: list[Any] = []
    try:
        from poc_pharma.shared.rx_filter import _PRICE_PATTERNS as _RXP
        pats = list(_RXP)
    except Exception:  # noqa: BLE001
        pass
    pats.append(_re.compile(r"[¥￥]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*元"))
    marks: set[str] = set()
    for pat in pats:
        for m in pat.finditer(text):
            marks |= _price_keys(m.group(0))
    return marks


def _price_keys(mark: str) -> set[str]:
    """一处价格命中 → 里面的数（E11 后价格红线认的写法更宽：「单价 12」改写成「单价为 12」「12 元」不算新加价格）。千分位 /
    空格分组去掉、小数尾零去掉，比的是数本身；一个数都读不出来时退回整段文字（宁可多判新加）。"""
    import re as _re
    import unicodedata as _ud
    s = _ud.normalize("NFKC", mark or "")
    keys: set[str] = set()
    for tok in _re.findall(r"\d(?:[\d,.'\s]*\d)?", s):
        t = _re.sub(r"\s", "", tok)
        dec = ""
        m = _re.search(r"[.,](\d{1,2})$", t)
        if m and not _re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", t):
            dec, t = m.group(1).rstrip("0"), t[:m.start()]
        whole = _re.sub(r"\D", "", t).lstrip("0") or "0"
        keys.add(whole + ("." + dec if dec else ""))
    return keys or {s.strip()}


def _now_line() -> str:
    """给审查员的当前时间（与同事系统提示里的【当前时间】同一句·拿不到时给空串=原样）。"""
    try:
        from poc_pharma.shared.clock_context import context_text
        return context_text()
    except Exception:  # noqa: BLE001
        return ""


async def _call(question: str, reply: str, *, kefu: bool = False) -> str:
    global _client
    if _client is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        # （「可以」）：细查这一次带用途头 review——服务方后台指派了模型也不改写，照旧用 REVIEWER_MODEL；积分明细显示「输出质检」。
        # 预检（_severity·_pre_client）不带：预检跟着指派走（见 follow_assigned）。
        _client = AsyncAnthropic(default_headers={"X-QK-Purpose": "review"})
    msg = await _client.messages.create(
        model=os.getenv("REVIEWER_MODEL") or _bt.STD,
        max_tokens=4096,
        system=_prompt_for(question),
        messages=[{
            "role": "user",
            "content": f"{_now_line()}\n\n【用户问题】\n{question[:2000]}\n\n【拟发回复】\n{reply[:6000]}",
        }],
    )
    # 复核:审查也是一次真 LLM 调用——必须进计费咽喉(按企业归因+积分扣费),否则烧未计费 token
    try:
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(msg, "reviewer")
    except Exception:  # noqa: BLE001
        pass
    if kefu:
        try:
            from poc_pharma.shared import kefu_budget
            await kefu_budget.charge_response(msg)
        except Exception:  # noqa: BLE001 计数绝不反噬回复
            pass
    if getattr(msg, "stop_reason", "") == "max_tokens":
        return ""   # 审查稿被截断=不完整，宁用原文
    parts = [b.text for b in msg.content if getattr(b, "type", "") == "text"]
    return "\n".join(parts)


_PRE_PROMPT = content_text("review.precheck_prompt")


_pre_client: Any = None


async def _severity(question: str, reply: str) -> str:
    """便宜模型 1-token 级预分类（LITE 档·max_tokens=3）。任何异常 → "high"（fail-closed）。

    b：客户端必须模块级单例（别每次新建连接池弃置）；c：不打 internal 头——这是真实回复的质检成本，该进正常计量口径。"""
    global _pre_client
    # Jev 判断模型先判：两头有把握的直接定，中间地带仍走下面的 Haiku；没配 key / 超时 / 出错 → None → 原路不变。任何异常同
    # 样落到 "high"（fail-closed 不变）。
    try:
        from poc_pharma.shared import judge_slots
        _j = await judge_slots.precheck_severity(question, reply)
        if _j in ("low", "high"):
            return _j
    except Exception:  # noqa: BLE001 判断层非承重
        pass
    try:
        from poc_pharma.shared.llm_cache import log_cache_usage
        from poc_pharma.shared.llm_client import AsyncAnthropic

        if _pre_client is None:
            _pre_client = AsyncAnthropic(timeout=8.0, max_retries=0)
        client = _pre_client
        msg = await asyncio.wait_for(client.messages.create(
            model=_follow(os.getenv("REVIEWER_PRECHECK_MODEL") or _bt.LITE),   # 预检跟着服务方后台指派走
            max_tokens=3,
            system=_PRE_PROMPT,
            messages=[{"role": "user",
                       "content": f"【用户问题】\n{question[:800]}\n\n【拟发回复】\n{reply[:2500]}"}],
        ), timeout=float(os.getenv("REVIEWER_PRECHECK_TIMEOUT_S", "5")))   # 压预检时限，两段串行最坏 30s
        try:
            log_cache_usage(msg, "reviewer_pre")
        except Exception:  # noqa: BLE001
            pass
        txt = "".join(getattr(b, "text", "") for b in msg.content
                      if getattr(b, "type", "") == "text").strip().lower()
        return "low" if txt.startswith("low") else "high"
    except Exception:  # noqa: BLE001
        return "high"
