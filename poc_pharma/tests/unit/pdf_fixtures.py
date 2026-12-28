"""测试用 PDF 构造器（reportlab·BSD）——测试不再用 PyMuPDF 造 PDF（AGPL·已移出依赖）。"""
from __future__ import annotations

import io

from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen import canvas


def text_pdf(pages: list[str], *, size: tuple[float, float] = (595, 842), x: float = 50,
             box_width: float = 250, font_size: float = 10, invisible: bool = False) -> bytes:
    """每页一段文字，左对齐排在 x 起、宽 box_width 的单栏里（自动折行）。invisible=透明文字（render mode 3）。"""
    bio = io.BytesIO()
    c = canvas.Canvas(bio, pagesize=size)
    for t in pages:
        if t:
            tx = c.beginText()
            if invisible:
                tx.setTextRenderMode(3)
            tx.setFont("Helvetica", font_size)
            tx.setTextOrigin(x, size[1] - 50)
            for para in t.split("\n"):
                for line in simpleSplit(para, "Helvetica", font_size, box_width) or [""]:
                    tx.textLine(line)
            c.drawText(tx)
        c.showPage()
    c.save()
    return bio.getvalue()


def image_pdf(images: list[bytes], *, size: tuple[float, float] = (595, 842)) -> bytes:
    """每页一张铺满整页的图（扫描件形态·无文字层）。"""
    bio = io.BytesIO()
    c = canvas.Canvas(bio, pagesize=size)
    for im in images:
        c.drawImage(ImageReader(io.BytesIO(im)), 0, 0, size[0], size[1])
        c.showPage()
    c.save()
    return bio.getvalue()


def blank_pdf(n: int = 1, *, size: tuple[float, float] = (200, 200)) -> bytes:
    bio = io.BytesIO()
    c = canvas.Canvas(bio, pagesize=size)
    for _ in range(n):
        c.showPage()
    c.save()
    return bio.getvalue()


def png(color: int = 255, text: str = "", size: tuple[int, int] = (400, 300)) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, (color, color, color))
    if text:
        ImageDraw.Draw(img).text((20, 20), text, fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
