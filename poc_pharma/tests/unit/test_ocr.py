"""本地 OCR / PDF 文字层增强（#1 图片PDF其实带文字抽不到 + #2 扫描件本地识别入库）。

价格红线正交：OCR 只做「字节→文字」，识别结果入库后走既有检索链，不碰价格。
数据不出内网：tesseract 是本机二进制；无二进制时优雅降级(诚实 note·绝不抛)。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import ocr
from poc_pharma.tests.unit.pdf_fixtures import blank_pdf, text_pdf


def _make_text_pdf(text: str) -> bytes:
    return text_pdf([text])


def test_pdf_text_layer_extracts_hidden_text():
    """#1：PDFium 抽出 PDF 文字层（含透明文字层·OCR 软件产物）。"""
    raw = _make_text_pdf("LUCIA OCR TEST 12345")
    got = ocr.pdf_text_layer(raw)
    assert "LUCIA OCR TEST" in got
    hidden = text_pdf(["INVISIBLE LAYER 777"], invisible=True)
    assert "INVISIBLE LAYER 777" in ocr.pdf_text_layer(hidden)


def test_extract_with_ocr_pdf_uses_text_layer():
    """#2 兜底入口：带文字层的 PDF → 走 PDFium 文字层（快·本地），不用 OCR。"""
    raw = _make_text_pdf("HELLO FROM TEXT LAYER")
    text, notes = ocr.extract_with_ocr("x.pdf", raw)
    assert "HELLO FROM TEXT LAYER" in text
    assert any("文字层" in n for n in notes)


def test_ocr_degrades_without_tesseract(monkeypatch):
    """无 tesseract 二进制 → 图片/扫描件优雅降级：诚实 note、绝不抛、绝不假装入库。"""
    monkeypatch.setattr(ocr, "tesseract_available", lambda: False)
    # 图片
    t, notes = ocr.extract_with_ocr("photo.jpg", b"\xff\xd8\xff not-real-jpeg")
    assert t == "" and any("OCR" in n or "tesseract" in n for n in notes)
    # 无文字层的"扫描件"PDF（空内容页）
    raw = _make_text_pdf("")   # 空文字页 → 文字层为空 → 需 OCR，但无 tesseract
    t2, notes2 = ocr.extract_with_ocr("scan.pdf", raw)
    assert t2 == "" and notes2


def test_ocr_image_bytes_no_tesseract_returns_empty(monkeypatch):
    monkeypatch.setattr(ocr, "tesseract_available", lambda: False)
    assert ocr.ocr_image_bytes(b"anything") == ""
    assert ocr.ocr_pdf(b"anything") == ""


def test_extract_with_ocr_unknown_type_empty():
    """非 PDF/图片类型 → 空（不误处理）。"""
    t, notes = ocr.extract_with_ocr("data.bin", b"\x00\x01\x02")
    assert t == ""


def test_ocr_pdf_oom_bomb_page_skipped(monkeypatch):
    """超大 MediaBox（投毒 PDF）→ 渲染前查像素超限跳页，绝不分配数 GB OOM。"""
    raw = blank_pdf(1, size=(14400, 14400))   # PDF 最大页·200dpi 渲染≈4.8GB
    monkeypatch.setattr(ocr, "tesseract_available", lambda: True)
    import sys
    import types
    fake = types.ModuleType("pytesseract")

    class _PT:
        tesseract_cmd = ""

    fake.pytesseract = _PT()
    fake.image_to_string = lambda *a, **k: "SHOULD_NOT_RENDER"   # 若渲染了会返回它
    monkeypatch.setitem(sys.modules, "pytesseract", fake)
    assert ocr.ocr_pdf(raw) == ""   # 超限页被跳过，从未渲染（否则会有 SHOULD_NOT_RENDER）


def test_ocr_image_bytes_runs_when_available(monkeypatch):
    """有 tesseract 时真调 pytesseract（用桩验证链路通，不依赖真二进制）。"""
    monkeypatch.setattr(ocr, "tesseract_available", lambda: True)
    import sys
    import types
    fake = types.ModuleType("pytesseract")

    class _PT:
        tesseract_cmd = ""

    fake.pytesseract = _PT()
    fake.image_to_string = lambda img, lang=None: "识别出的文字"
    monkeypatch.setitem(sys.modules, "pytesseract", fake)
    # PIL.Image.open 需能开——给个真 1x1 PNG
    png = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
           b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
           b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82")
    assert ocr.ocr_image_bytes(png) == "识别出的文字"


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
