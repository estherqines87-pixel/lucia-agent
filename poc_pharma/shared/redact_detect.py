"""对外发布前打码要找的东西：照片里露出的手机号 / 证件号、车牌、人脸。

全部在本机跑、不调任何外部服务：
- **手机号 / 证件号 / 车牌号文字**：本机 tesseract 认字带每个词的位置（`image_to_data`），按行拼起来用正则找
  中国大陆手机号、马来西亚手机号、中国居民身份证（带校验位）、马来西亚身份证（YYMMDD-PB-####）、中国车牌号，
  命中的词合成一个框。认字引擎不在 → 如实报「没检查文字」，调用方决定提醒还是拒发。
- **人脸 / 车牌（模型）**：onnxruntime + 签名清单下载的小模型（交付方案 B·权重不进镜像）。模型不在 → 如实报「没检查」，
  不假装检查过。适配器只认登记过的输出格式（见 FACE_MODEL / PLATE_MODEL），上架时须用真实样张验收（vision_eval redact 集）。

只找位置、不改图；打码在 publish_redact。不碰任何价格逻辑。
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from typing import Any

# 候选模型（等 上架进 kbv_models 签名清单后自动生效·没上架 = 这一类检测「没做」并如实提示）
FACE_MODEL = os.getenv("REDACT_FACE_MODEL", "redact/face_detection_yunet_2023mar.onnx")   # OpenCV Zoo YuNet·MIT
PLATE_MODEL = os.getenv("REDACT_PLATE_MODEL", "redact/license_plate_end2end.onnx")         # 待选型（见交接）
FACE_MIN_SCORE = float(os.getenv("REDACT_FACE_MIN_SCORE", "0.6"))
PLATE_MIN_SCORE = float(os.getenv("REDACT_PLATE_MIN_SCORE", "0.5"))


@dataclass
class Hit:
    kind: str                       # face / plate / phone / id_card
    box: tuple[int, int, int, int]  # x0, y0, x1, y1（原图像素）
    text: str = ""                  # 文字类命中的原文（只在内存里用，不落盘不进日志）


# ── 1. 文字类 ─────────────────────────────────────────────────────────────────
_CN_MOBILE = re.compile(r"(?<!\d)(?:\+?86)?1[3-9]\d{9}(?!\d)")
_MY_MOBILE = re.compile(r"(?<!\d)(?:\+?60|0)1\d{8,9}(?!\d)")
_CN_ID = re.compile(r"(?<![0-9Xx])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[0-9Xx](?![0-9Xx])")
_MY_IC = re.compile(r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])-?\d{2}-?\d{4}(?!\d)")
_CN_PLATE = re.compile(r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-HJ-NP-Z][A-HJ-NP-Z0-9]{4,5}[A-HJ-NP-Z0-9挂学警港澳]?")
_ID_W = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)


def cn_id_ok(s: str) -> bool:
    t = s.upper()
    if len(t) != 18 or not t[:17].isdigit():
        return False
    return "10X98765432"[sum(int(c) * w for c, w in zip(t[:17], _ID_W, strict=True)) % 11] == t[17]


def digits_of(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def find_sensitive(line: str) -> list[tuple[str, int, int]]:
    """一行文字（已去掉空格横杠的连续串）里的敏感号码 → [(类别, 起, 止)]。"""
    out: list[tuple[str, int, int]] = []
    for m in _CN_ID.finditer(line):
        if cn_id_ok(m.group(0)):
            out.append(("id_card", m.start(), m.end()))
    taken = [(a, b) for _k, a, b in out]

    def _free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in taken)

    for rx, kind in ((_MY_IC, "id_card"), (_CN_MOBILE, "phone"), (_MY_MOBILE, "phone"), (_CN_PLATE, "plate")):
        for m in rx.finditer(line):
            if _free(m.start(), m.end()):
                out.append((kind, m.start(), m.end()))
                taken.append((m.start(), m.end()))
    return out


def ocr_words(img: Any) -> list[dict[str, Any]] | None:
    """本机 tesseract 认字带位置 → [{text, box, line}]；认字引擎不在 → None。"""
    try:
        import pytesseract

        from poc_pharma.shared import ocr
        if not ocr.tesseract_available():
            return None
        d = pytesseract.image_to_data(img, lang=ocr._ocr_lang(), output_type=pytesseract.Output.DICT)
    except Exception:  # noqa: BLE001
        return None
    out: list[dict[str, Any]] = []
    for i, txt in enumerate(d.get("text") or []):
        t = str(txt or "").strip()
        if not t:
            continue
        x, y, w, h = (int(d[k][i]) for k in ("left", "top", "width", "height"))
        line = (int(d["block_num"][i]), int(d["par_num"][i]), int(d["line_num"][i]))
        out.append({"text": t, "box": (x, y, x + w, y + h), "line": line})
    return out


def text_hits(words: list[dict[str, Any]], *, keep: set[str] | None = None) -> list[Hit]:
    """按行拼起来找敏感号码，命中的词合成一个框。keep = 不打码的号码（只比数字：草稿正文里本来就公开写出的联系电话）。"""
    keep_d = {digits_of(k) for k in (keep or set()) if digits_of(k)}
    lines: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
    for w in words:
        lines.setdefault(w["line"], []).append(w)
    hits: list[Hit] = []
    for ws in lines.values():
        ws.sort(key=lambda w: w["box"][0])
        joined, owner = "", []
        for wi, w in enumerate(ws):
            t = re.sub(r"[\s\-–—()（）·.]", "", w["text"])
            joined += t
            owner += [wi] * len(t)
        for kind, a, b in find_sensitive(joined):
            txt = joined[a:b]
            if kind == "phone" and any(k and (k in digits_of(txt) or digits_of(txt) in k) for k in keep_d):
                continue
            idx = sorted(set(owner[a:b]))
            if not idx:
                continue
            xs0, ys0, xs1, ys1 = zip(*(ws[i]["box"] for i in idx), strict=True)
            hits.append(Hit(kind, (min(xs0), min(ys0), max(xs1), max(ys1)), txt))
    return hits


# ── 2. 模型类（onnxruntime·适配器只认登记过的输出格式）──────────────────────────
_SESS: dict[str, Any] = {}


def _session(rel: str) -> Any:
    if rel in _SESS:
        return _SESS[rel]
    from poc_pharma.shared import model_store
    path = model_store.find(rel)
    sess = None
    if path:
        try:
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = max(1, min(4, (os.cpu_count() or 2) // 2))
            sess = ort.InferenceSession(path, sess_options=opts, providers=["CPUExecutionProvider"])
        except Exception as exc:  # noqa: BLE001
            print(f"[redact] 检测模型加载失败: {type(exc).__name__}")
            sess = None
    _SESS[rel] = sess
    return sess


def nms(boxes: list[tuple[float, float, float, float, float]], iou: float = 0.3) -> list[tuple[float, float, float, float, float]]:
    """(x0, y0, x1, y1, 分数) 去重叠。"""
    keep: list[tuple[float, float, float, float, float]] = []
    for b in sorted(boxes, key=lambda x: -x[4]):
        ok = True
        for k in keep:
            ix = max(0.0, min(b[2], k[2]) - max(b[0], k[0]))
            iy = max(0.0, min(b[3], k[3]) - max(b[1], k[1]))
            inter = ix * iy
            union = (b[2] - b[0]) * (b[3] - b[1]) + (k[2] - k[0]) * (k[3] - k[1]) - inter
            if union > 0 and inter / union > iou:
                ok = False
                break
        if ok:
            keep.append(b)
    return keep


def decode_yunet(outputs: dict[str, Any], size: tuple[int, int], min_score: float) -> list[tuple[float, float, float, float, float]]:
    """YuNet（2023mar）输出：cls_/obj_/bbox_{8,16,32} → 框（输入图坐标）。与 OpenCV FaceDetectorYN 后处理同一公式。"""
    import numpy as np
    w, h = size
    out: list[tuple[float, float, float, float, float]] = []
    for s in (8, 16, 32):
        cls = np.asarray(outputs[f"cls_{s}"]).reshape(-1)
        obj = np.asarray(outputs[f"obj_{s}"]).reshape(-1)
        bb = np.asarray(outputs[f"bbox_{s}"]).reshape(-1, 4)
        cols = int(math.ceil(w / s))
        for idx in range(min(len(cls), len(bb))):
            score = math.sqrt(min(1.0, max(0.0, float(cls[idx]))) * min(1.0, max(0.0, float(obj[idx]))))
            if score < min_score:
                continue
            r, c = divmod(idx, cols)
            cx, cy = (c + float(bb[idx][0])) * s, (r + float(bb[idx][1])) * s
            bw, bh = math.exp(float(bb[idx][2])) * s, math.exp(float(bb[idx][3])) * s
            out.append((cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2, score))
    return nms(out)


def decode_end2end(arr: Any, min_score: float) -> list[tuple[float, float, float, float, float]]:
    """带 NMS 的端到端导出：每行 (x0, y0, x1, y1, 分数, 类别) 或 (批次, x0, y0, x1, y1, 类别, 分数)（输入图坐标）。"""
    import numpy as np
    a = np.asarray(arr)
    a = a.reshape(-1, a.shape[-1]) if a.ndim >= 2 else a.reshape(1, -1)
    out: list[tuple[float, float, float, float, float]] = []
    for row in a:
        if len(row) == 6:
            x0, y0, x1, y1, sc = (float(v) for v in row[:5])
        elif len(row) == 7:
            x0, y0, x1, y1, sc = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[6])
        else:
            continue
        if sc >= min_score and x1 > x0 and y1 > y0:
            out.append((x0, y0, x1, y1, sc))
    return nms(out)


def _letterbox(img: Any, side: int) -> tuple[Any, float]:
    from PIL import Image
    scale = side / max(img.size)
    im = img.convert("RGB").resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.BILINEAR)
    canvas = Image.new("RGB", (side, side), (0, 0, 0))
    canvas.paste(im, (0, 0))
    return canvas, scale


def detect_faces(img: Any) -> list[Hit] | None:
    """人脸框；模型没上架 / 跑不了 → None（调用方如实说「没检查人脸」）。"""
    sess = _session(FACE_MODEL)
    if sess is None:
        return None
    try:
        import numpy as np
        side = 640
        canvas, scale = _letterbox(img, side)
        x = np.asarray(canvas, dtype=np.float32)[:, :, ::-1].transpose(2, 0, 1)[None]   # BGR·NCHW
        names = [o.name for o in sess.get_outputs()]
        res = dict(zip(names, sess.run(None, {sess.get_inputs()[0].name: x}), strict=False))
        boxes = decode_yunet(res, (side, side), FACE_MIN_SCORE)
    except Exception as exc:  # noqa: BLE001
        print(f"[redact] 人脸检测失败: {type(exc).__name__}")
        return None
    return [Hit("face", _clip((b[0] / scale, b[1] / scale, b[2] / scale, b[3] / scale), img.size)) for b in boxes]


def detect_plates(img: Any) -> list[Hit] | None:
    """车牌框（模型）；没上架 / 跑不了 → None（文字类里的车牌号正则仍然生效）。"""
    sess = _session(PLATE_MODEL)
    if sess is None:
        return None
    try:
        import numpy as np
        inp = sess.get_inputs()[0]
        side = int(inp.shape[-1]) if isinstance(inp.shape[-1], int) else 640
        canvas, scale = _letterbox(img, side)
        x = (np.asarray(canvas, dtype=np.float32) / 255.0).transpose(2, 0, 1)[None]
        boxes = decode_end2end(sess.run(None, {inp.name: x})[0], PLATE_MIN_SCORE)
    except Exception as exc:  # noqa: BLE001
        print(f"[redact] 车牌检测失败: {type(exc).__name__}")
        return None
    return [Hit("plate", _clip((b[0] / scale, b[1] / scale, b[2] / scale, b[3] / scale), img.size)) for b in boxes]


def _clip(b: tuple[float, float, float, float], size: tuple[int, int]) -> tuple[int, int, int, int]:
    w, h = size
    return (max(0, int(b[0])), max(0, int(b[1])), min(w, int(math.ceil(b[2]))), min(h, int(math.ceil(b[3]))))


def models_status() -> dict[str, bool]:
    from poc_pharma.shared import model_store
    return {"face": bool(model_store.find(FACE_MODEL)), "plate": bool(model_store.find(PLATE_MODEL))}
