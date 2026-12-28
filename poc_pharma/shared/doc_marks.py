"""印章和签字检测：合同有没有盖章、签字——**只看有没有，不判真假**。

每一页两路一起看（本机·一个字节都不出客户机）：
- 印章：**像素颜色检测**（红 / 蓝色连成片、大小像章、长宽比接近 1、不是一行红字）——确定性、不用模型、马上能用；
  再加本机看图模型的判断（kbvision `/v1/marks`）。任一路说有 = 有（像素检测只说「疑似印章」：红色 logo 也可能被算进去）。
- 签字：只能靠看图模型（手写签名和打印的名字要看懂才分得开）；看图模型不在 → 签字一栏如实写「没检查」，不猜。
云端看图在这里不用（合同通常涉密·判断有没有章不值得把整页发出去）。结果给 AI 同事 / 用户看，绝不说「章是真的」。
"""
from __future__ import annotations

from typing import Any

MAX_PAGES = 30
VERDICT_ZH = {"yes": "有", "no": "没看到", "unsure": "看不清", "": "没检查"}


def seal_boxes(img: Any) -> list[dict[str, Any]]:
    """红 / 蓝色印章候选框（原图坐标）。按 4 像素方块连片；大小在页面短边 3%~35%、长宽比 0.6~1.7、填充率 6%~80%。"""
    import numpy as np
    from PIL import Image
    w0, h0 = img.size
    scale = min(1.0, 800 / max(w0, h0))
    im = img.convert("RGB")
    if scale < 1.0:
        im = im.resize((max(1, int(w0 * scale)), max(1, int(h0 * scale))), Image.BILINEAR)
    a = np.asarray(im, dtype=np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    masks = {"red": (r > 110) & (r - g > 50) & (r - b > 40), "blue": (b > 100) & (b - r > 50) & (b - g > 20)}
    h, w = r.shape
    t = 4
    gh, gw = h // t, w // t
    short = min(w, h)
    out: list[dict[str, Any]] = []
    for color, m in masks.items():
        if m.mean() < 0.0005:
            continue
        grid = m[: gh * t, : gw * t].reshape(gh, t, gw, t).mean(axis=(1, 3)) > 0.08
        seen = np.zeros_like(grid)
        for j in range(gh):
            for i in range(gw):
                if not grid[j, i] or seen[j, i]:
                    continue
                stack, pts = [(j, i)], []
                seen[j, i] = True
                while stack:
                    y, x = stack.pop()
                    pts.append((y, x))
                    for dy in (-1, 0, 1):
                        for dx in (-1, 0, 1):
                            yy, xx = y + dy, x + dx
                            if 0 <= yy < gh and 0 <= xx < gw and grid[yy, xx] and not seen[yy, xx]:
                                seen[yy, xx] = True
                                stack.append((yy, xx))
                y0, y1 = min(p[0] for p in pts) * t, (max(p[0] for p in pts) + 1) * t
                x0, x1 = min(p[1] for p in pts) * t, (max(p[1] for p in pts) + 1) * t
                bw, bh = x1 - x0, y1 - y0
                if not (0.03 * short <= max(bw, bh) <= 0.35 * short) or not (0.6 <= bw / max(1, bh) <= 1.7):
                    continue
                fill = float(m[y0:y1, x0:x1].mean())
                if not (0.06 <= fill <= 0.8):
                    continue
                out.append({"color": color, "box": (int(x0 / scale), int(y0 / scale), int(x1 / scale), int(y1 / scale)),
                            "shape": "round" if 0.85 <= bw / max(1, bh) <= 1.18 else "oval"})
    return out


async def check(name: str, raw: bytes, *, eid: int | None) -> dict[str, Any]:
    """→ {ok, pages:[{no, seal(yes/no/unsure), seal_count, seal_by, signature(yes/no/unsure/""), signature_where, seal_where}],
    summary, notes} 或 {ok: False, message}。"""
    from poc_pharma.shared import doc_vision as dv
    imgs, total = await dv.to_thread(dv.page_images, name, raw, MAX_PAGES)
    if not imgs:
        return {"ok": False, "message": "这份文件打不开（不是图片或 PDF，或者已经损坏），换一份清楚的照片或扫描件再试。"}
    if not await dv.billing_ok(eid):
        return {"ok": False, "message": "本企业积分不足，暂时没法识别，请联系管理员充值后再试。"}
    local = await dv.local_ready(eid)
    notes: list[str] = []
    if total > len(imgs):
        notes.append(f"文件共 {total} 页，只检查了前 {len(imgs)} 页。")
    if not local:
        notes.append("本机看图模型这会儿不可用：印章只用颜色检测，签字没检查。")
    pages: list[dict[str, Any]] = []
    async with dv.Metered(eid):
        for no, img in enumerate(imgs, 1):
            boxes = await dv.to_thread(seal_boxes, img)
            v: dict[str, Any] = {}
            if local:
                v = await dv.kbv_post("/v1/marks", {"image_b64": dv.b64png(img)}, count_images=1) or {}
            model_seal = str(v.get("has_seal") or "")
            seal = "yes" if boxes or model_seal == "yes" else (model_seal or ("no" if not local else "unsure"))
            by = "颜色检测和看图" if boxes and model_seal == "yes" else "颜色检测" if boxes else "看图" if model_seal == "yes" else ""
            pages.append({"no": no, "seal": seal, "seal_count": len(boxes), "seal_by": by,
                          "signature": str(v.get("has_signature") or ""),
                          "signature_where": str(v.get("signature_where") or ""), "seal_where": str(v.get("seal_where") or "")})
    return {"ok": True, "pages": pages, "summary": summarize(pages), "notes": notes}


def summarize(pages: list[dict[str, Any]]) -> str:
    def _pages(key: str, val: str) -> list[int]:
        return [p["no"] for p in pages if p.get(key) == val]
    lines = []
    seals = _pages("seal", "yes")
    lines.append(f"盖章：第 {'、'.join(map(str, seals))} 页有" if seals else "盖章：每一页都没看到章")
    unsure = _pages("seal", "unsure")
    if unsure:
        lines.append(f"（第 {'、'.join(map(str, unsure))} 页看不清有没有章）")
    if all(not p.get("signature") for p in pages):
        lines.append("签字：没检查（本机看图模型不可用）")
    else:
        sig = _pages("signature", "yes")
        lines.append(f"签字：第 {'、'.join(map(str, sig))} 页有" if sig else "签字：每一页都没看到手写签字")
        su = _pages("signature", "unsure")
        if su:
            lines.append(f"（第 {'、'.join(map(str, su))} 页看不清有没有签字）")
    lines.append("只判断有没有，不判断真假。")
    return "\n".join(lines)
