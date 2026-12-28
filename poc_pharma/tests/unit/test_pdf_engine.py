"""PDF 底层换 pypdfium2（PyMuPDF 是 AGPL/商业双许可，交付镜像不能带）行为锁。

锁住：①能力不少（页数/文字层含透明层/渲染 DPI/旋转/超大页不渲染/版面统计口径）；②加密/损坏 PDF 不崩、
说人话；③多线程并发调用不崩（PDFium 非线程安全·进程锁）；④依赖层：代码里不再有 PyMuPDF、两份
requirements 同版钉死 pypdfium2、Dockerfile 带中文回落字体；⑤许可证体检认 pypdfium2 为可商用。
"""
from __future__ import annotations

import io
import re
import threading
from pathlib import Path

import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from poc_pharma.shared import pdf_engine
from poc_pharma.tests.unit.pdf_fixtures import blank_pdf, image_pdf, png, text_pdf

REPO = Path(__file__).resolve().parents[3]


def _encrypt(raw: bytes, user: str, owner: str = "owner-x") -> bytes:
    from pypdf import PdfReader, PdfWriter
    wr = PdfWriter()
    for p in PdfReader(io.BytesIO(raw)).pages:
        wr.add_page(p)
    wr.encrypt(user_password=user, owner_password=owner, algorithm="AES-256")
    bio = io.BytesIO()
    wr.write(bio)
    return bio.getvalue()


def _two_col_pdf() -> bytes:
    bio = io.BytesIO()
    c = canvas.Canvas(bio, pagesize=(595, 842))
    for col_x in (40, 320):                      # 先排完左栏、再排右栏（内容流顺序=双栏排版软件的常态）
        y = 780
        for k in range(30):
            c.setFont("Helvetica", 10)
            c.drawString(col_x, y, f"column text line {k} lorem ipsum dolor")
            y -= 14
    c.showPage()
    c.save()
    return bio.getvalue()


def _table_rows_pdf() -> bytes:
    """单栏表格：每格一个文字对象（表格右边几列不该被算成「右栏」）。"""
    bio = io.BytesIO()
    c = canvas.Canvas(bio, pagesize=(595, 842))
    y = 780
    for r in range(25):
        for k, x in enumerate((60, 200, 330, 460)):
            c.setFont("Helvetica", 10)
            c.drawString(x, y, f"cell{r}-{k} value 1234.50")
        y -= 16
    c.showPage()
    c.save()
    return bio.getvalue()


# ── ① 能力 ──
def test_页数与文字层_含透明文字层():
    raw = text_pdf(["PAGE ONE ALPHA", "PAGE TWO BRAVO"])
    assert pdf_engine.probe(raw) == (2, pdf_engine.ERR_NONE)
    t = pdf_engine.text_layer(raw)
    assert "PAGE ONE ALPHA" in t and "PAGE TWO BRAVO" in t
    assert "\r" not in t
    hidden = text_pdf(["OCR LAYER 4721"], invisible=True)      # 扫描仪/OCR 软件常见产物
    assert "OCR LAYER 4721" in pdf_engine.text_layer(hidden)


def test_不嵌入的中文CID字体_文字层照样抽得出():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))     # 本产品报价单生成器同款
    bio = io.BytesIO()
    c = canvas.Canvas(bio)
    c.setFont("STSong-Light", 14)
    c.drawString(60, 760, "海盐柠檬气泡水 单价 368.50")
    c.showPage()
    c.save()
    assert "海盐柠檬气泡水" in pdf_engine.text_layer(bio.getvalue())


def test_渲染_DPI与旋转_图像独立于PDFium缓冲():
    raw = text_pdf(["RENDER ME"], size=(300, 400))
    with pdf_engine.PdfFile(raw) as pf:
        img = pf.render(0, 2.0, 80_000_000)
    assert img is not None and img.mode == "RGB" and img.size == (600, 800)
    assert img.getextrema()[0][0] < 128             # 真画出了字（有深色像素）
    img.load()                                      # 文档关掉后图像仍可用（已拷贝·不悬空）
    from pypdf import PdfReader, PdfWriter
    wr = PdfWriter()
    for p in PdfReader(io.BytesIO(raw)).pages:
        p.rotate(90)
        wr.add_page(p)
    bio = io.BytesIO()
    wr.write(bio)
    with pdf_engine.PdfFile(bio.getvalue()) as pf:
        assert pf.page_size(0) == (400.0, 300.0)      # 按 /Rotate 转正（同 MuPDF page.rect）
        assert pf.render(0, 1.0, 1e9).size == (400, 300)


def test_超大页面_渲染前就拒_不分配内存():
    raw = blank_pdf(1, size=(14400, 14400))
    with pdf_engine.PdfFile(raw) as pf:
        assert pf.render(0, 200 / 72, 80_000_000) is None
    pngs, total = pdf_engine.render_png(raw, scale=2.0, cap=5, max_pixels=60_000_000)
    assert pngs == [b""] and total == 1                # 占位保页码对齐


def test_render_png_只渲前N页_报总页数():
    raw = image_pdf([png(200, f"p{i}", (300, 400)) for i in range(4)], size=(300, 400))
    pngs, total = pdf_engine.render_png(raw, scale=1.0, cap=2, max_pixels=1e9)
    assert total == 4 and len(pngs) == 2 and all(p.startswith(b"\x89PNG") for p in pngs)


def test_版面统计_嵌套表单里的图片按矩阵换回页面坐标():
    bio = io.BytesIO()
    c = canvas.Canvas(bio, pagesize=(600, 800))
    c.beginForm("F1")
    c.drawImage(ImageReader(io.BytesIO(png(120, "", (100, 100)))), 10, 10, 100, 50)
    c.endForm()
    c.saveState()
    c.translate(300, 500)
    c.scale(2, 2)
    c.doForm("F1")
    c.restoreState()
    c.showPage()
    c.save()
    with pdf_engine.PdfFile(bio.getvalue()) as pf:
        lay = pf.layout(0)
    assert lay.image_ratio == pytest.approx(200 * 100 / (600 * 800), rel=0.02)   # 不换坐标会算成 1/4


def test_版面统计_双栏判右栏_单栏表格不误判():
    with pdf_engine.PdfFile(_two_col_pdf()) as pf:
        two = pf.layout(0)
    assert two.block_chars and two.right_chars / two.block_chars > 0.4
    with pdf_engine.PdfFile(_table_rows_pdf()) as pf:
        tab = pf.layout(0)
    assert tab.block_chars and tab.right_chars == 0    # 同一行高的格子并成一块、块左边缘在左


def test_要不要看图_双栏判columns_表格单栏不看():
    from poc_pharma.shared import vision_read
    raw = _two_col_pdf()
    assert vision_read.pdf_needs_vision(raw, pdf_engine.text_layer(raw)) == (True, "columns")
    tab = _table_rows_pdf()
    assert vision_read.pdf_needs_vision(tab, pdf_engine.text_layer(tab)) == (False, "")


# ── ② 加密 / 损坏 ──
def test_只设权限密码_照常读():
    raw = _encrypt(text_pdf(["OWNER ONLY 9035"]), user="")
    assert pdf_engine.probe(raw) == (1, pdf_engine.ERR_NONE)
    assert "OWNER ONLY 9035" in pdf_engine.text_layer(raw)


def test_设了打开密码_不崩_各入口说人话():
    from poc_pharma.feishu.ingest import extract_document_text
    from poc_pharma.shared import ocr, vision_read
    raw = _encrypt(text_pdf(["SECRET"]), user="1234")
    assert pdf_engine.probe(raw) == (0, pdf_engine.ERR_PASSWORD)
    assert pdf_engine.text_layer(raw) == ""
    assert pdf_engine.render_png(raw, scale=2.0, cap=3, max_pixels=1e9) == ([], 0)
    t, notes = ocr.extract_with_ocr("合同.pdf", raw)
    assert t == "" and notes == [pdf_engine.PASSWORD_NOTE]
    t2, n2 = extract_document_text("合同.pdf", raw)
    assert t2 == "" and any("密码" in n for n in n2)
    assert vision_read.pdf_needs_vision(raw, "") == (False, "")    # 不白送看图（云端同样打不开）


@pytest.mark.parametrize("raw", [b"", b"not a pdf at all", b"%PDF-1.7\n1 0 obj\n<<", None])
def test_损坏或截断_不崩_返回空(raw):
    from poc_pharma.shared import ocr, vision_read
    raw = raw if raw is not None else text_pdf(["TRUNCATED"])[:300]
    n, err = pdf_engine.probe(raw)
    assert n == 0 and err == pdf_engine.ERR_BROKEN
    assert pdf_engine.text_layer(raw) == ""
    with pdf_engine.PdfFile(raw) as pf:
        assert not pf.ok and pf.render(0, 1.0, 1e9) is None and pf.layout(0).chars == 0
    _t, notes = ocr.extract_with_ocr("坏.pdf", raw)
    assert notes == [pdf_engine.BROKEN_NOTE]
    assert vision_read.pdf_needs_vision(raw, "") == (False, "")
    assert vision_read.pdf_figure_pages(raw) == []


async def test_对话中枢与飞书_加密PDF不送原生块_说人话():
    from poc_pharma.feishu import ingest
    from poc_pharma.shared import dashboard_ingest
    raw = _encrypt(text_pdf(["SECRET"]), user="1234")
    item = await dashboard_ingest._ingest_pdf("报价.pdf", raw)
    assert item.get("blocks") in (None, []) and "密码" in item.get("note", "")

    class _FC:
        async def download_resource(self, *a, **k):
            return raw
    r = await ingest._handle_file(_FC(), {"file_name": "报价.pdf", "file_key": "k"}, {"message_id": "m"})
    assert r["content_blocks"] is None and "密码" in r["derived_text"]


# ── ③ 并发 ──
def test_多线程并发调用不崩_结果与串行一致():
    docs = [text_pdf([f"THREAD DOC {i} " + "x" * 50] * 3) for i in range(4)]
    want = [pdf_engine.text_layer(d) for d in docs]
    errors: list[str] = []

    def work(k: int) -> None:
        try:
            for j in range(12):
                d = docs[(k + j) % 4]
                if pdf_engine.text_layer(d) != want[(k + j) % 4]:
                    errors.append("text mismatch")
                pngs, total = pdf_engine.render_png(d, scale=0.5, cap=1, max_pixels=1e9)
                if total != 3 or not pngs[0]:
                    errors.append("render")
                with pdf_engine.PdfFile(d) as pf:
                    pf.layout(0)
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    ts = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    assert not errors


# ── ④ 依赖层 ──
def test_代码里不再有PyMuPDF():
    hits = []
    for p in (REPO / "poc_pharma").rglob("*.py"):
        if "/tests/" in str(p) or "__pycache__" in str(p):
            continue
        src = p.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"^\s*(import fitz|from fitz|import pymupdf|from pymupdf)", src, re.M):
            hits.append(str(p))
    assert hits == []


def test_两份requirements同版钉死pypdfium2_无pymupdf():
    vers = []
    for f in ("requirements.txt", "poc_pharma/requirements.txt"):
        txt = (REPO / f).read_text(encoding="utf-8")
        assert not re.search(r"^\s*pymupdf", txt, re.M | re.I), f
        m = re.search(r"^pypdfium2==([\d.]+)", txt, re.M)
        assert m, f
        vers.append(m.group(1))
    assert len(set(vers)) == 1


def test_Dockerfile_中文回落字体只进agents镜像_在代码层之前():
    df = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert "fonts-droid-fallback" in df and "AS cjkfont" in df
    app = df[df.index("FROM rtdeps AS app_code"):]
    font_at = app.index("COPY --from=cjkfont /usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf")
    assert font_at < app.index("COPY --from=builder /build/poc_pharma/")       # 改代码不重跑
    kbv = df[df.index("FROM kbvision_deps AS kbvision"):df.index("FROM app_code AS runtime")]
    assert "cjkfont" not in kbv                                                  # kbvision 不动
