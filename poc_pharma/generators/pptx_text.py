"""英文 / 马来语演示稿（python-pptx）的字体与防溢出。中文演示稿不经过这里（逐字节不变）。

- 字体：拉丁字 Arial，客户名 / 品名里的汉字由东亚字体 Microsoft YaHei 显示（与英马合同 contract_drafter 同一对）；
- 防溢出：英文、马来语比中文长，长品名 / 长卖点在默认 44 / 32 磅下会冲出占位框。按占位框的宽高估算折行后的行数，
  从大到小挑第一个放得下的字号（拉丁字按约 0.55 个字号宽、汉字等按 1 个字号宽、行高 1.2 倍——偏保守），
  同时开自动换行并标上「文字多了缩小以适应」（PowerPoint 打开时会再按实际字体收一次）。
  本机没有 LibreOffice，不能把幻灯片转成图核对；估算口径与核对结果写在交接 E8.md。
"""

# mypy: disable-error-code="no-untyped-call"

from __future__ import annotations

from typing import Any

LATIN_FONT = "Arial"
EAST_ASIA_FONT = "Microsoft YaHei"
TITLE_SIZES = (44, 36, 32, 28, 24, 20, 18)
BODY_SIZES = (24, 20, 18, 16, 14, 12)
_INSET_IN = 0.2      # 占位框左右 / 上下内边距合计（英寸·python-pptx 默认 0.1 + 0.1）


def _char_em(ch: str) -> float:
    if ch.isascii():
        return 0.3 if ch == " " else 0.55
    try:
        ch.encode("cp1252")
        return 0.55
    except UnicodeEncodeError:
        return 1.0


def lines_needed(text: str, pt: float, width_in: float) -> int:
    """这段文字在 pt 磅、宽 width_in 英寸的框里大约折成几行（按词折行；一个词比一行还长时按字硬折）。"""
    per_line = max(1.0, (width_in - _INSET_IN) * 72.0 / pt)    # 一行能放多少个「字号宽」
    total = 0
    for para in str(text or "").split("\n"):
        used, lines = 0.0, 1
        for word in para.split(" "):
            w = sum(_char_em(c) for c in word)
            gap = 0.3 if used > 0 else 0.0
            if used + gap + w <= per_line:
                used += gap + w
                continue
            if w <= per_line:
                lines += 1
                used = w
                continue
            # 一个词就比一行长：按字硬折
            if used > 0:
                lines += 1
                used = 0.0
            for c in word:
                cw = _char_em(c)
                if used + cw > per_line:
                    lines += 1
                    used = 0.0
                used += cw
        total += lines
    return total


def pick_size(text: str, width_in: float, height_in: float, sizes: tuple[int, ...], *, body: bool = False) -> int:
    """放得下的最大字号（都放不下 → 最小那档）。body：正文框（项目符号缩进约 0.4 英寸·每段段前约 0.2 行）。"""
    paras = str(text or "").count("\n") + 1
    for pt in sizes:
        lines = lines_needed(text, pt, width_in - (0.4 if body else 0.0)) + (0.2 * paras if body else 0.0)
        if lines * pt * 1.2 / 72.0 <= height_in - _INSET_IN:
            return pt
    return sizes[-1]


def _fonts(run: Any) -> None:
    from pptx.oxml.ns import qn
    run.font.name = LATIN_FONT
    rpr = run._r.get_or_add_rPr()
    ea = rpr.find(qn("a:ea"))
    if ea is None:
        ea = rpr.makeelement(qn("a:ea"), {})
        rpr.find(qn("a:latin")).addnext(ea)
    ea.set("typeface", EAST_ASIA_FONT)


def put(shape: Any, text: str, sizes: tuple[int, ...], *, body: bool = False) -> int:
    """把文字放进占位框：拉丁字体 + 东亚字体、按框大小挑字号、自动换行 + 缩小以适应。返回用的字号。"""
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.util import Emu, Pt
    tf = shape.text_frame
    tf.text = text
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    pt = pick_size(text, Emu(shape.width).inches, Emu(shape.height).inches, sizes, body=body)
    for p in tf.paragraphs:
        for r in p.runs:
            r.font.size = Pt(pt)
            _fonts(r)
    return pt
