"""PDF 底层引擎（全项目唯一出口）——渲染 / 文字层 / 版面统计全走 pypdfium2（Google PDFium）。

换掉 PyMuPDF：它是 AGPL-3.0/Artifex 商业双许可，打进交付给客户的镜像=未授权商用。pypdfium2 本身 Apache-2.0 OR
BSD-3-Clause，内置的 PDFium 及其依赖（FreeType/libjpeg-turbo/lcms2/openjpeg/zlib/libpng/ICU/abseil/agg 等）全是宽松许
可。页数统计仍用已在用的 pypdf（BSD）。

铁律（改这里之前先读完）：
1. **PDFium 不是线程安全的**——同一进程里两个线程同时调（哪怕是不同文档）都可能随机崩溃，而 ctypes 调用会放开
   GIL，所以调用方的 asyncio.to_thread 真会并发。本模块用一把进程级锁把**每一次** PDFium 调用串行化；
   所有 PDFium 对象都在锁内显式 close（不留给垃圾回收——回收可能发生在别的线程、锁外）。
2. **永不抛**：打不开 / 损坏 / 设了打开密码 → 空结果 + 原因码（ERR_*），调用方据此给人话。
3. **渲染前先按目标像素数判页**：投毒 PDF 的超大页面（14400pt 见方）按 200DPI 渲染要数 GB，超限的页不渲染。
4. 文档与渲染都只在内存里，不落盘。
"""
from __future__ import annotations

import threading
import unicodedata
from dataclasses import dataclass
from typing import Any

ERR_NONE = ""
ERR_UNAVAILABLE = "unavailable"   # 本机没装 pypdfium2
ERR_PASSWORD = "password"         # 设了打开密码
ERR_BROKEN = "broken"             # 文件损坏 / 不是 PDF / 被截断

PASSWORD_NOTE = "这份 PDF 设了打开密码，读不了——请去掉密码（或另存为不加密的 PDF）后再传"
BROKEN_NOTE = "这份 PDF 打不开，可能已损坏或没传完整——请重新导出后再传"

# 进程级锁：PDFium 全局状态不可重入并发（见铁律 1）。RLock=同一线程里嵌套调用不自锁。
_LOCK = threading.RLock()

_PDFIUM_ERR_PASSWORD = 4   # FPDF_ERR_PASSWORD


def _lib() -> Any:
    import pypdfium2 as pdfium  # 懒加载（首次 import 会初始化 PDFium 库）
    return pdfium


def available() -> bool:
    try:
        _lib()
        return True
    except Exception:  # noqa: BLE001
        return False


def _clean_text(s: str) -> str:
    """PDFium 的换行是 \\r\\n；软连字符等会出 U+FFFE/U+0002 之类的控制字符——统一成普通文本。"""
    s = (s or "").replace("\r\n", "\n").replace("\r", "\n")
    keep = []
    for ch in s:
        cat = unicodedata.category(ch)
        # 去控制/格式/未分配字符；保留换行制表与私用区字符（自造字体的字·MuPDF 也原样输出）
        if ch in "\n\t" or cat == "Co" or not cat.startswith("C"):
            keep.append(ch)
    return "".join(keep)


def _close(obj: Any) -> None:
    if obj is None:
        return
    try:
        obj.close()
    except Exception:  # noqa: BLE001
        pass


@dataclass
class PageLayout:
    """一页的版面统计（给「要不要看图」判定用·坐标与 MuPDF 的 page.rect 同口径：已按页面旋转转正）。"""
    width: float = 0.0          # 显示宽（pt·已按 /Rotate 转正）
    height: float = 0.0
    chars: int = 0              # 文字层可见字符数（去空白）
    image_ratio: float = 0.0    # 图片总面积 / 页面面积（不裁剪·与旧口径一致）
    paths: int = 0              # 矢量路径对象数（技能条/图表/装饰）
    right_chars: int = 0        # 文字块左边缘在页宽 38% 以右的字符数（双栏判定）
    block_chars: int = 0        # 参与双栏统计的字符总数


class PdfFile:
    """with PdfFile(raw) as pf: ...  —— 打开失败不抛，看 pf.error；每个方法内部自带锁、失败返回空值。"""

    def __init__(self, raw: bytes, *, forms: bool = True) -> None:
        self._raw = raw
        self._forms = forms
        self.doc: Any = None
        self.error = ERR_NONE
        self.page_count = 0

    # ── 打开 / 关闭 ──
    def __enter__(self) -> PdfFile:
        try:
            pdfium = _lib()
        except Exception:  # noqa: BLE001
            self.error = ERR_UNAVAILABLE
            return self
        if not self._raw:
            self.error = ERR_BROKEN
            return self
        with _LOCK:
            try:
                self.doc = pdfium.PdfDocument(self._raw)
                if self._forms:       # 表单域外观一起渲染（与 MuPDF 默认画注释/表单同口径）·失败不影响正文
                    try:
                        self.doc.init_forms()
                    except Exception:  # noqa: BLE001
                        pass
                self.page_count = len(self.doc)
            except Exception as exc:  # noqa: BLE001 - PdfiumError / 坏数据
                code = getattr(exc, "err_code", None)
                self.error = ERR_PASSWORD if code == _PDFIUM_ERR_PASSWORD else ERR_BROKEN
                _close(self.doc)
                self.doc = None
                self.page_count = 0
        return self

    def __exit__(self, *_exc: Any) -> None:
        with _LOCK:
            _close(self.doc)
            self.doc = None

    @property
    def ok(self) -> bool:
        return self.doc is not None

    # ── 单页操作（各自持锁·页对象用完即关）──
    def page_size(self, i: int) -> tuple[float, float]:
        """显示尺寸（pt）：PDFium 的页宽高已按 /Rotate 转正（同 MuPDF page.rect）。失败 → (0, 0)。"""
        if not self.ok:
            return 0.0, 0.0
        with _LOCK:
            page = None
            try:
                page = self.doc[i]
                w, h = page.get_size()
                return float(w), float(h)
            except Exception:  # noqa: BLE001
                return 0.0, 0.0
            finally:
                _close(page)

    def page_text(self, i: int) -> str:
        if not self.ok:
            return ""
        with _LOCK:
            page = tp = None
            try:
                page = self.doc[i]
                tp = page.get_textpage()
                return _clean_text(tp.get_text_range())
            except Exception:  # noqa: BLE001
                return ""
            finally:
                _close(tp)
                _close(page)

    def render(self, i: int, scale: float, max_pixels: float) -> Any:
        """渲染第 i 页 → PIL RGB 图（独立内存·与 PDFium 缓冲脱钩）。超像素上限/失败 → None。"""
        if not self.ok:
            return None
        with _LOCK:
            page = bm = None
            try:
                page = self.doc[i]
                w, h = page.get_size()
                if w <= 0 or h <= 0 or (w * scale) * (h * scale) > max_pixels:
                    return None
                bm = page.render(scale=scale, draw_annots=True)
                return bm.to_pil().convert("RGB")      # convert = 拷贝一份，之后关掉 PDFium 位图
            except Exception:  # noqa: BLE001
                return None
            finally:
                _close(bm)
                _close(page)

    def layout(self, i: int) -> PageLayout:
        """版面统计（文字量/图片占比/矢量路径数/右侧文字占比）。失败 → 全 0。"""
        if not self.ok:
            return PageLayout()
        with _LOCK:
            page = tp = None
            try:
                page = self.doc[i]
                w, h = page.get_size()
                out = PageLayout(width=float(w), height=float(h))
                tp = page.get_textpage()
                out.chars = len("".join(_clean_text(tp.get_text_range()).split()))
                _walk_objects(page, out, max(float(w) * float(h), 1.0))
                _text_columns(page, tp, out)
                return out
            except Exception:  # noqa: BLE001
                return PageLayout()
            finally:
                _close(tp)
                _close(page)


def _walk_objects(page: Any, out: PageLayout, area: float) -> None:
    """图片面积占比 + 矢量路径数。嵌套表单（Form XObject）里的对象坐标在表单自身坐标系——逐层乘表单矩阵
    换回页面坐标（实测 PDFium 不替你换·不换会把缩放/平移过的图算错面积）。"""
    import pypdfium2.raw as c
    from pypdfium2 import PdfMatrix

    def rec(form: Any, level: int, mat: Any) -> None:
        if level > 12:
            return
        for o in page.get_objects(form=form, level=level, max_depth=1):
            t = o.type
            if t == c.FPDF_PAGEOBJ_PATH:
                out.paths += 1
            elif t == c.FPDF_PAGEOBJ_IMAGE:
                try:
                    lb, bb, rb, tb = o.get_bounds()
                    if mat is not None:
                        lb, bb, rb, tb = mat.on_rect(lb, bb, rb, tb)
                    out.image_ratio += max(0.0, (rb - lb) * (tb - bb)) / area
                except Exception:  # noqa: BLE001
                    pass
            elif t == c.FPDF_PAGEOBJ_FORM:
                try:
                    fm = o.get_matrix()
                    sub = fm if mat is None else fm.multiply(mat)
                except Exception:  # noqa: BLE001
                    sub = mat if mat is not None else PdfMatrix()
                rec(o, level + 1, sub)

    rec(None, 0, None)


def _text_columns(page: Any, tp: Any, out: PageLayout) -> None:
    """按「文字块」左边缘统计右侧文字（双栏判定·对齐旧 MuPDF get_text("blocks") 的口径）。

    PDFium 的文字矩形是「一个文字对象一段」（表格每格、标签与值都各成一段）；MuPDF 的块则把**内容流里
    相邻、落在同一行高上**的几段并成一块、块左边缘取最左。只拿矩形算会把表格右边几列、行尾金额都当成
    「右栏」（语料实测把单栏手册算出 10~25% 右栏·逼近 25% 阈值），所以这里先按内容顺序把同一行高的相邻
    矩形并成一行块再判左边缘。坐标先换到显示坐标（按 /Rotate 转正），落在页宽 38% 以右的块计入 right_chars。"""
    try:
        rot = int(page.get_rotation() or 0) % 360
        left, bottom, right, top = page.get_cropbox()
    except Exception:  # noqa: BLE001
        rot, (left, bottom, right, top) = 0, (0.0, 0.0, out.width, out.height)

    def disp(rl: float, rb: float, rr: float, rt: float) -> tuple[float, float, float]:
        """→ (显示 x0, 显示 y 上沿, 显示 y 下沿)（y 向下）。"""
        if rot == 90:
            return rb - bottom, rl - left, rr - left
        if rot == 180:
            return right - rr, rb - bottom, rt - bottom
        if rot == 270:
            return top - rt, right - rr, right - rl
        return rl - left, top - rt, top - rb

    rows: list[list[float]] = []      # [x0, y_top, y_bottom, 字数]
    for k in range(tp.count_rects()):
        try:
            rl, rb, rr, rt = tp.get_rect(k)
        except Exception:  # noqa: BLE001
            continue
        cnt = len("".join((tp.get_text_bounded(rl, rb, rr, rt) or "").split()))
        if not cnt:
            continue
        # 矩形是「字形实际墨迹」框，左边缘比字的落笔点（MuPDF 块口径）多出字形左侧留白——取首字的
        # 宽松框（按落笔点+字体度量）修正，免得正好排在 38% 线上的栏被判反（语料实测踩过）
        try:
            idx = tp.get_index(rl + 0.5, (rb + rt) / 2, 1.0, 1.0)
            if idx is not None:
                lb = tp.get_charbox(idx, loose=True)
                rl, rb, rr, rt = min(rl, lb[0]), min(rb, lb[1]), max(rr, lb[2]), max(rt, lb[3])
        except Exception:  # noqa: BLE001
            pass
        x0, y0, y1 = disp(rl, rb, rr, rt)
        if rows:
            cur = rows[-1]
            ov = min(cur[2], y1) - max(cur[1], y0)
            if ov > 0.5 * max(min(cur[2] - cur[1], y1 - y0), 0.1):     # 同一行高 → 并进当前行块
                cur[0] = min(cur[0], x0)
                cur[1], cur[2] = min(cur[1], y0), max(cur[2], y1)
                cur[3] += cnt
                continue
        rows.append([x0, y0, y1, float(cnt)])
    for row_x0, _top, _bottom, row_chars in rows:
        out.block_chars += int(row_chars)
        if row_x0 > out.width * 0.38:
            out.right_chars += int(row_chars)


# ── 高层便捷函数（调用方只用这些就够）──
def probe(raw: bytes) -> tuple[int, str]:
    """(页数, 错误码)。打不开 → (0, ERR_*)。"""
    with PdfFile(raw, forms=False) as pf:
        return pf.page_count, pf.error


def text_layer(raw: bytes, max_pages: int = 2000) -> str:
    """整份文字层（PDFium 抽字·对「pypdf 抽不出」的隐藏文字层/怪编码更稳）。失败 → ""。"""
    with PdfFile(raw, forms=False) as pf:
        if not pf.ok:
            return ""
        parts = [pf.page_text(i) for i in range(min(pf.page_count, max_pages))]
    return "\n".join(parts).strip()


def render_png(raw: bytes, *, scale: float, cap: int, max_pixels: float,
               keep_skipped: bool = True) -> tuple[list[bytes], int]:
    """前 cap 页渲染成 PNG → (列表, 总页数)。超像素上限的页：keep_skipped=True 占位 b""（保持页码对齐）。
    打不开 → ([], 0)。"""
    import io
    out: list[bytes] = []
    with PdfFile(raw) as pf:
        if not pf.ok:
            return [], 0
        total = pf.page_count
        for i in range(min(total, cap)):
            img = pf.render(i, scale, max_pixels)
            if img is None:
                if keep_skipped:
                    out.append(b"")
                continue
            bio = io.BytesIO()
            img.save(bio, "PNG")
            out.append(bio.getvalue())
    return out, total


__all__ = ["BROKEN_NOTE", "ERR_BROKEN", "ERR_NONE", "ERR_PASSWORD", "ERR_UNAVAILABLE", "PASSWORD_NOTE",
           "PageLayout", "PdfFile", "available", "probe", "render_png", "text_layer"]
