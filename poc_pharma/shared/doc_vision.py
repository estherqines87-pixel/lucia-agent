"""单据 / 表格 / 图表 / 手写识别的公共出入口。

表格还原（68）、票据拆字段（69）、手写（70）、印章签字（71）、营业执照（72）、图表还原（80）都要做同几件事：
把上传的照片 / 扫描件 / PDF 拆成一页页图、交识别、算本机识别用量、判能不能上云。这里一处做，各功能只管自己的那部分。

规矩（与知识库精读同一套·shared/kb_vision）：
- **本机优先**：本机识别服务 kbvision 在就只用它（数据不出客户机）；
- **云端档默认关**：只有老板开了「资料云端看图」（FF_KB_VISION）、且这份内容不是机密，才会把图交云端读；
- **机密永不上云**：调用方标了机密 / 识别出的文字里有机密红线词 / 红线名单读不到（从严）→ 一律不上云；
- 本机识别用量照知识库口径记（kb_vision.meter）→ 服务端在我们这里的企业按「资料识别」扣积分（compute_billing·私有化恒 0）。
只做「字节 → 文字 / 结构」，不碰任何价格判定；价格红线由各功能自己在出口处接（rx_scrub / compute_guard 宽名单）。
"""
from __future__ import annotations

import asyncio
import base64
import io
import os
from typing import Any

MAX_PAGES = int(os.getenv("DOC_VISION_MAX_PAGES", "10"))       # 一份文件最多读几页
_TIMEOUT = float(os.getenv("DOC_VISION_TIMEOUT", "900"))       # 单次本机识别超时（含首次加载模型）


def kbv_url() -> str:
    return (os.getenv("KB_VISION_URL", "http://kbvision:8000") or "").strip().rstrip("/")


def is_pdf(name: str, raw: bytes) -> bool:
    return (os.path.splitext(name or "")[1].lower() == ".pdf") or raw[:5] == b"%PDF-"


def open_rgb(name: str, raw: bytes) -> Any:
    """任意照片字节 → 转正后的 RGB 图（HEIC / RAW / 扩展名对不上都认·统一读取层）。打不开抛 ValueError。"""
    from poc_pharma.shared import media_reader
    img = media_reader.open_image(name, raw)
    if getattr(img, "n_frames", 1) and int(getattr(img, "n_frames", 1) or 1) > 1:
        img.seek(0)
    return img.convert("RGB")


def png_bytes(img: Any, max_side: int = 0) -> bytes:
    """RGB 图 → PNG 字节（像素重建·不带任何元数据）。"""
    from PIL import Image

    from poc_pharma.shared import image_privacy as ip
    im = img
    if max_side and max(im.size) > max_side:
        im = im.copy()
        im.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    ip.rebuild(im).save(buf, format="PNG")
    return buf.getvalue()


def page_images(name: str, raw: bytes, cap: int | None = None) -> tuple[list[Any], int]:
    """→ (每页一张转正后的 RGB 图, 总页数)。PDF 按页渲染（144DPI·PDFium 锁内）；图片 = 一页。读不了 → ([], 0)。"""
    lim = max(1, int(cap if cap is not None else MAX_PAGES))
    if is_pdf(name, raw):
        from PIL import Image

        from poc_pharma.shared import pdf_engine
        try:
            pngs, total = pdf_engine.render_png(raw, scale=2.0, cap=lim, max_pixels=60_000_000)
        except Exception:  # noqa: BLE001
            return [], 0
        out = []
        for p in pngs:
            if not p:
                continue
            try:
                out.append(Image.open(io.BytesIO(p)).convert("RGB"))
            except Exception:  # noqa: BLE001
                continue
        return out, total
    try:
        return [open_rgb(name, raw)], 1
    except Exception:  # noqa: BLE001
        return [], 0


# ── 机密判定（任一命中 → 绝不上云）──────────────────────────────────────────
async def confidential(text: str = "", sensitivity: str = "") -> bool:
    """调用方标了机密 / 文字里有当下的机密红线词 / 红线名单读不到 → True（从严）。"""
    if str(sensitivity or "") == "confidential":
        return True
    try:
        from poc_pharma.shared import redline_levels
        terms = await redline_levels.confidential_terms_strict()
    except Exception:  # noqa: BLE001 名单读不到 → 从严
        return True
    if terms is None:
        return True
    return any(t and t in (text or "") for t in terms)


async def cloud_allowed(eid: int | None, text: str = "", sensitivity: str = "") -> bool:
    """这次能不能交云端读：老板开了「资料云端看图」且不是机密。"""
    try:
        from poc_pharma.shared import kb_vision
        if not kb_vision.cloud_enabled(eid):
            return False
    except Exception:  # noqa: BLE001
        return False
    return not await confidential(text, sensitivity)


async def gate_text(imgs: list[Any]) -> str:
    """退云前判机密用的整页文字：本机 tesseract（shared/ocr·不出客户机·不走识别服务、不计费）逐页认一遍。
    认不出 / 没装 → ""。"""
    parts: list[str] = []
    try:
        from poc_pharma.shared import ocr
    except Exception:  # noqa: BLE001
        return ""
    for img in list(imgs or [])[:MAX_PAGES]:
        try:
            parts.append(await asyncio.to_thread(ocr.ocr_image_bytes, png_bytes(img)) or "")
        except Exception:  # noqa: BLE001
            parts.append("")
    return "\n".join(p for p in parts if p.strip())


async def cloud_ok(eid: int | None, imgs: list[Any], *, ocr_text: str = "", sensitivity: str = "") -> bool:
    """同 cloud_gate，只要能不能上云。"""
    ok, _text = await cloud_gate(eid, imgs, ocr_text=ocr_text, sensitivity=sensitivity)
    return ok


async def cloud_gate(eid: int | None, imgs: list[Any], *, ocr_text: str = "", sensitivity: str = "") -> tuple[bool, str]:
    """退云前最后一道：真要把这几页图交云端之前，用**整页文字**再判一次机密。

    原来各功能只在开头 `cloud_allowed(eid, "", sensitivity)`——文字是空的，「含机密红线词不上云」判不到任何东西；
    本机认字出了字、只是结构化失败时，整页图照样上云。现在：
    ① 开关 / 调用方标的机密 / 名单读得到（同 cloud_allowed 空文字那一判）；
    ② 文字 = 本机识别服务刚认出的整页字（调用方传 ocr_text）；没有（本机不在 / 没认出）→ 本机 tesseract 先认一遍；
    ③ 一个字都认不出来 = 判不了 → **不上云**；认出了 → 文字里有当下的机密红线词就不上云。

    返回 (能不能上云, 判定用的整页文字)。（xa）：只走云端时整页字原来用完就丢——调用方要把它并进价格红线判定（本机
    tesseract 认出的品名也算），所以连字一起回传。开关没开 / 调用方标机密时没认字 → 文字为空。"""
    if not await cloud_allowed(eid, "", sensitivity):
        return False, ""
    text = ocr_text if (ocr_text or "").strip() else await gate_text(imgs)
    if not text.strip():
        _log("doc_vision_cloud_blocked", eid, reason="no_text")
        return False, ""
    ok = await cloud_allowed(eid, text, sensitivity)
    if not ok:
        _log("doc_vision_cloud_blocked", eid, reason="confidential")
    return ok, text


def _log(event: str, eid: Any, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, eid=eid, **fields)
    except Exception:  # noqa: BLE001
        pass


async def local_ready(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import kb_vision
        return await kb_vision.local_available(eid)
    except Exception:  # noqa: BLE001
        return False


async def local_task(img: Any, task: str) -> str | None:
    """一张图交本机识别服务的固定任务（ocr / table / chart / describe）。失败 → None。"""
    from poc_pharma.shared import kb_vision
    return await kb_vision.local_read(png_bytes(img), task)


async def kbv_post(path: str, body: dict[str, Any], *, timeout: float | None = None,
                   count_images: int = 0) -> dict[str, Any] | None:
    """本机识别服务的扩展端点（/v1/extract、/v1/chart-data、/v1/marks、/v1/handwriting…）。
    非 200 / 连不上 / 坏回包 → None。真跑成了（200）才按张数记本机识别用量。"""
    url = kbv_url()
    if not url or url.lower() == "off":
        return None
    try:
        import httpx
        async with httpx.AsyncClient(timeout=timeout or _TIMEOUT, trust_env=False) as c:
            r = await c.post(f"{url}{path}", json=body)
        if r.status_code != 200:
            return None
        d = r.json()
    except Exception as exc:  # noqa: BLE001
        print(f"[doc-vision] 本机识别扩展端点失败: {type(exc).__name__}")
        return None
    if count_images:
        try:
            from poc_pharma.shared import kb_vision
            kb_vision._count(images=count_images)
        except Exception:  # noqa: BLE001
            pass
    return d if isinstance(d, dict) else None


def b64png(img: Any, max_side: int = 1600) -> str:
    return base64.b64encode(png_bytes(img, max_side)).decode("ascii")


async def cloud_read(images: list[Any], purpose: str, agent: str) -> str | None:
    """云端看图（vision_read·积分计费走它的单一咽喉）。调用方先判过 cloud_allowed。失败 → None。"""
    try:
        from poc_pharma.shared import vision_read
        r = await vision_read.read_images([png_bytes(i, 1600) for i in images], purpose=purpose, agent=agent)
    except Exception:  # noqa: BLE001
        return None
    return r.text if r is not None and r.ok else None


# ── 本机识别用量计费（hosted 才扣·私有化恒 0）──────────────────────────────
class Metered:
    """`async with Metered(eid) as m:` 圈住一次识别——退出时把本机识别张数按「资料识别」扣分（compute_billing）。"""

    def __init__(self, eid: int | None) -> None:
        self.eid = eid
        self._cm: Any = None
        self.usage: dict[str, float] = {"images": 0, "audio_s": 0.0}

    async def __aenter__(self) -> Metered:
        from poc_pharma.shared import kb_vision
        self._cm = kb_vision.meter()
        self.usage = self._cm.__enter__()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._cm is not None:
            self._cm.__exit__(None, None, None)
        imgs = int(self.usage.get("images") or 0)
        mins = float(self.usage.get("audio_s") or 0.0) / 60.0
        if self.eid is None or (imgs <= 0 and mins <= 0):
            return
        try:
            from poc_pharma.shared import compute_billing
            await compute_billing.charge_kb_ai(int(self.eid), images=imgs, audio_minutes=mins)
        except Exception as e:  # noqa: BLE001 计费失败不影响结果（hosted 才有这一步）
            print(f"[doc-vision] 识别用量计费失败: {type(e).__name__}")


async def billing_ok(eid: int | None) -> bool:
    """服务端在我们这里的企业：积分够才开始识别（私有化恒 True）。"""
    try:
        from poc_pharma.shared import compute_billing
        return await compute_billing.allowed(eid)
    except Exception:  # noqa: BLE001
        return True


async def to_thread(fn: Any, *a: Any, **kw: Any) -> Any:
    return await asyncio.to_thread(fn, *a, **kw)
