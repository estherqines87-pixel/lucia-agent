"""对外固定话术选语种：中文 / 英文 / 马来语（确定性·零大模型）。

对外客服（网页 /chat）与海外四通道的固定话术（限流、垃圾拦截、欢迎语、返点/大单、转人工）原来只分中/英，
马来西亚客户用马来语来问，收到的是英文。这里按客户这句话判：含汉字 → zh；有马来语常用词 → ms；其余 → en。

马来语判定刻意保守：一个「只在马来语里出现」的词即可（berapa / harga / saya / boleh …），
泛用短词（ada / apa / dan / yang …）要两个以上才算——免得英文名字或单个缩写被误判。判错的代价只是
固定话术换了一种语言，绝不影响任何放行判定。
"""
from __future__ import annotations

import re

_CJK = re.compile(r"[㐀-鿿]")
# E10（十五种语言误报排查）：
# - 「anda」（西 / 葡「¿Cómo anda mi pedido?」）、「tak」（波兰语「Tak, poproszę」＝是的）与马来语同形，从强词降为弱词——
#   马来语里它们几乎总跟别的马来语词一起出现（「Anda ada stok?」「Tak ada」照样判 ms）；
# - 补几种马来语独有的常用词（全大写标题「TERMA DAN SYARAT」「JUALAN HEBAT 11.11 DAN 12.12」、营业时间「Isnin hingga
#   Jumaat」原来只有弱词 dan、判成英文）。
_MS_STRONG = re.compile(
    r"\b(berapa|harga|saya|awak|boleh|tidak|nak|mahu|hendak|untuk|dengan|terima\s+kasih|"
    r"tolong|sila|encik|puan|kami|kita|beli|belian|pembelian|pesanan|pukal|borong|diskaun|rebat|komisen|"
    r"pengedar|ejen|kedai|ubat|barang|hantar|penghantaran|bila|macam\s+mana|apa\s+khabar|selamat|"
    r"bagaimana|mengapa|kenapa|sahaja|juga|sudah|belum|lagi|sekarang|esok|semalam|manusia|kakitangan|"
    r"siapa|perlu|terma|syarat|jualan|hebat|percuma|waktu|hingga|sehingga|petang|isnin|selasa|rabu|khamis|jumaat|sabtu)\b",
    re.I)
_MS_WEAK = re.compile(r"\b(ada|apa|yang|dan|ini|itu|ke|di|dari|pada|atau|stok|produk|anda|tak)\b", re.I)
# E10：日文（假名）/ 韩文（谚文）/ 泰文——固定话术没有这几种语言，英文比中文通用（turn_lang 同一条）
_KANA = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_HIRA = re.compile(r"[\u3041-\u309f]")
_HANGUL_THAI = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f\u0e00-\u0e7f]")


def script_lang(text: str) -> str | None:
    """日文 / 韩文 / 泰文 → "en"；不是 → None。

    日文：假名至少 2 个、平假名至少两种（或通篇没有汉字），且假名占「汉字 + 假名」两成以上——中文网络用语里夹一个「の」不算。
    韩文 / 泰文：谚文 / 泰文字母至少 2 个且不比汉字少——中文里引一个韩国人名仍按中文。"""
    t = text or ""
    cjk = len(_CJK.findall(t))
    kana = len(_KANA.findall(t))
    if kana >= 2 and (len(set(_HIRA.findall(t))) >= 2 or cjk == 0) and kana * 5 >= kana + cjk:
        return "en"
    other = len(_HANGUL_THAI.findall(t))
    if other >= 2 and other >= cjk:
        return "en"
    return None


def lang_of(text: str) -> str:
    """zh / en / ms。空串 → en（海外通道的默认面）。"""
    t = text or ""
    if script_lang(t):
        return "en"
    if _CJK.search(t):
        return "zh"
    if _MS_STRONG.search(t):
        return "ms"
    if len({m.lower() for m in _MS_WEAK.findall(t)}) >= 2:
        return "ms"
    return "en"


def pick(texts: dict[str, str], lang: str) -> str:
    """按语种取话术；缺该语种 → 中文（中文永远在）。"""
    return texts.get(lang) or texts.get("zh") or next(iter(texts.values()), "")
