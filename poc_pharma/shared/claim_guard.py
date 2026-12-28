"""二级合规守卫：绝对化用语 / 疗效保证 词表扫描（防 AI 瞎编的兜底网）。

定位 = **兜底网，非主防线**。主防线是"只注入核实知识 + 强化铁律"（结构上做不到编）。
本守卫只在万一漏网时，检测到绝对化/疗效保证用语 → 追加合规软化说明，避免违规绝对化外发。

与 filter_rx_price（处方药价格价格红线）**完全独立、互不影响**：那条管价格，这条管绝对化措辞。
"""
from __future__ import annotations

import re

# 医药强监管禁用的绝对化/疗效保证用语。保守起见只收最明确的几类，避免误伤正常表述。
_ABSOLUTE_TERMS: tuple[str, ...] = (
    "保证最低价", "保证有货", "绝对有货", "包治", "根治", "药到病除",
    "百分百", "100%", "绝对", "万无一失", "最佳疗效", "疗效保证", "彻底治愈",
)

_SOFT_NOTE = "（依合规要求，不作绝对化承诺，具体以企业核实资料为准）"
# 按本轮用户原话的语种给（shared/turn_lang·没登记 / 判不出 = 上面中文原句）——对外客服的英文 / 马来语访客原来也收到中文这句
_SOFT_NOTE_I18N = {
    "zh": _SOFT_NOTE,
    "en": "(As required for compliance, this is not an absolute promise; the company's verified information prevails.)",
    "ms": "(Mengikut keperluan pematuhan, ini bukan janji mutlak; maklumat yang disahkan oleh syarikat adalah terpakai.)",
}


# E10（十五种语言误报排查）：「100%」紧挨着材质名是成分说明，不是承诺——「100%纯棉」「100% cotton」「綿100%」「면 100%」
# 「ฝ้าย 100%」原来 15 种语言全中，对外客服 / 话术回复末尾都被追加一句合规说明。只认最常见的纺织 / 皮革材质，「疗效100%」
# 「100%有效」照旧算。
_COMPOSITION = re.compile(
    r"100\s*%\s*(?:的)?\s*(?:纯?棉|全棉|羊毛|羊绒|蚕丝|真丝|涤纶|亚麻|苎麻|尼龙|真皮|牛皮|cotton|wool|cashmere|silk|linen|polyester|"
    r"nylon|leather|katun|kapas|baumwolle|wolle|seide|leinen|algod[oó]n|algod[aã]o|lana|seda|lino|coton|laine|soie|lin|"
    r"cotone|seta|katoen|wol|zijde|linnen|bawe[lł]n\w*|we[lł]n\w*|jedwab\w*|l[aà]n|bông|lụa|len)(?![A-Za-z])"
    r"|(?:棉|綿|毛|면|울|실크|ฝ้าย|ขนสัตว์|ไหม)\s*100\s*%",
    re.I)


def scan_absolute_claims(text: str) -> list[str]:
    """返回文本里命中的绝对化/疗效保证用语（用于测试与告警）。"""
    t = text or ""
    hits = [w for w in _ABSOLUTE_TERMS if w in t]
    if "100%" in hits and "100%" not in _COMPOSITION.sub(" ", t):
        hits.remove("100%")
    return hits


def soften_absolute_claims(text: str) -> str:
    """命中绝对化/疗效保证用语 → 文末追加合规软化说明（兜底网，不删改原文）。

    没命中则原样返回。空文本安全返回。
    """
    if not text:
        return text
    if scan_absolute_claims(text):
        try:
            from poc_pharma.shared.turn_lang import pick
            note = pick(_SOFT_NOTE_I18N)
        except Exception:  # noqa: BLE001
            note = _SOFT_NOTE
        return text.rstrip() + "\n" + note
    return text
