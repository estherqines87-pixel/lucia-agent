"""任意文件 → 文字（对话入口共用·「所有入口同一套能力」）。

给只能收文字的入口（企业微信）和各入口的派生文字用：照片=本机认字(+图意)，音视频=新语音路由 +
画面识别，文档=统一抽取（含老格式转换/网页可见文字/SVG/Lottie/网页项目 zip），扫描 PDF=本机按页认字。
底层全是 media_reader / kb_vision / kb_media / feishu.ingest.extract_document_text，这里只做分流。
永不抛；读不出 → ("", [人话说明])。
"""
from __future__ import annotations

import asyncio
from typing import Any


async def enrich(name: str, raw: bytes, text: str, *, deadline: float | None = None) -> tuple[str, str]:
    """与知识库同一条本机精读：kb_vision.plan 判定（扫描件/图片/带图表的 PDF·Office/纯动画网页/网页项目）
    → read_document（本机档）。返回 (精读文字, 类型)；没必要/读不出/超时 → ("", "")。
    对话入口用它补派生文字：云端不可用时也有文字可答，风控/注入防护也看得到。"""
    import os

    from poc_pharma.shared import kb_vision
    if not await kb_vision.local_available(None):
        return "", ""
    try:
        kind = await asyncio.to_thread(kb_vision.plan, name, raw, text or "")
    except Exception:  # noqa: BLE001
        return "", ""
    if not kind:
        return "", ""
    dl = deadline if deadline is not None else float(os.getenv("CHAT_LOCAL_READ_DEADLINE", "120"))
    try:
        body, _notes, _used = await asyncio.wait_for(
            kb_vision.read_document(name, raw, text or "", kind, use_cloud=False, use_local=True), timeout=dl)
    except Exception:  # noqa: BLE001 超时/失败 → 不阻塞对话
        return "", ""
    return (body or "").strip(), kind


async def scan_first(name: str, raw: bytes | None = None, *, path: str | None = None, source: str = "chat",
                     enterprise_id: Any = None, user_id: Any = None) -> dict[str, Any]:
    """五个上传入口（知识库 / 简历 / 对话中枢 / 飞书 / 企业微信·另加海外渠道）在识别之前都先调它——查毒引擎 + 结构风险 + 一条
    查毒记录（shared/file_guard）。返回界面结果：blocked=True → 调用方不再识别、不保存，把 message 回给发件人；其余照
    常识别，并把 label（「已查毒·安全」/「未启用查毒」…）显示给人看。永不抛。"""
    from poc_pharma.shared import file_guard
    return await file_guard.check(name, raw, path=path, source=source, enterprise_id=enterprise_id, user_id=user_id)


async def read_any(name: str, raw: bytes, *, purpose: str = "chat",
                   deadline: float | None = None, scan_source: str = "",
                   enterprise_id: Any = None, user_id: Any = None) -> tuple[str, list[str]]:
    """scan_source 不空（企业微信 / 海外渠道）→ 先 scan_first：拦下了直接回 ("", [拦下的话])，不识别。"""
    from poc_pharma.shared import kb_vision, media_reader
    if scan_source:
        sc = await scan_first(name, raw, source=scan_source, enterprise_id=enterprise_id, user_id=user_id)
        if sc.get("blocked"):
            return "", [str(sc.get("message") or "")]
    kind = media_reader.kind_of(name)
    try:
        if kind == "undecodable_video":
            return "", [media_reader.UNDECODABLE_VIDEO[media_reader.ext_of(name)]]
        if kind in ("audio", "video"):
            from poc_pharma.shared import kb_media
            fr = None
            if kind == "video" and await kb_vision.local_available(None):
                async def fr(frames: list[bytes]) -> str:
                    return await kb_vision.frame_reader(frames, eid=None, confidential=True)
            return await kb_media.media_to_text(name, raw, frame_reader=fr, purpose=purpose)
        notes: list[str] = []
        rname, rraw = name, raw
        if kind == "legacy":
            cn, cr = await asyncio.to_thread(media_reader.convert_legacy, name, raw)
            if cr:
                rname, rraw = cn, cr
        text = ""
        if kind != "image":
            from poc_pharma.feishu.ingest import extract_document_text
            text, notes = await asyncio.to_thread(extract_document_text, rname, rraw)
        if media_reader.ext_of(name) in media_reader.SVG_EXTS:
            text = media_reader.svg_text(raw)
        deep, dkind = await enrich(rname, rraw, text, deadline=deadline)
        if deep:
            if dkind in ("image", "scan") or not text.strip():
                text = deep
            else:
                text = text.rstrip() + "\n\n（本机识别出的图表/画面内容）\n" + deep
        if not text.strip() and kind in ("image", "pdf") and media_reader.ext_of(name) not in media_reader.SVG_EXTS:
            # 本机识别模型还没下好/不可用 → 回落普通本机 OCR（与知识库同一条兜底）
            from poc_pharma.shared.ocr import extract_with_ocr
            t2, n2 = await asyncio.to_thread(extract_with_ocr, name, raw)
            if t2.strip():
                text, notes = t2, [n for n in n2 if "OCR" not in n]
        if kind == "image" and "动态照片里录到的声音" not in text:
            said = await kb_vision.motion_photo_speech(name, raw, purpose)
            if said:
                text += f"\n（动态照片里录到的声音）{said}"
        if not text.strip() and not notes:
            notes.append("这个文件里没识别出文字")
        return text.strip(), [n for n in notes if n]
    except Exception as exc:  # noqa: BLE001
        print(f"[reader] 读取失败 {media_reader.ext_of(name)}: {type(exc).__name__}")
        return "", ["这个文件没能读出来，可能已损坏——请换个格式再发"]


__all__: list[Any] = ["read_any", "scan_first"]
