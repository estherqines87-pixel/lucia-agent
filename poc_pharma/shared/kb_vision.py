"""知识库多模态精读。

两档可插拔后端（同一套路由，按资料逐份决定走哪档）：
- **local（默认）**：本机多模态识别服务 `kbvision` 容器（PaddleOCR-VL-1.6 读字/表格/图表数据 +
  Qwen3-VL-4B 看懂图表/照片/示意图）——**数据不出客户机**，零积分。开关 `FF_KB_VISION_LOCAL`
  （企业级·默认开）；服务没起来（旧编排/内存不够）→ 自动回落现有本机 OCR。
- **cloud**：AI 视觉读图（`vision_read`·按积分计费）。开关 `FF_KB_VISION`（企业级·**出厂默认关**：
  把资料原文送云端属于数据外流，老板自己点开才走）。**机密资料无论开关一律不上云**。

流程（上传端点不变慢）：上传时照旧先走本机文字抽取/本机 OCR 当场入库；需要精读的资料
（扫描件/图片/HEIC/带图表的 PDF·PPT·Word）丢进**后台串行队列**（并发默认 1）精读，完成后按原名
覆盖入库（密级沿用当前值），进度与结果落 Redis 供前端显示（含「首次加载模型」提示）。
抽不出任何文字的资料不再直接判失败，而是登记「后台识别中」等精读结果——一份都不静默丢。

只做「字节 → 文字」：入库仍走 knowledge_base 统一咽喉（注入防护/对客库闸/完整性校验/密级全继承），
不碰任何价格判定。
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import io
import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from poc_pharma.shared.media_reader import IMAGE_EXTS  # noqa: E402 手机/相机/RAW/SVG/APNG 全格式

_URL = os.getenv("KB_VISION_URL", "http://kbvision:8000").strip()
_MAX_PAGES = int(os.getenv("KB_VISION_MAX_PAGES", "30"))      # 扫描件本机精读页数上限
_MAX_FIGS = int(os.getenv("KB_VISION_MAX_FIGURES", "12"))     # 每份资料最多精读几张插图
_MAX_FIG_PAGES = int(os.getenv("KB_VISION_MAX_FIG_PAGES", "10"))  # 扫描件里「像有图表」的页最多补读几页图意

# 扫描页认字结果像有图表：整行只有数字/百分比（坐标轴、柱顶数值），或整行只有月份/季度/年份标签
_NUM_LINE = re.compile(r"^\s*(?:[-+]?\d[\d,.]*\s*[%％]?\s+){2,}[-+]?\d[\d,.]*\s*[%％]?\s*$")
_LABEL_LINE = re.compile(r"^\s*(?:(?:\d{1,2}月|Q[1-4]|第[一二三四1-4]季度|\d{4}年?)\s+){2,}"
                         r"(?:\d{1,2}月|Q[1-4]|第[一二三四1-4]季度|\d{4}年?)\s*$")
_FIG_WORDS = ("柱状图", "折线图", "饼图", "示意图", "流程图", "趋势图", "占比", "同比", "环比")


def looks_like_figure(page_text: str) -> bool:
    """本机认字只认得出字，图表的含义和漏读的柱顶数值要另看一遍——这里判断这页值不值得多看。"""
    lines = [ln for ln in (page_text or "").splitlines() if ln.strip()]
    if any(_NUM_LINE.match(ln) or _LABEL_LINE.match(ln) for ln in lines):
        return True
    return any(w in (page_text or "") for w in _FIG_WORDS)
_TIMEOUT = float(os.getenv("KB_VISION_TIMEOUT", "900"))       # 单张图本机识别超时（含首次加载）
_TASKS: set[asyncio.Task[Any]] = set()
_SEM: asyncio.Semaphore | None = None
_HEALTH: dict[str, Any] = {"at": 0.0, "ok": False}

# 进度/结果（Redis）
_PROG_KEY = "kb:vision:progress:{scope}"
_RES_KEY = "kb:vision:results:{scope}"

MODE_REPLACE, MODE_APPEND = "replace", "append"

# ── 用量计数（服务端在我们这里的客户：知识库入库的本机识别按用量扣积分）──
# 只在调用方用 meter() 圈起来的那一段里数（知识库精读 run_job / 知识库音视频转写 kb_media）；
# 对话入口、简历、素材整理不圈 = 不数（素材整理自己按 media_organize 的口径计）。只数**识别服务真跑成了**的：
# 看图 / 认字一张算一张（HTTP 200），转写按送进去的音频秒数。contextvar 随 asyncio.to_thread / 新任务一起带过去。
_METER: contextvars.ContextVar[dict[str, float] | None] = contextvars.ContextVar("kb_vision_meter", default=None)


@contextlib.contextmanager
def meter() -> Iterator[dict[str, float]]:
    """圈一段：返回 {"images": 张数, "audio_s": 秒数}，这一段里的本机识别用量会累加进来。"""
    m: dict[str, float] = {"images": 0, "audio_s": 0.0}
    tok = _METER.set(m)
    try:
        yield m
    finally:
        _METER.reset(tok)


def _count(*, images: int = 0, audio_s: float = 0.0) -> None:
    m = _METER.get()
    if m is not None:
        m["images"] += images
        m["audio_s"] += audio_s


def _sem() -> asyncio.Semaphore:
    global _SEM
    if _SEM is None:
        _SEM = asyncio.Semaphore(max(1, int(os.getenv("KB_VISION_JOBS", "1"))))
    return _SEM


def _flag(name: str, eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.snapshot(eid).get(name, runtime_flags.is_on(name)))
    except Exception:  # noqa: BLE001
        return False


def cloud_enabled(eid: int | None) -> bool:
    """云端看图（FF_KB_VISION·出厂默认关）。"""
    try:
        from poc_pharma.shared import vision_read
        return vision_read.enabled() and _flag("FF_KB_VISION", eid)
    except Exception:  # noqa: BLE001
        return False


def local_configured(eid: int | None) -> bool:
    return bool(_URL) and _URL.lower() != "off" and _flag("FF_KB_VISION_LOCAL", eid)


async def local_available(eid: int | None = None) -> bool:
    """本机识别服务在不在、模型齐不齐（30 秒缓存）。"""
    if not local_configured(eid):
        return False
    now = time.time()
    if now - float(_HEALTH["at"]) < 30:
        return bool(_HEALTH["ok"])
    ok = False
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3, trust_env=False) as c:
            r = await c.get(f"{_URL}/health")
            d = r.json() if r.status_code == 200 else {}
            m = d.get("models") or {}
            ok = bool(d.get("ok")) and bool(m.get("doc")) and bool(m.get("vl"))
    except Exception:  # noqa: BLE001
        ok = False
    _HEALTH.update(at=now, ok=ok)
    return ok


async def local_status() -> dict[str, Any]:
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3, trust_env=False) as c:
            r = await c.get(f"{_URL}/status")
            return dict(r.json()) if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return {}


def _to_png(raw: bytes, max_side: int = 1600) -> bytes:
    """任意图（已转正）→ ≤max_side 的 PNG。EXIF 方向在这里再兜一次（横拍竖拍必须转正再认字）。"""
    from PIL import Image, ImageOps
    img = Image.open(io.BytesIO(raw))
    try:
        img = ImageOps.exif_transpose(img) or img
    except Exception:  # noqa: BLE001
        pass
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


_CELL = re.compile(r"<(?:fcel|lcel|ecel|ucel|xcel)>")


_HTML_TABLE = re.compile(r"<table\b.*?</table>", re.S | re.I)


def _html_table_md(block: str) -> str:
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", block, re.S | re.I)
    out: list[str] = []
    for i, r in enumerate(rows):
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", r, re.S | re.I)]
        if not cells:
            continue
        out.append("| " + " | ".join(cells) + " |")
        if i == 0:
            out.append("|" + "---|" * len(cells))
    return "\n".join(out)


def table_tokens_to_md(s: str) -> str:
    """文档模型的表格标记（<fcel>…<nl> 或 HTML <table>）→ Markdown 表格；不是就原样返回。"""
    if "<table" in s.lower():
        s = _HTML_TABLE.sub(lambda m: "\n" + _html_table_md(m.group(0)) + "\n", s)
    if "<fcel>" not in s and "<nl>" not in s:
        return s
    rows = [r for r in s.split("<nl>") if r.strip()]
    out: list[str] = []
    for i, r in enumerate(rows):
        cells = [c.strip() for c in _CELL.split(r)[1:]] or [r.strip()]
        out.append("| " + " | ".join(cells) + " |")
        if i == 0:
            out.append("|" + "---|" * len(cells))
    return "\n".join(out)


async def local_read(img: bytes, task: str) -> str | None:
    """一张图交本机识别服务。失败 → None（调用方回落）。"""
    try:
        import httpx
        png = await asyncio.to_thread(_to_png, img)
        body = {"task": task, "image_b64": base64.b64encode(png).decode("ascii"),
                "media_type": "image/png", "max_tokens": 3072}
        async with httpx.AsyncClient(timeout=_TIMEOUT, trust_env=False) as c:
            r = await c.post(f"{_URL}/v1/read", json=body)
        if r.status_code != 200:
            return None
        _count(images=1)
        return table_tokens_to_md(str(r.json().get("text") or "")).strip()
    except Exception as exc:  # noqa: BLE001
        print(f"[kb-vision] 本机识别失败: {type(exc).__name__}")
        return None


# ── 这份资料要不要精读 ──
def plan(name: str, raw: bytes, local_text: str) -> str:
    """'' = 不需要；'image' / 'scan' / 'figures'。纯本机判断，不调模型。"""
    ext = Path(name or "").suffix.lower()
    if ext in (".svg", ".html", ".htm", ".xhtml", ".zip"):
        # 矢量图/网页：文字层太少（纯动画/画布/图形字）→ 隔离浏览器渲染后看图电路板资料包（Gerber / ODB++ 的 zip）也整包当一份
        # 资料：它不是网页，读不了就是读不了，不进后台渲染看图
        if ext == ".zip":
            from poc_pharma.shared import eng_reader
            if eng_reader.is_eng(name, raw):
                return ""
        from poc_pharma.shared import resume_formats as rf
        return "render" if rf._visible_len(local_text or "") < rf._SPARSE_CHARS else ""
    if ext in IMAGE_EXTS:
        return "image"
    if ext == ".pdf":
        # 判「扫描件」只看 PDF 自带的文字层——不能看本机 OCR 的产出（扫描件 OCR 出几百字后会被误判成「有文字的 PDF」，精读结果只
        # 被追加在 OCR 稿后面而不是替换它·实测踩过）
        try:
            from poc_pharma.shared.ocr import pdf_text_layer
            layer = pdf_text_layer(raw)
        except Exception:  # noqa: BLE001
            layer = local_text or ""
        vis = len("".join((layer or "").split()))
        try:
            from poc_pharma.shared.dashboard_ingest import _pdf_page_count
            pages = max(1, _pdf_page_count(raw))
        except Exception:  # noqa: BLE001
            pages = 1
        if vis / pages < 120:
            return "scan"
        try:
            from poc_pharma.shared import vision_read
            if vision_read.pdf_figure_pages(raw, max_pages=1):
                return "figures"
        except Exception:  # noqa: BLE001
            pass
        return ""
    if ext in (".pptx", ".docx"):
        try:
            from poc_pharma.shared import vision_read
            if vision_read.office_images(name, raw, max_n=1):
                return "figures"
            if ext == ".pptx" and vision_read.pptx_chart_text(raw):
                return "figures"
        except Exception:  # noqa: BLE001
            pass
    return ""


def _pdf_pages_png(raw: bytes, cap: int) -> tuple[list[bytes], int]:
    """前 cap 页按 2 倍（144DPI）渲染成 PNG → (列表, 总页数)。超大页（>6000 万像素）占位 b""（页码对齐·
    调用方写「本页尺寸异常，已跳过」）。打不开/设了密码 → ([], 0)。PDFium 渲染（pdf_engine·线程安全锁内）。"""
    from poc_pharma.shared import pdf_engine
    return pdf_engine.render_png(raw, scale=2.0, cap=cap, max_pixels=60_000_000)


def _image_pieces(name: str, raw: bytes) -> list[bytes]:
    """任意照片 → 转正后的若干张（动图取帧去重、长截图切块）。统一读取层解码。"""
    from poc_pharma.shared import media_reader
    return media_reader.image_frames(name, raw)


async def is_confidential(scope: str, name: str, local_text: str, sensitivity: str) -> bool:
    """机密判定（任一命中 → 绝不上云）：上传时标机密 / 库里同名资料已是机密 / 正文含机密红线词。"""
    if sensitivity == "confidential":
        return True
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            v = await conn.fetchval(
                "SELECT sensitivity FROM kb_chunks WHERE chat_id=$1 AND source_name=$2 LIMIT 1", scope, name)
        if v == "confidential":
            return True
    except Exception:  # noqa: BLE001 库读不了=核实不了密级 → 保守：不上云
        return True
    try:
        from poc_pharma.shared import redline_levels
        terms = await redline_levels.confidential_terms()
        if terms and any(t and t in (local_text or "") for t in terms):
            return True
    except Exception:  # noqa: BLE001 分级读不到 → 保守：不上云
        return True
    return False


Progress = Any   # async (done:int, total:int, stage:str) -> None


async def _noop(_d: int, _t: int, _s: str) -> None:
    return None


async def read_document(name: str, raw: bytes, local_text: str, kind: str, *, use_cloud: bool,
                        use_local: bool, progress: Progress = _noop) -> tuple[str, list[str], str]:
    """精读一份资料 → (精读文字, 说明, 用了哪档 local/cloud/'')。文字为空 = 没读出来。

    kind=image/scan：返回的是**整份正文**（替换本机 OCR 结果）；
    kind=figures：返回的是**插图说明段落**（追加到原文后）。"""
    from poc_pharma.shared import vision_read
    notes: list[str] = []
    ext = Path(name).suffix.lower()

    # ── 云端档（老板开了且非机密）：整份 PDF/图片一次读 ──
    if use_cloud:
        r = None
        if kind in ("scan", "image"):
            if ext == ".pdf":
                r = await vision_read.read_pdf(raw, purpose="kb", agent="kb_vision")
            else:
                pieces = await asyncio.to_thread(_image_pieces, name, raw)
                r = await vision_read.read_images(pieces, purpose="kb", agent="kb_vision")
        else:
            figs = await _figures(name, raw)
            if figs:
                r = await vision_read.read_images([b for _, b in figs], purpose="kb_figure", agent="kb_vision")
        if r is not None and r.ok:
            return r.text, notes + r.notes, "cloud"
        notes.append("云端看图暂时不可用，改用本机识别")

    if not use_local:
        return "", notes, ""

    # ── 本机档 ──
    if kind == "scan":
        pages, total = await asyncio.to_thread(_pdf_pages_png, raw, _MAX_PAGES)
        texts: list[str | None] = []
        # 两轮：先整份认字（同一个模型连着跑），再给像图表的页补读图意——不在页与页之间来回换模型
        for i, png in enumerate(pages, 1):
            await progress(i - 1, len(pages), "page")
            t = await local_read(png, "ocr") if png else None
            if t is None and png:
                return "", notes + ["本机多模态识别没成功"], ""
            texts.append(t)
        out: list[str] = []
        fig_pages = 0
        for i, (png, t) in enumerate(zip(pages, texts, strict=False), 1):
            page = f"[第{i}页]\n{t or '（本页尺寸异常，已跳过）'}"
            # 扫描页上的图表：认字模型会漏柱顶数值、也说不出含义 → 像有图表的页再交看图模型补【图意】
            if t and png and fig_pages < _MAX_FIG_PAGES and looks_like_figure(t):
                fig_pages += 1
                await progress(i - 1, len(pages), "figure")
                meaning = await local_read(png, "describe")
                if meaning:
                    page += f"\n\n【图意】{meaning}"
            out.append(page)
        if total > len(pages):
            notes.append(f"扫描件共 {total} 页，本机精读了前 {len(pages)} 页，其余用普通识别"
                         "（管理员可调 KB_VISION_MAX_PAGES）")
        return "\n\n".join(out), notes, "local"
    if kind == "render":
        from poc_pharma.shared import resume_formats as rf
        if ext == ".zip":                                  # 网页项目整包渲染
            files, _zn = await asyncio.to_thread(rf.unpack_zip, raw)
            entry = rf.pick_entry_html(list(files))
            shots = await rf.screenshot_pages(files, entry) if entry else []
        else:
            shots = await rf.screenshot_pages({name: raw}, name)
        if not shots:
            return "", notes + ["渲染没成功，已保留文字部分"], ""
        parts = []
        for i, sh in enumerate(shots, 1):
            await progress(i - 1, len(shots), "page")
            t = await local_read(sh, "ocr")
            if t:
                parts.append(t)
        meaning = await local_read(shots[0], "describe")
        if meaning:
            parts.append(f"【画面】{meaning}")
        body = "\n".join(dict.fromkeys(p for p in parts if p))
        return body, notes, "local" if body else ""
    if kind == "image":
        pieces = await asyncio.to_thread(_image_pieces, name, raw)
        texts: list[str] = []
        for i, p in enumerate(pieces, 1):
            await progress(i - 1, len(pieces) * 2, "page")
            t = await local_read(p, "ocr")
            if t is None:
                return "", notes + ["本机多模态识别没成功"], ""
            texts.append(t)
        await progress(len(pieces), len(pieces) + 1, "figure")
        meaning = await local_read(pieces[0], "describe") if pieces else None
        body = "\n".join(x for x in texts if x)
        if meaning:
            body = (body + "\n\n" if body else "") + f"【图意】{meaning}"
        said = await motion_photo_speech(name, raw)
        if said:
            body = (body + "\n\n" if body else "") + f"【动态照片里录到的声音】{said}"
        return body, notes, "local" if body else ""
    # figures
    figs = await _figures(name, raw)
    parts: list[str] = []
    for i, (label, img) in enumerate(figs, 1):
        await progress(i - 1, len(figs), "figure")
        t = await local_read(img, "describe")
        if t:
            parts.append(f"[{label}] {t}")
    if ext == ".pptx":
        charts = await asyncio.to_thread(vision_read.pptx_chart_text, raw)
        if charts:
            parts.append(charts)
    return "\n".join(parts), notes, ("local" if parts else "")


async def motion_photo_speech(name: str, raw: bytes, purpose: str = "background") -> str:
    """三星/谷歌动态照片（JPEG 尾部嵌短视频）→ 视频里的声音转写；不是动态照片/没声音 → 空串。"""
    from poc_pharma.shared import media_reader
    if media_reader.ext_of(name) not in (".jpg", ".jpeg", ".jfif", ""):
        return ""
    mv = media_reader.motion_photo_video(raw)
    if not mv:
        return ""
    try:
        from poc_pharma.shared import asr
        return (await asr.transcribe_audio_bytes(mv, suffix=".mp4", purpose=purpose)).strip()
    except Exception:  # noqa: BLE001
        return ""


async def _figures(name: str, raw: bytes) -> list[tuple[str, bytes]]:
    from poc_pharma.shared import vision_read
    ext = Path(name).suffix.lower()
    if ext == ".pdf":
        pages = await asyncio.to_thread(vision_read.pdf_figure_pages, raw, max_pages=_MAX_FIGS)
        return [(f"第{n}页·图", b) for n, b in pages]
    imgs = await asyncio.to_thread(vision_read.office_images, name, raw, max_n=_MAX_FIGS)
    return [(f"插图{i}", b) for i, b in enumerate(imgs, 1)]


# ── 进度与结果（Redis·前端轮询）──
async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def _set_progress(scope: str, name: str, **kw: Any) -> None:
    try:
        r = await _redis()
        key = _PROG_KEY.format(scope=scope)
        if kw.get("clear"):
            await r.hdel(key, name)
            return
        await r.hset(key, name, json.dumps({"name": name, "ts": int(time.time()), **kw}, ensure_ascii=False))
        await r.expire(key, 86400)
    except Exception:  # noqa: BLE001
        pass


async def _record(scope: str, name: str, ok: bool, note: str, chunks: int = 0,
                  queued_row: bool = False) -> None:
    try:
        r = await _redis()
        key = _RES_KEY.format(scope=scope)
        await r.lpush(key, json.dumps({"name": name, "ok": ok, "note": note, "chunks": chunks,
                                       "ts": int(time.time())}, ensure_ascii=False))
        await r.ltrim(key, 0, 49)
        await r.expire(key, 7 * 86400)
    except Exception:  # noqa: BLE001
        pass
    if queued_row:    # 上传时登记成「后台识别中」的那一行，必须翻成终态（上线闸①看它）
        try:
            from poc_pharma.shared import kb_intake_status
            await kb_intake_status.mark(name, "ok" if ok else "failed", scope=scope, note=note, chunks=chunks)
        except Exception:  # noqa: BLE001
            pass


async def status(scope: str) -> dict[str, Any]:
    """前端：现在在精读哪几份、进行到哪、最近结果、本机模型状态。"""
    running: list[dict[str, Any]] = []
    recent: list[dict[str, Any]] = []
    try:
        r = await _redis()
        for v in (await r.hgetall(_PROG_KEY.format(scope=scope)) or {}).values():
            try:
                running.append(json.loads(v))
            except Exception:  # noqa: BLE001
                continue
        for v in await r.lrange(_RES_KEY.format(scope=scope), 0, 19) or []:
            try:
                recent.append(json.loads(v))
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    st = await local_status()
    phase = str(st.get("phase") or "")
    hint = ""
    dl: dict[str, Any] = {}
    try:
        from poc_pharma.shared import model_fetch
        dl = await model_fetch.progress()
    except Exception:  # noqa: BLE001
        dl = {}
    if dl.get("state") == "downloading" and dl.get("total_bytes"):
        pct = int(100 * int(dl.get("done_bytes") or 0) / max(1, int(dl["total_bytes"])))
        hint = (f"本机识别模型首次下载中（{pct}%），下载完之前先用普通识别，完成后自动切换·"
                "网络慢可以用 U 盘导入模型包")
    elif phase == "loading":
        hint = "本机识别模型正在加载（首次约半分钟），加载完会自动继续"
    elif running:
        hint = "资料正在后台精读，按页排队处理，完成后自动更新"
    return {"running": running, "recent": recent, "engine": {
        "local_ready": bool(st), "phase": phase or ("unavailable" if not st else "idle"),
        "queue": int(st.get("queue") or 0)}, "hint": hint,
        "models": {"state": str(dl.get("state") or ""), "done_bytes": int(dl.get("done_bytes") or 0),
                   "total_bytes": int(dl.get("total_bytes") or 0), "tier": str(dl.get("tier") or st.get("tier") or ""),
                   "present": st.get("models") or {}}}


# ── 后台精读任务 ──
async def _existing_sensitivity(scope: str, name: str) -> str | None:
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            v = await conn.fetchval(
                "SELECT sensitivity FROM kb_chunks WHERE chat_id=$1 AND source_name=$2 LIMIT 1", scope, name)
        return str(v) if v else None
    except Exception:  # noqa: BLE001
        return None


async def run_job(scope: str, name: str, path: str, *, kind: str, local_text: str, eid: int | None,
                  sensitivity: str = "internal", queued_row: bool = False, uploaded_by: str = "",
                  read_as: str = "") -> dict[str, Any]:
    """后台本体：排队（串行）→ 精读 → 按原名覆盖入库（密级沿用当前值）→ 回执。

    被取消（重启/升级的优雅停机）时**不删暂存文件**：由 `_tracked` 打 dead 标记，下一代进程的
    运维自愈（selfheal）能把这一份原样重排一次；重排不了才翻成诚实失败。"""
    from poc_pharma.shared import knowledge_base as kb
    await _set_progress(scope, name, stage="queued", done=0, total=0)
    cancelled = False
    try:
        async with _sem():
            try:
                with open(path, "rb") as fh:
                    raw = fh.read()
            except OSError:
                await _record(scope, name, False, "暂存文件读不回来了，请重传这一份", queued_row=queued_row)
                return {"ok": False}

            async def _prog(done: int, total: int, stage: str) -> None:
                st = await local_status()
                if st.get("phase") == "loading":
                    stage = "loading_model"
                await _set_progress(scope, name, stage=stage, done=done, total=total)

            conf = await is_confidential(scope, name, local_text, sensitivity)
            use_cloud = cloud_enabled(eid) and not conf
            use_local = await local_available(eid)
            # 服务端在我们这里（hosted）：识别按用量扣积分——排队期间积分用完了 → 不做精读（已入库的普通识别结果原样保留·人话提示充
            # 值后重传）。私有化 / 计费总开关关着：allowed 恒真、不碰库
            from poc_pharma.shared import compute_billing
            if (use_cloud or use_local) and not await compute_billing.allowed(eid):
                await _record(scope, name, False, compute_billing.MSG["kb_no_points_scan" if queued_row else "kb_no_points"],
                              queued_row=queued_row)
                return {"ok": False, "no_points": True}
            # read_as：老格式转换后的文件名（按 .docx/.pptx 读图表与插图），入库仍用原名
            with meter() as used_n:
                text, notes, used = await read_document(read_as or name, raw, local_text, kind,
                                                        use_cloud=use_cloud, use_local=use_local, progress=_prog)
            # 识别服务真跑成了几张 / 几分钟就收几张 / 几分钟（结果入不入库都已经用了服务器）；私有化恒 0、不碰库
            await compute_billing.charge_kb_ai(eid, images=int(used_n["images"]),
                                               audio_minutes=float(used_n["audio_s"]) / 60.0)
            if not text.strip():
                if queued_row:
                    await _record(scope, name, False, "；".join(notes) or
                                  "没能识别出文字——请换更清晰的版本或转成文字版再传", queued_row=True)
                else:
                    await _record(scope, name, False, "；".join(notes) or "精读没成功，已保留普通识别的结果")
                return {"ok": False}
            if kind == "figures":
                full = (local_text.rstrip() + "\n\n== 图表与插图说明 ==\n" + text.strip())
            elif kind == "render" and local_text.strip():
                full = (local_text.rstrip() + "\n\n== 画面识别（渲染后看图）==\n" + text.strip())
            else:
                full = text.strip()
            sens = sensitivity
            if not queued_row:
                cur = await _existing_sensitivity(scope, name)
                if cur is None:      # 精读期间老板把这份删了 → 不复活
                    await _record(scope, name, False, "资料已被删除，精读结果未写入")
                    return {"ok": False}
                sens = cur
            r = await kb.ingest_document_whole(scope, name, full, uploaded_by=uploaded_by, sensitivity=sens)
            chunks = int(r.get("chunks") or 0)
            if r.get("skipped") or not chunks:
                issues = "；".join(str(x) for x in (r.get("issues") or []))
                await _record(scope, name, False, issues or "精读完成但未入库", queued_row=queued_row)
                return {"ok": False}
            how = "本机多模态模型" if used == "local" else "AI 看图"
            what = "补充了图表与插图说明" if kind == "figures" else "重新识别了全文（含表格与图表）"
            await _record(scope, name, True, f"已用{how}{what}" + (f"（{'；'.join(notes)}）" if notes else ""),
                          chunks, queued_row=queued_row)
            return {"ok": True, "chunks": chunks, "backend": used}
    except Exception as exc:  # noqa: BLE001 后台任务绝不抛
        print(f"[kb-vision] 精读失败: {type(exc).__name__}")
        await _record(scope, name, False, "精读出错，已保留普通识别的结果" if not queued_row
                      else "识别出错，请重传这一份", queued_row=queued_row)
        return {"ok": False}
    except BaseException:
        cancelled = True
        raise
    finally:
        if not cancelled:
            await _set_progress(scope, name, clear=True)
            try:
                os.remove(path)
            except OSError:
                pass


# ── 排队标记（运维自愈用）：进程被重启/升级打断后，下一代进程能把没做完的精读原样重排一次 ──
_PENDING_KEY = "kb:vision:pending"
_BOOT = f"{os.getpid()}-{int(time.time())}"
_REQUEUE_MAX = int(os.getenv("KB_REQUEUE_MAX", "1"))
_JOB_KEYS = ("kind", "eid", "sensitivity", "queued_row", "uploaded_by", "read_as")


async def _mark(scope: str, name: str, meta: dict[str, Any]) -> None:
    try:
        r = await _redis()
        await r.hset(_PENDING_KEY, f"{scope}|{name}", json.dumps(meta, ensure_ascii=False))
    except Exception:  # noqa: BLE001 标记尽力而为
        pass


async def _tracked(scope: str, name: str, path: str, lt_path: str, retries: int,
                   kw: dict[str, Any]) -> dict[str, Any]:
    """run_job 外面包一层：开跑前记标记；跑完（成功/失败都算终态）撤标记+删旁路文字；
    被取消 → 标记打 dead、两个暂存文件都留着。"""
    job = {k: kw.get(k) for k in _JOB_KEYS if k in kw}
    await _mark(scope, name, {"boot": _BOOT, "ts": int(time.time()), "path": path, "lt_path": lt_path,
                              "retries": int(retries), **job})
    local_text = str(kw.get("local_text") or "")
    if lt_path and not local_text:
        try:
            with open(lt_path, encoding="utf-8") as fh:
                local_text = fh.read()
        except OSError:
            local_text = ""
    args = {k: v for k, v in kw.items() if k != "local_text"}
    done = False
    try:
        res = await run_job(scope, name, path, local_text=local_text, **args)
        done = True
        return res
    except BaseException:
        try:
            r = await _redis()
            cur = await r.hget(_PENDING_KEY, f"{scope}|{name}")
            meta = json.loads(cur) if cur else {}
            if meta:
                meta["dead"] = True
                await r.hset(_PENDING_KEY, f"{scope}|{name}", json.dumps(meta, ensure_ascii=False))
        except BaseException:  # noqa: BLE001 收尾失败绝不掩盖原始异常
            pass
        raise
    finally:
        if done:
            try:
                r = await _redis()
                await r.hdel(_PENDING_KEY, f"{scope}|{name}")
            except Exception:  # noqa: BLE001
                pass
            if lt_path:
                try:
                    os.remove(lt_path)
                except OSError:
                    pass


def _bill_eid(scope: str, kw: dict[str, Any]) -> int:
    """重排任务该记到哪家企业：标记里存的 eid 优先，没有再从 scope 末尾的 `:{企业号}` 取（多租户库名形状）；都没有 → 0。"""
    try:
        e = int(kw.get("eid") or 0)
    except (TypeError, ValueError):
        e = 0
    if e > 0:
        return e
    tail = str(scope or "").rpartition(":")[2]
    return int(tail) if tail.isdigit() and int(tail) > 0 else 0


async def _requeued(scope: str, name: str, path: str, lt_path: str, retries: int,
                    kw: dict[str, Any]) -> dict[str, Any]:
    """运维自愈重排的那一份：原来在维护循环里起任务、没有计费上下文——云端精读那几次模型调用落「未归属」，托管企业一分不扣。这
    里在任务自己的上下文里钉 `dash:{企业}`（与 dashboard _set_billing_ctx 同口径），不外溢到维护循环。认不出企业（单租
    户的普通库名）→ 不钉，照旧按本实例企业记（后台口径）。"""
    eid = _bill_eid(scope, kw)
    if eid:
        try:
            from poc_pharma.shared import operator_context
            from poc_pharma.shared.kb_tool import current_chat_id
            operator_context.current_operator.set("")
            current_chat_id.set(f"dash:{eid}:sys")
        except Exception:  # noqa: BLE001
            pass
    try:   # 没人发起的后台重排：扣分照旧按这家企业，老板「成本与用量」里算后台（不算人主动）
        from poc_pharma.shared import usage_tracker
        usage_tracker.mark_background()
    except Exception:  # noqa: BLE001
        pass
    return await _tracked(scope, name, path, lt_path, retries, kw)


def spawn(scope: str, name: str, raw: bytes, **kw: Any) -> bool:
    """落盘 → 丢后台（强引用防 GC）。落盘失败 → False（调用方按原路处理）。

    普通识别的文字（local_text）另落一个旁路暂存文件：被打断后重排时要用它（精读结果是「补充」
    在普通识别之后的），而标记里只放路径不放正文。"""
    try:
        from poc_pharma.shared import kb_media
        path = kb_media._spill(raw)
    except Exception:  # noqa: BLE001
        return False
    lt_path = ""
    lt = str(kw.get("local_text") or "")
    if lt:
        try:
            lt_path = kb_media._spill(lt.encode("utf-8"))
        except Exception:  # noqa: BLE001 旁路文字落不了盘也照跑（只是被打断后没法重排）
            lt_path = ""
    loop = asyncio.get_running_loop()
    t = loop.create_task(_tracked(scope, name, path, lt_path, 0, kw))
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    return True


async def recover_orphans(*, stale_progress_sec: int = 6 * 3600) -> dict[str, list[str]]:
    """运维自愈：上一代进程留下（或本代被取消）的精读任务——文件在、没重排过 → 重排一次；
    否则如实翻成失败（queued 台账行一并翻）并清掉暂存。另清 6 小时没更新的陈旧进度项。
    返回 {"requeued": [...], "closed": [...], "stale": [...]}（都是资料名）。"""
    out: dict[str, list[str]] = {"requeued": [], "closed": [], "stale": []}
    try:
        r = await _redis()
        rows = await r.hgetall(_PENDING_KEY) or {}
    except Exception:  # noqa: BLE001
        return out
    from poc_pharma.shared import kb_media
    for fkey, val in rows.items():
        try:
            meta = json.loads(val) or {}
        except Exception:  # noqa: BLE001
            meta = {}
        if meta.get("boot") == _BOOT and not meta.get("dead"):
            continue                       # 本代进程还在排队/在跑
        scope, _, name = str(fkey).partition("|")
        p = str(meta.get("path") or "")
        lt_path = str(meta.get("lt_path") or "")
        retries = int(meta.get("retries") or 0)
        can = (bool(p) and retries < _REQUEUE_MAX and kb_media._is_spill_file(p) and os.path.exists(p))
        if can:
            try:
                claimed = bool(await r.set(f"kb:vision:requeue:{fkey}", _BOOT, nx=True, ex=3600))
            except Exception:  # noqa: BLE001
                claimed = False
            if not claimed:
                continue
            kw = {k: meta.get(k) for k in _JOB_KEYS if k in meta}
            kw["queued_row"] = bool(kw.get("queued_row"))
            kw["sensitivity"] = str(kw.get("sensitivity") or "internal")
            kw["kind"] = str(kw.get("kind") or "")
            kw["uploaded_by"] = str(kw.get("uploaded_by") or "")
            kw["read_as"] = str(kw.get("read_as") or "")
            loop = asyncio.get_running_loop()
            t = loop.create_task(_requeued(scope, name, p, lt_path, retries + 1, kw))
            _TASKS.add(t)
            t.add_done_callback(_TASKS.discard)
            out["requeued"].append(name)
            continue
        # 重排不了：诚实收尾（不删任何已入库数据——只删暂存、翻台账、清进度）
        queued_row = bool(meta.get("queued_row"))
        await _record(scope, name, False,
                      "识别被服务重启打断，请重传这一份" if queued_row
                      else "精读被服务重启打断，已保留普通识别的结果", queued_row=queued_row)
        await _set_progress(scope, name, clear=True)
        try:
            await r.hdel(_PENDING_KEY, fkey)
        except Exception:  # noqa: BLE001
            pass
        for fp in (p, lt_path):
            if fp and kb_media._is_spill_file(fp):
                try:
                    os.remove(fp)
                except OSError:
                    pass
        out["closed"].append(name)
    # 陈旧进度项：进度条 6 小时没动、本进程也没有这一份的任务 → 清掉（界面不再永远显示「精读中」）
    try:
        now = int(time.time())
        live = {f for f in (await r.hgetall(_PENDING_KEY) or {})}
        async for key in r.scan_iter(match=_PROG_KEY.format(scope="*")):
            scope = str(key)[len(_PROG_KEY.format(scope="")):]
            for nm, v in (await r.hgetall(key) or {}).items():
                try:
                    ts = int((json.loads(v) or {}).get("ts") or 0)
                except Exception:  # noqa: BLE001
                    ts = 0
                if now - ts > stale_progress_sec and f"{scope}|{nm}" not in live:
                    await r.hdel(key, nm)
                    out["stale"].append(nm)
    except Exception:  # noqa: BLE001
        pass
    return out


async def frame_reader(frames: list[bytes], *, eid: int | None, confidential: bool) -> str:
    """视频关键帧：本机档逐帧看懂（最多 6 帧）/ 云端档一次读。空串 = 没读出来（调用方回落 OCR）。"""
    from poc_pharma.shared import vision_read
    picked = await asyncio.to_thread(vision_read.dedupe_images, frames, 6)
    if cloud_enabled(eid) and not confidential:
        r = await vision_read.read_images(picked, purpose="video", agent="kb_vision")
        if r.ok:
            return r.text
    if await local_available(eid):
        out = []
        for i, f in enumerate(picked, 1):
            t = await local_read(f, "describe")
            if t:
                out.append(f"[画面{i}] {t}")
        return "\n".join(out)
    return ""


async def quick_read(name: str, raw: bytes, *, describe: bool | None = None,
                     deadline: float | None = None) -> str:
    """对话入口（中枢/飞书/企微）用：一张图 → 本机认字（+有显卡时补图意），有时限、读不出返回空串。
    云端模型照样看原图；这份文字给云端不可用时兜底、也让风控/注入防护看得到图里的字。"""
    if not await local_available(None):
        return ""
    dl = deadline if deadline is not None else float(os.getenv("CHAT_LOCAL_READ_DEADLINE", "90"))
    st = await local_status()
    want_desc = bool(st.get("gpu")) if describe is None else describe

    async def _go() -> str:
        pieces = await asyncio.to_thread(_image_pieces, name, raw)
        parts: list[str] = []
        for p in pieces[:4]:
            t = await local_read(p, "ocr")
            if t:
                parts.append(t)
        if want_desc and pieces:
            m = await local_read(pieces[0], "describe")
            if m:
                parts.append(f"【图意】{m}")
        return "\n".join(parts).strip()
    try:
        return await asyncio.wait_for(_go(), timeout=dl)
    except Exception:  # noqa: BLE001 超时/失败 → 不阻塞对话
        return ""


async def quick_frames(frames: list[bytes], *, deadline: float | None = None, max_n: int = 4) -> str:
    """对话入口的视频关键帧 → 本机认字（去重后最多 max_n 帧·有时限）。读不出 → 空串（不阻塞对话）。"""
    if not frames or not await local_available(None):
        return ""
    dl = deadline if deadline is not None else float(os.getenv("CHAT_LOCAL_READ_DEADLINE", "90"))
    from poc_pharma.shared import vision_read

    async def _go() -> str:
        picked = await asyncio.to_thread(vision_read.dedupe_images, frames, max_n)
        out: list[str] = []
        for i, f in enumerate(picked, 1):
            t = await local_read(f, "ocr")
            if t:
                out.append(f"[画面{i}] {t}")
        return "\n".join(dict.fromkeys(out)).strip()
    try:
        return await asyncio.wait_for(_go(), timeout=dl)
    except Exception:  # noqa: BLE001
        return ""


async def read_images_local(images: list[bytes], *, max_images: int = 8) -> str:
    """若干张图 → 本机逐张认字 + 首张图意（简历在云端不可用时的回落·与知识库同一套模型）。"""
    out: list[str] = []
    for im in images[:max_images]:
        t = await local_read(im, "ocr")
        if t:
            out.append(t)
    if images:
        d = await local_read(images[0], "describe")
        if d:
            out.append(f"【图意】{d}")
    return "\n".join(out).strip()


def local_asr_blocking(wav: bytes, *, purpose: str = "chat", lang: str = "",
                       timeout: float | None = None) -> dict[str, Any] | None:
    """一段 16k 单声道 wav 交本机语音识别（同步·asr 在线程池里调）。服务不在/失败 → None。"""
    if not _URL or _URL.lower() == "off":
        return None
    try:
        import httpx
        tmo = timeout if timeout is not None else float(os.getenv("ASR_LOCAL_TIMEOUT", "3600"))
        with httpx.Client(timeout=tmo, trust_env=False) as c:
            r = c.post(f"{_URL}/v1/asr", json={"wav_b64": base64.b64encode(wav).decode("ascii"),
                                               "purpose": purpose, "lang": lang})
        if r.status_code != 200:
            return None
        _count(audio_s=max(0, len(wav) - 44) / 32000.0)   # 16k 单声道 16 位：每秒 32000 字节（去掉 wav 头）
        return dict(r.json())
    except Exception as exc:  # noqa: BLE001
        print(f"[kb-vision] 本机语音识别失败: {type(exc).__name__}")
        return None


def local_asr_ready_blocking() -> bool:
    """本机语音识别在不在（30 秒缓存·同步版）。"""
    now = time.time()
    if now - float(_ASR_HEALTH["at"]) < 30:
        return bool(_ASR_HEALTH["ok"])
    ok = False
    if _URL and _URL.lower() != "off":
        try:
            import httpx
            with httpx.Client(timeout=3, trust_env=False) as c:
                r = c.get(f"{_URL}/health")
            d = r.json() if r.status_code == 200 else {}
            ok = bool((d.get("models") or {}).get("asr"))
        except Exception:  # noqa: BLE001
            ok = False
    _ASR_HEALTH.update(at=now, ok=ok)
    return ok


_ASR_HEALTH: dict[str, Any] = {"at": 0.0, "ok": False}


__all__ = ["IMAGE_EXTS", "local_asr_blocking", "local_asr_ready_blocking", "quick_frames", "quick_read", "read_images_local", "MODE_APPEND", "MODE_REPLACE", "cloud_enabled", "frame_reader", "is_confidential",
           "local_available", "local_configured", "local_read", "plan", "read_document", "run_job", "spawn",
           "status", "table_tokens_to_md"]
