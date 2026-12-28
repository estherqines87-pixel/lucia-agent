"""手写识别：手写单据、白板照片。

- **手写单据**（发票 / 送货单等手填的）走单据拆字段（doc_fields·handwriting=True：所有字段先标黄让人核对）；
- **手写笔记 / 白板照片**走这里：先把白板照片「拉平」（大范围模糊估出背景亮度再除掉——阴影、灯光不均、白板反光的灰底变白，
  笔迹变清楚），再两路本机识别：看图模型逐行抄（kbvision `/v1/handwriting`·它自己标哪行没把握）+ 文档模型整页认字；
  两路对不上的行、模型自己没把握的行、有「□」认不出字的行一律标「【待核对】」——手写最容易错字，宁可多标。
本机不在 → 老板开了「资料云端看图」且非机密才交云端；都没有 → 如实说。结果是外来内容：调用方过注入防护。
"""
from __future__ import annotations

import difflib
import re
from typing import Any

UNSURE_MARK = "【待核对】"
MAX_PAGES = 5


def flatten_whiteboard(img: Any) -> Any:
    """白板 / 纸张照片拉平：灰度 ÷ 大半径模糊背景 → 拉伸对比度。彩色笔迹保留为灰度深浅（认字够用）。"""
    import numpy as np
    from PIL import Image, ImageFilter, ImageOps
    g = img.convert("L")
    radius = max(15, min(g.size) // 25)
    bg = g.filter(ImageFilter.GaussianBlur(radius))
    a = np.asarray(g, dtype=np.float32)
    b = np.maximum(np.asarray(bg, dtype=np.float32), 1.0)
    flat = np.clip(a / b * 235.0, 0, 255).astype("uint8")
    return ImageOps.autocontrast(Image.fromarray(flat), cutoff=1).convert("RGB")


def _norm(s: str) -> str:
    return re.sub(r"[\s，,。.：:；;、!！?？()（）\-—]", "", s or "")


def merge(lines: list[dict[str, Any]], ocr_text: str) -> list[dict[str, Any]]:
    """看图模型的行 + 整页认字 → 每行 {text, unsure, why}。原文为空（认字没跑）时只按模型自己的标记和□。"""
    ocr = _norm(ocr_text)
    out: list[dict[str, Any]] = []
    for ln in lines:
        text = str(ln.get("text") or "").strip()
        if not text:
            continue
        why = []
        if ln.get("unsure"):
            why.append("识别时就没把握")
        if "□" in text:
            why.append("有认不出的字")
        n = _norm(text)
        if ocr and len(n) >= 2 and n not in ocr:
            sm = difflib.SequenceMatcher(None, n, ocr, autojunk=False)
            if sum(b.size for b in sm.get_matching_blocks()) / len(n) < 0.7:
                why.append("和整页认字对不上")
        out.append({"text": text, "unsure": bool(why), "why": "；".join(why)})
    return out


def render(lines: list[dict[str, Any]]) -> str:
    return "\n".join((UNSURE_MARK if x["unsure"] else "") + x["text"] for x in lines)


async def read(name: str, raw: bytes, *, eid: int | None, sensitivity: str = "") -> dict[str, Any]:
    """→ {ok, text(带【待核对】标记), lines, unsure, engine, notes} 或 {ok: False, message}。"""
    from poc_pharma.shared import doc_vision as dv
    imgs, total = await dv.to_thread(dv.page_images, name, raw, MAX_PAGES)
    if not imgs:
        return {"ok": False, "message": "这份文件打不开（不是图片或 PDF，或者已经损坏），换一份清楚的照片或扫描件再试。"}
    if not await dv.billing_ok(eid):
        return {"ok": False, "message": "本企业积分不足，暂时没法识别，请联系管理员充值后再试。"}
    local = await dv.local_ready(eid)
    cloud = await dv.cloud_allowed(eid, "", sensitivity)
    if not local and not cloud:
        return {"ok": False, "message": ("这台服务器上的本机识别服务没装好或没开，「资料云端看图」也没开，这次没法识别手写。"
                                         "可以请管理员检查本机识别服务，或由老板打开「资料云端看图」（机密资料不会上云）。")}
    from poc_pharma.shared.doc_fields import retake_notes
    notes = await retake_notes(imgs, eid, name)
    if total > len(imgs):
        notes.append(f"文件共 {total} 页，只读了前 {len(imgs)} 页。")
    flats = [await dv.to_thread(flatten_whiteboard, i) for i in imgs]
    all_lines: list[dict[str, Any]] = []
    engine = ""
    ocrs: list[str] = []
    async with dv.Metered(eid):
        if local:
            ocrs = [await dv.local_task(f, "ocr") or "" for f in flats]
            for f, o in zip(flats, ocrs, strict=True):
                d = await dv.kbv_post("/v1/handwriting", {"image_b64": dv.b64png(f)}, count_images=1)
                if d and d.get("ok"):
                    all_lines += merge(list(d.get("lines") or []), o)
                elif o.strip():                   # 看图模型没成功：退回整页认字，整页都标待核对
                    all_lines += [{"text": t, "unsure": True, "why": "只有整页认字结果"} for t in o.splitlines() if t.strip()]
            engine = "local" if all_lines else ""
        # 退云前用整页认字结果再判机密（本机没认出字 → 本机 tesseract 先认；判不了不上云）
        if not all_lines and cloud and await dv.cloud_ok(eid, flats, ocr_text="\n".join(ocrs), sensitivity=sensitivity):
            text = await dv.cloud_read(flats, "general", "kb_vision")
            if text:
                all_lines = [{"text": t, "unsure": True, "why": "云端看图·手写请核对"} for t in text.splitlines() if t.strip()]
                engine = "cloud"
    if not all_lines:
        return {"ok": False, "message": "这张照片没认出字来，请离近一点、正对着拍清楚再试。", "notes": notes}
    out = render(all_lines)
    try:
        from poc_pharma.shared import rx_scrub
        out = await rx_scrub.scrub_text(out)
    except Exception:  # noqa: BLE001
        pass
    # （xa）：原来只过 rx_scrub（只认产品名、只抹「品名 + 价格同现」、名单读不到原样放）——白板上一行写品名、下一行写「128
    # 一盒」照出。现在认出的整份字 + 文件名用宽名单判一次（读不到 = 命中）→ 价格写法与裸数字都抹（规格 / 编号保留），逐行结
    # 果同样抹；调用方据 rx 给同事的结果带受管制标记。
    from poc_pharma.shared import compute_guard
    names = await compute_guard.restricted_names()
    rx = compute_guard.rx_hit([out, name, *(x["text"] for x in all_lines)], names)
    if rx:
        out = compute_guard.mask_price(out, names)
        all_lines = [{**x, "text": compute_guard.mask_price(x["text"], names)} for x in all_lines]
    return {"ok": True, "text": out, "lines": all_lines, "unsure": sum(x["unsure"] for x in all_lines),
            "engine": engine, "notes": notes, "rx": rx}
