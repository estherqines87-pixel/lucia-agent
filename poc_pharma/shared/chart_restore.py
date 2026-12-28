"""图表截图还原数字：柱状图、折线图截图 → 数据表（Excel）。

里还有一句「看着难受，能不能做成 3D」——指什么还没问清、与 「立体感不做」冲突：**本项只做截图还原成数据，任何 3D 样式都不做**。

流程（本机优先）：截图 / PDF 页 → 本机看图模型按结构读（kbvision `/v1/chart-data`·JSON 约束：类型只认柱状 / 折线 / 其它、
横轴类别、每个系列与类别一一对应的数值、图上有没有标数字）+ 文档模型整页认字（交叉核对）：
- 图上标了数字：认字结果里找得到的数值算「对上了」，找不到的标黄「请核对」；
- 图上没标数字（按坐标轴估读）：每个数都标「估读」并在说明里写清——估读的数只能看趋势，别拿去对账；
- 饼图 / 雷达图 / 3D 图等其它类型：如实说「只支持柱状图和折线图」，不硬读。
本机不在 → 老板开了「资料云端看图」且非机密才交云端（同一份要求·只拿 JSON 回来）；都没有 → 如实说。
价格红线：横轴类别 / 系列名含受管制品名、且系列是钱（价格 / 金额 / 销售额…）→ 这些数「【依规不显示】」（compute_guard.guard_chart·只读调用；
名单读不到且有钱类系列 → 整张不出数）。写进 Excel 的字符串一律按文字存（不当公式）。
"""
from __future__ import annotations

import io
import os
import re
from typing import Any

PLACEHOLDER = "【依规不显示】"
MAX_PAGES = 6
MSG_TYPE = "这张图不是柱状图或折线图（饼图、雷达图、3D 图等暂不支持），没有还原数字。"
MSG_NO_ENGINE = ("这台服务器上的本机识别服务没装好或没开，「资料云端看图」也没开，这次没法还原图表数字。"
                 "可以请管理员检查本机识别服务，或由老板打开「资料云端看图」（机密资料不会上云）。")


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def normalize(d: dict[str, Any]) -> dict[str, Any] | None:
    """模型输出 → {type, title, unit, x, series:[{name, values}], labeled, unsure}；不是柱 / 折线 → None。"""
    if not isinstance(d, dict) or d.get("chart_type") not in ("bar", "line"):
        return None
    x = [str(v or "").strip()[:60] for v in (d.get("x_labels") or [])][:120]
    series = []
    # （xa）：原来收 12 个系列、价格红线 guard_chart 只取前 8 个——9~12 个系列时 guard 里 zip(strict) 抛错（接口 500），改成
    # 非 strict 又会让后 4 个系列没过价格红线。现在按 guard_chart 的上限截，多出来的不还原、在说明里写明。
    from poc_pharma.shared.compute_guard import CHART_MAX_SERIES
    raw_series = [s for s in (d.get("series") or []) if isinstance(s, dict)]
    for s in raw_series[:CHART_MAX_SERIES]:
        vals = [_num(v) for v in (s.get("values") or [])][:120]
        if len(vals) < len(x):
            vals += [None] * (len(x) - len(vals))
        series.append({"name": str(s.get("name") or "").strip()[:60], "values": vals[: max(len(x), len(vals))]})
    if not x and series:
        x = [f"第{i + 1}项" for i in range(max(len(s["values"]) for s in series))]
    if not x or not series:
        return None
    return {"type": d["chart_type"], "title": str(d.get("title") or "")[:120], "unit": str(d.get("unit") or "")[:30],
            "x": x, "series": series, "labeled": bool(d.get("labeled")), "unsure": bool(d.get("unsure")),
            **({"series_dropped": len(raw_series) - CHART_MAX_SERIES} if len(raw_series) > CHART_MAX_SERIES else {})}


def _fmt(v: float) -> list[str]:
    s = {f"{v:g}", f"{v:.2f}", f"{v:.1f}", str(int(v)) if float(v).is_integer() else f"{v:g}"}
    return [x.replace(".", "\\.") for x in s]


def cross_check(spec: dict[str, Any], ocr_text: str) -> dict[str, Any]:
    """每个数标状态：ok（认字里找得到）/ check（标了数字但对不上）/ est（图上没标·估读）。"""
    digits = " ".join(re.findall(r"-?\d[\d,]*(?:\.\d+)?", ocr_text or "")).replace(",", "")
    found = set(digits.split())
    vals = [(si, i, v) for si, s in enumerate(spec["series"]) for i, v in enumerate(s["values"]) if v is not None]
    hit = [(si, i) for si, i, v in vals if any(re.fullmatch(p, t) for p in _fmt(v) for t in found)]
    labeled = spec["labeled"] and (len(hit) >= max(1, len(vals) // 2) if vals else False)
    status: dict[tuple[int, int], str] = {}
    for si, i, _v in vals:
        status[(si, i)] = "ok" if (si, i) in hit else ("check" if labeled else "est")
    spec["status"] = status
    spec["estimated"] = not labeled
    return spec


async def restricted_names() -> set[str] | None:
    try:
        from poc_pharma.shared import compute_guard
        return await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001
        return None


def guard(spec: dict[str, Any], names: set[str] | None) -> tuple[dict[str, Any] | None, int]:
    """价格红线：钱类系列里涉及受管制品名的数 → None（显示占位）。名单读不到 + 有钱类系列 → (None, 0) 整张不出数。

    （调用方这半）：判「是不是钱」时把**图表标题和单位**算进去——「各产品单价对比（元）」这种图，系列名常是「2025」「本
    月」，原来只看系列名 + 单位，标题说是价格也不算钱、一个都不藏。另：标题 / 单位 / 这一页整页认字里出现受管制名且系
    列是钱 → 这些系列整条置空（整页认字里的名字只在对不上横轴 / 系列名时才算·调用方兜底·两边重叠无害）。"""
    from poc_pharma.shared import compute_guard
    title, unit = str(spec.get("title") or ""), str(spec.get("unit") or "")
    ocr = str(spec.pop("_ocr", "") or "")
    judge_unit = f"{unit} {title}".strip() if compute_guard.MONEY_HDR.search(f"{title} {unit}") else unit
    cs = {"type": "bar", "title": title, "x": spec["x"],
          "series": [{"name": s["name"], "unit": judge_unit, "values": s["values"]} for s in spec["series"]]}
    out, info = compute_guard.guard_chart(cs, names)
    if out is None:
        return None, 0
    hidden_cells = set()
    for si, (old, new) in enumerate(zip(spec["series"], out["series"], strict=True)):
        for i, (a, b) in enumerate(zip(old["values"], new["values"], strict=False)):
            if a is not None and b is None:
                hidden_cells.add((si, i))
        old["name"] = new["name"]
    hidden = int(info.get("values_hidden") or 0)
    # 整页认字里的受管制名只在「对不上横轴类别 / 系列名」时才算（图上本来就印着类别名·对得上的按格隐藏就够了）
    placed = " ".join([str(x) for x in spec["x"]] + [str(s["name"]) for s in spec["series"]])
    stray = bool(names) and any(n and n in ocr and n not in placed for n in (names or ()))
    if names and (compute_guard.any_rx([title, unit], names) or stray):
        for si, s in enumerate(spec["series"]):
            if not compute_guard.MONEY_HDR.search(f"{s['name']} {judge_unit}"):
                continue                                   # 数量类系列放行
            for i, v in enumerate(s["values"]):
                if v is not None and (si, i) not in hidden_cells:
                    hidden_cells.add((si, i))
                    hidden += 1
    for si, i in hidden_cells:                             # 被藏的数连原值一起清掉（不只靠显示时查表）
        if i < len(spec["series"][si]["values"]):
            spec["series"][si]["values"][i] = None
    spec["x"], spec["title"] = out["x"], out["title"]
    spec["hidden"] = hidden_cells
    return spec, hidden


def build_xlsx(charts: list[dict[str, Any]], *, source: str, engine: str, notes: list[str]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    wb.properties.creator = ""
    wb.remove(wb.active)
    yellow = PatternFill("solid", fgColor="FFF59D")
    grey = PatternFill("solid", fgColor="EEEEEE")

    def _s(cell: Any, v: str) -> None:
        cell.value = v
        if cell.data_type == "f":
            cell.data_type = "s"

    for k, c in enumerate(charts, 1):
        ws = wb.create_sheet(title=(f"图表{k}" if len(charts) > 1 else "数据")[:31])
        r0 = 1
        if c["title"]:
            _s(ws.cell(row=1, column=1), c["title"])
            ws.cell(row=1, column=1).font = Font(bold=True)
            r0 = 2
        _s(ws.cell(row=r0, column=1), "类别" + (f"（单位：{c['unit']}）" if c["unit"] else ""))
        for si, s in enumerate(c["series"]):
            _s(ws.cell(row=r0, column=si + 2), s["name"] or "数值")
        for col in range(1, len(c["series"]) + 2):
            ws.cell(row=r0, column=col).font = Font(bold=True)
        for i, lab in enumerate(c["x"]):
            _s(ws.cell(row=r0 + 1 + i, column=1), lab)
            for si, s in enumerate(c["series"]):
                cell = ws.cell(row=r0 + 1 + i, column=si + 2)
                v = s["values"][i] if i < len(s["values"]) else None
                if (si, i) in c.get("hidden", set()):
                    _s(cell, PLACEHOLDER)
                    continue
                cell.value = v
                st = c["status"].get((si, i))
                if st == "check":
                    cell.fill = yellow
                    cell.comment = Comment("图上标了数字，但和认出的字对不上，请对照原图核对", "Lucia")
                elif st == "est":
                    cell.fill = grey
        ws.column_dimensions["A"].width = 18
    info = wb.create_sheet(title="说明")
    lines = [f"来源文件：{source}",
             "识别方式：" + {"local": "本机识别（资料没离开这台服务器）", "cloud": "云端看图（老板开启了「资料云端看图」）"}.get(engine, "—"),
             "只还原柱状图和折线图的数据；图表样式（含 3D 效果）不还原。",
             "黄底 = 图上标了数字但没对上，请核对；灰底 = 图上没标数字、按坐标轴估读的，只能看趋势、别拿去对账。",
             *notes]
    for j, ln in enumerate(lines, 1):
        _s(info.cell(row=j, column=1), ln)
    info.column_dimensions["A"].width = 80
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def summary(charts: list[dict[str, Any]], max_rows: int = 12) -> str:
    parts = []
    for c in charts[:3]:
        head = "| 类别 | " + " | ".join(s["name"] or "数值" for s in c["series"]) + " |"
        rows = [head, "|" + "---|" * (len(c["series"]) + 1)]
        for i, lab in enumerate(c["x"][:max_rows]):
            cells = []
            for si, s in enumerate(c["series"]):
                v = s["values"][i] if i < len(s["values"]) else None
                cells.append(PLACEHOLDER if (si, i) in c.get("hidden", set()) else ("" if v is None else f"{v:g}"))
            rows.append(f"| {lab} | " + " | ".join(cells) + " |")
        tag = "（图上没标数字，是按坐标轴估读的）" if c["estimated"] else ""
        parts.append(f"{c['title'] or '图表'}{tag}{'·单位：' + c['unit'] if c['unit'] else ''}\n" + "\n".join(rows))
    return "\n\n".join(parts)


async def _cloud(img: Any) -> dict[str, Any] | None:
    try:
        from poc_pharma.shared import doc_vision as dv
        from poc_pharma.shared import vision_read
        from poc_pharma.shared.kbv_extra import CHART_PROMPT, parse_json
        r = await vision_read._call([
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": dv.b64png(img)}},
            {"type": "text", "text": CHART_PROMPT + "\n只输出一个 JSON 对象，不要别的文字。"}],
            agent="kb_vision", client=None, max_tokens=3072, timeout=vision_read.VISION_TIMEOUT)
        return parse_json(r.text) if r.ok else None
    except Exception:  # noqa: BLE001
        return None


async def restore(name: str, raw: bytes, *, eid: int | None, sensitivity: str = "") -> dict[str, Any]:
    """→ {ok, xlsx, name, summary, charts, checks, estimated, hidden, notes, engine} 或 {ok: False, message}。"""
    from poc_pharma.shared import doc_vision as dv
    imgs, total = await dv.to_thread(dv.page_images, name, raw, MAX_PAGES)
    if not imgs:
        return {"ok": False, "message": "这份文件打不开（不是图片或 PDF，或者已经损坏），换一份清楚的截图再试。"}
    if not await dv.billing_ok(eid):
        return {"ok": False, "message": "本企业积分不足，暂时没法识别，请联系管理员充值后再试。"}
    local = await dv.local_ready(eid)
    cloud = await dv.cloud_allowed(eid, "", sensitivity)
    if not local and not cloud:
        return {"ok": False, "message": MSG_NO_ENGINE}
    from poc_pharma.shared.doc_fields import retake_notes
    notes = await retake_notes(imgs, eid, name)
    if total > len(imgs):
        notes.append(f"文件共 {total} 页，只读了前 {len(imgs)} 页。")
    charts: list[dict[str, Any]] = []
    others = 0
    engine = ""
    async with dv.Metered(eid):
        for img in imgs:
            d, ocr, eng = None, "", ""
            if local:
                ocr = await dv.local_task(img, "ocr") or ""
                d, eng = await dv.kbv_post("/v1/chart-data", {"image_b64": dv.b64png(img)}, count_images=1), "local"
            # 退云前用这一页的认字结果再判机密（本机没认出字 → 本机 tesseract 先认；判不了不上云）
            if not d and cloud and await dv.cloud_ok(eid, [img], ocr_text=ocr, sensitivity=sensitivity):
                d, eng = await _cloud(img), "cloud"
            if not d:
                continue
            spec = normalize(d)
            if spec is None:
                others += 1
                continue
            spec = cross_check(spec, ocr)
            if spec.pop("series_dropped", 0):
                from poc_pharma.shared.compute_guard import CHART_MAX_SERIES
                notes.append(f"有一张图的系列超过 {CHART_MAX_SERIES} 个，只还原了前 {CHART_MAX_SERIES} 个。")
            spec["_ocr"] = ocr                    # 价格红线判定用（guard 里取走·不进文件 / 摘要）
            charts.append(spec)
            engine = engine or eng
    if not charts:
        return {"ok": False, "message": MSG_TYPE if others else "没从这张截图里读出图表数据，请截清楚一点再试。", "notes": notes}
    names = await restricted_names()
    hidden = 0
    kept = []
    for c in charts:
        g, h = guard(c, names)
        if g is None:
            notes.append("图表里有价格 / 金额类数据，但受管制品名单暂时读不到，依规这张图不出数。")
            continue
        hidden += h
        kept.append(g)
    if not kept:
        return {"ok": False, "message": notes[-1], "notes": notes}
    if hidden:
        notes.append(f"有 {hidden} 个数涉及受管制品类的价格或金额，依规不显示。")
    if others:
        notes.append(f"另有 {others} 张不是柱状图或折线图，没有还原。")
    xlsx = await dv.to_thread(build_xlsx, kept, source=name, engine=engine, notes=notes)
    text = summary(kept)
    try:
        from poc_pharma.shared import rx_scrub
        text = await rx_scrub.scrub_text(text)
    except Exception:  # noqa: BLE001
        pass
    stem = os.path.splitext(os.path.basename(name or "图表"))[0][:60] or "图表"
    return {"ok": True, "xlsx": xlsx, "name": f"{stem}_数据.xlsx", "summary": text, "charts": len(kept),
            "checks": sum(1 for c in kept for v in c["status"].values() if v == "check"),
            "estimated": any(c["estimated"] for c in kept), "hidden": hidden, "notes": notes, "engine": engine}
