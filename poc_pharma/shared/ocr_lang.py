"""本机认字的语种自动挑选（更多语种：繁体、日文、韩文、泰文、越南文 + 加的西班牙语、德语）。

原来本机 tesseract 一律用「简体 + 繁体 + 英文 + 马来语」一起认——语种越多越慢越容易认错（实测简体扫描件被认成繁体·记账），
也认不了日韩泰越西德。现在分两步（全在本机·不用模型·不调外部服务）：
  ① 先认「这是哪种文字」（tesseract 自带的文字方向与文字系统检测 OSD：Han / Japanese / Hangul / Thai / Latin …）；
  ② 按文字系统挑候选语种：汉字 → 简体、繁体各认一遍，**按平均把握度挑高的**（不再把简体认成繁体）；
     日文 / 韩文 / 泰文各用自己的语言包；拉丁字母 → 先英文 + 马来语认一遍，再看结果里有没有越南文 / 西班牙文 / 德文的特征字母，
     有就换那种语言包再认一遍。
没装的语言包自动跳过（老镜像照旧用原来那串）；运维显式配了 `OCR_LANG` → 完全按配置走（不自动挑）；`OCR_AUTO_LANG=0` 关掉。
语言包（Debian tesseract-ocr-jpn / kor / tha / vie / spa / deu·Apache-2.0）在主镜像 Dockerfile 里装。
"""
from __future__ import annotations

import os
import re
from typing import Any

CANDIDATES: dict[str, tuple[str, ...]] = {
    "Han": ("chi_sim+eng", "chi_tra+eng"),
    "Japanese": ("jpn+eng",),
    "Hangul": ("kor+eng",),
    "Korean": ("kor+eng",),
    "Thai": ("tha+eng",),
    "Latin": ("eng+msa",),
}
LATIN_REFINE: dict[str, str] = {"vie": "vie+eng", "spa": "spa+eng", "deu": "deu+eng"}
NEW_LANGS = ("jpn", "kor", "tha", "vie", "spa", "deu")   # 新加的语言包（Dockerfile 锁核对）

_VIE = re.compile(r"[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹĂÂĐÊÔƠƯ]")
_SPA_CH = re.compile(r"[ñÑ¿¡]")
_SPA_W = re.compile(r"\b(?:que|para|los|las|del|una|por|con|está|también|gracias|precio)\b", re.I)
_DEU_CH = re.compile(r"[ßäöüÄÖÜ]")
_DEU_W = re.compile(r"\b(?:und|der|die|das|nicht|mit|für|ist|ein|eine|bitte|danke)\b", re.I)


def auto_on() -> bool:
    if os.getenv("OCR_LANG"):
        return False                       # 运维显式配了语种 → 按配置走
    return (os.getenv("OCR_AUTO_LANG", "1") or "1").strip() != "0"


def installed() -> set[str]:
    try:
        import pytesseract
        return set(pytesseract.get_languages(config=""))
    except Exception:  # noqa: BLE001
        return set()


def _ok(lang: str, have: set[str]) -> bool:
    return bool(have) and all(x in have for x in lang.split("+"))


def latin_language(text: str) -> str:
    """拉丁字母文字里的越南文 / 西班牙文 / 德文特征 → vie / spa / deu；看不出 → ""。"""
    s = text or ""
    if len(_VIE.findall(s)) >= 3:
        return "vie"
    spa = len(_SPA_CH.findall(s)) * 3 + len(_SPA_W.findall(s))
    deu = len(_DEU_CH.findall(s)) * 2 + len(_DEU_W.findall(s))
    if max(spa, deu) < 3:
        return ""
    return "spa" if spa >= deu else "deu"


def script_of(img: Any) -> str:
    """tesseract OSD 认文字系统（Han / Japanese / Hangul / Thai / Latin …）；字太少 / 没装 osd → ""。"""
    try:
        import pytesseract
        d = pytesseract.image_to_osd(img, output_type=pytesseract.Output.DICT)
        return str(d.get("script") or "")
    except Exception:  # noqa: BLE001
        return ""


def _read(img: Any, lang: str) -> tuple[str, float]:
    """按某语种认一遍 → (文字, 平均把握度 0~100)。"""
    import pytesseract
    d = pytesseract.image_to_data(img, lang=lang, output_type=pytesseract.Output.DICT)
    words, confs = [], []
    line_key = None
    out: list[str] = []
    for i, t in enumerate(d.get("text") or []):
        k = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        if k != line_key and words:
            out.append(" ".join(words))
            words = []
        line_key = k
        t = str(t or "").strip()
        if t:
            words.append(t)
            try:
                c = float(d["conf"][i])
            except (TypeError, ValueError):
                c = -1.0
            if c >= 0:
                confs.append(c)
    if words:
        out.append(" ".join(words))
    return "\n".join(out).strip(), (sum(confs) / len(confs) if confs else 0.0)


def ocr_auto(img: Any, fallback_lang: str) -> tuple[str, str]:
    """一张图 → (文字, 实际用的语种串)。挑不出 / 失败 → 用 fallback_lang 认一遍。"""
    import pytesseract
    have = installed()
    script = script_of(img) if auto_on() else ""
    cands = [c for c in CANDIDATES.get(script, ()) if _ok(c, have)]
    if not cands:
        return (pytesseract.image_to_string(img, lang=fallback_lang) or "").strip(), fallback_lang
    best = ("", -1.0, cands[0])
    for c in cands:
        text, conf = _read(img, c)
        if conf > best[1]:
            best = (text, conf, c)
    text, conf, used = best
    if script == "Latin":
        sub = latin_language(text)
        lang2 = LATIN_REFINE.get(sub, "")
        if lang2 and _ok(lang2, have):
            t2, c2 = _read(img, lang2)
            if t2 and c2 >= conf - 5:          # 换成那种语言包后不比原来差太多就用它（特征字母才认得对）
                text, used = t2, lang2
    return text, used
