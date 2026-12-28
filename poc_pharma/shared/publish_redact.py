"""对外发布前自动打码：人脸、车牌、照片里露出的手机号和证件号。

接在内容中心「提交发布审批」那一步、发布安全闸之前（publish_approval.submit 调 prepare_draft）：
- 图文稿里的每张图片：本机找（redact_detect）→ 有就打马赛克，从像素重建另存一张（image_privacy·不带任何元数据），
  草稿里换成打码后的那张（原图不再被草稿引用、不会被发出去）——**老板在预览里看到、确认的就是打码后的版本**，
  内容指纹跟着变（之前的确认作废），之后的自动发布 / 素材包用的都是这一张。
- 同一张图（按内容指纹）查过就不再查；打码后的图再提交不会重复打码。
- **去不掉就拒发、如实说**：图片读不出来 / 打码后存不下 → 不许提交（ContentError·写明哪一张、为什么）。
- 文字认字引擎不在 / 人脸或车牌检测模型没上架 → 这一类「没检查」如实写进发布检查的提醒（老板预览里看得到）；
  `PUBLISH_REDACT_STRICT=1` 时改成直接不许提交（要不要默认从严 = 待定）。
- 草稿正文 / 标题 / 话题里本来就公开写出的号码（比如店里的联系电话）在图里不打码——作者明说要公开的。
- 视频画面不做逐帧打码（要重出片）：提交时写一条提醒请人工确认。

开关 `FF_PUBLISH_REDACT`（企业级·出厂开）；人脸打码另有 env `PUBLISH_REDACT_FACES=0` 可整体关（营销照片里本来就要露脸
时）。不碰任何价格判定；只会让发出去的东西更少。
"""
from __future__ import annotations

import hashlib
import io
import os
from typing import Any

FLAG = "FF_PUBLISH_REDACT"
KIND_ZH = {"face": "人脸", "plate": "车牌", "phone": "手机号", "id_card": "证件号"}

RULE_REDACTED = "redacted"
RULE_UNVERIFIED = "redact_unverified"
RULE_VIDEO = "redact_video"
LABELS = {RULE_REDACTED: "已自动打码", RULE_UNVERIFIED: "有一类没能自动检查", RULE_VIDEO: "视频画面没有自动打码"}
TEXT_VIDEO = "视频画面里的人脸、车牌、手机号、证件号没有自动打码（要重新出片），发布前请人工看一遍。"
TEXT_NO_OCR = "这台服务器的认字引擎不可用，没能检查图片里露出的手机号和证件号，发布前请人工看一遍。"
TEXT_NO_FACE = "本机还没装人脸检测，没能自动给人脸打码，发布前请人工看一遍。"
TEXT_NO_PLATE = "本机还没装车牌检测模型，只认得出图片里清楚的车牌号文字，发布前请人工看一遍。"
TEXT_REDACTED = ("图片里自动打了码（人脸 {face} 处、车牌 {plate} 处、手机号 {phone} 处、证件号 {id_card} 处），"
                 "老板预览里看到的就是打码后的版本。")
ERR_DECODE = "第 {n} 张图片读不出来，没法检查要不要打码，所以不能提交。请换一张清楚的图片再试。"
ERR_SAVE = "第 {n} 张图片需要打码，但打码后的图片没能保存，所以不能提交。请稍后再试或换一张。"
ERR_STRICT = "按公司设置，图片必须先自动检查人脸和车牌才能发布，这台服务器还没装好检测，所以暂时不能提交带图片的内容。"


def enabled(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return False


def strict() -> bool:
    return (os.getenv("PUBLISH_REDACT_STRICT", "0") or "0").strip() == "1"


def faces_on() -> bool:
    return (os.getenv("PUBLISH_REDACT_FACES", "1") or "1").strip() != "0"


def available() -> dict[str, bool]:
    """这台机器现在能查哪几类（认字引擎 / 人脸模型 / 车牌模型）。查过的图只在多装上了新检测时才重查。"""
    from poc_pharma.shared import redact_detect as rd
    try:
        from poc_pharma.shared import ocr
        text = bool(ocr.tesseract_available())
    except Exception:  # noqa: BLE001
        text = False
    ms = rd.models_status()
    return {"text": text, "face": (not faces_on()) or ms["face"], "plate": ms["plate"]}


def pixelate(img: Any, box: tuple[int, int, int, int], *, pad: int = 6) -> None:
    """原地把一块打成粗马赛克（块边长 ≥ 框短边的 1/5·至少 8 像素·先缩到极小再放大＝不可逆）。"""
    from PIL import Image
    x0, y0, x1, y1 = box
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
    w, h = x1 - x0, y1 - y0
    if w <= 1 or h <= 1:
        return
    block = max(8, min(w, h) // 5)
    region = img.crop((x0, y0, x1, y1))
    small = region.resize((max(1, w // block), max(1, h // block)), Image.BILINEAR)
    img.paste(small.resize((w, h), Image.NEAREST), (x0, y0))


def scan(img: Any, *, keep: set[str] | None = None) -> dict[str, Any]:
    """一张图 → {hits: [Hit], checked: {text, face, plate}}。checked 里 False = 这一类没检查（引擎 / 模型不在）。"""
    from poc_pharma.shared import redact_detect as rd
    hits: list[Any] = []
    checked = {"text": False, "face": False, "plate": False}
    words = rd.ocr_words(img)
    if words is not None:
        checked["text"] = True
        hits += rd.text_hits(words, keep=keep)
    if faces_on():
        faces = rd.detect_faces(img)
        if faces is not None:
            checked["face"] = True
            hits += faces
    else:
        checked["face"] = True          # 运维按 env 整体关了人脸打码 = 有意不查（不再提醒）
    plates = rd.detect_plates(img)
    if plates is not None:
        checked["plate"] = True
        hits += plates
    return {"hits": hits, "checked": checked}


def redact_bytes(name: str, raw: bytes, *, keep: set[str] | None = None) -> dict[str, Any]:
    """图片字节 → {found: {类别: 数量}, checked, data(打码后·没命中为 b""), ext}。读不出来抛 ValueError。"""
    from PIL import Image

    from poc_pharma.shared import image_privacy as ip
    from poc_pharma.shared import media_reader
    src = media_reader.open_image(name, raw)          # 打不开抛 ValueError
    if int(getattr(src, "n_frames", 1) or 1) > 1:
        src.seek(0)
    fmt = str(getattr(src, "format", "") or "").upper()
    rgb = ip.rebuild(src, flatten=True) if src.mode not in ("RGB",) else src.copy()
    if rgb.mode != "RGB":
        rgb = rgb.convert("RGB")
    res = scan(rgb, keep=keep)
    found: dict[str, int] = {}
    for h in res["hits"]:
        found[h.kind] = found.get(h.kind, 0) + 1
    if not found:
        return {"found": {}, "checked": res["checked"], "data": b"", "ext": ""}
    for h in res["hits"]:
        pixelate(rgb, h.box)
    buf = io.BytesIO()
    if fmt == "PNG":
        ip.save_png(rgb, buf)
        ext = "png"
    else:
        ip.save_jpeg(rgb, buf, quality=ip.Q_PUBLISH)
        ext = "jpg"
    del Image
    return {"found": found, "checked": res["checked"], "data": buf.getvalue(), "ext": ext}


def keep_numbers(draft: dict[str, Any]) -> set[str]:
    """草稿公开文字里写出的号码（作者明说要公开的·图里同号不打码）。"""
    import re
    text = " ".join([str(draft.get("title") or ""), str(draft.get("body") or ""), " ".join(draft.get("hashtags") or [])])
    return {m.group(0) for m in re.finditer(r"\+?\d[\d\s\-]{6,}\d", text)}


async def prepare_draft(eid: Any, draft: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """提交审批前：图文稿图片逐张检查并打码（换成打码后的图）→ (最新草稿, 给发布检查报告的提醒)。
    去不掉（读不出 / 存不下 / 从严模式下没装检测）→ ContentError（调用方原样回给界面）。开关关着 → 原样返回。"""
    from poc_pharma.shared import content_store as cs
    if not enabled(eid):
        return draft, []
    warns: list[dict[str, str]] = []
    if draft.get("kind") == "video":
        warns.append({"rule": RULE_VIDEO, "label": LABELS[RULE_VIDEO], "detail": TEXT_VIDEO})
        return draft, warns
    eid_i, did = int(draft["eid"]), int(draft["id"])
    keep = keep_numbers(draft)
    plan: dict[str, dict[str, Any]] = {}     # 原文件名 → 新条目（只放需要改的）
    found_all: dict[str, int] = {}
    unchecked: set[str] = set()
    import asyncio
    avail = available()
    n = 0
    for m in draft.get("media") or []:
        if not isinstance(m, dict) or m.get("kind") != "image":
            continue
        n += 1
        sha = str(m.get("sha256") or "")
        mark = m.get("redact") if isinstance(m.get("redact"), dict) else {}
        done = mark.get("checked") or {}
        if sha and mark.get("sha") == sha and all(done.get(k) for k, v in avail.items() if v):
            unchecked |= {k for k in avail if not done.get(k)}
            continue                                       # 这张查过、之后也没装上新的检测：不再重查
        p = cs.safe_file(eid_i, did, str(m.get("name") or ""), draft)
        if p is None:
            raise cs.ContentError(ERR_DECODE.format(n=n))
        try:
            r = await asyncio.to_thread(redact_bytes, str(m.get("label") or p.name), p.read_bytes(), keep=keep)
        except Exception:  # noqa: BLE001
            raise cs.ContentError(ERR_DECODE.format(n=n)) from None
        for k, v in r["checked"].items():
            if not v:
                unchecked.add(k)
        if strict() and not (r["checked"]["face"] and r["checked"]["plate"]):
            raise cs.ContentError(ERR_STRICT)
        if not r["found"]:
            plan[str(m.get("name"))] = {**m, "redact": {"sha": sha, "checked": r["checked"], "found": {}}}
            continue
        data = r["data"]
        new_sha = hashlib.sha256(data).hexdigest()
        new_name = f"rd_{new_sha[:12]}.{r['ext']}"
        try:
            dest = cs.media_dir(eid_i, did) / new_name
            await asyncio.to_thread(dest.write_bytes, data)
        except Exception:  # noqa: BLE001
            raise cs.ContentError(ERR_SAVE.format(n=n)) from None
        for k, v in r["found"].items():
            found_all[k] = found_all.get(k, 0) + v
        new = {k: v for k, v in m.items() if k not in ("original", "source", "transcode")}
        new.update(name=new_name, rel_path=cs.rel_path(eid_i, did, new_name), sha256=new_sha, size=len(data),
                   mime="image/png" if r["ext"] == "png" else "image/jpeg",
                   redact={"sha": new_sha, "from_sha": sha, "checked": r["checked"], "found": r["found"]})
        plan[str(m.get("name"))] = new
    if plan:
        async def _edit(d: dict[str, Any]) -> tuple[list[dict[str, Any]], None]:
            out = []
            for m in d.get("media") or []:
                key = str(m.get("name")) if isinstance(m, dict) else ""
                out.append(plan.get(key, m) if isinstance(m, dict) else m)
            return out, None
        changed = any(v.get("name") != k for k, v in plan.items())
        _before, draft = await cs.edit_media(eid_i, did, _edit, as_edit=changed)
    if found_all:
        warns.append({"rule": RULE_REDACTED, "label": LABELS[RULE_REDACTED],
                      "detail": TEXT_REDACTED.format(**{k: found_all.get(k, 0) for k in KIND_ZH})})
        _audit(eid_i, did, found_all)
    for k, text in (("text", TEXT_NO_OCR), ("face", TEXT_NO_FACE), ("plate", TEXT_NO_PLATE)):
        if k in unchecked:
            warns.append({"rule": RULE_UNVERIFIED, "label": LABELS[RULE_UNVERIFIED], "detail": text})
    return draft, warns


def _audit(eid: int, did: int, found: dict[str, int]) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("publish_redacted", eid=eid, draft=did, **{f"n_{k}": v for k, v in found.items()})
    except Exception:  # noqa: BLE001
        pass
