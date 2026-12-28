"""多模态摄取层 test：build_multimodal_input 各消息类型 + 容量/兜底 + 价格红线(derived_text 带敏感词)。

下载用 fake fc 注入 fixture 字节；语音/视频 monkeypatch（CI 不跑真 whisper/ffmpeg）。
fixture 用安装好的库现场造（PNG/PDF/docx/pptx/xlsx），不依赖磁盘文件。
"""
from __future__ import annotations

import io
import json

import pytest

from poc_pharma.feishu import ingest
from poc_pharma.feishu.ingest import build_multimodal_input

# ---------- fixtures（现场造字节） ----------

class _FakeFC:
    """假 FeishuClient：download_resource 返回预置字节（或抛错模拟失败）。"""

    def __init__(self, data: bytes = b"", raise_exc: bool = False) -> None:
        self._data = data
        self._raise = raise_exc

    async def download_resource(self, message_id: str, file_key: str, kind: str = "file") -> bytes:
        if self._raise:
            raise RuntimeError("飞书资源下载失败: HTTP 403")
        return self._data


def _msg(mtype: str, content: dict) -> dict:
    return {"message_type": mtype, "message_id": "om_test", "content": json.dumps(content)}


def _png(size=(12, 12)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 100, 50)).save(buf, format="PNG")
    return buf.getvalue()


def _pdf(text="price sheet VC 10") -> bytes:
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, text)
    c.showPage()
    c.save()
    return buf.getvalue()


def _pdf_pages(n: int, text="price sheet line item ABC 123 ") -> bytes:
    """造 n 页、每页带 ASCII 文字的 PDF（pypdf 能抽出来）。"""
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i in range(n):
        c.drawString(72, 720, f"Page {i + 1}: {text * 3}")
        c.showPage()
    c.save()
    return buf.getvalue()


def _docx(text: str) -> bytes:
    import docx
    d = docx.Document()
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _pptx(text: str) -> bytes:
    import io as _io

    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    tb = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1))
    tb.text_frame.text = text
    buf = _io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _xlsx(rows: list[list]) -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------- text / post ----------

async def test_text_passthrough() -> None:
    out = await build_multimodal_input(_FakeFC(), _msg("text", {"text": "查维C价格"}))
    assert out["kind"] == "text"
    assert out["content_blocks"] is None
    assert out["derived_text"] == "查维C价格"


async def test_post_flattened() -> None:
    content = {"post": {"zh_cn": {"title": "标题", "content": [[{"tag": "text", "text": "你好"}, {"tag": "a", "text": "链接", "href": "x"}]]}}}
    out = await build_multimodal_input(_FakeFC(), _msg("post", content))
    assert out["kind"] == "post"
    assert "你好" in out["derived_text"] and "链接" in out["derived_text"]


# ---------- image / sticker ----------

async def test_image_block() -> None:
    out = await build_multimodal_input(_FakeFC(_png()), _msg("image", {"image_key": "img_1"}))
    assert out["kind"] == "image"
    blk = out["content_blocks"][0]
    assert blk["type"] == "image" and blk["source"]["media_type"] == "image/png"
    assert blk["source"]["data"]  # base64 非空
    assert out["derived_text"]  # 有标记文字（非空，能过空白守卫）
    # 价格红线外的体验红线：必须显式让 Agent「识别→分析→讲给用户」，否则只会回「需要我做什么」
    instr = out["content_blocks"][-1]
    assert instr["type"] == "text" and "分析" in instr["text"]


async def test_image_oversized_compressed_with_note() -> None:
    big = _png((4000, 3000))  # 长边 > 2576 → 触发缩放重编码 JPEG
    out = await build_multimodal_input(_FakeFC(big), _msg("image", {"image_key": "k"}))
    blk = out["content_blocks"][0]
    assert blk["source"]["media_type"] == "image/jpeg"  # 重编码成 JPEG
    assert any("压缩" in n for n in out["notes"])  # 写了 note，不静默


async def test_image_download_failed_graceful() -> None:
    out = await build_multimodal_input(_FakeFC(b""), _msg("image", {"image_key": "k"}))
    assert out["content_blocks"] is None and out["derived_text"] == ""
    assert out["notes"]  # 有兜底提示


async def test_sticker_falls_back_to_text() -> None:
    out = await build_multimodal_input(_FakeFC(raise_exc=True), _msg("sticker", {"file_key": "s"}))
    assert out["kind"] == "sticker"
    assert "表情" in out["derived_text"]  # 拿不到图也优雅当文字


# ---------- file 分流 ----------

async def test_file_pdf_document_block() -> None:
    out = await build_multimodal_input(_FakeFC(_pdf()), _msg("file", {"file_key": "f", "file_name": "报价.pdf"}))
    blk = out["content_blocks"][0]
    assert blk["type"] == "document" and blk["source"]["media_type"] == "application/pdf"
    assert "报价.pdf" in out["derived_text"]
    # PDF 也要附「通读→分析→讲给用户」指令，确保 Agent 真的读并汇报，而非只确认收到
    instr = out["content_blocks"][-1]
    assert instr["type"] == "text" and "分析" in instr["text"]


async def test_file_pdf_too_big_note() -> None:
    big = b"%PDF-1.4" + b"0" * (ingest.MAX_PDF_BYTES + 10)
    out = await build_multimodal_input(_FakeFC(big), _msg("file", {"file_key": "f", "file_name": "huge.pdf"}))
    assert out["content_blocks"] is None
    assert any("太大" in n for n in out["notes"])


async def test_file_image_ext_to_image_block() -> None:
    out = await build_multimodal_input(_FakeFC(_png()), _msg("file", {"file_key": "f", "file_name": "p.png"}))
    assert out["content_blocks"][0]["type"] == "image"


async def test_file_docx_extracted_to_text() -> None:
    out = await build_multimodal_input(_FakeFC(_docx("阿莫西林 处方药 需资质")), _msg("file", {"file_key": "f", "file_name": "a.docx"}))
    assert out["content_blocks"] is None
    assert "阿莫西林" in out["derived_text"] and "处方药" in out["derived_text"]


async def test_file_pptx_extracted() -> None:
    out = await build_multimodal_input(_FakeFC(_pptx("招商方案 维生素C")), _msg("file", {"file_key": "f", "file_name": "x.pptx"}))
    assert "维生素C" in out["derived_text"]


async def test_file_xlsx_extracted() -> None:
    out = await build_multimodal_input(_FakeFC(_xlsx([["产品", "价格"], ["维C", "10"]])), _msg("file", {"file_key": "f", "file_name": "s.xlsx"}))
    assert "维C" in out["derived_text"] and "价格" in out["derived_text"]


async def test_file_csv_decoded() -> None:
    out = await build_multimodal_input(_FakeFC("产品,价格\n维C,10".encode()), _msg("file", {"file_key": "f", "file_name": "d.csv"}))
    assert "维C" in out["derived_text"]


async def test_file_unknown_ext_graceful() -> None:
    # 原来拿 weird.dwg 当「不支持」的例子——CAD 图纸已支持，换一个真不认识的扩展名
    out = await build_multimodal_input(_FakeFC(b"\x00\x01rubbish"), _msg("file", {"file_key": "f", "file_name": "weird.qqzz"}))
    assert out["content_blocks"] is None
    assert any("不支持" in n for n in out["notes"])


async def test_file_broken_dwg_says_cannot_read() -> None:
    """坏的 DWG：不再说「不支持这个格式」，而是照实说图纸读不了 + 怎么导出。"""
    out = await build_multimodal_input(_FakeFC(b"\x00\x01rubbish"), _msg("file", {"file_key": "f", "file_name": "weird.dwg"}))
    notes = " ".join(out["notes"]) + " " + str(out.get("text") or "")
    assert "不支持" not in " ".join(out["notes"]) and ("读不了" in notes or "DXF" in notes), notes


# ---------- audio / video（monkeypatch 重活） ----------

async def test_audio_transcribed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_transcribe(raw, suffix=".ogg"):
        return "查一下维C的价格"
    monkeypatch.setattr("poc_pharma.shared.asr.transcribe_audio_bytes", fake_transcribe)
    out = await build_multimodal_input(_FakeFC(b"audio-bytes"), _msg("audio", {"file_key": "a"}))
    assert out["kind"] == "audio"
    assert out["content_blocks"] is None
    assert out["derived_text"].startswith("用户语音说（语音转写")
    assert out["derived_text"].endswith("：查一下维C的价格")  # ASR 容错标记+原文保留


async def test_audio_empty_transcript_graceful(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_transcribe(raw, suffix=".ogg"):
        return ""
    monkeypatch.setattr("poc_pharma.shared.asr.transcribe_audio_bytes", fake_transcribe)
    out = await build_multimodal_input(_FakeFC(b"x"), _msg("audio", {"file_key": "a"}))
    assert out["derived_text"] == "" and out["notes"]


async def test_video_frames_plus_transcript(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_extract(raw, max_frames=40):
        return [_png(), _png()], "视频里在说阿莫西林", ["已抽取 2 帧覆盖全程。"]
    monkeypatch.setattr("poc_pharma.shared.video_ingest.extract_video", fake_extract)
    out = await build_multimodal_input(_FakeFC(b"vid"), _msg("media", {"file_key": "v"}))
    assert out["kind"] == "video"
    types = [b["type"] for b in out["content_blocks"]]
    assert types.count("image") == 2 and types[-1] == "text"  # 2 帧 + 1 段转写文字
    assert "阿莫西林" in out["derived_text"]  # 价格红线：视频语音里的敏感词进 derived_text
    assert "分析" in out["content_blocks"][-1]["text"]  # 末段文字要求 Agent 分析并汇报
    assert any("抽取" in n for n in out["notes"])


# ---------- 兜底 / 价格红线 ----------

async def test_unsupported_message_type() -> None:
    out = await build_multimodal_input(_FakeFC(), _msg("location", {"x": 1}))
    assert out["content_blocks"] is None
    assert any("不支持" in n for n in out["notes"])


async def test_never_raises_on_bad_content() -> None:
    # content 不是合法 JSON → 不抛、优雅兜底
    out = await build_multimodal_input(_FakeFC(), {"message_type": "image", "message_id": "x", "content": "{bad"})
    assert out["content_blocks"] is None and isinstance(out["notes"], list)


async def test_redline_sensitive_word_reaches_derived_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """价格红线：语音/文件里的敏感词必须落进 derived_text，risk_check 才拦得到。"""
    from poc_pharma.shared.risk_control import risk_check

    async def fake_transcribe(raw, suffix=".ogg"):
        return "这个大单给点返点"
    monkeypatch.setattr("poc_pharma.shared.asr.transcribe_audio_bytes", fake_transcribe)
    out = await build_multimodal_input(_FakeFC(b"x"), _msg("audio", {"file_key": "a"}))
    blocked, _reason = risk_check(out["derived_text"])
    assert blocked is True  # derived_text 带「返点」→ 风控拦住（价格红线链路完整）


# ---------- 省 token：大 PDF 转文字 + 成本估算 ----------

async def test_pdf_large_text_extracted_to_save_tokens() -> None:
    """文字型大 PDF(>5页)→抽文字(content_blocks=None)，省 token；不再整本渲染。"""
    out = await build_multimodal_input(_FakeFC(_pdf_pages(6)), _msg("file", {"file_key": "f", "file_name": "big.pdf"}))
    assert out["content_blocks"] is None
    assert "Page 1" in out["derived_text"]
    assert any("转文字" in n for n in out["notes"])


async def test_pdf_small_stays_document_block() -> None:
    """小 PDF(≤5页)仍走原生 document 块（保真+便宜）。"""
    out = await build_multimodal_input(_FakeFC(_pdf_pages(3)), _msg("file", {"file_key": "f", "file_name": "small.pdf"}))
    assert out["content_blocks"][0]["type"] == "document"


# ---------- Tier-2 知识库：上传文档暴露 kb_text/kb_name 供自动入库 ----------

async def test_file_docx_exposes_kb_text_for_kb() -> None:
    out = await build_multimodal_input(_FakeFC(_docx("退货政策 七天无理由")), _msg("file", {"file_key": "f", "file_name": "手册.docx"}))
    assert out["kb_name"] == "手册.docx"
    assert "退货政策" in out["kb_text"]  # 干净正文进 KB（不带"用户发来文件"包装）


async def test_image_has_no_kb_text() -> None:
    out = await build_multimodal_input(_FakeFC(_png()), _msg("image", {"image_key": "k"}))
    assert out["kb_text"] is None  # 图片不进文字知识库


def test_estimate_input_tokens() -> None:
    from poc_pharma.feishu.ingest import estimate_input_tokens
    img = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    assert estimate_input_tokens([img], "") >= 1300          # 一张图 ~1300
    assert estimate_input_tokens(None, "x" * 30) >= 9        # 纯文本按字数/3
    assert estimate_input_tokens(None, "") == 0
