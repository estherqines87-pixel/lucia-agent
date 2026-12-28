"""Dashboard 上传摄取:任意图片/视频/语音/文件 → Claude 多模态块 + 派生文字。

复用飞书摄取层(feishu/ingest)的识别件(图片压缩/PDF 双策略/Office 抽字)与
asr(whisper 语音转写)/video_ingest(智能抽帧),但输入是浏览器 multipart 上传的
原始字节,不依赖 FeishuClient/message_id。

契约(与飞书 build_multimodal_input 同构):
  ingest_upload(filename, raw, mime) -> {name, kind, blocks, derived, note}
  - blocks: Claude 内容块(image/document/text);无需原生块时为 []
  - derived: 派生文字(转写/抽取正文/说明)——价格红线靠它过输入侧风控,一定非空
  - note: 给用户看的诚实提示(不支持/太大/转写失败),空串=正常

价格红线正交:这里只做「进」不做「出」——输出侧 filter_rx_price 在各 Agent 照过。永不抛。
"""
from __future__ import annotations

import os
from pathlib import Path

from poc_pharma.feishu.ingest import (
    _ANALYZE_IMAGE,
    _IMAGE_EXTS,
    MAX_PDF_BYTES,
    NATIVE_PDF_MAX_BYTES,
    NATIVE_PDF_MAX_PAGES,
    PDF_TEXT_PAGES,
    _analyze_pdf,
    _cap_text,
    _image_block,
    _pdf_block,
    _try_pdf_text,
    extract_document_text,
)
from poc_pharma.shared import media_reader as _mr  # noqa: E402 统一读取层（全部入口同一张格式表）

_AUDIO_EXTS = set(_mr.AUDIO_EXTS)
_VIDEO_EXTS = set(_mr.VIDEO_EXTS) | set(_mr.UNDECODABLE_VIDEO)
# Dashboard 单视频抽帧上限(比飞书的 40 收敛:一条消息可带多个附件,AskRequest 总块数 ≤120)
_DASH_VIDEO_FRAMES = 16

_SUPPORTED_HINT = ("支持:照片(含手机/相机格式)/视频/语音/PDF/Word/Excel/PPT(含老格式与 WPS/苹果文件)/CAD 图纸(DWG/DXF)/"
                   "电路板(Gerber/KiCad/Eagle/Altium/IPC-2581/ODB++)/三维模型(STEP/IGES/STL/OBJ/3MF)/网页/文本")


def _item(name: str, kind: str, blocks: list | None, derived: str, note: str = "") -> dict:
    return {"name": name, "kind": kind, "blocks": blocks or [], "derived": derived or "", "note": note}


async def _ingest_image(fname: str, raw: bytes) -> dict:
    """照片 → 原生图片块（任意手机/相机格式先转 JPEG、按 EXIF 转正）+ 本机识别文字进 derived
    （云端不可用时也有文字可答；风控/注入防护也看得到图里的字）。"""
    notes: list[str] = []
    try:
        blocks = [_image_block(raw, notes, name=fname), {"type": "text", "text": _ANALYZE_IMAGE}]
    except Exception:  # noqa: BLE001 - 坏图/伪装扩展名 → 诚实告知（SVG 退到文字层）
        if _mr.ext_of(fname) in _mr.SVG_EXTS:
            t = _mr.svg_text(raw)
            if t:
                return _item(fname, "image", None, f"用户上传了矢量图「{fname}」，其中文字：\n{t}", "")
        return _item(fname, "image", None, f"用户上传了图片「{fname}」，但文件已损坏或格式无法解析。",
                     f"「{fname}」无法解析（文件可能损坏），请换一张试试")
    derived = f"用户上传图片：{fname}。"     # 图中文字由 ingest_upload 统一补本机精读
    return _item(fname, "image", blocks, derived, "；".join(notes))


async def _ingest_audio(fname: str, raw: bytes, ext: str) -> dict:
    from poc_pharma.shared import asr, kb_media
    notes: list[str] = []
    try:   # 新语音路由（聊天=低延迟档）；微信 silk 先解码
        if ext in (".silk", ".slk"):
            body, notes = await kb_media.media_to_text(fname, raw, purpose="chat")
            text = body.split("== 语音内容 ==", 1)[-1].strip() if body else ""
        else:
            text = await asr.transcribe_audio_bytes(raw, suffix=ext or ".webm", purpose="chat")
    except Exception:  # noqa: BLE001
        text = ""
    return _audio_item(fname, text, notes)


def _audio_item(fname: str, text: str, notes: list[str]) -> dict:
    """转写结果 → 附件（字节读法与按路径读法共用一处）。"""
    if not text:
        return _item(fname, "audio", None, f"用户上传了语音「{fname}」，但没能转写出内容。",
                     "；".join(notes) or f"「{fname}」没听清（转写为空），请重录或换文件")
    return _item(fname, "audio", None, f"用户上传语音「{fname}」，转写内容如下：\n{text}", "")


async def _ingest_video(fname: str, raw: bytes) -> dict:
    from poc_pharma.shared import video_ingest
    if _mr.ext_of(fname) in _mr.UNDECODABLE_VIDEO:
        hint = _mr.UNDECODABLE_VIDEO[_mr.ext_of(fname)]
        return _item(fname, "video", None, f"用户上传了视频「{fname}」，但{hint}。", hint)
    try:
        frames, transcript, vnotes = await video_ingest.extract_video(raw, max_frames=_DASH_VIDEO_FRAMES,
                                                                      purpose="chat")
    except Exception:  # noqa: BLE001
        frames, transcript, vnotes = [], "", ["视频解析失败"]
    return await _video_item(fname, frames, transcript, vnotes)


async def _video_item(fname: str, frames: list | None, transcript: str, vnotes: list[str] | None) -> dict:
    """关键帧 + 转写 → 附件（字节读法与按路径读法共用一处）。"""
    notes: list[str] = list(vnotes or [])
    blocks: list[dict] = []
    for fr in frames or []:
        try:
            blocks.append(_image_block(fr, notes, label="视频帧"))
        except Exception:  # noqa: BLE001 - 单帧坏了跳过，别废整条视频
            continue
    if not blocks and not transcript:
        return _item(fname, "video", None, f"用户上传了视频「{fname}」，但没能解析出画面或声音。",
                     f"「{fname}」无法解析（格式不支持或文件损坏）")
    summary = (
        f"以上是视频「{fname}」的关键帧（共 {len(blocks)} 帧，按时间顺序）。"
        + (f"\n视频语音转写：\n{transcript}" if transcript else "\n（视频没有可转写的语音。）")
        + "\n请结合关键帧和转写理解视频内容，把关键信息和你的判断清楚地讲给我；"
          "属于你职责范围的请直接处理。"
    )
    blocks.append({"type": "text", "text": summary})
    derived = f"用户上传视频「{fname}」。" + (f"语音转写：{transcript}" if transcript else "")
    from poc_pharma.shared import kb_vision
    seen = await kb_vision.quick_frames(frames or [], max_n=6)
    if seen:        # 画面上的字也进派生文字：云端不可用时有文字可答、风控看得到
        derived += f"\n（本机识别出的画面文字）\n{seen}"
    return _item(fname, "video", blocks, derived, "；".join(n for n in notes if n))


# 普查#5：文字抽取的页数硬顶。实测(1600m)：12000 页解析 76 秒/峰值 556MB，36000 页 224 秒/
# 峰值 1571MB→OOM——页数才是解析的血量，尺寸闸挡不住"小而超长"的病理 PDF。
_PDF_PARSE_MAX_PAGES = int(os.getenv("PDF_PARSE_MAX_PAGES", "3000"))


def _pdf_page_count(raw: bytes) -> int:
    """只读 xref 数页数，不抽正文（代价 ≪ 全文抽取）。失败 → -1=未知（放行给下游自兜）。"""
    try:
        import io

        from pypdf import PdfReader
        return len(PdfReader(io.BytesIO(raw)).pages)
    except Exception:  # noqa: BLE001
        return -1


async def _ingest_pdf(fname: str, raw: bytes) -> dict:
    import asyncio
    notes: list[str] = []
    # 普查#5：闸必须在代价**前面**。原来先整份解析完、第二步才看大小——文字型 PDF 永远走不到
    # 尺寸闸，24.7MB/36000 页在 1600m 里 224 秒卡死事件循环后 OOM（main=飞书接入+后台+调度器一起断）。
    if len(raw) > MAX_PDF_BYTES:
        note = f"PDF「{fname}」太大（>{MAX_PDF_BYTES // 1_000_000}MB），请拆分或发关键页"
        return _item(fname, "file", None, f"用户上传了 PDF「{fname}」，但{note}。", note)
    pages_probe = await asyncio.to_thread(_pdf_page_count, raw)
    if pages_probe > _PDF_PARSE_MAX_PAGES:
        note = f"PDF「{fname}」页数太多（{pages_probe} 页 > {_PDF_PARSE_MAX_PAGES} 页），请拆分后再传"
        return _item(fname, "file", None, f"用户上传了 PDF「{fname}」，但{note}。", note)
    # 与飞书 _handle_file 同策略:大文字型 PDF → 抽文字省 token；小/扫描件 → 原生 document 块(可 OCR)。
    # 解析是 CPU 重活：丢线程池（asr/video_ingest 同款处理），同步跑会堵死 main 的事件循环。
    text, pages = await asyncio.to_thread(_try_pdf_text, raw)
    if not text.strip():
        from poc_pharma.feishu.ingest import _pdf_unreadable_note
        _bad: list[str] = []
        # 设了打开密码：原件送云端也读不了（接口直接拒）→ 说人话。损坏的照旧交原生块/OCR 兜底
        if await asyncio.to_thread(_pdf_unreadable_note, raw, _bad) == "password":
            note = f"PDF「{fname}」：{_bad[0]}"
            return _item(fname, "file", None, f"用户上传了 PDF「{fname}」，但{_bad[0]}。", note)
    # 原生块有 API 硬上限（31MB/100页）——超出的不再一刀拒，改走本地路（抽字/本地 OCR）。
    _known = pages if pages > 0 else (pages_probe if pages_probe > 0 else 0)
    native_ok = len(raw) <= NATIVE_PDF_MAX_BYTES and (
        _known <= NATIVE_PDF_MAX_PAGES if _known else True
    )
    if len(text) > 200 and (pages > PDF_TEXT_PAGES or not native_ok):
        text = _cap_text(text, notes, label=f"PDF {fname}")
        derived = (f"用户上传 PDF「{fname}」（{pages}页），请阅读后把要点、关键信息和你的分析"
                   f"清楚地讲给我。内容如下：\n{text}")
        return _item(fname, "file", None, derived, "；".join(notes))
    if native_ok:
        blocks = [_pdf_block(raw), {"type": "text", "text": _analyze_pdf(fname)}]
        derived = f"用户上传 PDF 文件：{fname}。"
        if text.strip():         # 文字层也进 derived：云端不可用时有文字可答、风控看得到
            derived += "\n（文件文字层）\n" + _cap_text(text.strip(), notes, label=f"PDF {fname}")
        return _item(fname, "file", blocks, derived, "")
    # 大扫描件（超原生块上限且无可用文字层）→ 本地 OCR（不出内网），识别不了才诚实拒。
    from poc_pharma.shared.ocr import ocr_pdf, tesseract_available
    if not tesseract_available():
        note = (f"PDF「{fname}」是大扫描件（超出 {NATIVE_PDF_MAX_BYTES // 1_000_000}MB/"
                f"{NATIVE_PDF_MAX_PAGES} 页直读上限），且当前环境未装本地 OCR——"
                "请转文字版 PDF 或拆分后再传。")
        return _item(fname, "file", None, f"用户上传了 PDF「{fname}」，但{note}", note)
    ocr_notes: list[str] = []
    ocr_text = await asyncio.to_thread(ocr_pdf, raw, None, ocr_notes)
    if ocr_text:
        notes.append(f"PDF「{fname}」是大扫描件，已本地 OCR 识别成文字。")
        notes.extend(ocr_notes)
        ocr_text = _cap_text(ocr_text, notes, label=f"PDF {fname}")
        derived = (f"用户上传扫描版 PDF「{fname}」，以下是本地 OCR 识别出的内容，"
                   f"请阅读后把要点、关键信息和你的分析清楚地讲给我：\n{ocr_text}")
        return _item(fname, "file", None, derived, "；".join(notes))
    note = f"PDF「{fname}」是大扫描件，本地 OCR 没能识别出文字——请换更清晰的版本或拆分后再传"
    return _item(fname, "file", None, f"用户上传了 PDF「{fname}」，但{note}。",
                 "；".join([note] + ocr_notes))


async def ingest_path(filename: str, path: str, mime: str = "", kind: str = "") -> dict | None:
    """大文件（对话中枢分片上传落盘的）按路径读：视频＝抽关键帧 + 转写声音；录音＝转写。与字节读法同一套产出（_video_item /
    _audio_item），只是不把整个文件读进内存（内存与文件大小无关）。kind 由调用方按文件内容判好（media_sniff）；其它类
    型 → None（调用方按字节读）。永不抛。"""
    fname = filename or "file"
    ext = Path(fname).suffix.lower()
    m = (mime or "").lower()
    k = kind or ("video" if (m.startswith("video/") or ext in _VIDEO_EXTS) else
                 "audio" if (m.startswith("audio/") or ext in _AUDIO_EXTS) else "")
    try:
        if k == "video":
            from poc_pharma.shared import video_ingest
            if _mr.ext_of(fname) in _mr.UNDECODABLE_VIDEO:
                hint = _mr.UNDECODABLE_VIDEO[_mr.ext_of(fname)]
                return _item(fname, "video", None, f"用户上传了视频「{fname}」，但{hint}。", hint)
            try:
                frames, transcript, vnotes = await video_ingest.extract_video_path(
                    path, max_frames=_DASH_VIDEO_FRAMES, purpose="chat")
            except Exception:  # noqa: BLE001
                frames, transcript, vnotes = [], "", ["视频解析失败"]
            return await _video_item(fname, frames, transcript, vnotes)
        if k == "audio":
            from poc_pharma.shared import asr
            try:
                text = await asr.transcribe_audio_path(path, purpose="chat")
            except Exception:  # noqa: BLE001
                text = ""
            return _audio_item(fname, text, [])
    except Exception as exc:  # noqa: BLE001 - 摄取层永不抛
        return _item(fname, "file", None, f"用户上传了文件「{fname}」，解析时出错。",
                     f"「{fname}」解析失败（{type(exc).__name__}），请重试或换格式")
    return None


async def ingest_upload(filename: str, raw: bytes, mime: str = "") -> dict:
    """浏览器上传的一个文件 → 多模态块 + 派生文字。按 mime 优先、扩展名兜底分流。永不抛。
    派生文字统一补本机精读（与知识库同一条：扫描件/图表/插图/纯动画网页/网页项目）。"""
    item = await _ingest_upload_inner(filename, raw, mime)
    try:
        if item.get("kind") in ("image", "file"):
            from poc_pharma.shared import universal_reader
            fname = filename or "file"
            if item.get("kind") == "image":
                deep, _k = await universal_reader.enrich(fname, raw, "")
            else:
                import asyncio as _aio
                base = ""
                if _mr.kind_of(fname) in ("pdf", "office", "web", "zip", "image"):
                    base, _n = await _aio.to_thread(extract_document_text, fname, raw)
                deep, _k = await universal_reader.enrich(fname, raw, base)
            if deep and deep not in item.get("derived", ""):
                item["derived"] = (item.get("derived", "") + "\n（本机识别出的内容）\n" + deep).strip()
    except Exception:  # noqa: BLE001 补充失败不影响主结果
        pass
    return item


async def _ingest_upload_inner(filename: str, raw: bytes, mime: str = "") -> dict:
    fname = filename or "file"
    ext = Path(fname).suffix.lower()
    mime = (mime or "").lower()
    try:
        # 工程文件先认扩展名：浏览器常把 .dwg / .dxf 报成 image/vnd.dwg、image/vnd.dxf，按 mime 会被当成照片去解码（硬件类同理：
        # 有的系统把 Gerber 报成 image/x-gerber、STL 报成 model/stl——共用扩展名再看文件头）
        from poc_pharma.shared import eng_reader as _eng_reader
        if ext in _mr.ENG_EXTS or _eng_reader.is_eng(fname, raw):
            mime = ""
        if mime.startswith("image/") or ext in _IMAGE_EXTS:
            return await _ingest_image(fname, raw)
        if mime.startswith("audio/") or ext in _AUDIO_EXTS:
            return await _ingest_audio(fname, raw, ext)
        if mime.startswith("video/") or ext in _VIDEO_EXTS or ext == ".webm":
            return await _ingest_video(fname, raw)
        if mime == "application/pdf" or ext == ".pdf":
            return await _ingest_pdf(fname, raw)
        # 文档类（docx/pptx/xlsx/文本 + 老格式/WPS/苹果三件套 + 工程文件/CAD 图纸 + 网页可见文字 + SVG/Lottie + 网页项目 zip）
        # → 统一抽取进 derived（风控也看得到）
        import asyncio as _aio
        text, notes = await _aio.to_thread(extract_document_text, fname, raw)
        if not text:
            return _item(fname, "file", None,
                         f"用户上传了文件「{fname}」，但没能抽出文字内容。",
                         "；".join(notes) or f"「{fname}」抽不出内容（可能是空文件），{_SUPPORTED_HINT}")
        derived = (f"用户上传文件「{fname}」，请阅读后把要点、关键信息和你的分析清楚地讲给我。"
                   f"内容如下：\n{text}")
        return _item(fname, "file", None, derived, "；".join(notes))
    except Exception as exc:  # noqa: BLE001 - 摄取层永不抛,单文件失败不废整批
        return _item(fname, "file", None,
                     f"用户上传了文件「{fname}」，解析时出错。",
                     f"「{fname}」解析失败（{type(exc).__name__}），请重试或换格式")
