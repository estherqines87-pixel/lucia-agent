"""本轮用户原话的语种（英文客户实测）：系统固定回复 / 回复末尾的固定尾注按它选中 / 英 / 马。

为什么要「本轮」而不是「这一句」：经 Nova 进程内转派时，同事拿到的 message 是 Nova 写的 task，不是用户说的话——
英文用户的问题被转成一句中文 task，同事出口加的「📊 数据来源」就会按中文给。所以在**最外层**那位同事的 ask 入口
登记一次用户原话（scoped 装饰器·只在还没登记时登记、ask 返回时还原），本轮里各位同事、各个出口都按同一个语种。

判定口径（与 reply_lang 同一套·只多两条保守规则）：
- 原话末尾带界面发来的回复语言提示「(Please reply in English.)」/「(Sila balas dalam Bahasa Melayu.)」→ 照提示
  （界面按钮把中文指令交给同事时会带这一句·见 frontend LiquidChat）；
- 去掉链接 / 邮箱后：日文（假名）/ 韩文（谚文）/ 泰文 → en（E10·见下）；含汉字 → zh；两个字母以上的拉丁词不到两个
  （「1」「👍」「ok」「yes」）→ zh（判不出 = 与改前一样）；
- 其余 → reply_lang.lang_of（en / ms）。
固定文字只有中 / 英 / 马三套，判错时英文比中文更通用
- 日文（假名够多·见 `_script_lang`）、韩文、泰文的话判 en（原来日文因为有汉字判成 zh、韩 / 泰没有拉丁词「判不出」也落 zh）；
  中文里偶尔夹一个「の」不算日文（要两种以上平假名、且假名占汉字 + 假名的两成以上），汉字比谚文 / 泰文多的仍按中文；
- 拉丁词按带变音的拉丁字母切（越南语「Mẫu mới chạy rất êm」原来被声调字母拆成单字母、不到两个词落 zh）；
- 西 / 葡「anda」、波兰语「tak」与马来语同形——在 reply_lang 里降为弱信号（要两个弱词才算马来语）。
「用户自己说的话」= route_guard.own_words（去掉「先出方案 / 试验场」入口加的固定说明与附件读取内容）。

**没登记、也没给文字 = zh**：调用方拿到中文固定句，与改前逐字节相同（定时任务 / 后台推送 / 单测都是这条）。
纯函数 + contextvar，不联网、不调模型、绝不抛。
"""
from __future__ import annotations

import contextvars
import functools
import re
from collections.abc import Awaitable, Callable
from typing import Any

LANGS = ("zh", "en", "ms")

# 本轮语种（None = 本轮没人登记）；_SURE = 登记时判得出（False = 用户只回了「1」「👍」这类、先按中文——见 refine）
_LANG: contextvars.ContextVar[str | None] = contextvars.ContextVar("qk_turn_lang", default=None)
_SURE: contextvars.ContextVar[bool] = contextvars.ContextVar("qk_turn_lang_sure", default=False)
_Tok = tuple[contextvars.Token[str | None], contextvars.Token[bool]]

_CJK = re.compile(r"[㐀-鿿]")
# E10：带变音的拉丁字母也算字母（拉丁-1 补充 / 扩展 A·B / 越南语用的扩展附加区）
_LATIN_WORD = re.compile(r"[A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f\u1e00-\u1eff]{2,}")
_LINKS = re.compile(r"https?://\S+|www\.\S+|[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+", re.I)
# 界面发来的回复语言提示（frontend/src/LiquidChat.tsx 同一句）——只认末尾那一句
_HINT_EN = re.compile(r"\(\s*please\s+reply\s+in\s+english\.?\s*\)\s*$", re.I)
_HINT_MS = re.compile(r"\(\s*sila\s+balas\s+dalam\s+bahasa\s+melayu\.?\s*\)\s*$", re.I)
_MAX = 4000   # 判语种只看前这么多字（够判·不扫整份附件）


def _strip_tail(text: str) -> str:
    """网关拿到的「最后一条用户消息」末尾可能带「系统附加·本轮」块（当前时间等·中文）——那不是用户说的。"""
    try:
        from poc_pharma.shared.llm_cache import TURN_TAIL_MARK
        cut = text.find(TURN_TAIL_MARK)
        return text if cut < 0 else text[:cut]
    except Exception:  # noqa: BLE001
        return text


def words_of(message: Any) -> str:
    """本轮用户自己说的话（去掉先出方案 / 试验场固定说明与附件读取内容）。切不出 → 整条。永不抛。"""
    msg = str(message or "")
    try:
        from poc_pharma.shared.route_guard import own_words
        return own_words(msg)
    except Exception:  # noqa: BLE001
        return msg


def _script_lang(t: str) -> str | None:
    """日文 / 韩文 / 泰文 → "en"（固定文字没有这几种·英文比中文通用）；不是 → None。判定唯一一份在 reply_lang.script_lang。"""
    from poc_pharma.shared.reply_lang import script_lang
    return script_lang(t)


def _judge2(text: Any) -> tuple[str, bool]:
    """(语种, 判得出)。判不出 = ("zh", False)。"""
    try:
        t = _strip_tail(str(text or ""))
        tail = t.rstrip()[-80:]
        if _HINT_EN.search(tail):
            return "en", True
        if _HINT_MS.search(tail):
            return "ms", True
        t = _LINKS.sub(" ", t[:_MAX])
        if _script_lang(t):
            return "en", True
        if _CJK.search(t):
            return "zh", True
        if len(_LATIN_WORD.findall(t)) < 2:   # 合并统一（与 doc_lang 同口径）：只有一个拉丁词（「ok」「yes」）也算判不出
            return "zh", False
        from poc_pharma.shared.reply_lang import lang_of
        lang = lang_of(t)
        return (lang, True) if lang in LANGS else ("zh", False)
    except Exception:  # noqa: BLE001
        return "zh", False


def judge(text: Any) -> str:
    """一段用户原话 → zh / en / ms；判不出 → zh（= 与改前一样）。永不抛。"""
    return _judge2(text)[0]


def begin(message: Any) -> _Tok | None:
    """同事 ask 入口：本轮还没登记 → 按这条消息里用户自己说的话登记语种，返回还原用的 token；
    已登记（Nova 进程内转派到同事那一跳）→ 不覆盖、返回 None。永不抛。"""
    try:
        if _LANG.get() is not None:
            return None
        lang, sure = _judge2(words_of(message))
        return _LANG.set(lang), _SURE.set(sure)
    except Exception:  # noqa: BLE001
        return None


def end(token: _Tok | None) -> None:
    """ask 返回时还原（只还原自己登记的那一次）。永不抛。"""
    if token is None:
        return
    try:
        _SURE.reset(token[1])
        _LANG.reset(token[0])
    except Exception:  # noqa: BLE001 - 跨上下文还原不了：留着也只影响本任务里之后的固定句语种
        pass


def refine(text: Any) -> None:
    """本轮登记时判不出（用户只回了「1」「2」选上一轮反问里的一项）→ 用这一轮接着办的那句原话（反问前的原始请求）再判一次，
    判得出就改用它（英文用户选完序号，回复尾注不再落回中文）。本轮没登记 / 已判得出 → 什么都不做。永不抛。"""
    try:
        if _LANG.get() is None or _SURE.get():
            return
        lang, sure = _judge2(words_of(text))
        if sure:
            _LANG.set(lang)
            _SURE.set(True)
    except Exception:  # noqa: BLE001
        pass


def registered() -> bool:
    return _LANG.get() is not None


def current(text: Any = None) -> str:
    """本轮语种：登记过 → 登记的；没登记但给了文字 → 按这段文字里用户自己说的话判；都没有 → zh。永不抛。"""
    v = _LANG.get()
    if v is not None:
        return v
    if text is not None:
        return judge(words_of(text))
    return "zh"


def pick(table: dict[str, str], lang: str | None = None) -> str:
    """按语种取一句；缺该语种 → 中文（中文永远在）。"""
    lg = lang or current()
    return table.get(lg) or table.get("zh") or next(iter(table.values()), "")


def scoped[F: Callable[..., Awaitable[Any]]](fn: F) -> F:
    """装饰同事的 ask 入口：第一个字符串参数（或 message=）就是这一轮的用户原话。只在本轮还没登记时登记，返回时还原。"""
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        msg = kwargs.get("message")
        if msg is None:
            msg = next((a for a in args if isinstance(a, str)), "")
        tok = begin(msg)
        try:
            return await fn(*args, **kwargs)
        finally:
            end(tok)
    return wrapper  # type: ignore[return-value]


__all__ = ["LANGS", "begin", "current", "end", "judge", "pick", "refine", "registered", "scoped", "words_of"]
