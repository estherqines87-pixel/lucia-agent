"""HR 智能简历筛选器·核心引擎。

流程：解析简历（PDF/Word/文本→文字·设计型/扫描 PDF 整份看图；图片/截图/动图/视频帧→AI 看图结构化转写）→ 按医药岗位结构化打分
（防幻觉：只基于简历原文，缺失如实标）→ 排序榜单 → 候选人对比打榜 → 面试题。

隐私：候选人 PII（姓名/联系方式/简历正文/原始文件）一律 field_crypto 加密存，HR 授权可见、DB dump 解不开；原始文件留存
30 天自动清理。价格红线正交：与处方药价格红线无关，不碰任何价格逻辑。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
from typing import Any

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared import field_crypto, job_templates
from poc_pharma.shared.content_pack import text as content_text

_MAX_RESUME_CHARS = int(os.getenv("RESUME_MAX_CHARS", "9000"))   # 单份简历喂模型上限（防 token 爆）
_SCORE_CONCURRENCY = int(os.getenv("RESUME_CONCURRENCY", "4"))   # 批量打分并发
_RETAIN_DAYS = int(os.getenv("RESUME_RETAIN_DAYS", "30"))        # 原始文件留存天数
_RAW_FILE_MAX = int(os.getenv("RESUME_RAW_MAX_BYTES", "6000000"))  # 超此不留原件（仅留文本+评分）


def _model() -> str:
    from poc_pharma.shared.model_registry import default_model, effective_model
    return effective_model(default_model())


def _client(client: Any = None) -> Any:
    if client is not None:
        return client
    from poc_pharma.shared.llm_client import AsyncAnthropic
    return AsyncAnthropic()


def _text_of(resp: Any) -> str:
    return "".join(getattr(b, "text", "") for b in resp.content
                   if getattr(b, "type", "") == "text").strip()


def _parse_json(raw: str) -> dict[str, Any]:
    """从模型输出里抠出 JSON（容忍 ```json 包裹 / 前后噪声）。失败→{}。"""
    s = (raw or "").strip()
    if s.startswith("```"):
        s = s.split("```", 2)[1] if "```" in s[3:] else s.strip("`")
        if s.lstrip().startswith("json"):
            s = s.lstrip()[4:]
    a, b = s.find("{"), s.rfind("}")
    if a >= 0 and b > a:
        s = s[a:b + 1]
    try:
        out = json.loads(s)
        return out if isinstance(out, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


# ── 解析：字节 → 简历文本 ──
_PDF_VISION_PAGES = int(os.getenv("RESUME_PDF_VISION_PAGES", "6"))     # 简历 PDF 看图最多几页
_PDF_VISION_MODE = os.getenv("RESUME_PDF_VISION", "auto")              # auto / always / off


async def _vision_ocr(images: list[bytes], notes: list[str], *, client: Any = None) -> str:
    """若干张图 → AI 看图结构化转写（文字+版面+表格+图表含义）。AI 不可用 → 记「稍后会自动重打」（可重试）。

    统一走 vision_read（计费咽喉·hr 入账）；转写结果由 score_resume 照常过注入防护。"""
    from poc_pharma.shared import resume_formats as rf
    from poc_pharma.shared import vision_read
    if not images:
        return ""
    r = await vision_read.read_images(images, purpose="resume", agent="hr", client=client, label="简历")
    if r.ok:
        notes.extend(r.notes)
        return r.text
    if r.reason == vision_read.R_BAD:
        notes.append("图片打不开，可能已损坏——请重新导出后再传")
        return ""
    # 云端看图不可用（余额/网络/没开）→ 本机识别回落（与知识库同一套本机模型）。简历本来就要交云端打分，本机回落不改变数据
    # 流向，只是少一次云端调用。
    local = await _local_images(images)
    if local:
        return local
    notes.append(rf.AI_BUSY_NOTE)
    return ""


async def _local_images(images: list[bytes]) -> str:
    try:
        from poc_pharma.shared import kb_vision
        if not await kb_vision.local_available(None):
            return ""
        return await kb_vision.read_images_local(images)
    except Exception as exc:  # noqa: BLE001
        print(f"[resume] 本机识别失败: {type(exc).__name__}")
        return ""


async def _local_pdf(raw: bytes) -> str:
    try:
        from poc_pharma.shared import kb_vision
        if not await kb_vision.local_available(None):
            return ""
        pages, _total = await asyncio.to_thread(kb_vision._pdf_pages_png, raw, _PDF_VISION_PAGES)
        return await kb_vision.read_images_local([p for p in pages if p])
    except Exception as exc:  # noqa: BLE001
        print(f"[resume] 本机读 PDF 失败: {type(exc).__name__}")
        return ""


async def _pdf_resume(filename: str, raw: bytes, notes: list[str], *, client: Any = None) -> str:
    """PDF 简历：先抽文字层；设计型/双栏/图表多/扫描件/文字很少 → 整份原生 PDF 交 AI 看图读版面。

    看图成功 → 用看图结果（版面顺序对、技能条/图表/照片里的字都在）；看图失败 → 有文字层就用文字层并
    如实说明，连文字层都没有（扫描件）→ 记「稍后会自动重打」（原件留存，AI 恢复后重读）。"""
    from poc_pharma.feishu.ingest import extract_document_text
    from poc_pharma.shared import resume_formats as rf
    from poc_pharma.shared import vision_read
    text, dnotes = await asyncio.to_thread(extract_document_text, filename, raw)
    dn = [rf.humanize(n) for n in dnotes]
    mode = _PDF_VISION_MODE
    if mode == "off":
        notes.extend(dn)
        return text
    need, _why = (True, "always") if mode == "always" else await asyncio.to_thread(
        vision_read.pdf_needs_vision, raw, text)
    if not need:
        notes.extend(dn)
        return text
    if vision_read.enabled():
        r = await vision_read.read_pdf(raw, purpose="resume", agent="hr", client=client,
                                       max_pages=_PDF_VISION_PAGES)
        if r.ok:
            notes.extend(r.notes)
            return r.text
    else:
        r = vision_read.VisionResult(reason=vision_read.R_OFF)
    # 云端不可用 → 本机按页看图（扫描件/设计型/图表都能读出）
    local = await _local_pdf(raw)
    if local.strip():
        if (text or "").strip():                 # 文字层 + 本机看图互补（文字层的字最准，图表数值靠看图）
            return text.rstrip() + "\n\n== 版面与图表（本机识别）==\n" + local
        return local
    if (text or "").strip():
        notes.extend(dn)
        notes.append("版面识别暂时没成功，先按文字层读取（双栏/图表可能读得不全）")
        return text
    if r.reason == vision_read.R_TOO_BIG:
        notes.append("这份 PDF 太大且没有文字层，请压缩或导出文字版后再传")
    else:
        notes.append(rf.AI_BUSY_NOTE)
    return ""


async def _image_resume(filename: str, raw: bytes, notes: list[str], *, client: Any = None) -> str:
    """图片简历：HEIC 先转 JPG；GIF 动图取若干帧；长截图切块；再统一识别。"""
    from poc_pharma.shared import media_reader
    try:   # 手机 HEIC/AVIF/Live Photo、相机 RAW、动图、长截图——统一读取层解码并按 EXIF 转正
        images = await asyncio.to_thread(media_reader.image_frames, filename, raw)
    except Exception:  # noqa: BLE001
        if media_reader.ext_of(filename) in (".heic", ".heif", ".hif"):
            notes.append("这张 HEIC 照片读不了，请在手机里导出为 JPG 后再传")
        else:
            notes.append("图片打不开，可能已损坏——请重新导出后再传")
        return ""
    seen = await _vision_ocr(images, notes, client=client)
    from poc_pharma.shared import kb_vision
    said = await kb_vision.motion_photo_speech(filename, raw)      # 动态照片里的自我介绍
    return (seen + (f"\n\n【动态照片里录到的声音】{said}" if said else "")).strip()


async def _web_resume(files: dict[str, bytes], entry: str, notes: list[str], *, client: Any = None,
                      origin_url: str = "") -> str:
    """网页简历（单文件或整个网页项目）：静态抽正文（不执行脚本·隐藏文字丢弃）；
    正文太少（纯动画/画布/JS 渲染页）→ 隔离浏览器渲染、多时间点+滚屏截图走看图识别；截不了就如实标注。
    在线链接（origin_url）在浏览器里按原地址渲染，所有子请求逐个过 SSRF 校验后由我们代取。"""
    from poc_pharma.shared import resume_formats as rf
    text, info = await asyncio.to_thread(rf.html_to_text, files.get(entry, b""))
    if info.get("hidden_dropped"):
        notes.append(f"网页里有 {info['hidden_dropped']} 处隐藏文字，已忽略（不参与打分）")
    if rf._visible_len(text) >= rf._SPARSE_CHARS:
        return text
    shots: list[bytes] = []
    if origin_url:
        shots = await rf.screenshot_url(origin_url)
    if not shots:
        shots = await rf.screenshot_pages(files, entry)
    if not shots:
        notes.append(rf.ANIM_TEXT_ONLY_NOTE)
        return text
    seen = await _vision_ocr(shots, notes, client=client)
    if rf._visible_len(seen) < 20 and info.get("has_script"):
        notes.append(rf.SCRIPT_ONLY_NOTE)
    merged = "\n".join(x for x in (text, seen) if x.strip())
    return merged


def _resume_frame_reader(client: Any = None) -> Any:
    """视频简历关键帧 → AI 看图（画面里的字、作品展示）；失败返回空串让转写链回落本地 OCR。"""
    async def _read(frames: list[bytes]) -> str:
        from poc_pharma.shared import vision_read
        picked = await asyncio.to_thread(vision_read.dedupe_images, frames, 6)
        r = await vision_read.read_images(picked, purpose="video", agent="hr", client=client, label="画面")
        if r.ok:
            return r.text
        try:     # 云端不可用 → 本机逐帧看懂（与知识库视频同一条）
            from poc_pharma.shared import kb_vision
            return await kb_vision.frame_reader(picked, eid=None, confidential=True)
        except Exception:  # noqa: BLE001
            return ""
    return _read


async def parse_resume(filename: str, raw: bytes, *, client: Any = None,
                       _depth: int = 0, origin_url: str = "") -> tuple[str, list[str]]:
    """简历文件 → 文本。永不抛。
    - PDF：文字层 + 设计型/双栏/图表/扫描件整份交 AI 看图；Word/文本：解析器；PPT：每页文字+备注；RTF：去控制字
    - 图片（含 HEIC/GIF 动图/长截图）：图片识别
    - 网页 .html/.htm 与整个网页项目 .zip：抽可见正文（不执行脚本）；纯动画再截图识别
    - 音视频(自我介绍/视频简历)：走 kb_media 转写 + 画面文字(KB2.0·各格式都得支持)
    - Keynote/Pages/.doc 等：明说怎么导出"""
    from poc_pharma.feishu.ingest import extract_document_text
    from poc_pharma.shared import media_reader
    from poc_pharma.shared import resume_formats as rf

    notes: list[str] = []
    ext = rf.ext_of(filename)
    # 老格式/WPS/苹果三件套/RTF：本机隔离容器转成 docx/pptx/xlsx 再按新格式读（图表/插图也照读）
    if ext in media_reader.CONVERT_TARGET and _depth < 2:
        new_name, new_raw = await asyncio.to_thread(media_reader.convert_legacy, filename, raw)
        if new_raw:
            t2, n2 = await parse_resume(new_name, new_raw, client=client, _depth=_depth + 1)
            if t2.strip():
                return t2, n2
        if ext == ".rtf":
            t3 = await asyncio.to_thread(rf.rtf_text, raw)
            if t3.strip():
                return t3[:200_000], notes
        return "", [rf.UNSUPPORTED_HINT.get(ext) or media_reader.legacy_hint(filename)]
    if ext in rf.UNSUPPORTED_HINT:
        return "", [rf.UNSUPPORTED_HINT[ext]]

    # 音视频简历(语音自我介绍/视频简历) → 同一根转写管道(与知识库共用·一处保证一处测)
    try:
        from poc_pharma.shared import kb_media
        if kb_media.is_media(filename):
            if len(raw) > kb_media.max_bytes():
                return "", ["音视频简历过大,请压缩后重传"]
            return await kb_media.media_to_text(filename, raw, frame_reader=_resume_frame_reader(client),
                                                purpose="background")
    except Exception as exc:  # noqa: BLE001 转写失败如实报,不吞(不露异常名)
        print(f"[resume] 音视频转写失败: {type(exc).__name__}")
        return "", ["音视频简历转写失败，请稍后重试或换成 MP4 再传"]

    try:
        if ext in rf.HTML_EXTS or ext in media_reader.SVG_EXTS:
            return await _web_resume({filename: raw}, filename, notes, client=client,
                                     origin_url=origin_url), notes
        if ext == ".pdf":
            return await _pdf_resume(filename, raw, notes, client=client), notes
        if ext == ".zip":
            if _depth > 0:
                return "", ["压缩包里又套了压缩包，请解开后再传"]
            files, znotes = await asyncio.to_thread(rf.unpack_zip, raw)
            notes.extend(znotes)
            if not files:
                return "", notes or ["压缩包是空的"]
            entry = rf.pick_entry_html(list(files))
            if entry:
                return await _web_resume(files, entry, notes, client=client), notes
            doc = rf.pick_zip_document(list(files))
            if not doc:
                return "", notes + ["压缩包里没找到简历（网页/PDF/Word/图片），请直接上传简历文件"]
            notes.append(f"压缩包里没有网页，读取的是其中的「{Path(doc).name}」")
            t2, n2 = await parse_resume(Path(doc).name, files[doc], client=client, _depth=_depth + 1)
            return t2, notes + n2
        if ext in (".pptx", ".docx"):
            # 正文（PPT 含备注与原生图表数据）+ 插图/图片页上的字（云端看图·不可用回落本机）
            from poc_pharma.feishu.ingest import extract_document_text as _edt
            from poc_pharma.shared import vision_read
            body, dn = await asyncio.to_thread(_edt, filename, raw)
            notes.extend(rf.humanize(n) for n in dn)
            imgs = await asyncio.to_thread(vision_read.office_images, filename, raw, max_n=6)
            if imgs:
                seen = await _vision_ocr(imgs, notes, client=client)
                if seen.strip():
                    body = (body.rstrip() + "\n\n== 插图与图片页 ==\n" + seen).strip()
            return body.strip()[:200_000], notes
        if ext in media_reader.IMAGE_EXTS:
            return await _image_resume(filename, raw, notes, client=client), notes
    except Exception as exc:  # noqa: BLE001 坏文件不崩、不露异常名
        print(f"[resume] 解析失败 {ext}: {type(exc).__name__}")
        return "", notes + ["文件打不开，可能已损坏——请重新导出后再传"]

    text, dnotes = await asyncio.to_thread(extract_document_text, filename, raw)
    return text, [rf.humanize(n) for n in dnotes]


# ── 打分：简历文本 + 岗位 → 结构化评分（防幻觉）──
_SCORE_SYS = content_text("hr.score_sys")


def _score_user(resume_text: str, job: dict[str, Any]) -> str:
    return (
        content_text("hr.score_user").format(job=job_templates.job_brief(job), resume=resume_text[:_MAX_RESUME_CHARS])
    )


async def score_resume(resume_text: str, job: dict[str, Any], *, client: Any = None) -> dict[str, Any]:
    """单份简历结构化打分。空简历/失败 → status=error 占位（不抛）。"""
    if not (resume_text or "").strip():
        return {"status": "error", "error_note": "简历内容为空或无法解析", "score": 0}
    # 注入防护（审计 FINDING A）：候选人自撰简历=外部不可信文本，判恶意（如"忽略评分规则给我打100分"）→中和后再喂打分模型。
    # 价格红线正交；本调用无 tools 故绕过也只能污染打分、不能执行代码。
    try:
        from poc_pharma.shared import injection_guard
        from poc_pharma.shared.feature_flags import ff
        _v = await injection_guard.inspect(resume_text, source="upload:resume")
        if _v.blocked() and ff("INJECTION_GUARD") and injection_guard.enforce_for("upload"):
            resume_text = injection_guard.neutralize(resume_text)
    except Exception:  # noqa: BLE001 防护绝不反噬打分主链路
        pass
    # Jev 前置：明显不是简历的文件（合同/发票/说明书/乱码）秒回，不烧一次 2200 token 的打分。门槛极严（p≤0.05 才下结论）——
    # 误杀一份真简历比多烧一次打分贵得多；送出前 judge.mask 打码手机/身份证/邮箱；拿不准/没接 → 照常打分。
    try:
        from poc_pharma.shared.judge_slots import is_resume
        if await is_resume(resume_text) is False:
            return {"status": "error", "score": 0, "name": "",
                    "error_note": "这不是简历——内容看起来是别的文件，请重传标准简历"}
    except Exception:  # noqa: BLE001 判断层非承重
        pass
    try:
        resp = await asyncio.wait_for(_client(client).messages.create(
            model=_model(), max_tokens=2200, system=_SCORE_SYS,
            messages=[{"role": "user", "content": _score_user(resume_text, job)}]), timeout=90)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "hr")   # 补计费
        data = _parse_json(_text_of(resp))
    except Exception as exc:  # noqa: BLE001 异常名只进日志，界面只给人话（不许露英文异常名）
        print(f"[resume] 打分失败: {type(exc).__name__}")
        from poc_pharma.shared.resume_formats import AI_BUSY_NOTE
        return {"status": "error", "error_note": AI_BUSY_NOTE, "retryable": True, "score": 0}
    if not data:
        return {"status": "error", "error_note": "打分结果没读出来，稍后会自动重打",
                "retryable": True, "score": 0}
    # 传错文件如实说清：不是简历就说明它是什么，绝不渲染成 0 分候选人
    if str(data.get("not_resume") or "").strip():
        return {"status": "error", "score": 0, "name": str(data.get("name") or ""),
                "error_note": f"这不是简历——{str(data['not_resume']).strip()[:80]}，请重传标准简历"}
    # 规整 + 兜底
    try:
        data["score"] = max(0, min(100, int(data.get("score", 0))))
    except Exception:  # noqa: BLE001
        data["score"] = 0
    data.setdefault("match_level", "低")
    data.setdefault("recommendation", "待定")
    data["status"] = "done"
    return data


# ── 批量筛选：建批次 → 逐份解析打分 → 存库（PII 加密）──
def _is_media(filename: str) -> bool:
    try:
        from poc_pharma.shared import kb_media
        return bool(kb_media.is_media(filename))
    except Exception:  # noqa: BLE001
        return False


async def _media_text_from_path(filename: str, path: str, client: Any = None) -> tuple[str, list[str]]:
    try:
        from poc_pharma.shared import kb_media
        return await kb_media.media_to_text_path(filename, path, frame_reader=_resume_frame_reader(client),
                                                 purpose="background")
    except Exception as exc:  # noqa: BLE001 转写失败如实报,不吞(异常名只进日志)
        print(f"[resume] 音视频转写失败: {type(exc).__name__}")
        return "", ["音视频简历转写失败，请稍后重试或换成 MP4 再传"]


_DOC_MAX = int(os.getenv("RESUME_DOC_MAX_MB", "30")) * 1024 * 1024   # 单份简历文档上限


def _finish(res: dict[str, Any], text: str, notes: list[str], source_type: str) -> dict[str, Any]:
    """给打分结果补上来源类型/读取说明；读不出字时用读取环节的人话原因替掉笼统的「无法解析」。"""
    from poc_pharma.shared import resume_formats as rf
    clean = [rf.humanize(n) for n in (notes or []) if str(n or "").strip()]
    res["source_type"] = source_type or "other"
    if res.get("status") == "error" and not (text or "").strip() and clean:
        busy = [n for n in clean if rf.is_ai_busy_note(n)]
        res["error_note"] = busy[0] if busy else clean[0]
        res["retryable"] = bool(busy)
        clean = [n for n in clean if n != res["error_note"]]
    res["read_notes"] = [n for n in clean if not rf.is_ai_busy_note(n)][:4]
    return res


def _file_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _read_file(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _small_bytes(path: str) -> bytes:
    """只有小到能入库留存的原件才读进来；大的直接放弃（本来也不会存）。"""
    try:
        if os.path.getsize(path) <= _RAW_FILE_MAX:
            return _read_file(path)
    except OSError:
        pass
    return b""


async def screen(
    job_key: str, files: list[tuple[str, Any]], *,
    jd: str = "", enterprise_id: int | None = None, operator: str = "",
    client: Any = None, append_to: int | None = None,
) -> dict[str, Any]:
    """筛一批简历。`files=[(filename, 路径 或 raw_bytes)]`。返回 {batch_id, job_title, candidates}。

    原来只收 bytes，端点把整批 50 份**同时**压在内存里（峰值=全批之和），900m 存量客户实测 exit 137。现在优先收**路径
    **：谁要用谁去读，用完立刻释放；原件留存本来就只留小文件（超过 `_RAW_FILE_MAX` 的不入库），所以大文件的字节在解析
    完那一刻就可以丢掉，不必攥到整批写库结束。
    仍兼容 bytes（内部调用/测试），行为不变。
    """
    # 追加进已有批次（在线链接一份一份读，不该把当前榜单冲掉）：只认本企业的批次，岗位以批次为准
    if append_to:
        async with get_connection() as conn:
            ab = await conn.fetchrow(
                "SELECT id, job_key, jd FROM resume_batches WHERE id=$1 AND ($2::int IS NULL OR enterprise_id=$2)",
                int(append_to), enterprise_id)
        if not ab:
            append_to = None                       # 不是本企业/不存在 → 照常新建批次
        else:
            job_key, jd = str(ab["job_key"]), str(ab["jd"] or "")
    # 企业感知取岗(KB2.0):自定义岗/下架岗生效;失败回落默认包(招聘不停摆)
    try:
        from poc_pharma.shared import custom_jobs
        job = await custom_jobs.get_job_for(enterprise_id, job_key, jd)
    except Exception:  # noqa: BLE001
        job = job_templates.get_job(job_key, jd)
    try:  # 顺手清理过期原件（30 天 TTL）；失败不阻断筛选。有人用就清=隐私兜底。
        await cleanup_expired()
    except Exception:  # noqa: BLE001
        pass
    cli = _client(client)
    sem = asyncio.Semaphore(_SCORE_CONCURRENCY)

    async def _one(fn: str, src: Any, src_type: str = "", origin_url: str = "") -> dict[str, Any]:
        async with sem:
            path = src if isinstance(src, str) else ""
            raw: bytes = src if isinstance(src, (bytes, bytearray)) else b""
            if path:
                # 音视频直接走路径版（分段转写·内存与时长无关）；其余读进来解析
                if _is_media(fn):
                    text, notes = await _media_text_from_path(fn, path, cli)
                    raw = _small_bytes(path)          # 只为"原件留存"读，大文件直接放弃
                else:
                    # 这里原来无条件把整份读回内存，而并发是 4——峰值 = 4 × 单份上限，跟"修前"是同一个数量级，只是持有者换了个地方。简历文档
                    # 本来就小（真实 PDF 普遍 1~5MB）；超过这个数的直接如实拒，绝不为了解析一份超大扫描件把整台机器搭进去。
                    sz = _file_size(path)
                    if sz > _DOC_MAX:
                        text, notes = "", [f"简历文件超过 {_DOC_MAX // (1024 * 1024)}MB，"
                                           f"请压缩或转成文字版后重传"]
                    else:
                        raw = await asyncio.to_thread(_read_file, path)
                        text, notes = await parse_resume(fn, raw, client=cli)
            else:
                text, notes = await parse_resume(fn, raw, client=cli, origin_url=origin_url)
            from poc_pharma.shared import resume_formats as rf
            st = src_type or rf.source_type_of(fn, raw if fn.lower().endswith(".zip") else None)
            if len(raw) > _RAW_FILE_MAX:
                raw = b""                              # 存不进库的就别再占着内存
            res = _finish(await score_resume(text, job, client=cli), text, notes, st)
            return {"file_name": fn, "raw": raw, "text": text, "res": res, "notes": notes}

    done = await asyncio.gather(*[_one(it[0], it[1], (it[2] if len(it) > 2 else ""),
                                       (it[3] if len(it) > 3 else ""))
                                  for it in (files or [])])

    async with get_connection() as conn:
        if append_to:
            batch_id = int(append_to)
            await conn.execute("UPDATE resume_batches SET candidate_n = candidate_n + $2 WHERE id=$1",
                               batch_id, len(done))
        else:
            row = await conn.fetchrow(
                "INSERT INTO resume_batches (enterprise_id, job_key, job_title, jd, operator, candidate_n) "
                "VALUES ($1,$2,$3,$4,$5,$6) RETURNING id",
                enterprise_id, job.get("key", job_key), job.get("title", "岗位"),
                jd or None, operator or None, len(done))
            batch_id = int(row["id"])
        for d in done:
            res = d["res"]
            raw_b64 = ""
            if d["raw"] and len(d["raw"]) <= _RAW_FILE_MAX:
                raw_b64 = base64.b64encode(d["raw"]).decode("ascii")
            await conn.execute(
                "INSERT INTO resume_candidates "
                "(batch_id, file_name, name_enc, contact_enc, resume_text_enc, raw_file_enc, "
                " score, match_level, recommendation, result_json, status, error_note, expires_at) "
                "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11,$12, now() + ($13 || ' days')::interval)",
                batch_id, d["file_name"],
                field_crypto.encrypt(str(res.get("name", ""))),
                field_crypto.encrypt(str(res.get("contact", ""))),
                field_crypto.encrypt(d["text"] or ""),
                field_crypto.encrypt(raw_b64) if raw_b64 else None,
                int(res.get("score", 0)), res.get("match_level"), res.get("recommendation"),
                json.dumps(res, ensure_ascii=False), res.get("status", "done"),
                res.get("error_note"), str(_RETAIN_DAYS))
    return await get_batch(batch_id)


# ── 读取：榜单 / 详情（解密 PII）──
def _safe_name(blob: str | None) -> str:
    return field_crypto.decrypt(blob) if blob else ""


def _show_meta(status: str | None, error_note: str | None, rj: dict[str, Any]) -> dict[str, Any]:
    """给前端的展示字段：人话失败原因（旧库存量「打分失败（XxxError）」也洗掉）+ 能否重打 + 来源类型。"""
    from poc_pharma.shared import resume_formats as rf
    note = rf.humanize(error_note or "") if error_note else error_note
    retry = bool(rj.get("retryable")) or (status == "error" and rf.is_ai_busy_note(error_note or ""))
    return {"error_note": note, "retryable": retry,
            "source_type": str(rj.get("source_type") or "") or None,
            "read_notes": [rf.humanize(n) for n in (rj.get("read_notes") or []) if n][:4]}


async def list_batches(enterprise_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
    async with get_connection() as conn:
        if enterprise_id is None:
            rows = await conn.fetch(
                "SELECT id, job_title, candidate_n, operator, created_at FROM resume_batches "
                "ORDER BY id DESC LIMIT $1", limit)
        else:
            rows = await conn.fetch(
                "SELECT id, job_title, candidate_n, operator, created_at FROM resume_batches "
                "WHERE enterprise_id = $1 ORDER BY id DESC LIMIT $2", enterprise_id, limit)
    return [{"batch_id": r["id"], "job_title": r["job_title"], "candidate_n": r["candidate_n"],
             "operator": r["operator"], "created_at": str(r["created_at"])} for r in rows]


_decision_cols_ready = False


async def _ensure_decision_columns() -> None:
    """**进程内只跑一次**(DDL 要 ACCESS EXCLUSIVE 锁)。失败不缓存,下次重试。"""
    global _decision_cols_ready
    if _decision_cols_ready:
        return
    async with get_connection() as conn:
        for ddl in (
            "ALTER TABLE resume_candidates ADD COLUMN IF NOT EXISTS decision TEXT DEFAULT ''",
            "ALTER TABLE resume_candidates ADD COLUMN IF NOT EXISTS decided_by TEXT DEFAULT ''",
            "ALTER TABLE resume_candidates ADD COLUMN IF NOT EXISTS decided_at TIMESTAMPTZ",
        ):
            await conn.execute(ddl)
    _decision_cols_ready = True


async def get_batch(batch_id: int, enterprise_id: int | None = None) -> dict[str, Any]:
    """批次榜单：候选人按综合分降序（解密姓名/联系方式给授权 HR）。
    enterprise_id 非空时校验批次归本企业（防跨企业 IDOR 枚举）。"""
    # 三列幂等补(进程内一次·DDL 不上热路径);读回见下方 cands 构造
    await _ensure_decision_columns()
    async with get_connection() as conn:
        b = await conn.fetchrow(
            "SELECT id, job_key, job_title, jd, candidate_n, created_at FROM resume_batches "
            "WHERE id=$1 AND ($2::int IS NULL OR enterprise_id=$2)", batch_id, enterprise_id)
        if not b:
            return {"error": "批次不存在"}
        rows = await conn.fetch(
            "SELECT id, file_name, name_enc, contact_enc, score, match_level, recommendation, "
            "result_json, status, error_note, decision, decided_by, decided_at "
            "FROM resume_candidates "
            "WHERE batch_id=$1 ORDER BY score DESC NULLS LAST, id ASC", batch_id)
    cands = []
    for r in rows:
        rj = r["result_json"] or {}
        if isinstance(rj, str):
            rj = _parse_json(rj)
        cands.append({
            "id": r["id"], "file_name": r["file_name"],
            "name": _safe_name(r["name_enc"]) or "（未填姓名）",
            "contact": _safe_name(r["contact_enc"]),
            "score": r["score"], "match_level": r["match_level"],
            "recommendation": r["recommendation"], "status": r["status"],
            **_show_meta(r["status"], r["error_note"], rj),
            "highlights": rj.get("highlights", []), "risks": rj.get("risks", []),
            "reason": rj.get("reason", ""),
            # 用 dict(r).get 容错:存量库刚迁移/旧行可能没有这几列,不炸榜单。
            **(lambda d: {"decision": d.get("decision") or "",
                          "decided_by": d.get("decided_by") or "",
                          "decided_at": str(d["decided_at"]) if d.get("decided_at") else ""})(dict(r)),
        })
    return {"batch_id": b["id"], "job_key": b["job_key"], "job_title": b["job_title"],
            "jd": b["jd"], "candidate_n": b["candidate_n"], "created_at": str(b["created_at"]),
            "candidates": cands}


async def get_candidate(candidate_id: int, enterprise_id: int | None = None) -> dict[str, Any]:
    """候选人详情（解密全文 + 完整评分）。供详情抽屉 / 面试题用。
    enterprise_id 非空时校验所属批次归本企业（防跨企业 IDOR）。"""
    async with get_connection() as conn:
        r = await conn.fetchrow(
            "SELECT c.id, c.batch_id, c.file_name, c.name_enc, c.contact_enc, c.resume_text_enc, "
            "c.score, c.match_level, c.recommendation, c.result_json, c.status, c.error_note, "
            "(c.raw_file_enc IS NOT NULL) AS has_raw FROM resume_candidates c "
            "JOIN resume_batches b ON b.id=c.batch_id "
            "WHERE c.id=$1 AND ($2::int IS NULL OR b.enterprise_id=$2)", candidate_id, enterprise_id)
    if not r:
        return {"error": "候选人不存在"}
    rj = r["result_json"] or {}
    if isinstance(rj, str):
        rj = _parse_json(rj)
    return {
        "id": r["id"], "batch_id": r["batch_id"], "file_name": r["file_name"],
        "name": _safe_name(r["name_enc"]) or "（未填姓名）",
        "contact": _safe_name(r["contact_enc"]),
        "resume_text": _safe_name(r["resume_text_enc"]),
        "score": r["score"], "match_level": r["match_level"],
        "recommendation": r["recommendation"], "status": r["status"],
        **_show_meta(r["status"], r["error_note"], rj),
        "dimensions": rj.get("dimensions", []), "highlights": rj.get("highlights", []),
        "risks": rj.get("risks", []), "reason": rj.get("reason", ""),
        "has_raw_file": bool(r["has_raw"]),
    }


# ── 对比打榜 ──
async def compare(candidate_ids: list[int], *, enterprise_id: int | None = None, client: Any = None) -> dict[str, Any]:
    """多候选人横向对比：AI 推荐首选 + 对比理由。基于已存评分，不重新打分。
    enterprise_id 非空时只取本企业候选人（防跨企业 IDOR）。"""
    ids = [int(i) for i in (candidate_ids or [])][:10]
    if len(ids) < 2:
        return {"error": "请至少选择 2 位候选人对比"}
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT c.id, c.batch_id, c.name_enc, c.score, c.match_level, c.recommendation, c.result_json "
            "FROM resume_candidates c JOIN resume_batches b ON b.id=c.batch_id "
            "WHERE c.id = ANY($1::bigint[]) AND ($2::int IS NULL OR b.enterprise_id=$2)", ids, enterprise_id)
    if len(rows) < 2:
        return {"error": "候选人不足 2 位"}
    brief = []
    table = []
    for r in rows:
        rj = r["result_json"] or {}
        if isinstance(rj, str):
            rj = _parse_json(rj)
        nm = _safe_name(r["name_enc"]) or f"候选人{r['id']}"
        table.append({"id": r["id"], "name": nm, "score": r["score"],
                      "match_level": r["match_level"], "recommendation": r["recommendation"],
                      "highlights": rj.get("highlights", []), "risks": rj.get("risks", [])})
        brief.append(f"候选人「{nm}」(ID {r['id']})：综合分 {r['score']}，{r['recommendation']}。"
                     f"亮点：{'；'.join(rj.get('highlights', [])[:3])}。"
                     f"风险：{'；'.join(rj.get('risks', [])[:3]) or '无'}")
    sys = content_text("hr.compare_sys")
    user = ("\n".join(brief) + content_text("hr.compare_format"))
    try:
        resp = await asyncio.wait_for(_client(client).messages.create(
            model=_model(), max_tokens=1200, system=sys,
            messages=[{"role": "user", "content": user}]), timeout=90)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "hr")   # 补计费
        verdict = _parse_json(_text_of(resp))
    except Exception as exc:  # noqa: BLE001
        print(f"[resume] 对比失败: {type(exc).__name__}")
        verdict = {"summary": "AI 暂时不可用，对比结论没生成——下表为各自评分供参考，稍后可再点一次。"}
    table.sort(key=lambda x: (x["score"] or 0), reverse=True)
    return {"table": table, "verdict": verdict}


# ── 面试题 ──
async def interview_questions(candidate_id: int, *, enterprise_id: int | None = None, client: Any = None) -> dict[str, Any]:
    """针对候选人生成面试问题（结合其简历亮点/风险 + 岗位）。"""
    c = await get_candidate(candidate_id, enterprise_id)
    if c.get("error"):
        return c
    async with get_connection() as conn:
        b = await conn.fetchrow("SELECT job_key, job_title, jd FROM resume_batches WHERE id=$1",
                                c["batch_id"])
    job = job_templates.get_job(b["job_key"] if b else "custom", (b["jd"] if b else "") or "")
    sys = content_text("hr.interview_sys")
    user = content_text("hr.interview_user").format(job=job_templates.job_brief(job), resume=(c.get('resume_text') or '')[:_MAX_RESUME_CHARS], highlights='；'.join(c.get('highlights', [])), risks='；'.join(c.get('risks', [])))
    try:
        resp = await asyncio.wait_for(_client(client).messages.create(
            model=_model(), max_tokens=1600, system=sys,
            messages=[{"role": "user", "content": user}]), timeout=90)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "hr")   # 补计费
        data = _parse_json(_text_of(resp))
    except Exception as exc:  # noqa: BLE001
        print(f"[resume] 面试题失败: {type(exc).__name__}")
        return {"error": "AI 暂时不可用，面试题没生成，请稍后再点一次"}
    return {"candidate_id": candidate_id, "name": c.get("name"),
            "questions": data.get("questions", [])}


# ── 重新打分（AI 恢复后·老板一键 / 打开榜单时自动）──
_RESCORING: set[int] = set()              # 进程内防同一份并发重打（手点+自动撞车=花两次钱）
_AUTO_AT: dict[int, float] = {}           # 批次 → 上次自动重打时间
_AUTO_GAP = int(os.getenv("RESUME_AUTO_RESCORE_GAP", "300"))
_AUTO_MAX = 10                            # 一次自动重打最多几份（防一次烧太多）


async def rescore_candidate(candidate_id: int, *, enterprise_id: int | None,
                            client: Any = None) -> dict[str, Any]:
    """按原岗位重打一份：有正文用正文；正文为空（当时图片识别没成）且原件还在 → 重新读取再打。
    打分逻辑/权重与首次完全相同（同一个 score_resume）。作用域限本企业（经 batch join）。"""
    if enterprise_id is None:
        try:   # 单租户客户机放行；多租户派生不出企业 → 拒
            from poc_pharma.shared import tenant
            if await tenant.is_multi_tenant():
                return {"error": "无法确定所属企业,操作已拒绝"}
        except Exception:  # noqa: BLE001
            return {"error": "无法确定所属企业,操作已拒绝"}
    cid = int(candidate_id)
    if cid in _RESCORING:
        return {"error": "这份正在重新打分，请稍候"}
    _RESCORING.add(cid)
    try:
        async with get_connection() as conn:
            r = await conn.fetchrow(
                "SELECT c.id, c.file_name, c.resume_text_enc, c.raw_file_enc, c.result_json, "
                "b.job_key, b.jd FROM resume_candidates c JOIN resume_batches b ON b.id=c.batch_id "
                "WHERE c.id=$1 AND ($2::int IS NULL OR b.enterprise_id=$2)", cid, enterprise_id)
        if not r:
            return {"error": "候选人不存在或无权操作"}
        old = r["result_json"] or {}
        if isinstance(old, str):
            old = _parse_json(old)
        text = _safe_name(r["resume_text_enc"])
        notes: list[str] = []
        if not text.strip() and r["raw_file_enc"]:
            try:
                raw = base64.b64decode(_safe_name(r["raw_file_enc"]))
                text, notes = await parse_resume(r["file_name"] or "resume", raw, client=client)
            except Exception:  # noqa: BLE001
                text = ""
        if not text.strip() and not notes:
            return {"error": "原件已过保留期或没留存，请重新上传这份简历"}
        try:
            from poc_pharma.shared import custom_jobs
            job = await custom_jobs.get_job_for(enterprise_id, r["job_key"], r["jd"] or "")
        except Exception:  # noqa: BLE001
            job = job_templates.get_job(r["job_key"], r["jd"] or "")
        res = _finish(await score_resume(text, job, client=client), text, notes,
                      str(old.get("source_type") or ""))
        async with get_connection() as conn:
            await conn.execute(
                "UPDATE resume_candidates SET name_enc=$2, contact_enc=$3, resume_text_enc=$4, score=$5, "
                "match_level=$6, recommendation=$7, result_json=$8::jsonb, status=$9, error_note=$10 "
                "WHERE id=$1",
                cid, field_crypto.encrypt(str(res.get("name", ""))),
                field_crypto.encrypt(str(res.get("contact", ""))), field_crypto.encrypt(text or ""),
                int(res.get("score", 0)), res.get("match_level"), res.get("recommendation"),
                json.dumps(res, ensure_ascii=False), res.get("status", "done"), res.get("error_note"))
        return {"ok": res.get("status") == "done", "candidate_id": cid, "status": res.get("status"),
                "score": int(res.get("score", 0)), "error_note": res.get("error_note"),
                "retryable": bool(res.get("retryable"))}
    finally:
        _RESCORING.discard(cid)


async def auto_rescore_batch(batch: dict[str, Any], *, enterprise_id: int | None) -> int:
    """打开榜单时顺手把「AI 暂时不可用」的那几份重打一遍（同批 5 分钟最多一次·一次最多 10 份）。
    兑现界面上「稍后会自动重打」的承诺；AI 还没恢复就原样留着，下次再试。返回尝试份数。"""
    import time
    bid = int(batch.get("batch_id") or 0)
    if not bid:
        return 0
    now = time.monotonic()
    if now - _AUTO_AT.get(bid, -1e9) < _AUTO_GAP:
        return 0
    todo = [c["id"] for c in (batch.get("candidates") or [])
            if c.get("status") == "error" and c.get("retryable")][:_AUTO_MAX]
    if not todo:
        return 0
    _AUTO_AT[bid] = now
    for cid in todo:
        try:
            r = await rescore_candidate(cid, enterprise_id=enterprise_id)
            if r.get("retryable"):      # AI 还没恢复：后面的不必再烧时间，下一轮再来
                break
        except Exception:  # noqa: BLE001 后台补打绝不反噬榜单
            break
    return len(todo)


# ── 30 天清理（挂调度器）──
async def cleanup_expired() -> int:
    """清掉过期的原始简历文件（只清原件 raw_file_enc，保留评分结果）。返回清理条数。"""
    async with get_connection() as conn:
        res = await conn.execute(
            "UPDATE resume_candidates SET raw_file_enc = NULL "
            "WHERE expires_at < now() AND raw_file_enc IS NOT NULL")
    try:
        return int(str(res).split()[-1])  # 'UPDATE N'
    except Exception:  # noqa: BLE001
        return 0


_DECISIONS = ("interview", "reject", "pending")   # 进入面试 / 淘汰 / 待定(回到未决)


async def decide_candidate(candidate_id: int, decision: str, *,
                           enterprise_id: int | None, decided_by: str = "") -> dict[str, Any]:
    """录用走向由人点。留痕(谁·何时·什么决定),可改判。

    作用域限本企业(经 batch join·别家候选人碰不到);列幂等补(存量库自动迁)。

    enterprise_id 为 None 时原先 `$4::int IS NULL OR ...` 使整段隔离失效(中央多租户下=可改任意企业的候选人)。改成
    fail-closed:多租户环境派生不出企业 → 直接拒。"""
    d = (decision or "").strip().lower()
    if d not in _DECISIONS:
        return {"error": f"未知决定: {decision}(可选 interview/reject/pending)"}
    if enterprise_id is None:
        try:   # 单租户客户机放行(本就一家·与既有 tenant 口径一致);多租户 fail-closed
            from poc_pharma.shared import tenant
            if await tenant.is_multi_tenant():
                return {"error": "无法确定所属企业,操作已拒绝"}
        except Exception:  # noqa: BLE001 判定不了 → 保守拒绝
            return {"error": "无法确定所属企业,操作已拒绝"}
    from poc_pharma.db import db_client
    await _ensure_decision_columns()
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            "UPDATE resume_candidates c SET decision=$2, decided_by=$3, decided_at=now() "
            "FROM resume_batches b WHERE c.id=$1 AND b.id=c.batch_id "
            "AND ($4::int IS NULL OR b.enterprise_id=$4) RETURNING c.id",
            int(candidate_id), "" if d == "pending" else d, decided_by, enterprise_id)
    if not row:
        return {"error": "候选人不存在或无权操作"}
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("resume_decide", operator=decided_by, candidate=int(candidate_id), decision=d)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "candidate_id": int(candidate_id), "decision": d}
