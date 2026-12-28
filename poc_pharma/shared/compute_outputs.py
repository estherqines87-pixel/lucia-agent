"""计算沙箱·新产出的受信处理（main 侧，只被 compute_api._finish 调）。

沙箱只交中间格式（lucia.save_*），这里逐项检查后才变成真东西：alerts 异常订单 / 异常低价 / 异常退货 → 交安全值守（
  Argus）提醒老板insight 给同事用的结论 → 存进本企业（shared/compute_insights），Aria / Iris 查得到（报告 / 写回台账见
  同目录 compute_report / compute_ledger。）

价格红线：提醒里涉及受管制品类的那一条数值不显示、文字里含受管制名的行数字隐藏；受管制名单读不到 → 全部数值不显示（从严）；
交叉销售建议里涉及受管制品类的整条不存。文字一律过「品名 + 价格同现」抹价与注入中和。
开关：FF_COMPUTE_ALERTS（企业级·出厂开·关了不交 Argus）/ FF_COMPUTE_INSIGHTS（见 compute_insights）。
每家企业每天最多交 ALERT_DAY_CAP 次提醒（防程序反复跑刷屏）。
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

FLAG_ALERTS = "FF_COMPUTE_ALERTS"
ALERT_DAY_CAP = 10
ALERT_MAX = 50
ALERT_TITLE = "计算发现的经营异常"
_LEVEL = {"high": 3, "medium": 2, "low": 1}


def alerts_on(eid: int) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(int(eid), FLAG_ALERTS)
    except Exception:  # noqa: BLE001
        return False


def parse(raw: bytes, kind: str) -> dict[str, Any] | None:
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("kind") == kind else None


def _txt(v: Any, n: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(v or ""))[:n].strip()


def guard_alerts(d: dict[str, Any], names: set[str] | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """→ (干净的提醒条目, 说明)。数值只收数字；涉及受管制名 / 名单读不到 → 数值置空。"""
    from poc_pharma.shared import compute_guard as g
    pat = g._price_pat()
    out: list[dict[str, Any]] = []
    hidden = 0
    for it in (d.get("items") or [])[:ALERT_MAX]:
        if not isinstance(it, dict):
            continue
        label, why = _txt(it.get("label"), 80), _txt(it.get("why"), 200)
        if not label and not why:
            continue
        v = it.get("value")
        val = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None
        rx = names is None or g.has_rx(label, names) or g.has_rx(why, names)
        if rx and val is not None:
            val, hidden = None, hidden + 1
        if names is None:
            label, why = pat.sub(g.PLACEHOLDER, label), pat.sub(g.PLACEHOLDER, why)
        else:
            label, why = str(g.scrub_cell(label, names)), str(g.scrub_cell(why, names))
            if g.has_rx(label + why, names):
                why = g.mask_rx_lines(why, names)
        lv = str(it.get("level") or "medium")
        out.append({"label": label, "why": why, "value": val, "level": lv if lv in _LEVEL else "medium"})
    return out, {"values_hidden": hidden}


def _neutral(s: str) -> str:
    try:
        from poc_pharma.shared import injection_guard
        if injection_guard.scan(s, aggressive=True).blocked():
            return injection_guard.neutralize(s)
    except Exception:  # noqa: BLE001
        pass
    return s


def alert_detail(user: dict[str, Any], title: str, items: list[dict[str, Any]]) -> str:
    who = str(user.get("name") or user.get("account") or "有人")[:20]
    parts = []
    for it in items[:8]:
        val = f"·{it['value']:g}" if isinstance(it.get("value"), float) else ""
        parts.append(f"{it['label'] or '一条记录'}（{it['why']}{val}）")
    head = f"{who} 让 AI 同事做的一次计算发现 {len(items)} 条异常" + (f"（{title}）" if title else "") + "："
    tail = "。完整清单在那次对话的计算结果里。" if len(items) > 8 else "。"
    return _neutral(head + "；".join(parts) + tail)[:600]


async def _day_take(eid: int) -> bool:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        k = f"compute:alerts:{int(eid)}:{datetime.now(UTC).strftime('%Y%m%d')}"
        n = int(await r.incr(k))
        await r.expire(k, 2 * 86400)
        return n <= ALERT_DAY_CAP
    except Exception:  # noqa: BLE001 - 缓存库不在：照交（Argus 自己按键去重）
        return True


async def process(user: dict[str, Any], run_id: str, extras: list[tuple[str, str, bytes]],
                  names: set[str] | None) -> dict[str, Any]:
    """extras = [(种类, 文件名, 内容)]（alerts / insight）。→ {notes, withheld, alerts, insights}。永不抛。"""
    from poc_pharma.shared import compute_insights
    eid = int(user["enterprise_id"])
    out: dict[str, Any] = {"notes": [], "withheld": [], "alerts": 0, "insights": []}
    for kind, name, blob in extras:
        try:
            if kind == "alerts":
                d = parse(blob, "alerts")
                if d is None:
                    out["withheld"].append({"name": name, "why": "bad_alerts"})
                    continue
                items, info = guard_alerts(d, names)
                if not items:
                    continue
                if not alerts_on(eid):
                    out["notes"].append("老板关了「计算发现的异常提醒老板」，这次的异常只在回复里说，没有另外提醒。")
                    continue
                if not await _day_take(eid):
                    out["notes"].append(f"今天交给安全值守的异常提醒已到 {ALERT_DAY_CAP} 次上限，这次只在回复里说。")
                    continue
                top = max((_LEVEL[i["level"]] for i in items), default=2)
                from poc_pharma.shared import argus
                argus.signal_nowait(eid, argus.Finding(
                    "biz.compute_anomaly", f"biz.compute_anomaly:{run_id}", "medium" if top >= 3 else "low",
                    ALERT_TITLE, alert_detail(user, _txt(d.get("title"), 60), items), ttl=7 * 86400))
                out["alerts"] += len(items)
                out["notes"].append(f"已把 {len(items)} 条异常交给安全值守提醒老板"
                                    + ("（严重的会直接推送）" if top >= 3 else "（记在安全值守的动态里）") + "。")
                if info.get("values_hidden"):
                    out["notes"].append(f"其中 {info['values_hidden']} 条涉及受管制品类，提醒里没写数值。")
            elif kind == "insight":
                d = parse(blob, "insight")
                ik = str((d or {}).get("type") or "")
                if d is None or ik not in compute_insights.KINDS:
                    out["withheld"].append({"name": name, "why": "bad_insight"})
                    continue
                if not compute_insights.on(eid):
                    out["notes"].append("老板关了「计算结论共享给同事」，这次的结论没有存给同事。")
                    continue
                got, info = compute_insights.guard(ik, d.get("items"), names)
                if got is None:
                    out["withheld"].append({"name": name, "why": str(info.get("withheld") or "withheld")})
                    out["notes"].append("这份结论没有存给同事（" + ("这会儿读不到受管制品名单" if info.get("withheld") ==
                                        "names_unavailable" else "没有可用的条目") + "）。")
                    continue
                ok = await compute_insights.save(eid, ik, got, title=_txt(d.get("title"), 60),
                                                 by=str(user.get("name") or user.get("account") or ""), run_id=run_id)
                if ok:
                    who = "销售助理 Aria" if ik == "cross_sell" else "客户管家 Iris"
                    out["insights"].append({"kind": ik, "items": len(got)})
                    out["notes"].append(f"「{compute_insights.KIND_CN[ik]}」{len(got)} 条已存给{who}，她回答相关问题时会参考（30 天有效）。")
                    if info.get("dropped_rx"):
                        out["notes"].append(f"有 {info['dropped_rx']} 条涉及受管制品类，按规定没进交叉销售建议。")
                else:
                    out["notes"].append("结论没存上（缓存库这会儿不可用），请稍后再算一次。")
        except Exception as exc:  # noqa: BLE001 - 单个产出出错不拖垮整次结果
            print(f"[compute_outputs] {kind} 处理失败: {type(exc).__name__}")
            out["withheld"].append({"name": name, "why": "error"})
    return out


# ── 带图表的 Word / PPT 报告（成品由 generators/compute_report 出·受信代码）─────────────────
FLAG_REPORT = "FF_COMPUTE_REPORT"
REPORT_MIME = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}


def report_on(eid: int) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(int(eid), FLAG_REPORT)
    except Exception:  # noqa: BLE001
        return False


async def _clean(text: Any, n: int, names: set[str] | None, chat_id: str, eid: int) -> str:
    from poc_pharma.shared import compute_guard as g
    s, _neu = await g.scrub_text(_txt(text, n).replace("\r", ""), names, chat_id=chat_id, eid=eid)
    return s[:n]


async def build_reports(user: dict[str, Any], chat_id: str, reports: list[tuple[str, bytes]],
                        tables: dict[str, dict[str, Any]], images: dict[str, bytes], names: set[str] | None,
                        rx_context: bool, cells_hidden: int) -> dict[str, Any]:
    """reports = [(文件名, 规格内容)]；tables = 本次检查过的表格（按名字）；images = 本次放行的图（按名字）。
    → {files: [(文件名, 内容, 类型)], notes, withheld}。永不抛。"""
    from poc_pharma.generators import compute_report as gen
    from poc_pharma.shared import compute_guard as g
    eid = int(user["enterprise_id"])
    out: dict[str, Any] = {"files": [], "notes": [], "withheld": []}
    if reports and not report_on(eid):
        out["notes"].append("老板关了「计算结果出 Word / PPT 报告」，这次只给了表格和图。")
        return out
    for name, blob in reports[:2]:
        stem = name[: -len(".report.json")]
        d = parse(blob, "report")
        if d is None:
            out["withheld"].append({"name": name, "why": "bad_report"})
            continue
        try:
            # 原来标题 / 摘要 / 每节标题 / 每节正文各自判——节标题写品名、正文写价格，正文里没品名就原样进文件。现在整份拼起来按宽名
            # 单判一次（读不到名单 = 命中）：命中 → 每一栏都抹价格写法；标题对全文、标题 + 摘要、每节「标题 + 正文」各当同一行，含
            # 受管制名的那一组数字一律隐藏。名单读不到且文字里有数字 → 整份报告先不出。
            secs = [s for s in (d.get("sections") or [])[:30] if isinstance(s, dict)]
            raw_title, raw_sum = _txt(d.get("title"), 80), _txt(d.get("summary"), 4000)
            raw_secs = [(_txt(s.get("heading"), 80), _txt(s.get("text"), 4000)) for s in secs]
            whole = " ".join([raw_title, raw_sum] + [f"{h} {t}" for h, t in raw_secs])
            if names is None and g._NUM.search(whole):
                out["withheld"].append({"name": name, "why": "names_unavailable"})
                out["notes"].append("这会儿读不到受管制品名单，报告「" + stem[:40] + "」先不出（表格和图照常给出，请稍后再算一次）。")
                continue
            doc_rx = names is None or g.has_rx(whole, names)
            # （xa）：原来只有「标题」写了受管制名才算整份——品名写在摘要、价格写在某节正文（那一节没品名）照出。标题或摘要里有受管
            # 制名 → 整份报告都在说它：每一节都隐藏数字（统一口径 mask_price：价格写法 + 裸数字·规格 / 编号保留）。
            all_rx = g.has_rx(f"{raw_title} {raw_sum}", names)
            head_rx = all_rx
            pat = g._price_pat()

            async def _field(text: str, n: int, rx_unit: bool) -> str:
                s = await _clean(text, n, names, chat_id, eid)
                if doc_rx:
                    s = pat.sub(g.PLACEHOLDER, s)
                if rx_unit:
                    s = g.mask_price(s, names)
                return s[:n]

            sections: list[dict[str, str]] = []
            for sec, (h, t) in zip(secs, raw_secs, strict=True):
                unit = all_rx or g.has_rx(f"{h} {t}", names)
                sections.append({"heading": await _field(h, 80, unit), "text": await _field(t, 4000, unit),
                                 "table": _txt(sec.get("table"), 60), "chart": _txt(sec.get("chart"), 60)})
            spec: dict[str, Any] = {"title": await _field(raw_title, 80, head_rx),
                                    "summary": await _field(raw_sum, 4000, head_rx),
                                    "sections": sections}
            notes: list[str] = []
            if cells_hidden:
                notes.append(g.NOTE + "。")
            if rx_context:
                notes.append("本次计算涉及受管制 / 敏感品类：这些品类的价格与金额不在本报告中。")
            fmt = d.get("format") if d.get("format") in ("docx", "pptx", "both") else "docx"
            for kind in ("docx", "pptx"):
                if fmt not in (kind, "both"):
                    continue
                builder = gen.build_docx if kind == "docx" else gen.build_pptx
                out["files"].append((f"{stem}.{kind}", builder(spec, tables, images, notes), REPORT_MIME[kind]))
            missing = [x["chart"] for x in sections if x["chart"] and x["chart"] not in images]
            missing += [x["table"] for x in sections if x["table"] and x["table"] not in tables]
            if missing:
                out["notes"].append("报告里有几处图或表这次没出成（" + "、".join(missing[:5]) + "），已在报告里注明。")
        except Exception as exc:  # noqa: BLE001
            print(f"[compute_outputs] 报告生成失败: {type(exc).__name__}")
            out["withheld"].append({"name": name, "why": "report_error"})
            out["notes"].append("报告没生成出来（排版出错），表格和图照常给出。")
    if len(reports) > 2:
        out["notes"].append("一次最多出 2 份报告，其余的没出。")
    return out
