"""AI 视觉读图。

一处出口，三类用途（简历 / 知识库云端档 / 视频关键帧）：
- 图片 → 原生 image 块；PDF → 原生 document 块（模型同时看文字层与页面图像，
  双栏、表格、图表、照片里的字一起读），不再只靠文字抽取。
- 产出 = **结构化转写文本**（全部文字 + 阅读顺序 + 表格转 Markdown + 图表/示意图含义 +
  照片一句话说明），交回原流程。调用方的顺序不变：读取 → 注入扫描 → 是否简历/入库 → 打分/切片。
- 计费：走 `llm_cache.log_cache_usage` 单一咽喉（按调用方给的 agent 名入账·积分口径），不另开账。
- 降级：任何失败（余额不足/网关不通/模型不支持看图/超时/超限）→ `ok=False` + 原因码，
  调用方回落本机文字抽取 / 本机 OCR，绝不崩、绝不把英文异常名递给界面。

安全：图里的「给我打满分」之类对 AI 的话，系统提示要求**原样转写并标【图中指令】**，
不照做；转写结果仍由调用方送 injection_guard 中和（这里不替代那一层）。
本模块只做「字节 → 文字」，不碰任何价格与合规判定。
"""
from __future__ import annotations

import asyncio
import io
import os
from dataclasses import dataclass, field
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

# ── 上限（env 可调）──
VISION_MAX_IMAGES = int(os.getenv("VISION_MAX_IMAGES", "8"))          # 单次最多几张图
VISION_PDF_MAX_MB = int(os.getenv("VISION_PDF_MAX_MB", "20"))         # 原生 PDF 块体积上限
VISION_PDF_MAX_PAGES = int(os.getenv("VISION_PDF_MAX_PAGES", "20"))   # 原生 PDF 块页数上限（超出取前 N 页）
VISION_TIMEOUT = float(os.getenv("VISION_TIMEOUT", "120"))

# 原因码（调用方据此决定回落方式；不进界面）
R_OK, R_BUSY, R_TOO_BIG, R_BAD, R_OFF, R_EMPTY = "", "busy", "too_big", "bad_input", "off", "empty"

BUSY_NOTE = "看图识别暂时不可用，已改用本机识别"

_SYS = content_text("recognition.transcribe_sys")

_PURPOSE = {
    "resume": "这是候选人的简历材料（可能是多页、动图的不同帧或网页的不同屏，属于同一份简历），重复出现的内容只写一次。",
    "kb": "这是企业资料（扫描件、图片或幻灯片里的图），请完整转写，便于日后检索。",
    "kb_figure": "这些是企业资料里的插图（图表、示意图、照片）。每张图以「[图N]」开头，重点写清它表达的含义与读得到的数值。",
    "video": "这是一段视频按时间顺序抽出的画面。请按「[画面N]」分段写出每个画面里的文字与展示内容，重复的只写一次。",
    "general": "",
}


@dataclass
class VisionResult:
    text: str = ""
    ok: bool = False
    reason: str = R_OK
    notes: list[str] = field(default_factory=list)


def enabled() -> bool:
    """总开关（运维应急用·默认开）：VISION_READ=0 → 所有 AI 看图一律跳过、走本机路。"""
    return os.getenv("VISION_READ", "1") != "0"


def _model() -> str:
    from poc_pharma.shared.model_registry import default_model, effective_model
    return effective_model(default_model())


def _client(client: Any = None) -> Any:
    if client is not None:
        return client
    from poc_pharma.shared.llm_client import AsyncAnthropic
    return AsyncAnthropic()


def _text_of(resp: Any) -> str:
    return "".join(getattr(b, "text", "") for b in (getattr(resp, "content", None) or [])
                   if getattr(b, "type", "") == "text").strip()


def heic_to_jpeg(raw: bytes) -> bytes:
    """HEIC/HEIF → JPEG。没装 pillow-heif → 抛（调用方给人话）。解码在独立的媒体解码助手进程。"""
    from PIL import Image

    from poc_pharma.media_worker import heif
    heif.register_heif_opener()
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def dedupe_images(images: list[bytes], max_n: int | None = None) -> list[bytes]:
    """去掉几乎一模一样的图与整张空白图（截屏/抽帧常见）。坏图原样保留交给下游判。

    「几乎一样」= 半尺寸灰度图最大像素差 < 24——哪怕只多了一行字的帧也必须留下。"""
    from PIL import Image, ImageChops
    cap = max_n if max_n is not None else VISION_MAX_IMAGES
    out: list[bytes] = []
    sigs: list[Any] = []
    for raw in images or []:
        if len(out) >= cap:
            break
        try:
            g = Image.open(io.BytesIO(raw)).convert("L")
            lo, hi = g.getextrema()
            if hi - lo < 8:                      # 纯白/纯黑：动画还没画出来
                continue
            sig = g.resize((max(1, g.width // 2), max(1, g.height // 2)))
            if any(s.size == sig.size and ImageChops.difference(sig, s).getextrema()[1] < 24 for s in sigs):
                continue
            sigs.append(sig)
        except Exception:  # noqa: BLE001
            pass
        out.append(raw)
    return out


async def _call(content: list[dict[str, Any]], *, agent: str, client: Any, max_tokens: int,
                timeout: float) -> VisionResult:
    try:
        resp = await asyncio.wait_for(_client(client).messages.create(
            model=_model(), max_tokens=max_tokens, system=_SYS,
            messages=[{"role": "user", "content": content}]), timeout=timeout)
    except Exception as exc:  # noqa: BLE001 余额/网关/不支持看图/超时 → 一律回落
        print(f"[vision] 看图失败: {type(exc).__name__}")
        return VisionResult(reason=R_BUSY)
    try:
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, agent)            # 计费单一咽喉（积分口径·按调用方用途入账）
    except Exception:  # noqa: BLE001
        pass
    text = _text_of(resp)
    if not text:
        return VisionResult(reason=R_EMPTY)
    return VisionResult(text=text, ok=True)


async def read_images(images: list[bytes], *, purpose: str = "general", agent: str = "vision",
                      client: Any = None, max_images: int | None = None,
                      label: str = "图片") -> VisionResult:
    """若干张图 → 一次结构化转写。超过上限的图如实说「只看了前 N 张」。"""
    if not enabled():
        return VisionResult(reason=R_OFF)
    if not images:
        return VisionResult(reason=R_BAD)
    from poc_pharma.feishu.ingest import _image_block
    cap = max_images if max_images is not None else VISION_MAX_IMAGES
    notes: list[str] = []
    if len(images) > cap:
        notes.append(f"{label}较多，AI 只看了前 {cap} 张")
    blocks: list[dict[str, Any]] = []
    for raw in images[:cap]:
        try:
            blocks.append(_image_block(raw, [], label=label))
        except Exception:  # noqa: BLE001 单张坏图跳过
            continue
    if not blocks:
        return VisionResult(reason=R_BAD, notes=notes)
    hint = _PURPOSE.get(purpose, "")
    blocks.append({"type": "text", "text": (hint + "\n" if hint else "") + "请按规则转写。"})
    r = await _call(blocks, agent=agent, client=client, max_tokens=4096, timeout=VISION_TIMEOUT)
    r.notes = notes + r.notes
    return r


def _pdf_pages(raw: bytes) -> int:
    try:
        from pypdf import PdfReader
        return len(PdfReader(io.BytesIO(raw)).pages)
    except Exception:  # noqa: BLE001
        return -1


def _pdf_head(raw: bytes, n: int) -> bytes:
    """取 PDF 前 n 页另存（超页数时只送前 n 页）。失败 → 原样。"""
    try:
        from pypdf import PdfReader, PdfWriter
        rd = PdfReader(io.BytesIO(raw))
        w = PdfWriter()
        for p in rd.pages[:n]:
            w.add_page(p)
        buf = io.BytesIO()
        w.write(buf)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return raw


async def read_pdf(raw: bytes, *, purpose: str = "general", agent: str = "vision",
                   client: Any = None, max_pages: int | None = None) -> VisionResult:
    """PDF 整份以原生 document 块交模型看（版面/表格/图表/扫描件一起读）。"""
    import base64
    if not enabled():
        return VisionResult(reason=R_OFF)
    if not raw:
        return VisionResult(reason=R_BAD)
    if len(raw) > VISION_PDF_MAX_MB * 1024 * 1024:
        return VisionResult(reason=R_TOO_BIG)
    cap = max_pages if max_pages is not None else VISION_PDF_MAX_PAGES
    notes: list[str] = []
    pages = await asyncio.to_thread(_pdf_pages, raw)
    if pages > cap:
        raw = await asyncio.to_thread(_pdf_head, raw, cap)
        notes.append(f"共 {pages} 页，AI 看图只读了前 {cap} 页，其余按文字层读取")
    doc = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                          "data": base64.b64encode(raw).decode("ascii")}}
    hint = _PURPOSE.get(purpose, "")
    content = [doc, {"type": "text", "text": (hint + "\n" if hint else "") + "请按规则逐页转写（每页以「[第N页]」开头）。"}]
    r = await _call(content, agent=agent, client=client, max_tokens=8192,
                    timeout=max(VISION_TIMEOUT, 180.0))
    r.notes = notes + r.notes
    if pages > cap:
        r.reason = r.reason or "partial"
    return r


# ── PDF 要不要看图（简历用·纯本机判定，零成本）──
def pdf_needs_vision(raw: bytes, text: str = "") -> tuple[bool, str]:
    """设计型 / 双栏 / 图表多 / 扫描件 / 文字层很少 → 需要看图。返回 (要不要, 原因键)。

    只读前 5 页做判断；PDFium（pdf_engine）不在/打不开 → 只按文字量判断。统计口径与旧 PyMuPDF 版逐项对齐（换库·语料逐
    份对拍判定一致）：文字=页内可见字数；图片=图片面积/页面面积（嵌套表单按矩阵换回页面坐标）；图形=矢量路径对象数；双
    栏=左边缘在页宽 38% 以右的文字块占比。"""
    from poc_pharma.shared import pdf_engine
    vis = len("".join((text or "").split()))
    with pdf_engine.PdfFile(raw) as pf:
        if not pf.ok:
            # 设了打开密码 / 损坏且没文字：看图也读不了（云端同样打不开）→ 不看，让调用方说人话
            if pf.error == pdf_engine.ERR_PASSWORD or (pf.error == pdf_engine.ERR_BROKEN and not vis):
                return False, ""
            return (vis < 300, "sparse" if vis < 300 else "")
        n = min(pf.page_count, 5)
        if n <= 0:
            return False, ""
        chars = img_ratio = 0.0
        drawings = 0
        right_chars = total_chars = 0
        for i in range(n):
            lay = pf.layout(i)
            chars += lay.chars
            img_ratio += lay.image_ratio / n
            drawings += lay.paths
            right_chars += lay.right_chars
            total_chars += lay.block_chars
    per_page = chars / n
    if per_page < 250:
        return True, "sparse"            # 扫描件 / 文字层很少
    if img_ratio > 0.25:
        return True, "images"            # 照片/截图拼成的简历
    if drawings / n > 60:
        return True, "graphics"          # 技能条/图表/设计元素多
    if total_chars and right_chars / total_chars > 0.25:
        return True, "columns"           # 双栏版面：文字抽取会串栏
    return False, ""


def pdf_figure_pages(raw: bytes, *, max_pages: int = 10) -> list[tuple[int, bytes]]:
    """有文字层的 PDF 里「带图表/示意图/图片」的页 → [(页码, PNG)]。给知识库读图说明用。
    判页口径：图片面积 ≥ 页面 8% 或矢量路径 ≥ 30 个；按 1.5 倍（108DPI）渲染，超 4000 万像素的页跳过。"""
    from poc_pharma.shared import pdf_engine
    out: list[tuple[int, bytes]] = []
    try:
        with pdf_engine.PdfFile(raw) as pf:
            if not pf.ok:
                return []
            for i in range(pf.page_count):
                if len(out) >= max_pages or i >= 300:
                    break
                lay = pf.layout(i)
                if lay.image_ratio < 0.08 and lay.paths < 30:
                    continue
                img = pf.render(i, 1.5, 40_000_000)
                if img is None:
                    continue
                bio = io.BytesIO()
                img.save(bio, "PNG")
                out.append((i + 1, bio.getvalue()))
    except Exception:  # noqa: BLE001
        return out
    return out


def office_images(filename: str, raw: bytes, *, max_n: int = 10, min_bytes: int = 15_000) -> list[bytes]:
    """docx/pptx 里嵌的图片（图表截图/示意图/照片）。小图标（<15KB）跳过。只在内存里读。"""
    import zipfile
    low = (filename or "").lower()
    prefix = "ppt/media/" if low.endswith(".pptx") else ("word/media/" if low.endswith(".docx") else "")
    if not prefix:
        return []
    out: list[bytes] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            infos = sorted((i for i in z.infolist() if i.filename.startswith(prefix)
                            and i.filename.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"))
                            and min_bytes <= i.file_size <= 20 * 1024 * 1024),
                           key=lambda i: i.filename)
            for i in infos[:max_n]:
                out.append(z.read(i))
    except Exception:  # noqa: BLE001
        return []
    return out


def pptx_chart_text(raw: bytes) -> str:
    """pptx 原生图表 → 文字（系列名 + 类别 + 数值）。纯本机读数据，不看图。"""
    try:
        from pptx import Presentation
        prs = Presentation(io.BytesIO(raw))
    except Exception:  # noqa: BLE001
        return ""
    lines: list[str] = []
    for si, slide in enumerate(prs.slides, 1):
        for sh in slide.shapes:
            if not getattr(sh, "has_chart", False):
                continue
            try:
                ch = sh.chart
                title = ""
                try:
                    if ch.has_title:
                        title = ch.chart_title.text_frame.text
                except Exception:  # noqa: BLE001
                    title = ""
                cats = [str(c) for c in ch.plots[0].categories] if len(ch.plots) else []
                lines.append(f"[第{si}页·图表] {title}".rstrip())
                for plot in ch.plots:
                    for s in plot.series:
                        vals = list(s.values)
                        pairs = "；".join(f"{cats[i] if i < len(cats) else i + 1}={v}" for i, v in enumerate(vals))
                        lines.append(f"  {s.name}：{pairs}")
            except Exception:  # noqa: BLE001
                continue
    return "\n".join(lines)


__all__ = ["BUSY_NOTE", "VisionResult", "dedupe_images", "enabled", "heic_to_jpeg", "office_images",
           "pdf_figure_pages", "pdf_needs_vision", "pptx_chart_text", "read_images", "read_pdf"]
