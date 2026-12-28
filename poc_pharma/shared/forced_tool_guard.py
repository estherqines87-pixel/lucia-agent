"""「强制选工具」落空时的代码兜底。

为什么：新一代旗舰（brain_tiers.MAX55·默认、中央现役）不认 tool_choice any / tool——model_compat 把它改成auto + 一条「
本轮工具要求」，llm_client 只多试一次；网关替旧版客户端改写时一次都不重试。模型这时仍可能不调工具、直接用文字作答：编
出来的价格 / 营收数字 / 「已改好」会原样到用户面前（filter_rx_price 只在工具结果带标记时拦，没调工具就没有标记）。提示
词压不住，所以在同事层用代码兜：

- forced_missed(resp, tool_choice)：调用方**本来要求了**强制选工具、回复里却没有（对应的）工具调用——按请求时的
  要求判，与是谁把请求改写成 auto 的无关（客户端 model_compat 适配、网关改写都认）。
- needs_data_reply(answer, numbers=…)：本轮**一个工具都没调**的回答里有价格写法 / 受管制品名（/ 经营数字）→ 返回原因，
  调用方把回答换成 NO_DATA_REPLY（固定话术·无数字无品名·锁 test_v1113_audit_ai_forced）。
- Iris / Esther 也接这一道（首调不强制，所以是「本轮一个工具都没真执行」就核）。这两位常要复述用户自己这一轮给的数字（
  改价前的反问、照用户给的材料写一段话 / 总结一份上传的文件）——那不是凭印象报价：needs_data_reply(given=…) 把回答里**
  与本轮用户给的文字里逐个相同的数字**先遮掉再判价格 / 经营数字（given_text 取本轮原话 + 文字块里的附件读取内容，转派
  材料里的「对话前情」不算）；受管制品名照旧不豁免。不传 given（Aria / Atlas）= 与原来逐字节相同。运维回退：
  NO_TOOL_GUARD_WORKERS=0（只关 Iris / Esther 这两处）。
- 这两位首调不强制，「没调工具」的正常回答很多，原样照搬误伤重——Esther 不再判经营数字（「有 7 位 AI 同事」「还有 3 件
  事」「精简一下刚才的汇总」都中）；传了 given 的这条路另有三处收口（不传 = 原判定）：
  ① 举例里的数字不算（「你可以这样说：「把 XX 的正常价改成 ¥100」」）；② 讲发票 / 税的句子里的金额不算报价
  （「税率 13%，满 1000 元起开」·句子里有价格词或币种符号的照判）；③ 受管制品名 / 品类名是用户这一轮自己说的、
  回答里又没有任何价格写法和数字 → 不换（「帮我写一段话提醒团队：受管制品类不许对外报价」）。固定话术按用户这句话的语种给中 / 英 / 马。
- ForcedToolMissedError：Nova 合成不出转派时抛出，交 reply_with_retry 再试；用尽给 NO_DATA_REPLY（异常带 qk_fallback）。

价格红线正交：只**调用** rx_filter._PRICE_PATTERNS / rx_categories.sensitive_categories / kb_tool._rx_product_names（只读），
不改它们任何判定；本模块是防御纵深（数据层 null 价 + 输出层 filter_rx_price 仍是承重门）。
"""
from __future__ import annotations

import os
import re
import unicodedata
from typing import Any

# 固定安全话术：无数字、无产品名、无币种（物理上不可能带出任何价格）。口径＝「现在确认不了 + 缺什么 + 你可以…」。
NO_DATA_REPLY = ("这个我现在确认不了——缺的是系统里现查的数据（这次没有查成），我不凭印象报价格或数字。"
                 "你可以再发一次，我会先查系统再答。")

# 经营数字（Atlas 销售意图首调必查却没查时用）：金额单位 / 百分比 / 数量单位
_NUMBER_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?\s*(?:万|亿|千|%|％|件|盒|单|笔|箱|瓶|支|位|个客户)")


class ForcedToolMissedError(RuntimeError):
    """强制派工最终没调工具、又认不出该交哪位同事 → 不把文字当最终答复；reply_with_retry 再试，用尽回 qk_fallback。"""

    qk_fallback = NO_DATA_REPLY


def tool_names(resp: Any) -> list[str]:
    """一次模型回应里的工具调用名（思考块 / 文字块不算）。"""
    return [str(getattr(b, "name", "") or "") for b in (getattr(resp, "content", None) or [])
            if getattr(b, "type", None) == "tool_use"]


def forced_missed(resp: Any, tool_choice: Any) -> bool:
    """调用方要求了强制选工具（any / tool）、这次回应里却没有（对应的）工具调用。没要求强制 → False。"""
    if not isinstance(tool_choice, dict) or tool_choice.get("type") not in ("any", "tool"):
        return False
    names = tool_names(resp)
    if tool_choice.get("type") == "tool":
        return str(tool_choice.get("name") or "") not in names
    return not names


async def _rx_names() -> set[str]:
    try:
        from poc_pharma.shared.kb_tool import _rx_product_names
        return set(await _rx_product_names())
    except Exception:  # noqa: BLE001 - 名单取不到：只按价格写法与品类名判（不误杀也不放宽价格那条）
        return set()


# ── 本轮用户自己给的数字（Iris / Esther 用）──────────────────────────────────────────────
_NUM_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)?")
_GIVEN_MAX = 200_000          # 本轮材料最多看这么多字（转派材料封顶 8 万字·留足余量）
_MASK = "※"                   # 遮掉的数字换成它（不是数字、不是币种符号——价格写法 / 经营数字两组判定都认不出）


def _norm_num(tok: str) -> str:
    """数字写法归一：全角转半角、去千分位逗号、去小数末尾的零（「5,000」「5000.0」「５０００」是同一个数）。"""
    s = unicodedata.normalize("NFKC", tok).replace(",", "")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def given_text(message: Any, content_blocks: Any = None) -> str:
    """本轮用户自己给的文字：原话（含附件读取内容）+ 内容块里的文字块。转派材料里「对话前情」那一段不算
    （前情是以前的轮次——以前报过的价不能当这一轮的依据，价格要现查）。图片 / 原件块没有文字，不参与。永不抛。"""
    try:
        parts: list[str] = [str(message or "")]
        if isinstance(content_blocks, list):
            from poc_pharma.shared.handoff_context import PACK_HEAD
            for b in content_blocks:
                if isinstance(b, dict) and b.get("type") == "text":
                    t = str(b.get("text") or "")
                    cut = t.find(PACK_HEAD)
                    parts.append(t if cut < 0 else t[:cut])
        return "\n".join(parts)[:_GIVEN_MAX]
    except Exception:  # noqa: BLE001 - 取不到：当用户什么数字都没给（从严）
        return ""


def _mask_given(text: str, given: str) -> str:
    """把回答里「本轮用户给的文字里逐个相同的数字」遮掉；别的数字原样留着（照判）。"""
    have = {_norm_num(m.group(0)) for m in _NUM_TOKEN.finditer(unicodedata.normalize("NFKC", given))}
    if not have:
        return text
    return _NUM_TOKEN.sub(lambda m: _MASK if _norm_num(m.group(0)) in have else m.group(0), text)


# ── 首调不强制的同事（传了 given 的那条路）：正常回答里常见、但不是「凭印象报价」的两种写法 ──────────────────
# ① 举例：「比如 / 例如 / 你可以这样说」后面紧跟的引号里的内容是示范句，里面的数字不是在报哪个产品的价
_EXAMPLE_QUOTE = re.compile(
    r"(?:比如|例如|举例|举个例子|这样说|这么说|可以说|可以这样|such as|for example|e\.g\.|contoh(?:nya)?)"
    r"[^「」“”\"\n]{0,12}(?:「[^」\n]{1,120}」|“[^”\n]{1,120}”|\"[^\"\n]{1,120}\")", re.I)
# ② 讲发票 / 税的句子：金额是开票门槛、税额这类，不是报价——句子里有价格词或币种符号的不算这一类（照判）
_TAX_WORDS = re.compile(r"发票|开票|税率|税点|增值税|专票|普票|invoices?|tax rate|cukai|invois", re.I)
_PRICE_WORDS = re.compile(r"价|折扣|优惠|[¥￥$€]|(?<![A-Za-z])(?:RM|MYR|USD|EUR|CNY|RMB|AUD|SGD)(?![A-Za-z])|pric|quot|harga", re.I)
_SENTENCE = re.compile(r"[^。！？!?\n；;]+[。！？!?\n；;]?")
_ANY_NUMBER = re.compile(r"\d|[一二三四五六七八九十百千万两〇零]+\s*(?:元|块|毛|角)")


def _mask_digits(seg: str) -> str:
    return _NUM_TOKEN.sub(_MASK, seg)


def _mask_benign(text: str) -> str:
    """把「举例里的数字」「讲发票 / 税的句子里的金额」遮掉（只在传了 given 的那条路用）。"""
    out = _EXAMPLE_QUOTE.sub(lambda m: _mask_digits(m.group(0)), text)
    return _SENTENCE.sub(
        lambda m: _mask_digits(m.group(0)) if _TAX_WORDS.search(m.group(0)) and not _PRICE_WORDS.search(m.group(0))
        else m.group(0), out)


def _rx_said_by_user(text: str, given: str, hits: list[str]) -> bool:
    """受管制品名 / 品类名都是用户这一轮自己说的、回答里又没有任何价格写法和数字 → 只是在照着说，不算凭印象报。"""
    if not given or not hits or not all(h in given for h in hits):
        return False
    from poc_pharma.shared.rx_filter import _PRICE_PATTERNS
    plain = unicodedata.normalize("NFKC", text)
    return not any(p.search(plain) for p in _PRICE_PATTERNS) and not _ANY_NUMBER.search(plain)


# 固定话术的英文 / 马来语（与中文那一句同一个意思：现在确认不了 + 缺什么 + 你可以…·同样无数字无币种）
_NO_DATA_I18N = {
    "en": ("I can't confirm this right now. What's missing is data looked up live in the system (the lookup did not "
           "happen this time), and I don't quote prices or figures from memory. "
           "Please send it again and I'll check the system before answering."),
    "ms": ("Saya belum dapat mengesahkan perkara ini sekarang. Yang kurang ialah data yang disemak terus daripada sistem "
           "(semakan tidak dibuat kali ini); saya tidak menyebut harga atau angka berdasarkan ingatan. "
           "Sila hantar sekali lagi; saya akan semak sistem dahulu sebelum menjawab."),
}
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")


def no_data_reply_for(lang: str) -> str:
    """按语种取固定话术：zh / 认不出的语种 → NO_DATA_REPLY（逐字不变）。"""
    return _NO_DATA_I18N.get(str(lang or ""), NO_DATA_REPLY)


def no_data_reply(message: Any = None) -> str:
    """固定话术按用户这句话的语种给：含汉字 / 判不出 → 中文那一句（NO_DATA_REPLY·逐字不变）；英文 / 马来语 → 对应译文。永不抛。
    本轮登记过用户原话（shared/turn_lang·Nova 转派时同事拿到的 message 是 Nova 写的 task）→ 按登记的本轮语种；没登记 →
    按传进来的这句话判；什么都没有 → 中文。"""
    try:
        from poc_pharma.shared import turn_lang
        if turn_lang.registered() or message is None:
            return no_data_reply_for(turn_lang.current())
        t = str(message or "")[:4000]
        if not _LATIN_WORD.search(t):
            return NO_DATA_REPLY
        return no_data_reply_for(turn_lang.current(t))
    except Exception:  # noqa: BLE001
        return NO_DATA_REPLY


def workers_on() -> bool:
    """Iris / Esther 这两处的运维回退开关（默认开；NO_TOOL_GUARD_WORKERS=0 = 这两位回到没有这一道）。"""
    return (os.getenv("NO_TOOL_GUARD_WORKERS", "1") or "1").strip() != "0"


async def needs_data_reply(answer: str, *, numbers: bool = False, given: str = "") -> str:
    """没查任何工具的回答该不该换成 NO_DATA_REPLY：返回原因（price / number / rx），空串 = 不用换。永不抛（判不了 = price·从严）。
    given：本轮用户自己给的文字（given_text）——回答里与它逐个相同的数字不算凭印象报的（只对价格 / 经营数字两条）；
    传了 given 另有三处收口（举例里的数字 / 讲发票与税的句子里的金额 / 用户自己说的受管制品名且回答里没有价格与数字）。
    不传 = 原判定（逐字节相同）。"""
    text = str(answer or "")
    if not text.strip():
        return ""
    try:
        probe = _mask_benign(_mask_given(text, given)) if given else text
        from poc_pharma.shared.rx_filter import _PRICE_PATTERNS
        if any(p.search(probe) for p in _PRICE_PATTERNS):
            return "price"
        if numbers and _NUMBER_RE.search(probe):
            return "number"
        from poc_pharma.shared.rx_categories import sensitive_categories
        hits = [c for c in sensitive_categories() if c and c in text]
        hits += [n for n in await _rx_names() if n and n in text]
        if hits and not _rx_said_by_user(text, given, hits):
            return "rx"
        return ""
    except Exception:  # noqa: BLE001
        return "price"


def note(agent: str, why: str) -> None:
    """留痕（只记同事与原因词·绝不记原文）。永不抛。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("forced_tool_unanswered", agent=agent, why=why[:40])
    except Exception:  # noqa: BLE001
        pass


# ── 网关侧：旧版客户端没有上面的同事层兜底，网关替它把强制选工具改成 auto 时在这里兜 ──────────
# 网关不连客户的库：受管制品类只认出厂默认名单 + 价格写法 + 「已办成」宣称（与 route_guard 看回答的两条同一组判定）。
def risky_text(text: str) -> str:
    """强制选工具落空的那段文字该不该换掉：价格写法 → price；「已改好 / 已生效」类宣称 → claim；默认受管制品类名 → rx。
    都没有 → 空串（寒暄等照常给）。判不了 → price（从严）。"""
    t = str(text or "")
    if not t.strip():
        return ""
    try:
        from poc_pharma.shared.rx_filter import _PRICE_PATTERNS
        if any(p.search(t) for p in _PRICE_PATTERNS):
            return "price"
        from poc_pharma.shared.action_claim_guard import guard_action_claims
        if guard_action_claims(t, set()) != t:
            return "claim"
        from poc_pharma.shared.rx_categories import sensitive_categories
        if any(c and c in t for c in sensitive_categories()):
            return "rx"
        return ""
    except Exception:  # noqa: BLE001
        return "price"


def json_forced_missed(data: Any, forced: Any) -> bool:
    """网关拿到的上游回包（JSON）：要求了强制选工具、却没有（对应的）工具调用。拒答 / 截断不算（照原样回）。"""
    if not isinstance(data, dict) or data.get("stop_reason") not in ("end_turn", "stop_sequence", "tool_use"):
        return False
    if not isinstance(forced, dict) or forced.get("type") not in ("any", "tool"):
        return False
    names = [str(b.get("name") or "") for b in _json_blocks(data) if b.get("type") == "tool_use"]
    if forced.get("type") == "tool":
        return str(forced.get("name") or "") not in names
    return not names


def _json_blocks(data: dict[str, Any]) -> list[dict[str, Any]]:
    c = data.get("content")
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []


def json_safe_reply(data: dict[str, Any], message: Any = None) -> tuple[dict[str, Any], str]:
    """落空回包里的文字有风险 → 返回 (文字换成 NO_DATA_REPLY 的新回包, 原因)；没风险 → (原回包, "")。思考块原样保留。
    message：这次请求里最后一条用户消息（网关传·E2）——固定话术按它的语种给；不传 / 判不出 = 中文原句。"""
    raw = data.get("content")
    blocks: list[Any] = list(raw) if isinstance(raw, list) else []
    text = "".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    why = risky_text(text)
    if not why:
        return data, ""
    out_blocks: list[Any] = []
    placed = False
    for b in blocks:
        if isinstance(b, dict) and b.get("type") == "text":
            if not placed:
                out_blocks.append({"type": "text", "text": no_data_reply(message) if message else NO_DATA_REPLY})
                placed = True
            continue
        out_blocks.append(b)
    return {**data, "content": out_blocks}, why


__all__ = ["NO_DATA_REPLY", "ForcedToolMissedError", "forced_missed", "given_text", "json_forced_missed",
           "json_safe_reply", "needs_data_reply", "no_data_reply", "no_data_reply_for", "note", "risky_text",
           "tool_names", "workers_on"]
