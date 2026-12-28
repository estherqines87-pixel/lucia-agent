"""图文设计生成器 - 极简版

Phase 4-B Tier 3
业界做法: 用 Pillow 生成简单营销图（产品卡片）
"""

# mypy: disable-error-code="no-untyped-call"

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

# 主题色
COLOR_BG = (255, 255, 255)         # 白底
COLOR_PRIMARY = (31, 78, 121)      # 深蓝（标题）
COLOR_ACCENT = (79, 129, 189)      # 蓝（强调）
COLOR_TEXT = (51, 51, 51)          # 深灰
COLOR_PRICE = (192, 0, 0)          # 红（价格）


# ── 中 / 英 / 马三种：标签按语种、拉丁字用 DejaVu
# 汉字交中文字体（agents 镜像带 Droid Sans Fallback）、按像素宽度折行 + 字号收缩防溢出。
# 中文改前是英文标签（Spec / Indication / Advantages）+ 页脚「AI Auto-Generated | Demo Card」+ 全用 DejaVu（汉字画成方块）、
# 价格裸数字（Price: 12.0）——现在中文标签、正常页脚、汉字能显示、价格带币种（money.fmt）。
_LATIN_BOLD_FONTS = ("DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
_LATIN_FONTS = ("DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
_CJK_FONTS = (
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",   # agents 镜像（Dockerfile cjkfont 阶段）
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",              # 开发机常见
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)
CARD_TEXT: dict[str, dict[str, str]] = {
    "zh": {"spec": "规格：", "use": "适用说明：", "adv": "核心卖点：", "price": "价格：",
           "footer": "由 AI 生成 | 重要信息请核对"},
    "en": {"spec": "Spec:", "use": "Suitable for:", "adv": "Highlights:", "price": "Price:",
           "footer": "AI-generated | Please verify important details"},
    "ms": {"spec": "Spesifikasi:", "use": "Sesuai untuk:", "adv": "Kelebihan:", "price": "Harga:",
           "footer": "Dijana oleh AI | Sila semak maklumat penting"},
}


def _first_font(cands: tuple[str, ...], size: int) -> Any:
    for c in cands:
        try:
            return ImageFont.truetype(c, size)
        except Exception:  # noqa: BLE001
            continue
    return None


def _latin_ok(ch: str) -> bool:
    try:
        ch.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


class _Mixed:
    """一种字号的混排字体：拉丁字（cp1252 能编码的）用 DejaVu，其余交中文字体（找不到中文字体 → 拉丁字体·与原来一样）。"""

    def __init__(self, size: int, bold: bool = True) -> None:
        self.latin = _first_font(_LATIN_BOLD_FONTS if bold else _LATIN_FONTS, size) or ImageFont.load_default()
        self.cjk = _first_font(_CJK_FONTS, size) or self.latin
        self.size = size
        self.bold = bold

    def _f(self, ch: str) -> Any:
        return self.latin if _latin_ok(ch) else self.cjk

    def width(self, text: str) -> float:
        return float(sum(self._f(c).getlength(c) for c in text))

    def draw(self, d: Any, xy: tuple[float, float], text: str, fill: Any) -> None:
        x, y = xy
        for c in text:
            f = self._f(c)
            d.text((x, y), c, fill=fill, font=f)
            x += f.getlength(c)


def _wrap(m: _Mixed, text: str, max_w: float, max_lines: int) -> list[str]:
    """按像素宽度折行（拉丁按词、汉字按字）；超过 max_lines 行 → 最后一行截断加「…」。"""
    tokens: list[str] = []
    for word in str(text or "").replace("\n", " ").split(" "):
        if not word:
            continue
        buf = ""
        for c in word:                       # 汉字等逐字成词，拉丁连写成一个词
            if _latin_ok(c):
                buf += c
            else:
                if buf:
                    tokens.append(buf)
                    buf = ""
                tokens.append(c)
        if buf:
            tokens.append(buf)
        tokens.append(" ")
    lines: list[str] = []
    cur = ""
    for t in tokens:
        if t == " ":
            cur = cur + " " if cur else cur
            continue
        if m.width(cur + t) <= max_w:
            cur += t
            continue
        if cur.strip():
            lines.append(cur.rstrip())
            cur = ""
        if m.width(t) <= max_w:
            cur = t
            continue
        for c in t:                          # 一个词就比一行长：按字硬折
            if cur and m.width(cur + c) > max_w:
                lines.append(cur)
                cur = ""
            cur += c
    if cur.strip():
        lines.append(cur.rstrip())
    if len(lines) > max_lines:
        last = lines[max_lines - 1]
        while last and m.width(last + "…") > max_w:
            last = last[:-1]
        lines = lines[:max_lines - 1] + [last.rstrip() + "…"]
    return lines


def _fit(text: str, max_w: float, max_lines: int, sizes: tuple[int, ...], bold: bool = True) -> tuple[_Mixed, list[str]]:
    """从大到小挑第一个能在 max_lines 行内放下的字号（都放不下 → 最小字号 + 截断）。"""
    m = _Mixed(sizes[-1], bold)
    for s in sizes:
        m = _Mixed(s, bold)
        lines = _wrap(m, text, max_w, 10_000)
        if len(lines) <= max_lines:
            return m, lines
    return m, _wrap(m, text, max_w, max_lines)


def _generate_card(product_data: dict[str, Any], output_path: Path, lang: str, width: int, height: int) -> Path:
    from poc_pharma.shared import doc_lang, money
    tx = CARD_TEXT[lang]
    sep = "" if lang == "zh" else " "        # 中文标签以全角冒号结尾、后面不空格
    bold = lang != "zh"                      # 中文字体只有常规体：中文卡片的拉丁字 / 数字也用常规体（粗细一致）
    img = Image.new("RGB", (width, height), COLOR_BG)
    draw = ImageDraw.Draw(img)
    inner = width - 60
    draw.rectangle([(0, 0), (width, 80)], fill=COLOR_PRIMARY)
    m, lines = _fit(str(product_data.get("company_name") or ""), inner, 1, (20, 18, 16, 14), bold)
    if lines:
        m.draw(draw, (30, 40 - m.size * 0.6), lines[0], (255, 255, 255))
    m, lines = _fit(str(product_data.get("product_name") or ""), inner, 2, (36, 32, 28, 24, 22), bold)
    y = 105.0
    for ln in lines:
        m.draw(draw, (30, y), ln, COLOR_PRIMARY)
        y += m.size * 1.2
    y = max(y + 8, 190.0)
    spec = doc_lang.kb_fixed(product_data.get("spec") or "", lang)
    m, lines = _fit(f"{tx['spec']}{sep}{spec}", inner, 1, (20, 18, 16), bold)
    m.draw(draw, (30, y), lines[0] if lines else "", COLOR_TEXT)
    y += 34
    use = doc_lang.kb_fixed(product_data.get("indication") or "", lang)
    m, lines = _fit(f"{tx['use']}{sep}{use}", inner, 2, (20, 18, 16), bold)
    for ln in lines:
        m.draw(draw, (30, y), ln, COLOR_TEXT)
        y += m.size * 1.25
    top = max(y + 10, 285.0)
    draw.rectangle([(30, top), (width - 30, top + 150)], outline=COLOR_ACCENT, width=2)
    _Mixed(20, bold).draw(draw, (50, top + 12), tx["adv"], COLOR_ACCENT)
    adv = doc_lang.kb_fixed(product_data.get("advantage") or "", lang)
    m, lines = _fit(adv, width - 100, 4, (18, 16, 15, 14), bold=False)
    ly = top + 44
    for ln in lines:
        m.draw(draw, (50, ly), ln, COLOR_TEXT)
        ly += m.size * 1.35
    price = product_data.get("price")
    if price:                                # 价格红线：受管制品 lookup_price 恒 None → 不画（与中文版同一条件）
        try:
            ptxt = money.fmt(float(price))
        except (TypeError, ValueError):
            ptxt = str(price)
        m, lines = _fit(f"{tx['price']}{sep}{ptxt}", inner, 1, (32, 28, 24), bold)
        m.draw(draw, (30, top + 170), lines[0] if lines else "", COLOR_PRICE)
    draw.rectangle([(0, height - 50), (width, height)], fill=COLOR_PRIMARY)
    _Mixed(14, bold).draw(draw, (30, height - 35), tx["footer"], (255, 255, 255))
    img.save(str(output_path), "PNG")
    return output_path


def generate_product_card(
    product_data: dict[str, Any],
    output_path: Path,
    width: int = 800,
    height: int = 600,
) -> Path:
    """生成产品营销卡片（PNG）

    Args:
        product_data: 产品数据 dict，含:
            - product_name: 产品名
            - spec: 规格
            - indication: 适用说明
            - advantage: 优势
            - price: 价格（可选）
            - company_name: 企业名
            - lang: 可选 en / ms；没有 / 认不出 = 中文

    Returns:
        生成的 PNG 路径
    """
    from poc_pharma.shared.doc_lang import norm as _norm_lang
    return _generate_card(product_data, output_path, _norm_lang(product_data.get("lang")), width, height)


if __name__ == "__main__":
    demo = {
        "company_name": "Healthcare Pharma Demo Group",
        "product_name": "Nifedipine Sustained-Release",
        "spec": "10mg x 30 tablets",
        "indication": "Primary Hypertension",
        "advantage": "Sustained-release formula. Once daily dosing. Better compliance. Reduces BP variability.",
        "price": "VIP 18.50 / box",
    }

    out_dir = Path(__file__).parent.parent / "mock_data" / "demo_outputs"
    out_dir.mkdir(exist_ok=True, parents=True)
    out_path = out_dir / "demo_product_card.png"

    generate_product_card(demo, out_path)
    print("✅ 生成产品卡片: " + str(out_path))
    print("  大小: " + str(out_path.stat().st_size) + " bytes")
