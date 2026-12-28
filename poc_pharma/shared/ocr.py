"""本地 OCR——扫描件/图片型 PDF 也能入知识库。

链路（先快后准，全在本机）：
1. PDF 文字层：pypdf → 抽不出再试 PDFium（pdf_engine·很多"图片 PDF"其实带隐藏文字层）。
2. 真扫描件（无任何文字层）/图片文件：PDFium 把页面渲染成图 → tesseract 本地识别（中英马）。（PDF 底层由 PyMuPDF 换成
   pypdfium2——前者 AGPL/商业双许可，交付镜像不能带。）

依赖优雅降级：pypdfium2 / pytesseract / tesseract 二进制任一缺 → 返回空 + 诚实 note，绝不抛、绝不假装。
价格红线正交：只做「字节→文字」，不碰价格/库；识别出的文字入库后仍走既有检索链（机密标记照旧）。
数据不出内网：tesseract 是本机二进制，图像与识别全程留在客户机。
"""
from __future__ import annotations

import io
import os

# 多语种批：默认语言加 msa（马来语·英语 eng 本就在）。tesseract 对「配了但没装语言包」是整次识别直接报错——所以运行时按
# 已装包过滤，老镜像没装 msa 也只是自动降级回三语，绝不因新默认值弄坏存量 OCR。
_OCR_LANG = os.getenv("OCR_LANG", "chi_sim+chi_tra+eng+msa")
_OCR_LANG_CHECKED: str | None = None   # 进程级缓存（过滤一次）


def _ocr_lang() -> str:
    """实际传给 tesseract 的语言串：配置 ∩ 已装语言包；探测不了就原样用（保持旧行为）。"""
    global _OCR_LANG_CHECKED
    if _OCR_LANG_CHECKED is None:
        langs = _OCR_LANG
        try:
            import pytesseract
            installed = set(pytesseract.get_languages(config=""))
            kept = [x for x in _OCR_LANG.split("+") if x in installed]
            if kept:
                langs = "+".join(kept)
        except Exception:  # noqa: BLE001 - 探测失败 → 不过滤，按原配置试
            pass
        _OCR_LANG_CHECKED = langs
    return _OCR_LANG_CHECKED


_OCR_MAX_PAGES = int(os.getenv("OCR_MAX_PAGES", "50"))     # 扫描件最多 OCR 前 N 页（防超大件卡死）
_OCR_DPI = int(os.getenv("OCR_DPI", "200"))                # 渲染分辨率：200 够印刷体，更高更慢
# 单页像素上限——PDF 允许 14400×14400pt 的 MediaBox，200DPI 下渲染成 pixmap约 4.8GB 直接把容器 OOM（投毒 PDF 上传即可触
# 发）。超限的页跳过，不渲染。A4@200dpi ≈ 1654×2339 ≈ 390 万像素；给 8000 万上限（放得下 A0 大图纸），仍挡死炸弹。
_OCR_MAX_PIXELS = int(os.getenv("OCR_MAX_PIXELS", "80000000"))


def tesseract_available() -> bool:
    """tesseract 二进制 + pytesseract 是否可用（缺→OCR 静默降级）。"""
    try:
        from shutil import which

        import pytesseract  # noqa: F401
        return bool(which("tesseract") or os.getenv("TESSERACT_CMD"))
    except Exception:  # noqa: BLE001
        return False


def pdf_text_layer(raw: bytes) -> str:
    """用 PDFium 抽 PDF 文字层（pypdf 抽不出时的第二道·解决 #1「图片 PDF 其实带文字」）。缺库/失败→""。"""
    from poc_pharma.shared import pdf_engine
    try:
        return pdf_engine.text_layer(raw, max_pages=2000)   # 2000 页天花板防御（正常文档远小于此）
    except Exception:  # noqa: BLE001
        return ""


def ocr_image_bytes(raw: bytes) -> str:
    """单张图片字节 → 本地 OCR 文字。缺依赖/失败 → ""。"""
    if not tesseract_available():
        return ""
    try:
        import pytesseract
        from PIL import Image
        cmd = os.getenv("TESSERACT_CMD")
        if cmd:
            pytesseract.pytesseract.tesseract_cmd = cmd
        img = Image.open(io.BytesIO(raw))
        from poc_pharma.shared import (
            ocr_lang,  # 先认文字系统再挑语种（繁 / 日 / 韩 / 泰 / 越 / 西 / 德）
        )
        return ocr_lang.ocr_auto(img, _ocr_lang())[0]
    except Exception:  # noqa: BLE001
        return ""


def ocr_pdf(raw: bytes, max_pages: int | None = None, notes: list[str] | None = None) -> str:
    """扫描件 PDF → 逐页渲染成图 → 本地 OCR。缺 PDFium/tesseract → ""。

    传入 notes 列表可拿到诚实提示——只识别前 N 页/跳过异常页这类「没读全」的事必须说出来，不许静默截断让老板以为整份都
    读了。渲染一页、放锁、再 OCR（tesseract 几秒一页·不占着 PDFium 锁卡别的上传）。
    """
    if not tesseract_available():
        return ""
    try:
        import pytesseract

        from poc_pharma.shared import pdf_engine
    except Exception:  # noqa: BLE001
        return ""
    cap = max_pages if max_pages is not None else _OCR_MAX_PAGES
    out: list[str] = []
    skipped = 0
    try:
        with pdf_engine.PdfFile(raw) as pf:
            if not pf.ok:
                if notes is not None and pf.error == pdf_engine.ERR_PASSWORD:
                    notes.append(pdf_engine.PASSWORD_NOTE)
                return ""
            total = pf.page_count
            cmd = os.getenv("TESSERACT_CMD")
            if cmd:
                pytesseract.pytesseract.tesseract_cmd = cmd
            zoom = _OCR_DPI / 72.0
            from poc_pharma.shared import ocr_lang  # 第一页挑语种，后面各页沿用
            used = ""
            for i in range(min(total, cap)):
                # 渲染前查目标像素数——超大 MediaBox（投毒 PDF）会分配数 GB 直接 OOM，超限跳页
                img = pf.render(i, zoom, _OCR_MAX_PIXELS)
                if img is None:
                    skipped += 1
                    continue
                if not used:
                    txt, used = ocr_lang.ocr_auto(img, _ocr_lang())
                else:
                    txt = (pytesseract.image_to_string(img, lang=used) or "").strip()
                if txt:
                    out.append(txt)
        if notes is not None:
            if total > cap:
                notes.append(f"扫描件共 {total} 页，本地 OCR 只识别了前 {cap} 页——"
                             "后面的没读；需要完整识别请拆分后分批传（管理员可调 OCR_MAX_PAGES）")
            if skipped:
                notes.append(f"有 {skipped} 页尺寸异常，已跳过未识别")
        return "\n\n".join(out).strip()
    except Exception:  # noqa: BLE001
        return ""


def extract_with_ocr(filename: str, raw: bytes) -> tuple[str, list[str]]:
    """知识库上传兜底：常规抽取抽不出时调本层。返回 (文字, notes)。

    PDF：先 PDFium 文字层（快·纯本地）→ 空则渲染 OCR（慢·本地）。设了打开密码/文件损坏 → 人话说明。
    图片：直接本地 OCR。其它类型：不处理（返回空）。
    """
    from pathlib import Path
    ext = Path(filename or "").suffix.lower()
    notes: list[str] = []
    if ext == ".pdf":
        t = pdf_text_layer(raw)
        if t:
            return t, ["经增强文字层提取"]
        from poc_pharma.shared import pdf_engine
        _n, err = pdf_engine.probe(raw)
        if err == pdf_engine.ERR_PASSWORD:      # 加密件别装成「扫描件看不清」
            return "", [pdf_engine.PASSWORD_NOTE]
        if err == pdf_engine.ERR_BROKEN:
            return "", [pdf_engine.BROKEN_NOTE]
        if not tesseract_available():
            return "", ["扫描件需本地 OCR，但当前环境未装 tesseract（请转文字版 PDF 或联系管理员开启 OCR）"]
        t = ocr_pdf(raw, notes=notes)
        if t:
            return t, ["经本地 OCR 识别（扫描件）"] + notes
        return "", ["扫描件 OCR 未识别出文字，请换更清晰的版本"] + notes
    from poc_pharma.shared import media_reader
    if ext in media_reader.IMAGE_EXTS and ext not in media_reader.SVG_EXTS and not tesseract_available():
        return "", ["图片识别需本地 OCR，但当前环境未装 tesseract"]
    if ext in media_reader.IMAGE_EXTS and ext not in media_reader.SVG_EXTS:
        # 手机/相机任意照片（HEIC/AVIF/RAW/APNG…）：统一解码 + 按 EXIF 转正，再走同一条本地识别
        try:
            raw = media_reader.to_jpeg(filename, raw, max_side=4000)
            ext = ".jpg"
        except Exception:  # noqa: BLE001
            return "", ["这张照片打不开（文件可能损坏），请导出为 JPG 后再传"]
    if ext in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff", ".tif"}:
        if not tesseract_available():
            return "", ["图片识别需本地 OCR，但当前环境未装 tesseract"]
        t = ocr_image_bytes(raw)
        return (t, ["经本地 OCR 识别（图片）"]) if t else ("", ["图片 OCR 未识别出文字，请换更清晰的图"])
    return "", [f"「{filename or '该文件'}」不是 PDF/图片，OCR 帮不上——这类文件走不了识别通道"]
