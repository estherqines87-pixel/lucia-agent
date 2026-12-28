"""表格还原成 Excel。

输入：扫描件 / 照片 / PDF 里的表格。输出：一个 xlsx——
- 单元格文字按原表的行列还原（合并单元格照合并）；数字列转成真数字（前导零 / 12 位以上的编号 / 手机号 / 证件号保持文字），
  百分比、带货币符号的金额带格式——还原出来的表能直接拿去算（对话里的计算环境把它当「同事生成的文件」接着用）；
- **原表里的图片保留**：按版面找出表格线 → 每个格子判断是不是图片（颜色多、中间调占比高，不是白底黑字）→ 裁下来嵌进 Excel
  对应的格子；表格线找不到 / 格子数和识别出的行列数对不上 → 图片放在表格右边并写明「约在第几行」，绝不悄悄丢掉；
- **认不准的格子标黄 + 批注**：识别结果里带【看不清】/ 问号 / 数字列里夹了像 O、l 的字母 → 黄底「请核对原图」；
- 「说明」页：来源、用的哪种识别（本机 / 云端）、标黄格子清单、只读了前几页等。

价格红线：含受管制品名的行，钱类列（表头像「单价 / 金额」）与带价格写法的格子一律「【依规不显示】」、这一行的图片不嵌
（受管制名单 = compute_guard.restricted_names 宽名单·只读调用；名单读不到 → 所有钱类格与带价格写法的格子全隐藏）；
给 AI 同事看的文字摘要另过 rx_scrub。写进 Excel 的字符串一律按文字存（以 = 开头的也不会变成公式）。
"""
from __future__ import annotations

import html as _html
import io
import os
import re
from dataclasses import dataclass, field
from typing import Any

MAX_CELLS = int(os.getenv("TABLE_RESTORE_MAX_CELLS", "20000"))   # 一页最多还原多少格（防异常输出撑爆）
MAX_SPAN = 200
MAX_PICS = int(os.getenv("TABLE_RESTORE_MAX_PICTURES", "40"))    # 一份文件最多嵌多少张图
PIC_MAX_SIDE = 240                                                # 嵌进格子的图最长边（像素）
UNSURE_FILL = "FFF59D"                                            # 标黄（浅黄·与界面「请确认」同色系）
UNSURE_NOTE = "识别没把握，请对照原图核对"
PLACEHOLDER = "【依规不显示】"


@dataclass
class Cell:
    r: int
    c: int
    rs: int = 1
    cs: int = 1
    text: str = ""
    unsure: bool = False
    why: str = ""


@dataclass
class Table:
    cells: list[Cell] = field(default_factory=list)
    n_rows: int = 0
    n_cols: int = 0
    rx_cols: set[int] = field(default_factory=set)   # 价格红线：表头含受管制名的列（转置表·guard_table 填）

    def at(self, r: int, c: int) -> Cell | None:
        for x in self.cells:
            if x.r == r and x.c == c:
                return x
        return None

    def grid(self) -> list[list[str]]:
        g = [["" for _ in range(self.n_cols)] for _ in range(self.n_rows)]
        for x in self.cells:
            if x.r < self.n_rows and x.c < self.n_cols:
                g[x.r][x.c] = x.text
        return g


# ── 1. 解析识别结果（HTML <table> / 文档模型的 <fcel> 标记 / Markdown 表格）──────────────────
_TR = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_TD = re.compile(r"<t([dh])\b([^>]*)>(.*?)</t[dh]>", re.S | re.I)
_SPAN = {"rs": re.compile(r"rowspan\s*=\s*[\"']?(\d+)", re.I), "cs": re.compile(r"colspan\s*=\s*[\"']?(\d+)", re.I)}


def _cell_text(fragment: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", fragment or "", flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return _html.unescape(s).strip()


def _finish(cells: list[Cell]) -> Table:
    if not cells:
        return Table()
    return Table(cells, max(x.r + x.rs for x in cells), max(x.c + x.cs for x in cells))


def parse_html_table(block: str) -> Table:
    """一个 <table>…</table> → Table（rowspan / colspan 按占位格还原）。"""
    occupied: set[tuple[int, int]] = set()
    cells: list[Cell] = []
    for r_i, row in enumerate(_TR.findall(block or "")):
        c_i = 0
        for m in _TD.finditer(row):
            attrs = m.group(2) or ""
            spans = {}
            for k, rx in _SPAN.items():
                mm = rx.search(attrs)
                spans[k] = max(1, min(MAX_SPAN, int(mm.group(1)))) if mm else 1
            while (r_i, c_i) in occupied:
                c_i += 1
            cells.append(Cell(r_i, c_i, spans["rs"], spans["cs"], _cell_text(m.group(3))))
            for dr in range(spans["rs"]):
                for dc in range(spans["cs"]):
                    occupied.add((r_i + dr, c_i + dc))
            c_i += spans["cs"]
            if len(cells) > MAX_CELLS:
                return _finish(cells)
    return _finish(cells)


_MD_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _md_cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    parts = re.split(r"(?<!\\)\|", s)
    return [p.replace("\\|", "|").strip() for p in parts]


def parse_markdown_tables(text: str) -> list[Table]:
    """文字里连续的「| a | b |」行 → 一张张 Table（分隔行 |---| 跳过）。"""
    out: list[Table] = []
    block: list[str] = []

    def _flush() -> None:
        rows = [ln for ln in block if not _MD_SEP.match(ln)]
        if len(rows) >= 1 and any(len(_md_cells(r)) >= 2 for r in rows):
            cells = [Cell(i, j, text=t) for i, r in enumerate(rows) for j, t in enumerate(_md_cells(r))]
            out.append(_finish(cells[:MAX_CELLS]))
        block.clear()

    for ln in (text or "").splitlines():
        if ln.strip().startswith("|") and ln.count("|") >= 2:
            block.append(ln)
        else:
            if block:
                _flush()
    if block:
        _flush()
    return out


def parse_tables(text: str) -> list[Table]:
    """识别服务 / 云端看图的输出 → 其中所有表格。"""
    s = text or ""
    if "<table" in s.lower():
        tabs = [parse_html_table(m.group(0)) for m in re.finditer(r"<table\b.*?</table>", s, re.S | re.I)]
        return [t for t in tabs if t.cells]
    if "<fcel>" in s or "<nl>" in s or "<lcel>" in s:
        from poc_pharma.shared.kb_vision import table_tokens_to_md
        s = table_tokens_to_md(s)
    return [t for t in parse_markdown_tables(s) if t.cells]


# ── 2. 认不准的格子（表格这一路）─────────────────────────────────────
_UNSURE_TXT = re.compile(r"【看不清】|看不清|\[\?\]|[?？]{2,}|^[?？]$|□|�|\(\?\)|（\?）")
_NUMERIC = re.compile(r"^[-+]?(?:[¥￥$€£]|RM|S\$|A\$)?\s*\d[\d,]*(?:\.\d+)?\s*[%％]?$")
_LOOKALIKE = re.compile(r"[OoIlSsBZ]")


def _numeric(s: str) -> bool:
    return bool(_NUMERIC.match((s or "").strip()))


def mark_unsure(t: Table) -> int:
    """原地标黄：明说看不清的、数字列里夹了像字母的字符的。返回标了几格。"""
    n = 0
    for x in t.cells:
        if x.text and _UNSURE_TXT.search(x.text):
            x.unsure, x.why = True, "识别结果里写了看不清"
    for c in range(t.n_cols):
        col = [x for x in t.cells if x.c == c and x.r > 0 and x.text and not x.unsure]
        if len(col) < 3:
            continue
        nums = sum(_numeric(x.text) for x in col)
        if nums / len(col) < 0.6:
            continue
        for x in col:
            if not _numeric(x.text) and re.search(r"\d", x.text) and _LOOKALIKE.search(x.text) and not x.unsure:
                x.unsure, x.why = True, "数字里夹着像字母的字符（如 O 和 0、l 和 1）"
    for x in t.cells:
        n += x.unsure
    return n


# ── 3. 单元格取值（数字 / 百分比 / 金额 / 文字）──────────────────────────────────
_THOUSANDS = re.compile(r"^-?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_CUR = re.compile(r"^(-)?\s*([¥￥$€£]|RM|S\$|A\$)\s*(-)?\s*(\d[\d,]*(?:\.\d+)?)$")


def cell_value(text: str) -> tuple[Any, str | None]:
    """格子文字 → (写进 Excel 的值, 数字格式或 None)。拿不准的一律按文字存（宁可不算也不算错）。"""
    s = (text or "").strip()
    if not s:
        return None, None
    m = _CUR.match(s)
    if m:
        num = m.group(4)
        if _THOUSANDS.match(num) or re.fullmatch(r"\d+(?:\.\d+)?", num):
            v = float(num.replace(",", ""))
            if m.group(1) or m.group(3):
                v = -v
            sym = m.group(2).replace("￥", "¥")
            return v, f'"{sym}"#,##0.00'
        return s, None
    pm = re.fullmatch(r"([-+]?\d+(?:\.(\d+))?)\s*[%％]", s)
    if pm:
        dec = len(pm.group(2) or "")
        return float(pm.group(1)) / 100.0, "0" + ("." + "0" * dec if dec else "") + "%"
    t = s.replace(",", "") if _THOUSANDS.match(s) else s
    body = t.lstrip("+-")
    if re.fullmatch(r"\d+", body):
        if (len(body) > 1 and body.startswith("0")) or len(body) >= 12:
            return s, None                                   # 编号 / 手机号 / 证件号：保持文字
        v = int(t)
        return v, ("#,##0" if _THOUSANDS.match(s) else None)
    if re.fullmatch(r"\d*\.\d+", body):
        if body.startswith("0") and not body.startswith("0."):
            return s, None
        dec = len(body.split(".", 1)[1])
        return float(t), (("#,##0." if _THOUSANDS.match(s) else "0.") + "0" * dec)
    return s, None


# ── 4. 版面：表格线与图片格 ─────────────────────────────────────────────────────
def _positions(mask_1d: Any, gap: int = 3) -> list[int]:
    import numpy as np
    idx = np.nonzero(mask_1d)[0]
    if idx.size == 0:
        return []
    out: list[int] = []
    start = prev = int(idx[0])
    for v in idx[1:]:
        v = int(v)
        if v - prev > gap:
            out.append((start + prev) // 2)
            start = v
        prev = v
    out.append((start + prev) // 2)
    return out


def detect_grid(img: Any) -> tuple[list[int], list[int]] | None:
    """找表格线 → (横线 y 坐标们, 竖线 x 坐标们)（原图坐标）。线少于 2 条 → None。
    做法：暗像素（比整体亮度暗 35 以上）在一行里连成占宽度 1/6 以上的长条 = 横线（先上下各膨胀 1 像素，扛轻微倾斜）。"""
    import numpy as np
    g = np.asarray(img.convert("L"), dtype=np.int16)
    h, w = g.shape
    if h < 40 or w < 40:
        return None
    thr = max(60, min(190, int(g.mean()) - 35))
    dark = (g < thr).astype(np.int32)

    def _lines(m: Any, axis: int, length: int) -> list[int]:
        # 只留「细」的暗线：上下（竖线则左右）4 像素外**两边都不暗**才算线——大块暗区（照片 / 色块）的内部和边沿都不算
        t = 4
        thick = np.ones_like(m)
        if axis == 1:
            thick[t:-t, :] = m[:-2 * t, :] | m[2 * t:, :]
        else:
            thick[:, t:-t] = m[:, :-2 * t] | m[:, 2 * t:]
        m = m & (1 - thick)
        d = m.copy()
        if axis == 1:
            d[1:, :] |= m[:-1, :]
            d[:-1, :] |= m[1:, :]
        else:
            d[:, 1:] |= m[:, :-1]
            d[:, :-1] |= m[:, 1:]
        cs = np.cumsum(d, axis=axis)
        if axis == 1:
            run = cs[:, length:] - cs[:, :-length]
            hit = (run >= int(length * 0.92)).any(axis=1)
        else:
            run = cs[length:, :] - cs[:-length, :]
            hit = (run >= int(length * 0.92)).any(axis=0)
        return _positions(hit)

    ys = _lines(dark, 1, max(15, w // 6))
    xs = _lines(dark, 0, max(15, h // 6))
    if len(ys) < 2 or len(xs) < 2:
        return None
    return ys, xs


def picture_like(region: Any) -> bool:
    """这块是不是图片（照片 / 产品图 / 印刷图案），而不是白底黑字 / 纯色底字。
    颜色种类多（量化后占比 ≥0.5% 的颜色 ≥8 种）且中间调占比高 = 图片；文字格只有底色、字色和少量过渡色。"""
    import numpy as np
    a = np.asarray(region.convert("RGB"), dtype=np.int16)
    hh, ww = a.shape[:2]
    if hh < 24 or ww < 24:
        return False
    my, mx = max(1, hh // 10), max(1, ww // 10)
    a = a[my:hh - my, mx:ww - mx]
    if a.size == 0:
        return False
    gray = a.mean(axis=2)
    mid = float(((gray > 45) & (gray < 210)).mean())
    q = (a[..., 0] // 32) * 64 + (a[..., 1] // 32) * 8 + (a[..., 2] // 32)
    _vals, counts = np.unique(q, return_counts=True)
    colors = int((counts >= 0.005 * q.size).sum())
    return colors >= 8 and mid >= 0.25 and float(gray.std()) >= 18


def picture_regions(img: Any, tile: int = 32) -> list[tuple[int, int, int, int]]:
    """找不到表格线时：按 32 像素方块判图片样 → 连成块 → 外接框 (x0, y0, x1, y1)。面积小于整图 1% 的丢掉。"""
    import numpy as np
    w, h = img.size
    nx, ny = max(1, w // tile), max(1, h // tile)
    hit = np.zeros((ny, nx), dtype=bool)
    for j in range(ny):
        for i in range(nx):
            box = (i * tile, j * tile, min(w, (i + 1) * tile + tile // 2), min(h, (j + 1) * tile + tile // 2))
            hit[j, i] = picture_like(img.crop(box).resize((64, 64)))
    seen = np.zeros_like(hit)
    out: list[tuple[int, int, int, int]] = []
    for j in range(ny):
        for i in range(nx):
            if not hit[j, i] or seen[j, i]:
                continue
            stack, pts = [(j, i)], []
            seen[j, i] = True
            while stack:
                y, x = stack.pop()
                pts.append((y, x))
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < ny and 0 <= xx < nx and hit[yy, xx] and not seen[yy, xx]:
                        seen[yy, xx] = True
                        stack.append((yy, xx))
            if len(pts) < 4:
                continue
            y0, y1 = min(p[0] for p in pts), max(p[0] for p in pts)
            x0, x1 = min(p[1] for p in pts), max(p[1] for p in pts)
            bx = (x0 * tile, y0 * tile, min(w, (x1 + 1) * tile), min(h, (y1 + 1) * tile))
            if (bx[2] - bx[0]) * (bx[3] - bx[1]) >= 0.01 * w * h:
                out.append(bx)
    return out[:MAX_PICS]


@dataclass
class Picture:
    png: bytes
    r: int            # 嵌在第几行（表格坐标·从 0 数）
    c: int            # 嵌在第几列；c >= n_cols = 放在表格右边
    approx: bool      # True = 位置按版面估的（表格线和识别行列数对不上）
    w: int = 0
    h: int = 0


def _thumb(img: Any, box: tuple[int, int, int, int]) -> tuple[bytes, int, int]:
    from PIL import Image

    from poc_pharma.shared import image_privacy as ip
    x0, y0, x1, y1 = box
    pad = 3
    crop = img.crop((x0 + pad, y0 + pad, max(x0 + pad + 1, x1 - pad), max(y0 + pad + 1, y1 - pad)))
    crop.thumbnail((PIC_MAX_SIDE, PIC_MAX_SIDE), Image.LANCZOS)
    buf = io.BytesIO()
    ip.rebuild(crop).save(buf, format="PNG")
    return buf.getvalue(), crop.width, crop.height


def find_pictures(img: Any, t: Table) -> tuple[list[Picture], bool]:
    """原图里的图片 → 要嵌进 Excel 的图（带位置）。返回 (图们, 是否按格子对上了)。"""
    out: list[Picture] = []
    grid = detect_grid(img)
    if grid is not None:
        ys, xs = grid
        rows, cols = len(ys) - 1, len(xs) - 1
        matched = rows == t.n_rows and cols == t.n_cols
        for i in range(rows):
            for j in range(cols):
                box = (xs[j], ys[i], xs[j + 1], ys[i + 1])
                if box[2] - box[0] < 24 or box[3] - box[1] < 24:
                    continue
                if not picture_like(img.crop(box)):
                    continue
                png, w, h = _thumb(img, box)
                if matched:
                    out.append(Picture(png, i, j, False, w, h))
                else:
                    r = min(max(0, t.n_rows - 1), int(i * max(1, t.n_rows) / max(1, rows)))
                    out.append(Picture(png, r, t.n_cols + 1, True, w, h))
                if len(out) >= MAX_PICS:
                    return out, matched
        return out, matched
    height = img.size[1]
    for bx in picture_regions(img):
        png, w, h = _thumb(img, bx)
        cy = (bx[1] + bx[3]) / 2
        r = min(max(0, t.n_rows - 1), int(cy / max(1, height) * max(1, t.n_rows)))
        out.append(Picture(png, r, t.n_cols + 1, True, w, h))
    return out, False


# ── 5. 价格红线（受管制行的钱类格）──────────────────────────────────────────────────
def _money_hdr() -> Any:
    from poc_pharma.shared.compute_guard import MONEY_HDR
    return MONEY_HDR


def _price_pat() -> Any:
    from poc_pharma.shared.rx_scrub import _PRICE_PAT  # 价格写法唯一来源（只读用·不改）
    return _PRICE_PAT


def _span(n: int) -> int:
    return max(1, int(n or 1))


def outside_text(text: str) -> str:
    """识别结果里**表格以外**的文字（标题 / 表注 / 页眉页脚·xa 整份判定用）：去掉 HTML <table> 块、Markdown 表格行与文档模型
    的 <fcel> 表格标记，剩下的去标签。"""
    s = text or ""
    s = re.sub(r"<table\b.*?</table>", "\n", s, flags=re.S | re.I)
    if "<fcel>" in s or "<nl>" in s or "<lcel>" in s:
        return ""                                   # 文档模型这一路只出表格标记
    lines = [ln for ln in s.splitlines() if not (ln.strip().startswith("|") and ln.count("|") >= 2)]
    return re.sub(r"<[^>]+>", " ", "\n".join(lines)).strip()


def guard_table(t: Table, names: set[str] | None, *, whole: bool = False) -> tuple[int, set[int]]:
    """原地隐藏 → PLACEHOLDER：
    ① 受管制行（任一格含受管制名·**合并单元格按它盖住的每一行算**）里钱类列的数与带价格写法的格子；
    ② 转置表：表头那一格含受管制名 → 这一列里、行名是钱（单价 / 金额…）的格子与带价格写法的格子；
    ③ 有受管制行 / 列时，合计 / 小计行（或合计列）里的钱也隐藏（不然减一减就倒推出来）。
    钱类列按表头算（合并表头按它盖住的每一列算）。names=None（名单读不到）→ 所有钱类列格与带价格写法的格子都隐藏（从严）。
    返回 (隐藏了几格, 受管制行号集合)；受管制列号记在 t.rx_cols（这些行 / 列的图片调用方不嵌）。

    原来只认「同一行里有受管制名」——rowspan 合并的品名只在第一行，后几行的价格照出；「表头 = 品名 × 行名 = 钱」的转置
    表一格都不藏（与 compute_guard.guard_table 同一套规则补齐）。

    （xa）：whole=True（调用方整份判过：文件名 / 表格外页面文字含受管制名）或名单读不到 → 整张表按受管制品处理：钱类列
    **与钱类行**的数、带价格写法的格子全藏；表里一个钱类列 / 行都认不出时，第 2 列起所有纯数字格都藏（分不清哪列是价格）。"""
    from poc_pharma.shared.compute_guard import TOTAL_LABEL
    money_re, price = _money_hdr(), _price_pat()
    header: dict[int, str] = {}
    labels: dict[int, str] = {}
    for x in t.cells:
        if x.r == 0:
            for c in range(x.c, x.c + _span(x.cs)):
                header[c] = x.text
        if x.c <= 0 < x.c + _span(x.cs):
            for r in range(x.r, x.r + _span(x.rs)):
                labels[r] = x.text
    money_cols = {c for c, h in header.items() if money_re.search(h or "")}
    total_cols = {c for c, h in header.items() if c > 0 and TOTAL_LABEL.match(h or "")}
    money_rows = {r for r, s in labels.items() if r > 0 and money_re.search(s or "")}
    total_rows = {r for r, s in labels.items() if r > 0 and TOTAL_LABEL.match(s or "")}
    rx_rows: set[int] = set()
    rx_cols: set[int] = set()
    if names is not None:
        for x in t.cells:
            if x.text and any(n and n in x.text for n in names):
                if x.r == 0:
                    rx_cols |= set(range(x.c, x.c + _span(x.cs)))
                else:
                    rx_rows |= set(range(x.r, x.r + _span(x.rs)))
    t.rx_cols = rx_cols
    any_rx = bool(rx_rows or rx_cols)
    strict = names is None or whole
    no_money = not money_cols and not money_rows
    hidden = 0
    for x in t.cells:
        if x.r == 0 or not x.text or x.text == PLACEHOLDER:
            continue
        rows = range(x.r, x.r + _span(x.rs))
        cols = range(x.c, x.c + _span(x.cs))
        has_price = bool(price.search(x.text))
        num_or_price = _numeric(x.text) or has_price
        in_money_col = any(c in money_cols for c in cols)
        in_money_row = any(r in money_rows for r in rows)
        hide = False
        if strict:
            hide = ((in_money_col or in_money_row) and num_or_price) or has_price \
                or (no_money and x.c > 0 and _numeric(x.text))
        elif any(r in rx_rows for r in rows):
            hide = (in_money_col and num_or_price) or has_price
        if not hide and x.c > 0 and any(c in rx_cols for c in cols):
            hide = (in_money_row and num_or_price) or has_price
        if not hide and any_rx and num_or_price and (
                (in_money_col and any(r in total_rows for r in rows))
                or (rx_cols and in_money_row and any(c in total_cols for c in cols))):
            hide = True
        if hide:
            x.text, x.unsure = PLACEHOLDER, False
            hidden += 1
    return hidden, rx_rows


async def restricted_names() -> set[str] | None:
    try:
        from poc_pharma.shared import compute_guard
        return await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001
        return None


# ── 6. 写 Excel ────────────────────────────────────────────────────────────────
@dataclass
class Page:
    no: int
    table: Table
    pictures: list[Picture] = field(default_factory=list)
    matched: bool = True


def _safe_str(cell: Any, s: str) -> None:
    """字符串一律按文字存：以 = 开头的也不让 openpyxl 当公式。"""
    cell.value = s
    if cell.data_type == "f":
        cell.data_type = "s"


def build_xlsx(pages: list[Page], *, source: str, engine: str, notes: list[str]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.properties.creator = ""
    wb.properties.lastModifiedBy = ""
    wb.remove(wb.active)
    yellow = PatternFill("solid", fgColor=UNSURE_FILL)
    unsure_list: list[str] = []
    multi = len(pages) > 1
    for k, pg in enumerate(pages, 1):
        title = (f"第{pg.no}页" if multi else "表格") + (f"-{k}" if sum(p.no == pg.no for p in pages) > 1 else "")
        ws = wb.create_sheet(title=title[:31])
        t = pg.table
        for x in t.cells:
            cell = ws.cell(row=x.r + 1, column=x.c + 1)
            val, fmt = cell_value(x.text) if x.text != PLACEHOLDER else (PLACEHOLDER, None)
            if isinstance(val, str):
                _safe_str(cell, val)
            else:
                cell.value = val
            if fmt:
                cell.number_format = fmt
            cell.alignment = Alignment(wrap_text=True, vertical="center")
            if x.r == 0:
                cell.font = Font(bold=True)
            if x.unsure:
                cell.fill = yellow
                cell.comment = Comment(f"{UNSURE_NOTE}：{x.why}", "Lucia")
                unsure_list.append(f"{ws.title}!{get_column_letter(x.c + 1)}{x.r + 1}（{x.why}）")
            if x.rs > 1 or x.cs > 1:
                ws.merge_cells(start_row=x.r + 1, start_column=x.c + 1,
                               end_row=x.r + x.rs, end_column=x.c + x.cs)
        for c in range(t.n_cols):
            longest = max((len(x.text) for x in t.cells if x.c == c and x.cs == 1), default=4)
            ws.column_dimensions[get_column_letter(c + 1)].width = max(8, min(48, longest * 1.6 + 2))
        side = 0
        for p in pg.pictures:
            col = p.c
            row = p.r
            if p.approx:
                col = t.n_cols + 1
                row = side
                cap = ws.cell(row=row + 1, column=col)
                _safe_str(cap, f"原表图片（约在第 {p.r + 1} 行）")
                cap.font = Font(color="666666", size=9)
                row += 1
                side += max(2, int(p.h / 20) + 2)
            img = XLImage(io.BytesIO(p.png))
            img.width, img.height = p.w, p.h
            ws.add_image(img, f"{get_column_letter(col + 1)}{row + 1}")
            letter = get_column_letter(col + 1)
            ws.column_dimensions[letter].width = max(ws.column_dimensions[letter].width or 8, p.w / 7 + 2)
            rd = ws.row_dimensions[row + 1]
            rd.height = max(rd.height or 15, p.h * 0.78)
    info = wb.create_sheet(title="说明")
    rows = [("来源文件", source), ("识别方式", {"local": "本机识别（资料没离开这台服务器）",
                                         "cloud": "云端看图（老板开启了「资料云端看图」）"}.get(engine, engine or "—")),
            ("还原了几张表", str(len(pages))), ("嵌入图片", str(sum(len(p.pictures) for p in pages))),
            ("标黄待核对", str(len(unsure_list)))]
    for i, (a, b) in enumerate(rows, 1):
        _safe_str(info.cell(row=i, column=1), a)
        _safe_str(info.cell(row=i, column=2), b)
        info.cell(row=i, column=1).font = Font(bold=True)
    r0 = len(rows) + 2
    lines = list(notes)
    if any(p.approx for pg in pages for p in pg.pictures):
        lines.append("有的图片找不准原来在哪一格，放在了表格右边并写明大约在第几行，请对照原图挪动。")
    lines.append("标黄的格子是识别没把握的，请对照原图核对后再用来计算。")
    for j, ln in enumerate(lines):
        _safe_str(info.cell(row=r0 + j, column=1), ln)
    if unsure_list:
        base = r0 + len(lines) + 1
        _safe_str(info.cell(row=base, column=1), "标黄的格子")
        info.cell(row=base, column=1).font = Font(bold=True)
        for j, u in enumerate(unsure_list[:500], 1):
            _safe_str(info.cell(row=base + j, column=1), u)
    info.column_dimensions["A"].width = 60
    info.column_dimensions["B"].width = 40
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def summary_markdown(pages: list[Page], max_rows: int = 8) -> str:
    """给 AI 同事看的前几行（Markdown）。调用方再过 rx_scrub。"""
    parts: list[str] = []
    for pg in pages[:3]:
        g = pg.table.grid()[:max_rows]
        if not g:
            continue
        lines = ["| " + " | ".join(c.replace("|", "/").replace("\n", " ")[:40] for c in row) + " |" for row in g]
        if len(lines) > 1:
            lines.insert(1, "|" + "---|" * len(g[0]))
        more = pg.table.n_rows - len(g)
        parts.append(f"第{pg.no}页：\n" + "\n".join(lines) + (f"\n（另有 {more} 行，见附件）" if more > 0 else ""))
    return "\n\n".join(parts)


# ── 7. 编排 ────────────────────────────────────────────────────────────────────
MSG_NO_ENGINE = ("这台服务器上的本机识别服务没装好或没开，「资料云端看图」也没开，这次没法把表格还原成 Excel。"
                 "可以请管理员检查本机识别服务，或由老板在「员工与权限 → 权限开关」里打开「资料云端看图」（机密资料不会上云）。")
MSG_BAD_FILE = "这份文件打不开（不是图片或 PDF，或者已经损坏），换一份清楚的照片或扫描件再试。"
MSG_NO_TABLE = "没在这份文件里找到表格。如果是照片，请正对着表格拍清楚、别拍斜，再试一次。"
MSG_NO_POINTS = "本企业积分不足，暂时没法识别，请联系管理员充值后再试。"


async def restore(name: str, raw: bytes, *, eid: int | None, sensitivity: str = "",
                  max_pages: int | None = None) -> dict[str, Any]:
    """扫描件 / 照片 / PDF → {ok, xlsx(bytes), name, summary, tables, pictures, unsure, hidden, notes, engine}
    或 {ok: False, message}。永不抛。"""
    from poc_pharma.shared import doc_vision as dv
    try:
        imgs, total = await dv.to_thread(dv.page_images, name, raw, max_pages)
    except Exception:  # noqa: BLE001
        imgs, total = [], 0
    if not imgs:
        return {"ok": False, "message": MSG_BAD_FILE}
    if not await dv.billing_ok(eid):
        return {"ok": False, "message": MSG_NO_POINTS}
    local = await dv.local_ready(eid)
    cloud = await dv.cloud_allowed(eid, "", sensitivity)
    if not local and not cloud:
        return {"ok": False, "message": MSG_NO_ENGINE}
    notes: list[str] = []
    if total > len(imgs):
        notes.append(f"文件共 {total} 页，只还原了前 {len(imgs)} 页。")
    from poc_pharma.shared.doc_fields import retake_notes
    notes += await retake_notes(imgs, eid, name)
    pages: list[Page] = []
    outside: list[str] = []          # 表格以外的页面文字（标题 / 表注…）——整份判定用（xa）
    engine = ""
    async with dv.Metered(eid):
        for no, img in enumerate(imgs, 1):
            text, eng = None, ""
            if local:
                text, eng = await dv.local_task(img, "table"), "local"
            # 退云前先认这一页的字再判机密（表格任务不出整页认字 → 本机 tesseract；判不了不上云）
            if not text and cloud and await dv.cloud_ok(eid, [img], sensitivity=sensitivity):
                text, eng = await dv.cloud_read([img], "kb", "kb_vision"), "cloud"
            tabs = parse_tables(text or "")
            if not tabs:
                notes.append(f"第 {no} 页没找到表格。")
                continue
            outside.append(outside_text(text or ""))
            engine = engine or eng
            for t in tabs:
                mark_unsure(t)
                try:
                    pics, matched = await dv.to_thread(find_pictures, img, t)
                except Exception:  # noqa: BLE001 找图失败不影响文字还原
                    pics, matched = [], True
                pages.append(Page(no, t, pics, matched))
    if not pages:
        return {"ok": False, "message": MSG_NO_TABLE, "notes": notes}
    names = await restricted_names()
    from poc_pharma.shared import compute_guard
    # （xa）：文件名 + 表格外页面文字（标题「管制品A 价格表」、表注…）整份判一次——命中 → 每张表按受管制品处理
    whole = names is not None and compute_guard.rx_hit([name, *outside], names)
    hidden = 0
    rx_any = names is None or whole
    for pg in pages:
        h, rx_rows = guard_table(pg.table, names, whole=whole)
        hidden += h
        rx_cols = pg.table.rx_cols
        rx_any = rx_any or bool(rx_rows or rx_cols)
        if names is None or whole or rx_rows or rx_cols:
            keep = [p for p in pg.pictures if names is not None and not whole and p.r not in rx_rows
                    and (p.approx or p.c not in rx_cols)]
            if len(keep) < len(pg.pictures):
                notes.append(f"第 {pg.no} 页有受管制品类的行，这些行的图片依规没有放进表格。")
            pg.pictures = keep
    budget = MAX_PICS
    for pg in pages:                      # 一份文件最多嵌 MAX_PICS 张（按页序）
        if len(pg.pictures) > budget:
            notes.append(f"原表图片较多，只放进了前 {MAX_PICS} 张。")
        pg.pictures = pg.pictures[:budget]
        budget -= len(pg.pictures)
    if hidden:
        notes.append(f"有 {hidden} 个格子涉及受管制品类的价格，依规不显示。")
    src = name
    if rx_any or hidden:
        src = compute_guard.mask_price(name, names)        # 文件名里直接写了价格：来源一栏 / 输出文件名也不留价
    try:
        xlsx = await dv.to_thread(build_xlsx, pages, source=src, engine=engine, notes=notes)
    except Exception as exc:  # noqa: BLE001
        print(f"[table-restore] 写 Excel 失败: {type(exc).__name__}")
        return {"ok": False, "message": "表格识别出来了，但写成 Excel 时出错了，请稍后再试。"}
    summary = summary_markdown(pages)
    try:
        from poc_pharma.shared import rx_scrub
        summary = await rx_scrub.scrub_text(summary)
    except Exception:  # noqa: BLE001
        pass
    # 摘要（给 AI 同事看的前几行）也走统一口径：摘要 + 文件名 + 表格外文字整份判，命中 → 价格写法与裸数字都抹
    (summary,), _hit = compute_guard.guard_texts([summary], names, context=[name, *outside])
    stem = os.path.splitext(os.path.basename(src or "表格"))[0][:60] or "表格"
    return {"ok": True, "xlsx": xlsx, "name": f"{stem}_还原.xlsx", "summary": summary, "tables": len(pages),
            "pictures": sum(len(p.pictures) for p in pages),
            "unsure": sum(x.unsure for p in pages for x in p.table.cells), "hidden": hidden,
            "rx": bool(rx_any or hidden), "notes": notes, "engine": engine}
