"""安全与隐私体检报告 PDF（Argus）——与价目表 / 报价单同款 reportlab 技术。

分工：数据由 `collect()` 从 Argus 引擎快照、动态流、数据去向（现算）、个人信息请求里只读汇总；`render()` 只排版。
口径：客户看得懂的话，可以拿给客户自己的客户或审计看——不含聊天内容、不含价格、不含密钥、不出现服务商或技术名词；
员工以「员工」泛称（报告会被转给外部的人看，不写员工姓名）。
"""
from __future__ import annotations

import io
import re
import time
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from poc_pharma.generators.pdf_quotation import CHINESE_FONT

_STATUS_CN = {"ok": "正常", "warn": "需留意", "bad": "需处理", "off": "未开启"}
_SEV_CN = {"high": "需处理", "medium": "需留意", "low": "提醒", "info": "记录"}
def _never_left_default() -> list[str]:
    """与数据去向页同一份「从未离开」清单（argus_egress.NEVER_LEFT·每条有测试锁）。"""
    try:
        from poc_pharma.shared import argus_egress
        return [x["text"] for x in argus_egress.NEVER_LEFT]
    except Exception:  # noqa: BLE001
        return ["标为「机密」的资料", "员工身份证号（只存打码后的样子和不可逆的校验值）", "二次验证密钥（加密保存在本机）"]


def _esc(s: Any) -> str:
    t = str(s if s is not None else "")
    t = re.sub(r"(?i)\b(?:https?)://\S+", "", t)
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _deperson(s: Any, names: list[str]) -> str:
    """报告会给外部的人看：员工姓名一律换成「员工」；外来原文（文件名等「原文：「…」」）不印；
    再统一过 scrub_text（抹电话 / 证件号 / 邮箱 / 网址 / 令牌）。"""
    t = str(s or "")
    for nm in sorted({n for n in names if n and len(n) >= 2}, key=len, reverse=True):
        t = t.replace(nm, "员工")
    t = re.sub(r"原文：「[^」]*」", "（一份资料）", t)
    try:
        from poc_pharma.agents.argus.tools import scrub_text
        t = scrub_text(t)
    except Exception:  # noqa: BLE001
        pass
    return t


def storage_note() -> str:
    """「记录存在哪」按部署形态分开写（这两句还要过法务·报告里不印记号）。"""
    try:
        from poc_pharma.shared import hosting
        if hosting.is_hosted():
            return ("所有巡查记录保存在服务方的服务器上，按企业隔离存放，只有贵公司老板能查看。")
    except Exception:  # noqa: BLE001
        pass
    return "所有巡查记录只保存在贵公司自己的服务器上，只有老板能查看。"


async def collect(eid: Any) -> dict[str, Any]:
    from poc_pharma.shared import argus
    snap = await argus.snapshot(eid)
    feed = await argus.feed(eid, limit=1000, days=30)
    names: list[str] = []
    company = ""
    try:
        from poc_pharma.agents.argus import tools
        names = [n for n in (await tools.staff_names(eid)).values() if n]
    except Exception:  # noqa: BLE001
        names = []
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            if eid is not None:
                company = str(await conn.fetchval("SELECT name FROM enterprises WHERE enterprise_id=$1", int(eid)) or "")
            else:
                company = str(await conn.fetchval("SELECT name FROM enterprises ORDER BY enterprise_id LIMIT 1") or "")
    except Exception:  # noqa: BLE001
        company = ""
    by_cat: dict[str, dict[str, int]] = {}
    for r in feed:
        c = argus.CATEGORIES.get(str(r.get("category")), "其他")
        d = by_cat.setdefault(c, {"found": 0, "recovered": 0})
        if r.get("type") in ("found", "escalated"):
            d["found"] += 1
        elif r.get("type") == "recovered":
            d["recovered"] += 1
    egress: dict[str, Any] | None = None
    try:
        from poc_pharma.shared import argus_egress
        egress = await argus_egress.summary(eid, 30)
    except Exception:  # noqa: BLE001
        egress = None
    preq: list[dict[str, Any]] = []
    try:
        from poc_pharma.shared import privacy_requests
        preq = list(await privacy_requests.list_requests(eid))
    except Exception:  # noqa: BLE001
        preq = []
    return {"company": company, "generated": time.strftime("%Y-%m-%d %H:%M"),
            "categories": snap["categories"], "open": [o for o in snap["open"] if str(o.get("severity")) != "info"],
            "by_cat": by_cat, "egress": egress, "privacy_requests": preq, "names": names}


def render(data: dict[str, Any]) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=2 * cm, bottomMargin=2.2 * cm, leftMargin=2 * cm,
                            rightMargin=2 * cm, title="安全与隐私体检报告")
    ss = getSampleStyleSheet()
    cn = ParagraphStyle("cn", parent=ss["Normal"], fontName=CHINESE_FONT, fontSize=9.5, leading=14)
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontName=CHINESE_FONT, fontSize=18, alignment=1)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontName=CHINESE_FONT, fontSize=12.5, spaceBefore=10, spaceAfter=4)
    small = ParagraphStyle("sm", parent=cn, fontSize=8, textColor=colors.grey)
    names = list(data.get("names") or [])
    gen = str(data.get("generated") or "")

    def _footer(canvas: Any, d: Any) -> None:
        canvas.saveState()
        canvas.setFont(CHINESE_FONT, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(A4[0] / 2, 1.2 * cm, f"生成于 {gen} · 本报告由系统规则自动生成，不含聊天内容与价格 · 第 {d.page} 页")
        canvas.restoreState()

    def _tbl(rows: list[list[Any]], widths: list[float]) -> Table:
        t = Table(rows, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), CHINESE_FONT), ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f2eff8")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d9d5e3")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        return t

    story: list[Any] = [Paragraph(_esc(f"{data.get('company') or ''} 安全与隐私体检报告"), h1), Spacer(1, 0.3 * cm),
                        Paragraph(_esc(f"生成时间：{gen}。以下为系统 24 小时规则巡查的当前状态与最近 30 天记录。"), cn)]
    story.append(Paragraph("一、当前状态", h2))
    rows: list[list[Any]] = [["类别", "状态", "待处理"]]
    for c in data.get("categories") or []:
        rows.append([c.get("label"), _STATUS_CN.get(str(c.get("status")), ""), str(c.get("open") or 0)])
    story.append(_tbl(rows, [6 * cm, 4 * cm, 3 * cm]))
    story.append(Paragraph("二、还没处理的问题", h2))
    opened = list(data.get("open") or [])
    if not opened:
        story.append(Paragraph("目前没有待处理的问题。", cn))
    else:
        rows = [["程度", "问题", "说明"]]
        for o in opened[:40]:
            rows.append([_SEV_CN.get(str(o.get("severity")), ""), Paragraph(_esc(o.get("title")), cn),
                         Paragraph(_esc(_deperson(o.get("detail"), names))[:300], cn)])
        story.append(_tbl(rows, [2 * cm, 5 * cm, 10 * cm]))
    story.append(Paragraph("三、最近 30 天发现与处理", h2))
    bc = data.get("by_cat") or {}
    if not bc:
        story.append(Paragraph("最近 30 天没有发现需要提醒的问题。", cn))
    else:
        rows = [["类别", "发现", "已恢复"]]
        for k, v in bc.items():
            rows.append([k, str(v.get("found", 0)), str(v.get("recovered", 0))])
        story.append(_tbl(rows, [6 * cm, 4 * cm, 4 * cm]))
    story.append(Paragraph("四、数据去向（最近 30 天）", h2))
    eg = data.get("egress") or {}
    dests = list(eg.get("destinations") or [])
    if not dests:
        story.append(Paragraph("暂时统计不到数据去向。", cn))
    else:
        sm = eg.get("summary") or {}
        story.append(Paragraph(_esc(f"有记录的离开次数 {sm.get('left_times', 0)} 次，去了 {sm.get('destinations', 0)} 个地方。"), cn))
        rows = [["去向", "次数", "数据类别", "保护"]]
        for d in dests:
            cnt = d.get("count")
            rows.append([Paragraph(_esc(d.get("name")), cn), "没有单独记录" if cnt is None else str(cnt),
                         Paragraph(_esc("、".join(d.get("categories") or [])), cn),
                         Paragraph(_esc("；".join(d.get("protections") or [])), cn)])
        story.append(_tbl(rows, [4.5 * cm, 2.2 * cm, 3.3 * cm, 7 * cm]))
    story.append(Paragraph("五、从未离开本服务器的数据", h2))
    nl = list((eg or {}).get("never_left") or []) or _never_left_default()
    for x in nl:
        story.append(Paragraph(_esc("· " + (x if isinstance(x, str) else str(x.get("name") or x))), cn))
    story.append(Paragraph("六、客户的个人信息请求", h2))
    pr = list(data.get("privacy_requests") or [])
    if not pr:
        story.append(Paragraph("最近没有客户提出查询、更正或删除个人信息的请求。", cn))
    else:
        rows = [["渠道", "类型", "期限", "状态"]]
        for r in pr[:30]:
            rows.append([str(r.get("channel_label") or r.get("channel") or ""),
                         str(r.get("type_label") or r.get("type") or ""), str(r.get("due") or ""),
                         "已处理" if r.get("status") == "done" else "待处理"])
        story.append(_tbl(rows, [4 * cm, 4 * cm, 4.5 * cm, 4 * cm]))
    story.append(Spacer(1, 0.4 * cm))
    story.append(Paragraph(_esc("说明：本报告由系统按固定规则自动生成；" + storage_note()
                                + "报告不包含聊天内容、价格或任何密钥。"), small))
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()


__all__ = ["collect", "render"]
