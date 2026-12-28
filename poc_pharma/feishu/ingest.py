"""多模态摄取层：把飞书各类消息 → Claude content blocks + derived_text。

仅 main 分发器调用。把语音/图片/文件/视频/表情转成 Claude 能吃的东西：
- 图片/PDF → 原生 content block（image / document），Claude 直接看。
- 语音/Office/文本文件/视频音轨 → 转成文字（derived_text），走现有文本推理。
- 视频 → 抽帧(image blocks) + 音轨转写(文字)。

返回契约：
  { "content_blocks": list[dict] | None,  # None=纯文本，agent 用 derived_text 当 user content
    "derived_text": str,                  # 喂空白守卫+风控+路由/历史（价格红线靠它过风控）
    "kind": str, "notes": list[str] }     # notes 给人看（压缩/截断/不支持/失败——不静默截断）

价格红线：任何可能触发风控的文字（如转写出的「阿莫西林」）都落进 derived_text；
图片/PDF 内含的文字看不到没关系——输出侧 filter_rx_price 与模态无关，照样兜底。
重依赖（PIL/docx/pptx/openpyxl/asr/video_ingest）全在 handler 内懒加载。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
from pathlib import Path
from typing import Any

from poc_pharma.feishu.client import FeishuClient

# ---- 容量上限（超出→压缩/截断并写 note，绝不静默） ----
MAX_IMAGE_BYTES = 4_500_000      # Claude 单图 ~5MB
MAX_IMAGE_DIM = 2576             # opus-4.x 高清长边
MAX_PDF_BYTES = int(os.getenv("PDF_ACCEPT_MAX_MB", "50")) * 1_000_000  # 收件上限（超出→诚实拒收）
# Claude 原生 document 块的 API 硬上限（~32MB/100 页·改不了）——超出的 PDF 不是拒收，
# 而是改走本地路：有文字层→本地抽字；纯扫描件→本地 OCR（shared/ocr.py·不出内网）。
NATIVE_PDF_MAX_BYTES = 31_000_000
NATIVE_PDF_MAX_PAGES = 100
MAX_TEXT_CHARS = 200_000         # 抽取文本封顶
MAX_XLSX_ROWS = 500              # 每个工作表行数封顶
PDF_TEXT_PAGES = int(os.getenv("PDF_TEXT_PAGES", "5"))  # 超此页数的文字型 PDF→抽文字省 token(小/扫描件仍走原生块)

# ---- 死线 / 帧数（env 可调，main 容器设） ----
ASR_DEADLINE = float(os.getenv("ASR_DEADLINE", "120"))
VIDEO_DEADLINE = float(os.getenv("VIDEO_DEADLINE", "300"))
VIDEO_MAX_FRAMES = int(os.getenv("VIDEO_MAX_FRAMES", "40"))

# 照片格式表统一在 shared/media_reader（手机 HEIC/AVIF/Live Photo、相机 RAW、SVG/APNG 全在内）
from poc_pharma.shared.media_reader import IMAGE_EXTS as _MR_IMAGE_EXTS  # noqa: E402

_IMAGE_EXTS = set(_MR_IMAGE_EXTS)
_TEXT_EXTS = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".log", ".xml", ".yaml", ".yml",
    ".html", ".htm", ".css", ".sql", ".py", ".js", ".ts", ".java", ".go",
    ".c", ".cpp", ".h", ".rs", ".rb", ".php", ".sh", ".ini", ".conf", ".toml",
}
_PIL_FMT_TO_MEDIA = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}

# 多模态分析指令：图片/PDF/视频这类「看的」内容，光把图喂给 Claude 还不够——必须明确要它
# 「识别→分析→把结果讲给用户」，否则模型可能只回「收到，您需要我做什么」而不真分析。
# 这段文字作为 user 轮的文本块随图一起发；价格红线不变：真实答案仍过输出侧 filter_rx_price。
_ANALYZE_IMAGE = (
    "请仔细查看上面的图片，识别并分析其中内容"
    "（产品/包装/单据/报价单/聊天截图/表格/证照等），"
    "把关键信息和你的专业判断清楚地讲给我；属于报价/产品/客户/经营范畴的请按你的职责直接处理。"
)
_ANALYZE_STICKER = "用户发来一个表情，请理解其情绪和意图，自然地回应。"


def _analyze_pdf(fname: str) -> str:
    return (
        f"请通读上面的 PDF「{fname}」，把关键内容、要点和你的分析清楚地讲给我；"
        "涉及报价/产品/合同/经营的请按你的职责处理。"
    )


def _result(content_blocks, derived_text, kind, notes=None, kb_text=None, kb_name=None):  # type: ignore[no-untyped-def]
    return {
        "content_blocks": content_blocks,
        "derived_text": derived_text or "",
        "kind": kind,
        "notes": notes or [],
        # 知识库自动入库用：上传文档的「干净正文」+ 文件名。
        "kb_text": kb_text,
        "kb_name": kb_name,
    }


def _cap_text(text: str, notes: list[str], label: str = "文件") -> str:
    if len(text) > MAX_TEXT_CHARS:
        notes.append(f"{label}内容较长，已截取前 {MAX_TEXT_CHARS} 字。")
        return text[:MAX_TEXT_CHARS]
    return text


# ============== 二进制 → Claude 块 ==============

def _image_block(raw: bytes, notes: list[str], label: str = "图片", name: str = "") -> dict:
    """图片字节 → base64 image 块。云端模型只收 jpeg/png/gif/webp：HEIC/AVIF/TIFF/BMP/RAW/JXL/APNG
    等一律转 JPEG，带 EXIF 旋转的照片转正后重编码，过大/超分缩放（统一读取层 media_reader）。"""
    from poc_pharma.shared import media_reader
    media, data, why = media_reader.model_image(name or "image", raw, max_bytes=MAX_IMAGE_BYTES,
                                                max_dim=MAX_IMAGE_DIM)
    if why == "resize":
        notes.append(f"{label}较大，已压缩适配（原 {len(raw)//1024}KB）。")
    return {"type": "image", "source": {"type": "base64", "media_type": media,
                                        "data": base64.b64encode(data).decode("ascii")}}


def _pdf_block(raw: bytes) -> dict:
    return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(raw).decode("ascii")}}


def _try_pdf_text(raw: bytes) -> tuple[str, int]:
    """抽 PDF 文字 + 页数。扫描件(无文字层)/失败 → ("", n)，调用方退回原生 document 块。"""
    text, pages = "", 0
    try:
        from pypdf import PdfReader  # 懒加载

        reader = PdfReader(io.BytesIO(raw))
        pages = len(reader.pages)
        text = "\n".join((p.extract_text() or "") for p in reader.pages).strip()
    except Exception:  # noqa: BLE001 - pypdf 解析不了（结构损坏/怪编码）→ 下面 PDFium 再试一次
        text = ""
    if not text:
        # #1 根治：pypdf 抽不出 → 试 PDFium 文字层（很多"图片 PDF"其实带隐藏文字层·pdf_engine）
        try:
            from poc_pharma.shared.ocr import pdf_text_layer
            text = pdf_text_layer(raw)
            if text and not pages:
                from poc_pharma.shared import pdf_engine
                pages = max(0, pdf_engine.probe(raw)[0])
        except Exception:  # noqa: BLE001
            pass
    return text, pages


def _pdf_unreadable_note(raw: bytes, notes: list[str]) -> str:
    """PDF 抽不出字时查一下是不是「设了打开密码 / 文件损坏」——是就往 notes 里补一句人话并返回错误码。
    （PDFium 自己都打不开的，原件交云端也读不了，调用方据此不再白送原生块。）"""
    from poc_pharma.shared import pdf_engine
    _n, err = pdf_engine.probe(raw)
    if err == pdf_engine.ERR_PASSWORD:
        notes.append(pdf_engine.PASSWORD_NOTE)
    elif err == pdf_engine.ERR_BROKEN:
        notes.append(pdf_engine.BROKEN_NOTE)
    else:
        return ""
    return err


def estimate_input_tokens(content_blocks: list[dict] | None, derived_text: str) -> int:
    """粗估这条多模态输入给 Claude 的 input token（成本可观测/评测闭环用，非精确）。
    图片~1300/张、PDF 文档块按体积估、文本按字数/3。"""
    total = max(len(derived_text) // 3, 0)
    for b in content_blocks or []:
        t = b.get("type")
        if t == "image":
            total += 1300
        elif t == "document":
            data = (b.get("source") or {}).get("data", "")
            total += int(len(data) * 0.75 / 3)  # base64→字节→粗估 token
        elif t == "text":
            total += len(b.get("text", "")) // 3
    return total


# ============== Office / 富文本抽取 ==============

def _flatten_post(content: dict) -> str:
    """飞书富文本(post) → 纯文字：递归收集所有 text 字段。"""
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("text"), str):
                out.append(node["text"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(content)
    return " ".join(s for s in out if s).strip()


# 防 zip 炸弹：docx/pptx/xlsx 都是 zip，小压缩包可解压成几 GB 撑爆内存。解压前查「解压后总字节」，超限即拒（正常 Office
# 文件解压后几 MB~几十 MB，200MB 极宽松）。
MAX_UNCOMPRESSED_BYTES = int(os.getenv("MAX_UNCOMPRESSED_BYTES", "200000000"))  # 200MB


def _zip_bomb_guard(raw: bytes) -> None:
    """Office 文件(zip)解压前的炸弹防护：解压后总大小超 MAX_UNCOMPRESSED_BYTES → 拒。

    不是 zip（坏文件/格式错）→ 放过，交下游 docx/pptx 自己报错（不在这层误伤）。
    """
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            total = sum(zi.file_size for zi in z.infolist())
    except zipfile.BadZipFile:
        return
    if total > MAX_UNCOMPRESSED_BYTES:
        raise ValueError(
            f"文件解压后 {total // 1_000_000}MB 超上限（疑似 zip 炸弹），拒绝处理"
        )


def _extract_docx(raw: bytes) -> str:
    import docx  # 懒加载

    _zip_bomb_guard(raw)
    d = docx.Document(io.BytesIO(raw))
    parts = [p.text for p in d.paragraphs if p.text]
    # 第13轮红②：paragraphs 不含表格单元格——医药资料的主体（产品规格表/批文清单/价目结构）
    # 恰恰在表格里，原来整个静默丢失、台账照记 ok。表格逐行抽出，合并单元格重复值无害。
    for t in d.tables:
        rows = []
        for row in t.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            parts.append("[表格]\n" + "\n".join(rows))
    return "\n".join(parts)


def _extract_pptx(raw: bytes) -> str:
    from pptx import Presentation  # 懒加载

    _zip_bomb_guard(raw)
    prs = Presentation(io.BytesIO(raw))
    out: list[str] = []
    for i, slide in enumerate(prs.slides, 1):
        texts = [sh.text for sh in slide.shapes if getattr(sh, "has_text_frame", False) and sh.text]
        # 第13轮红②：幻灯片表格是 GraphicFrame（has_text_frame=False），原来整体丢失。
        for sh in slide.shapes:
            if getattr(sh, "has_table", False):
                for row in sh.table.rows:
                    cells = [c.text.strip() for c in row.cells]
                    if any(cells):
                        texts.append(" | ".join(cells))
        note = ""
        try:     # 讲者备注（演讲稿里常有正文没写的要点·实测漏「郑雅文」）
            if slide.has_notes_slide:
                note = (slide.notes_slide.notes_text_frame.text or "").strip()
        except Exception:  # noqa: BLE001
            note = ""
        if texts or note:
            out.append(f"[第{i}页] " + " / ".join(texts) + (f"\n  （备注）{note}" if note else ""))
    try:         # 原生图表的数据（系列/类别/数值）——图表里的数只存在这里
        from poc_pharma.shared.vision_read import pptx_chart_text
        charts = pptx_chart_text(raw)
        if charts:
            out.append(charts)
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(out)


def _extract_xlsx(raw: bytes, notes: list[str]) -> str:
    _zip_bomb_guard(raw)
    import openpyxl  # 懒加载

    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    out: list[str] = []
    try:
        for ws in wb.worksheets:
            out.append(f"# 工作表：{ws.title}")
            for r, row in enumerate(ws.iter_rows(values_only=True)):
                if r >= MAX_XLSX_ROWS:
                    notes.append(f"工作表「{ws.title}」超过 {MAX_XLSX_ROWS} 行，已截断。")
                    break
                cells = ["" if c is None else str(c) for c in row]
                if any(cells):
                    out.append(",".join(cells))
    finally:
        wb.close()
    return "\n".join(out)


def _decode_text_bytes(raw: bytes, notes: list[str]) -> str:
    """文本文件解码（第13轮红①）：utf-8 / gb18030 依次**严格**尝试。

    Windows 记事本默认 ANSI 的 txt、中文 Excel「另存为 CSV」默认 GBK——中文企业最常见的
    两类文件。原来一律 utf-8 errors=replace：整篇变 � 乱码但非空 → 绕过「抽不出字才记
    failed」判定，乱码静默入库、台账照记「已入库」。全都解不动 → 数乱码占比，超阈值
    如实判失败（返回空 + 诚实 note），别再喂乱码假装读懂。
    """
    if not raw:
        return ""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    if raw[:3] == b"\xef\xbb\xbf":
        raw = raw[3:]
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, ValueError):
            continue
    text = raw.decode("utf-8", errors="replace")
    if text and text.count("�") / max(len(text), 1) > 0.15:
        notes.append("编码无法识别（不是 UTF-8/GBK），内容没能读出——请转存为 UTF-8 后重传")
        return ""
    notes.append("个别字符编码异常，已尽量还原")
    return text


def extract_document_text(filename: str, raw: bytes, _depth: int = 0) -> tuple[str, list[str]]:
    """纯字节 → 文本（知识库/简历/对话中枢/飞书/企微共用·不依赖飞书下载）。

    PDF/docx/pptx(含备注与图表数据)/xlsx/文本 → 抽文字；老格式/WPS/苹果三件套 → 本机隔离容器转换后再抽；
    工程文件（CAD 图纸 DWG/DXF 等·eng_files 登记的）→ 本机隔离容器解析 + 精确计数后的统计摘要（eng_reader）；
    网页 → 只取可见文字（隐藏文字丢弃）；SVG → 文字层；Lottie → 文字图层；
    图片 → 返回空串（调用方走本机看图/OCR）。不支持 / 坏文件 → 空串 + note。永不抛。
    CPU 重活（PDF/Office 解析、转换）——调用方自己下线程池。
    """
    from poc_pharma.shared import media_reader as mr
    notes: list[str] = []
    ext = Path(filename or "").suffix.lower()
    try:
        if ext in mr.CONVERT_TARGET and _depth == 0:
            new_name, new_raw = mr.convert_legacy(filename, raw)
            if new_raw:
                text, n2 = extract_document_text(new_name, new_raw, _depth=1)
                if text.strip():
                    return text, n2
            if ext == ".rtf":                      # 转换服务不在 → 本机简易解析兜底
                from poc_pharma.shared.resume_formats import rtf_text
                t = rtf_text(raw)
                if t.strip():
                    return _cap_text(t.strip(), notes, filename), notes
            return "", [mr.legacy_hint(filename)]
        from poc_pharma.shared import eng_reader
        if _depth == 0 and eng_reader.is_eng(filename, raw):   # 整份字节：zip 资料包要看结尾的中央目录
            # 工程文件（先接 CAD 图纸）：本机隔离容器里解析 + 程序精确计数 → 统计摘要文字；读不了 → 人话原因 + 怎么导出
            text, enotes = eng_reader.read_eng(filename, raw)
            notes.extend(enotes)
            return _cap_text(text.strip(), notes, filename), notes
        if ext == ".pdf":
            # 第12轮红②同款页数闸：先数页再解析，几万页的 PDF 不再先付全文解析的代价。
            from poc_pharma.shared.dashboard_ingest import _PDF_PARSE_MAX_PAGES, _pdf_page_count
            _pp = _pdf_page_count(raw)
            if _pp > _PDF_PARSE_MAX_PAGES:
                return "", [f"PDF「{filename}」页数太多（{_pp} 页），没能处理——请拆分后再传"]
            text, _pages = _try_pdf_text(raw)
            if not text.strip():
                _pdf_unreadable_note(raw, notes)      # 设了打开密码/文件损坏 → 人话（别装成「扫描件」）
            return _cap_text(text.strip(), notes, f"PDF {filename}"), notes
        if ext == ".docx":
            return _cap_text(_extract_docx(raw).strip(), notes, filename), notes
        if ext == ".pptx":
            return _cap_text(_extract_pptx(raw).strip(), notes, filename), notes
        if ext == ".xlsx":
            return _cap_text(_extract_xlsx(raw, notes).strip(), notes, filename), notes
        if ext in mr.WEB_EXTS:
            text, info = mr.web_visible_text(raw)
            if info.get("hidden_dropped"):
                notes.append(f"网页里有 {info['hidden_dropped']} 处隐藏文字，已忽略")
            return _cap_text(text.strip(), notes, filename), notes
        if ext in mr.SVG_EXTS:
            return _cap_text(mr.svg_text(raw).strip(), notes, filename), notes
        if ext == ".zip":                     # 网页项目整包：取各网页的可见文字（不执行脚本）
            from poc_pharma.shared import resume_formats as _rf
            files, znotes = _rf.unpack_zip(raw)
            notes.extend(znotes)
            if not mr.is_web_project(list(files)):
                return "", notes + ["压缩包请解开后上传，或直接在知识库上传压缩包"]
            entry = _rf.pick_entry_html(list(files))
            pages = [entry] + sorted(n for n in files if n.lower().endswith(mr.WEB_EXTS) and n != entry)
            parts = []
            for n in pages[:20]:
                t, info = mr.web_visible_text(files[n])
                if info.get("hidden_dropped"):
                    notes.append(f"「{Path(n).name}」里有 {info['hidden_dropped']} 处隐藏文字，已忽略")
                if t.strip():
                    parts.append(f"[{Path(n).name}]\n{t.strip()}")
            return _cap_text("\n\n".join(parts), notes, filename), notes
        if ext == ".json":
            lt = mr.lottie_text(raw)
            if lt is not None:
                return _cap_text(lt.strip(), notes, filename), notes
        if ext in _TEXT_EXTS or ext == "":
            return _cap_text(_decode_text_bytes(raw, notes).strip(), notes, filename), notes
        if ext in _IMAGE_EXTS:
            return "", notes  # 图片 → 调用方走本机看图/OCR
    except Exception as exc:  # noqa: BLE001 坏文件不崩
        return "", [f"文件「{filename}」解析失败（{type(exc).__name__}）"]
    return "", [f"暂不支持「{ext or '该'}」类型文件"]


# ============== 各消息类型 handler ==============

async def image_result(fname: str, raw: bytes, notes: list[str], *, kind: str = "image") -> dict:
    """一张图（任意手机/相机格式）→ 原生图片块给云端模型看 + 本机识别出的文字进 derived
    （云端不可用时也有文字可答；风控/注入防护也看得到图里的字）。"""
    try:
        blocks = [_image_block(raw, notes, name=fname), {"type": "text", "text": _ANALYZE_IMAGE}]
    except Exception:  # noqa: BLE001
        note = f"图片「{fname}」打不开（文件可能损坏或格式不支持），麻烦换一张。"
        return _result(None, note, kind, [note])
    from poc_pharma.shared import universal_reader
    seen, _k = await universal_reader.enrich(fname, raw, "")     # 与知识库同一条本机精读
    derived = f"用户发来图片「{fname}」。" if kind == "file" else "用户发来一张图片。"
    if seen:
        derived += f"\n（本机识别出的图中内容）\n{seen}"
    return _result(blocks, derived, kind, notes)


async def media_file_result(fname: str, raw: bytes) -> dict:
    """以「文件」形式发来的音视频（mp3/m4a/silk/mov/mts/…）→ 统一转写 + 画面识别。"""
    from poc_pharma.shared import kb_media, media_reader
    e = media_reader.ext_of(fname)
    if e in media_reader.UNDECODABLE_VIDEO:
        note = media_reader.UNDECODABLE_VIDEO[e]
        return _result(None, note, "file", [note])
    from poc_pharma.shared import kb_vision
    fr = None
    if media_reader.kind_of(fname) == "video" and await kb_vision.local_available(None):
        async def fr(frames: list[bytes]) -> str:            # 与知识库/企微同一套本机看帧
            return await kb_vision.frame_reader(frames, eid=None, confidential=True)
    try:
        text, notes = await asyncio.wait_for(kb_media.media_to_text(fname, raw, purpose="chat", frame_reader=fr),
                                             timeout=VIDEO_DEADLINE)
    except TimeoutError:
        note = f"「{fname}」有点长、处理超时了，麻烦发短一点的片段或传到知识库。"
        return _result(None, note, "file", [note])
    if not text:
        note = "；".join(notes) or f"「{fname}」没能识别出语音或画面文字。"
        return _result(None, note, "file", notes)
    return _result(None, f"用户发来音视频文件「{fname}」，识别内容如下：\n{text}", "file", notes,
                   kb_text=text, kb_name=fname)


async def _handle_text(fc, content, message):  # type: ignore[no-untyped-def]
    return _result(None, str(content.get("text", "")), "text")


async def _handle_post(fc, content, message):  # type: ignore[no-untyped-def]
    return _result(None, _flatten_post(content), "post")


async def _handle_image(fc, content, message):  # type: ignore[no-untyped-def]
    notes: list[str] = []
    raw = await fc.download_resource(message.get("message_id", ""), content.get("image_key", ""), kind="image")
    if not raw:
        return _result(None, "", "image", ["这张图我没下到，麻烦再发一次。"])
    return await image_result("image.jpg", raw, notes, kind="image")


async def _handle_sticker(fc, content, message):  # type: ignore[no-untyped-def]
    key = content.get("image_key") or content.get("file_key") or ""
    kind = "image" if content.get("image_key") else "file"
    try:
        raw = await fc.download_resource(message.get("message_id", ""), key, kind=kind)
        if raw:
            notes: list[str] = []
            blocks = [_image_block(raw, notes, label="表情"), {"type": "text", "text": _ANALYZE_STICKER}]
            return _result(blocks, "用户发来一个表情。", "sticker", notes)
    except Exception:
        pass
    # 表情拿不到图就当文字处理，友好兜底
    return _result(None, "用户发来一个表情贴纸。", "sticker", [])


async def _handle_file(fc, content, message):  # type: ignore[no-untyped-def]
    """文件消息：照旧出原生块/抽字，再统一补本机精读（与知识库同一条·扫描件/图表/插图/纯动画网页）。"""
    raw = await fc.download_resource(message.get("message_id", ""), content.get("file_key", ""), kind="file")
    # 先查毒再识别（统一读取层 scan_first）——拦下了直接回发件人，不识别、不入库
    _scan: dict = {}
    if raw:
        from poc_pharma.shared import universal_reader as _ur
        _scan = await _ur.scan_first(str(content.get("file_name", "file")), raw, source="feishu")
        if _scan.get("blocked"):
            _m = str(_scan.get("message") or "")
            return _result(None, "", "file", [_m])

    class _Pre:                              # 只下载一次：内层复用这份字节
        async def download_resource(self, *_a, **_k):  # type: ignore[no-untyped-def]
            return raw
    res = await _handle_file_inner(_Pre(), content, message)
    if _scan:
        from poc_pharma.shared import file_guard as _fg
        _note = _fg.chat_note(_scan)        # 引擎真扫过才附「文件已查毒，未发现病毒」（随回复末尾的备注显示）
        if _note:
            res.setdefault("notes", []).append(_note)
    try:
        fname = str(content.get("file_name", "file"))
        from poc_pharma.shared import media_reader as _mr
        if raw and _mr.kind_of(fname) in ("pdf", "office", "web", "zip", "legacy"):
            from poc_pharma.shared import universal_reader
            rname, rraw = fname, raw
            if _mr.kind_of(fname) == "legacy":
                cn, cr = await asyncio.to_thread(_mr.convert_legacy, fname, raw)
                if cr:
                    rname, rraw = cn, cr
            base, _n = await asyncio.to_thread(extract_document_text, rname, rraw)
            deep, _k = await universal_reader.enrich(rname, rraw, base)
            if deep and deep not in (res.get("derived_text") or ""):
                res["derived_text"] = ((res.get("derived_text") or "") + "\n（本机识别出的内容）\n" + deep).strip()
                res["kb_text"] = ((res.get("kb_text") or base or "") + "\n\n" + deep).strip()
    except Exception:  # noqa: BLE001 补充失败不影响主结果
        pass
    return res


async def _handle_file_inner(fc, content, message):  # type: ignore[no-untyped-def]
    notes: list[str] = []
    fname = str(content.get("file_name", "file"))
    ext = Path(fname).suffix.lower()
    raw = await fc.download_resource(message.get("message_id", ""), content.get("file_key", ""), kind="file")
    if not raw:
        return _result(None, "", "file", [f"文件「{fname}」我没下到，麻烦再发一次。"])

    if ext == ".pdf":
        # 第12轮红②：三件套对齐 Dashboard 口径（普查#5）——闸必须在代价**前面**。
        # 原来先整份同步解析（跑在 main 事件循环上，几万页 PDF 卡死 76~224s、5 bot 全断、
        # 1600m 容器可能被 OOM 杀），尺寸闸还在解析之后。现在：①尺寸闸最先；②页数探针
        # （只读 xref，代价 ≪ 全文解析）；③真解析下线程池，事件循环不再被堵。
        if len(raw) > MAX_PDF_BYTES:
            note = f"PDF「{fname}」太大（>{MAX_PDF_BYTES // 1_000_000}MB），麻烦拆分或发关键页。"
            return _result(None, note, "file", [note])
        from poc_pharma.shared.dashboard_ingest import _PDF_PARSE_MAX_PAGES, _pdf_page_count
        _probe = await asyncio.to_thread(_pdf_page_count, raw)
        if _probe > _PDF_PARSE_MAX_PAGES:
            note = f"PDF「{fname}」页数太多（{_probe} 页），麻烦拆分后再发。"
            return _result(None, note, "file", [note])
        # 大文字型 PDF → 抽文字（省 token）；小 PDF / 抽不出文字(扫描件) → 原生 document 块(保真+可 OCR)。
        text, pages = await asyncio.to_thread(_try_pdf_text, raw)
        if not text.strip():
            _bad: list[str] = []
            # 设了打开密码：原件送云端也读不了（接口直接拒）→ 说人话。损坏的照旧交原生块/OCR 兜底（云端偶尔读得动）
            if await asyncio.to_thread(_pdf_unreadable_note, raw, _bad) == "password":
                note = f"PDF「{fname}」：{_bad[0]}"
                return _result(None, note, "file", [note])
        # 原生块有 API 硬上限（31MB/100页）——超出的不再一刀拒，改走本地路（抽字/本地 OCR）。
        _known = pages if pages > 0 else (_probe if _probe > 0 else 0)
        native_ok = len(raw) <= NATIVE_PDF_MAX_BYTES and (
            _known <= NATIVE_PDF_MAX_PAGES if _known else True
        )
        if len(text) > 200 and (pages > PDF_TEXT_PAGES or not native_ok):
            text = _cap_text(text, notes, label=f"PDF {fname}")
            notes.append(f"PDF 共 {pages} 页，已转文字省 token；要看图表原件请发关键页。")
            return _result(
                None,
                f"用户发来 PDF「{fname}」（{pages}页），请阅读后把要点、关键信息和你的分析清楚地讲给我。内容如下：\n{text}",
                "file", notes, kb_text=text, kb_name=fname,
            )
        if native_ok:
            blocks = [_pdf_block(raw), {"type": "text", "text": _analyze_pdf(fname)}]
            # 小 PDF 走原生块给 Claude 看；若已抽到文字层也顺手入库，供以后文字检索。
            return _result(blocks, f"用户发来 PDF 文件：{fname}。", "file", notes,
                           kb_text=(text or None), kb_name=fname)
        # 大扫描件（超原生块上限且无可用文字层）→ 本地 OCR（不出内网），识别不了才诚实拒。
        from poc_pharma.shared.ocr import ocr_pdf, tesseract_available
        if not tesseract_available():
            note = (f"PDF「{fname}」是大扫描件（超出 {NATIVE_PDF_MAX_BYTES // 1_000_000}MB/"
                    f"{NATIVE_PDF_MAX_PAGES} 页直读上限），且当前环境未装本地 OCR——"
                    "请转文字版 PDF 或拆分后再发。")
            return _result(None, note, "file", [note])
        ocr_notes: list[str] = []
        ocr_text = await asyncio.to_thread(ocr_pdf, raw, None, ocr_notes)
        if ocr_text:
            notes.append(f"PDF「{fname}」是大扫描件，已本地 OCR 识别成文字。")
            notes.extend(ocr_notes)
            ocr_text = _cap_text(ocr_text, notes, label=f"PDF {fname}")
            return _result(
                None,
                f"用户发来扫描版 PDF「{fname}」，以下是本地 OCR 识别出的内容，"
                f"请阅读后把要点、关键信息和你的分析清楚地讲给我：\n{ocr_text}",
                "file", notes, kb_text=ocr_text, kb_name=fname,
            )
        note = f"PDF「{fname}」是大扫描件，本地 OCR 没能识别出文字——请换更清晰的版本或拆分后再发。"
        return _result(None, note, "file", [note] + ocr_notes)

    from poc_pharma.shared import media_reader as _mr
    if ext in _IMAGE_EXTS:
        return await image_result(fname, raw, notes, kind="file")
    if _mr.kind_of(fname) in ("audio", "video", "undecodable_video"):
        return await media_file_result(fname, raw)

    # 以下都抽成文字 → content_blocks=None，derived_text 带全文（风控也看得到）
    # 统一读取层：docx/pptx/xlsx/文本 + 老格式/WPS/苹果三件套（本机转换）+ 网页可见文字 + SVG/Lottie
    text, enotes = await asyncio.to_thread(extract_document_text, fname, raw)
    notes.extend(enotes)
    if not text.strip() and enotes:
        note = "；".join(enotes)
        return _result(None, note, "file", notes)
    text = _cap_text(text.strip(), notes, label=f"文件 {fname}")
    if not text:
        return _result(None, f"文件「{fname}」是空的或没读到内容。", "file", notes)
    return _result(
        None,
        f"用户发来文件「{fname}」，请阅读后把要点、关键信息和你的分析清楚地讲给我。内容如下：\n{text}",
        "file", notes, kb_text=text, kb_name=fname,
    )


async def _handle_audio(fc, content, message):  # type: ignore[no-untyped-def]
    raw = await fc.download_resource(message.get("message_id", ""), content.get("file_key", ""), kind="file")
    if not raw:
        return _result(None, "", "audio", ["这段语音我没下到，麻烦再发一次或转文字。"])
    from poc_pharma.shared.asr import transcribe_audio_bytes  # 懒加载（whisper）

    try:
        text = await asyncio.wait_for(transcribe_audio_bytes(raw, suffix=".ogg"), timeout=ASR_DEADLINE)
    except TimeoutError:
        return _result(None, "", "audio", ["语音有点长、识别超时了，麻烦发短一点或直接转文字给我。"])
    if not text:
        return _result(None, "", "audio", ["这段语音我没听清，麻烦再说一遍或转文字。"])
    # 语音轮给模型 ASR 容错指令——转写可能有同音错字/缺标点，按发音相近词理解、别把识别误差当用户原意较真（文字轮无此提示=文
    # 字输入不该被"容错"歪曲）。价格红线正交：转写文本仍完整落 derived_text 过风控。此前缀会被当"用户原话"落对话史逐轮重放
    # 并进沉淀语料——压到最短仍保 ASR 容错语义
    return _result(None, f"用户语音说（语音转写，同音字按业务词理解）：{text}", "audio", [])


async def _handle_video(fc, content, message):  # type: ignore[no-untyped-def]
    raw = await fc.download_resource(message.get("message_id", ""), content.get("file_key", ""), kind="file")
    if not raw:
        return _result(None, "", "video", ["这段视频我没下到，麻烦再发一次。"])
    from poc_pharma.shared.video_ingest import extract_video  # 懒加载（ffmpeg）

    try:
        frames, transcript, notes = await asyncio.wait_for(
            extract_video(raw, max_frames=VIDEO_MAX_FRAMES), timeout=VIDEO_DEADLINE
        )
    except TimeoutError:
        return _result(None, "", "video", ["视频处理超时了，麻烦发短一点的片段。"])
    if not frames and not transcript:
        return _result(None, "", "video", ["这段视频我没看清（可能太短或损坏），麻烦换一个。"])

    blocks: list[dict] = []
    img_notes: list[str] = []
    for fr in frames:
        try:
            blocks.append(_image_block(fr, img_notes, label="视频帧"))
        except Exception:
            pass
    summary = f"这是用户发来视频的 {len(blocks)} 帧画面（覆盖全程）。"
    if transcript:
        summary += f"\n视频里的语音转写：{transcript}"
    summary += (
        "\n请根据这些画面和语音，识别并分析视频内容，把发生了什么、关键信息和你的判断"
        "清楚地讲给我；涉及报价/产品/客户/经营的请按你的职责处理。"
    )
    blocks.append({"type": "text", "text": summary})
    derived = f"用户发来一段视频。语音：{transcript}" if transcript else "用户发来一段视频（无语音）。"
    from poc_pharma.shared import kb_vision
    seen = await kb_vision.quick_frames(frames, max_n=6)
    if seen:
        derived += f"\n（本机识别出的画面文字）\n{seen}"
    return _result(blocks, derived, "video", notes)


async def _handle_unsupported(fc, content, message):  # type: ignore[no-untyped-def]
    mtype = message.get("message_type", "")
    note = f"暂不支持「{mtype or '这种'}」消息，麻烦发文字 / 语音 / 图片 / 文件 / 视频给我。"
    return _result(None, note, mtype or "unknown", [note])


_DISPATCH = {
    "text": _handle_text,
    "post": _handle_post,
    "image": _handle_image,
    "sticker": _handle_sticker,
    "file": _handle_file,
    "audio": _handle_audio,
    "media": _handle_video,   # 飞书视频消息类型是 media
    "video": _handle_video,
}


async def build_multimodal_input(fc: FeishuClient, message: dict) -> dict:
    """把一条飞书消息摄取成 {content_blocks, derived_text, kind, notes}。永不抛、永不崩 webhook。"""
    mtype = message.get("message_type", "")
    try:
        content = json.loads(message.get("content") or "{}")
    except (json.JSONDecodeError, TypeError):
        content = {}
    handler = _DISPATCH.get(mtype, _handle_unsupported)
    try:
        return await handler(fc, content, message)
    except Exception as exc:  # 任何意外都优雅兜底
        return _result(
            None, "", mtype or "unknown",
            [f"这条消息我暂时没处理好（{type(exc).__name__}），麻烦换文字 / 图片 / PDF 发我。"],
        )
