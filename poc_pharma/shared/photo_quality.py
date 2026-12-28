"""上传时提醒重拍：照片模糊、太暗、反光、拍歪——本机像素统计，不用模型、不调任何服务、毫秒级。

接在三个地方：对话中枢上传图片（提醒交给 AI 同事、由他在回复里转告）、单据识别（识别结果上方直接提示）、表格还原（「说
明」页 + 回给同事）。只提醒、不拦：照片能用就照样识别——认不准的字另有标黄。

判定（阈值按 1600 像素长边归一·偏保守：宁可少提醒，别动不动就叫人重拍）：
- 模糊：灰度图拉普拉斯方差小（边缘糊成一片）；
- 太暗：平均亮度很低、或六成以上像素都很暗；
- 反光：有一大块连成片的「过曝白」（≥250）且它不是白纸底（白纸底四周一圈也亮，反光是局部一块）；
- 拍歪：文字行 / 表格线的主方向偏离水平超过 8 度（按横向边缘的投影找最清楚的角度）。**只对真照片判「太暗 / 模糊」**：
PNG、文件名像截图、没有相机信息（EXIF 里没有厂商 / 型号）的图不判这两项——深色模式的截图原来会被判「太暗」，让同事叫人
重拍一张截图。反光 / 拍歪照旧判。
"""
from __future__ import annotations

import io
import os
import re
from typing import Any

FLAG = "FF_PHOTO_HINT"
BLUR_VAR = 60.0          # 拉普拉斯方差低于此 = 模糊
DARK_MEAN = 60.0
DARK_SHARE = 0.6
GLARE_SHARE = 0.04       # 过曝白连片面积占比
SKEW_DEG = 8.0

TIPS = {
    "blur": "有点模糊（字可能认不清）",
    "dark": "太暗了",
    "glare": "有反光（一块发白的地方可能盖住了字）",
    "skew": "拍歪了",
}
ADVICE = "建议重拍：正对着拍、拿稳手机、光线充足、避开灯光直射。"


def enabled(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return False


def _gray(img: Any, side: int = 1000) -> Any:
    import numpy as np
    from PIL import Image
    g = img.convert("L")
    if max(g.size) > side:
        g = g.copy()
        g.thumbnail((side, side), Image.BILINEAR)
    return np.asarray(g, dtype=np.float32)


def blur_score(g: Any) -> float:
    import numpy as np
    lap = (-4 * g[1:-1, 1:-1] + g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:])
    return float(np.var(lap))


def glare_share(g: Any) -> float:
    """局部过曝白块面积占比（连片 ≥ 整图 0.5% 的才算；四周边框一圈也很亮的当白纸底，不算反光）。"""
    import numpy as np
    hot = g >= 250
    h, w = hot.shape
    border = np.concatenate([hot[: h // 20].ravel(), hot[-h // 20:].ravel(), hot[:, : w // 20].ravel(), hot[:, -w // 20:].ravel()])
    if border.size and border.mean() > 0.6:
        return 0.0
    if hot.mean() < 0.005:
        return 0.0
    # 粗连片：按 16 像素方块看「大半是过曝白」的方块
    bh, bw = max(1, h // 16), max(1, w // 16)
    blocks = hot[: bh * 16, : bw * 16].reshape(16, bh, 16, bw).mean(axis=(1, 3))
    return float((blocks > 0.7).mean())


def skew_degrees(g: Any) -> float:
    """主方向偏离水平几度（找不到明显的文字行 / 线 → 0）。"""
    import numpy as np
    from PIL import Image
    small = Image.fromarray(g.astype("uint8"))
    if max(small.size) > 600:
        small.thumbnail((600, 600), Image.BILINEAR)
    a = np.asarray(small, dtype=np.float32)
    dark = (a < a.mean() - 25).astype(np.uint8)
    if dark.mean() < 0.01 or dark.mean() > 0.6:
        return 0.0
    base = Image.fromarray(dark * 255)
    best, best_angle, scores = -1.0, 0.0, {}
    for deg in range(-20, 21, 2):
        r = np.asarray(base.rotate(deg, resample=Image.NEAREST, expand=False), dtype=np.float32) / 255.0
        prof = r.sum(axis=1)
        s = float(np.var(prof))
        scores[deg] = s
        if s > best:
            best, best_angle = s, float(deg)
    if scores.get(0, 0.0) <= 0 or best < scores[0] * 1.25:
        return 0.0                                  # 转了也没明显更整齐 = 没歪（或没有文字行）
    return abs(best_angle)


_SHOT_NAME = re.compile(r"screen\s*_?shot|screenshot|截图|截屏|屏幕快照|屏幕截图|snipaste", re.I)
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def is_photo(name: str, img: Any, head: bytes = b"") -> bool:
    """是不是相机 / 手机拍的照片：PNG（扩展名或文件头）/ 文件名像截图 / EXIF 里没有相机厂商与型号 → 不是。"""
    n = str(name or "")
    if _SHOT_NAME.search(n):
        return False
    if os.path.splitext(n)[1].lower() == ".png" or head[:8] == _PNG_MAGIC \
            or str(getattr(img, "format", "") or "").upper() == "PNG":
        return False
    try:
        exif = img.getexif()
        return bool(str(exif.get(271) or "").strip() or str(exif.get(272) or "").strip())
    except Exception:  # noqa: BLE001
        return False


def check(img: Any, *, photo: bool = True) -> list[str]:
    """一张图 → 问题清单（blur / dark / glare / skew）。空 = 没问题。photo=False（截图 / 无相机信息）→ 不判太暗与模糊。"""
    try:
        g = _gray(img)
    except Exception:  # noqa: BLE001
        return []
    if g.size < 64 * 64:
        return []
    out: list[str] = []
    mean = float(g.mean())
    if not photo:
        pass
    elif mean < DARK_MEAN or float((g < 50).mean()) > DARK_SHARE:
        out.append("dark")
    elif blur_score(g) < BLUR_VAR:
        out.append("blur")
    if glare_share(g) >= GLARE_SHARE:
        out.append("glare")
    try:
        if skew_degrees(g) > SKEW_DEG:
            out.append("skew")
    except Exception:  # noqa: BLE001
        pass
    return out


def check_bytes(name: str, raw: bytes) -> list[str]:
    try:
        from poc_pharma.shared import media_reader
        img = media_reader.open_image(name, raw)
        if int(getattr(img, "n_frames", 1) or 1) > 1:
            return []                               # 动图不提醒
    except Exception:  # noqa: BLE001
        try:
            from PIL import Image
            img = Image.open(io.BytesIO(raw))
        except Exception:  # noqa: BLE001
            return []
    return check(img, photo=is_photo(name, img, raw[:16]))


# 界面直接显示的提醒（一类问题一句·整句进三语词典；多页时「第 N 页照片…」走句型）
SENTENCES = {
    "blur": "{w}有点模糊，字可能认不清，建议拿稳手机重拍。",
    "dark": "{w}太暗了，建议到光线充足的地方重拍。",
    "glare": "{w}有反光，发白的地方可能盖住了字，建议避开灯光直射重拍。",
    "skew": "{w}拍歪了，建议正对着重拍。",
}


def sentences(problems: list[str], page: int | None = None) -> list[str]:
    w = "这张照片" if page is None else f"第 {page} 页照片"
    return [SENTENCES[p].format(w=w) for p in problems if p in SENTENCES]


def hint(problems: list[str], which: str = "这张照片") -> str:
    """人话提醒（空问题 → 空串）。"""
    if not problems:
        return ""
    return f"{which}" + "、".join(TIPS[p] for p in problems if p in TIPS) + "。" + ADVICE


def notes_for_blocks(blocks: list[dict[str, Any]], limit: int = 8) -> list[str]:
    """对话中枢上传的图片块（base64）→ 给 AI 同事的诚实提示（他会在回复里转告用户要不要重拍）。永不抛。"""
    import base64
    out: list[str] = []
    n = 0
    for b in blocks or []:
        if not isinstance(b, dict) or b.get("type") != "image":
            continue
        n += 1
        if n > limit:
            break
        try:
            src = b.get("source") or {}
            raw = base64.b64decode(str(src.get("data") or ""), validate=False)
            ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(
                str(src.get("media_type") or "").lower(), "")
            probs = check_bytes("image" + ext, raw) if raw else []
        except Exception:  # noqa: BLE001
            probs = []
        if probs:
            out.append(f"（拍照提醒：第 {n} 张图片" + "、".join(TIPS[p] for p in probs) +
                       "。回答时先如实告诉用户这张照片的问题，并建议重拍：正对着拍、拿稳、光线充足、避开灯光直射。）")
    return out
