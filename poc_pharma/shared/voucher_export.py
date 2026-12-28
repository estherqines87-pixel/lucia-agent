"""凭证草稿导出（C8-5）：把起草好的凭证写成各家会计软件「凭证 / 日记账导入」能读的文件——**只生成文件**，
永远不连、不写任何会计软件；会计在自己的软件里导入、核对、入账。

各家格式的依据（列名照各家公开的导入说明整理；本机打不开官方页面逐字核对、也没有真实样本 → **全部标「待真实样本验证」**，
第一家客户用之前请会计拿真实软件导一次、把差异告诉我们改列名）：
  · 用友（U8 / T3 / 好会计「总账 → 凭证 → 凭证引入」Excel）  https://www.yonyou.com/ （各产品帮助中心「凭证引入模板」）
  · 金蝶（KIS / 精斗云 / 云星空「凭证引入」Excel）         https://www.kingdee.com/ （各产品帮助中心「凭证引入」）
  · SQL Account（马来西亚·Journal Entry 导入 Excel）        https://www.sql.com.my/ （SQL Accounting 文档「Import Journal Entry」）
  · AutoCount（马来西亚·Import Journal Entry from Excel）   https://www.autocountsoft.com/ （AutoCount Wiki「Import Journal Entry」）
  · Xero（Manual Journal 导入 CSV·借正贷负）                 https://central.xero.com/s/article/Import-a-manual-journal
  · QuickBooks Online（Journal entries 导入 CSV·借贷两列）  https://quickbooks.intuit.com/learn-support/ （「Import journal entries」）
  · DATEV（Buchungsstapel·EXTF 格式 CSV·分号·Windows-1252）  https://developer.datev.de/ （Datenformate → Buchungsstapel）
只导出：没放弃、借贷平衡、不涉受管制品（金额没被藏）、每一行都有科目编码（DATEV / Xero / SQL Account / AutoCount / 用友 / 金蝶要编码；
QuickBooks 按科目名称）的凭证；其余逐张写明为什么没导出。
文字格防公式注入（= + - @ 开头的文字前加 '）；金额格是数字，不加。
"""
from __future__ import annotations

import base64
import csv
import io
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

FORMATS: dict[str, dict[str, Any]] = {
    "yonyou": {"name": "用友（凭证引入 Excel）", "ext": "xlsx", "needs_code": True, "verified": False},
    "kingdee": {"name": "金蝶（凭证引入 Excel）", "ext": "xlsx", "needs_code": True, "verified": False},
    "sql_account": {"name": "SQL Account（Journal Entry 导入）", "ext": "xlsx", "needs_code": True, "verified": False},
    "autocount": {"name": "AutoCount（Journal Entry 导入）", "ext": "xlsx", "needs_code": True, "verified": False},
    "xero": {"name": "Xero（Manual Journal CSV）", "ext": "csv", "needs_code": True, "verified": False},
    "quickbooks": {"name": "QuickBooks Online（Journal entries CSV）", "ext": "csv", "needs_code": False, "verified": False},
    "datev": {"name": "DATEV（Buchungsstapel·EXTF）", "ext": "csv", "needs_code": True, "verified": False},
}
VERIFY_NOTE = "待真实样本验证：列名照官方导入说明整理，第一次用请先在会计软件里试导一张。"
_LEAD = ("=", "+", "-", "@", "\t", "\r")


def formats_view() -> list[dict[str, Any]]:
    return [{"key": k, "name": v["name"], "ext": v["ext"], "verified": v["verified"],
             "note": "" if v["verified"] else VERIFY_NOTE} for k, v in FORMATS.items()]


def _txt(s: Any) -> str:
    t = str(s or "").replace("\r", " ").replace("\n", " ")
    return "'" + t if t.startswith(_LEAD) else t


def exportable(v: dict[str, Any], fmt: str) -> str:
    """能不能导出这张：能 → ""；不能 → 人话原因。"""
    if v.get("status") not in ("draft", "exported"):
        return "已放弃"
    if v.get("hidden"):
        return "涉及受管制品类，金额依规不显示"
    lines = v.get("lines") or []
    if not v.get("balanced") or not lines:
        return "借贷不平或没有分录"
    if any(ln.get("key") == "suspense" for ln in lines):
        return "还有待定科目"
    if FORMATS[fmt]["needs_code"] and any(not str(ln.get("code") or "").strip() for ln in lines):
        return "有科目还没填编码（到「科目对照」里填）"
    if fmt == "datev" and _datev_pairs(lines) is None:
        return "DATEV 一行只能记一借一贷：这张两边都有多行，请拆开"
    return ""


def _d(v: dict[str, Any]) -> date:
    try:
        return date.fromisoformat(str(v.get("date") or "")[:10])
    except ValueError:
        return datetime.now(UTC).date()


def _rows_generic(vs: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any], dict[str, Any]]]:
    out = []
    for i, v in enumerate(vs, start=1):
        for ln in v["lines"]:
            out.append((i, v, ln))
    return out


def _xlsx(header: list[str], rows: list[list[Any]]) -> bytes:
    import xlsxwriter  # type: ignore[import-untyped]
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
                                   "strings_to_numbers": False})
    ws = wb.add_worksheet("vouchers")
    for c, h in enumerate(header):
        ws.write_string(0, c, h)
    for r, row in enumerate(rows, start=1):
        for c, val in enumerate(row):
            if isinstance(val, (int, float, Decimal)) and not isinstance(val, bool):
                ws.write_number(r, c, float(val))
            elif val in (None, ""):
                ws.write_blank(r, c, None)
            else:
                ws.write_string(r, c, str(val))
    wb.close()
    return buf.getvalue()


def _amt(ln: dict[str, Any], side: str) -> Decimal | str:
    return Decimal(ln["amount"]) if ln.get("side") == side else ""


def _yonyou(vs: list[dict[str, Any]], cfg: dict[str, Any]) -> bytes:
    hdr = ["凭证类别", "凭证号", "制单日期", "附单据数", "摘要", "科目编码", "科目名称", "借方金额", "贷方金额", "辅助核算"]
    rows = [[cfg.get("voucher_word") or "记", i, _d(v).isoformat(), 1, _txt(v.get("summary")), _txt(ln["code"]),
             _txt(ln["name"]), _amt(ln, "debit"), _amt(ln, "credit"), _txt(ln.get("aux"))] for i, v, ln in _rows_generic(vs)]
    return _xlsx(hdr, rows)


def _kingdee(vs: list[dict[str, Any]], cfg: dict[str, Any]) -> bytes:
    hdr = ["日期", "凭证字", "凭证号", "摘要", "科目代码", "科目名称", "借方金额", "贷方金额", "核算项目"]
    rows = [[_d(v).isoformat(), cfg.get("voucher_word") or "记", i, _txt(v.get("summary")), _txt(ln["code"]), _txt(ln["name"]),
             _amt(ln, "debit"), _amt(ln, "credit"), _txt(ln.get("aux"))] for i, v, ln in _rows_generic(vs)]
    return _xlsx(hdr, rows)


def _sql_account(vs: list[dict[str, Any]], cfg: dict[str, Any]) -> bytes:
    hdr = ["DOCDATE", "DOCNO", "DESCRIPTION", "CODE", "DESCRIPTION2", "DR", "CR"]
    rows = [[_d(v).strftime("%d/%m/%Y"), f"JV-{v['id']}", _txt(v.get("summary")), _txt(ln["code"]),
             _txt(ln.get("aux") or ln["name"]), _amt(ln, "debit"), _amt(ln, "credit")] for _i, v, ln in _rows_generic(vs)]
    return _xlsx(hdr, rows)


def _autocount(vs: list[dict[str, Any]], cfg: dict[str, Any]) -> bytes:
    hdr = ["DocNo", "DocDate", "Description", "AccNo", "Desc", "DR", "CR"]
    rows = [[f"JV-{v['id']}", _d(v).strftime("%d/%m/%Y"), _txt(v.get("summary")), _txt(ln["code"]),
             _txt(ln.get("aux") or ln["name"]), _amt(ln, "debit"), _amt(ln, "credit")] for _i, v, ln in _rows_generic(vs)]
    return _xlsx(hdr, rows)


def _csv(header: list[str], rows: list[list[Any]], *, delimiter: str = ",", encoding: str = "utf-8-sig",
         pre: list[list[Any]] | None = None) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter, lineterminator="\r\n")
    for p in pre or []:
        w.writerow(p)
    w.writerow(header)
    for r in rows:
        w.writerow(r)
    return buf.getvalue().encode(encoding, errors="replace")


def _xero(vs: list[dict[str, Any]], cfg: dict[str, Any]) -> bytes:
    hdr = ["*Narration", "*Date", "Description", "*AccountCode", "*TaxRate", "*Amount", "TrackingName1", "TrackingOption1",
           "TrackingName2", "TrackingOption2"]
    rows = []
    for v in vs:
        for ln in v["lines"]:
            amt = Decimal(ln["amount"]) if ln["side"] == "debit" else -Decimal(ln["amount"])
            rows.append([_txt(f"{v.get('summary')} #{v['id']}"), _d(v).strftime("%d/%m/%Y"), _txt(ln.get("aux") or ln["name"]),
                         _txt(ln["code"]), _txt(cfg.get("xero_tax_rate") or "Tax Exempt"), f"{amt:.2f}", "", "", "", ""])
    return _csv(hdr, rows)


def _quickbooks(vs: list[dict[str, Any]], cfg: dict[str, Any]) -> bytes:
    hdr = ["Journal No", "Journal Date", "Account", "Debits", "Credits", "Description", "Name"]
    rows = [[f"JV-{v['id']}", _d(v).strftime("%m/%d/%Y"), _txt(ln["name"] if not ln.get("code") else f"{ln['code']} {ln['name']}"),
             f"{Decimal(ln['amount']):.2f}" if ln["side"] == "debit" else "",
             f"{Decimal(ln['amount']):.2f}" if ln["side"] == "credit" else "", _txt(v.get("summary")), _txt(ln.get("aux"))]
            for _i, v, ln in _rows_generic(vs)]
    return _csv(hdr, rows)


def _datev_pairs(lines: list[dict[str, Any]]) -> list[tuple[Decimal, str, str, str]] | None:
    """一借多贷 / 多借一贷 → [(金额, S/H, 科目, 对方科目)]；两边都多行 → None（DATEV 一行只记一对）。"""
    dr = [ln for ln in lines if ln["side"] == "debit"]
    cr = [ln for ln in lines if ln["side"] == "credit"]
    if len(cr) == 1:
        return [(Decimal(ln["amount"]), "S", str(ln.get("code") or ""), str(cr[0].get("code") or "")) for ln in dr]
    if len(dr) == 1:
        return [(Decimal(ln["amount"]), "H", str(ln.get("code") or ""), str(dr[0].get("code") or "")) for ln in cr]
    return None


def _datev(vs: list[dict[str, Any]], cfg: dict[str, Any]) -> bytes:
    dv = cfg.get("datev") or {}
    dates = [_d(v) for v in vs] or [datetime.now(UTC).date()]
    fy = str(dv.get("fy_start") or "0101")
    fy_start = f"{min(dates).year}{fy if len(fy) == 4 else '0101'}"
    now = datetime.now(UTC)
    # 第 1 行（Kopfzeile）：EXTF / 版本 700 / 类别 21 = Buchungsstapel / 格式版本 13 / 生成时间 / … / 顾问号 / 客户号 / 财年开始 /
    # 科目位数 / 期间起止 / 名称 / … / 记账类型 1 = Finanzbuchführung / 币种。具体字段以 DATEV 官方说明为准（待真实样本验证）。
    head = ["EXTF", "700", "21", "Buchungsstapel", "13", now.strftime("%Y%m%d%H%M%S") + "000", "", "RE", "", "",
            str(dv.get("consultant") or ""), str(dv.get("client") or ""), fy_start, str(dv.get("account_len") or 4),
            min(dates).strftime("%Y%m%d"), max(dates).strftime("%Y%m%d"), "Lucia", "", "1", "0", "0", "EUR", "", "", "", "", "",
            "", "", "", ""]
    hdr = ["Umsatz (ohne Soll/Haben-Kz)", "Soll/Haben-Kennzeichen", "WKZ Umsatz", "Kurs", "Basis-Umsatz", "WKZ Basis-Umsatz",
           "Konto", "Gegenkonto (ohne BU-Schlüssel)", "BU-Schlüssel", "Belegdatum", "Belegfeld 1", "Belegfeld 2", "Skonto",
           "Buchungstext"]
    rows = []
    for v in vs:
        for amt, sh, konto, gegen in _datev_pairs(v["lines"]) or []:
            rows.append([f"{amt:.2f}".replace(".", ","), sh, "EUR", "", "", "", konto, gegen, "", _d(v).strftime("%d%m"),
                         f"JV{v['id']}"[:36], "", "", _txt(v.get("summary"))[:60]])
    return _csv(hdr, rows, delimiter=";", encoding="cp1252", pre=[head])


_WRITERS = {"yonyou": _yonyou, "kingdee": _kingdee, "sql_account": _sql_account, "autocount": _autocount, "xero": _xero,
            "quickbooks": _quickbooks, "datev": _datev}
_MIME = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "csv": "text/csv"}


def build(vs: list[dict[str, Any]], fmt: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """凭证视图列表 → {filename, mime, content_b64, ids, skipped:[{id, reason}], note}（纯函数·不写库）。"""
    if fmt not in FORMATS:
        raise ValueError("没有这种导出格式")
    codes = dict(cfg.get("codes") or {})
    vs = [{**v, "lines": [{**ln, "code": "" if ln.get("key") == "suspense" else str(codes.get(ln.get("key")) or "")}
                          for ln in v.get("lines") or []]} for v in vs]     # 按此刻的科目对照出编码（草稿后改过对照也对）
    ok, skipped = [], []
    for v in vs:
        why = exportable(v, fmt)
        (skipped.append({"id": v["id"], "summary": v.get("summary") or "", "reason": why}) if why else ok.append(v))
    if not ok:
        return {"filename": "", "mime": "", "content_b64": "", "ids": [], "skipped": skipped, "note": VERIFY_NOTE}
    data = _WRITERS[fmt](ok, cfg)
    ext = FORMATS[fmt]["ext"]
    return {"filename": f"vouchers-{fmt}-{datetime.now(UTC).strftime('%Y%m%d')}.{ext}", "mime": _MIME[ext],
            "content_b64": base64.b64encode(data).decode("ascii"), "ids": [v["id"] for v in ok], "skipped": skipped,
            "note": ("" if FORMATS[fmt]["verified"] else VERIFY_NOTE) + "只生成了文件，没有写进任何会计软件。"}


async def export(eid: Any, ids: list[int], fmt: str) -> dict[str, Any]:
    """导出并把导出了的标「已导出」（还能再改、再导）。"""
    from poc_pharma.shared import biz_store
    from poc_pharma.shared import voucher_draft as vd
    cfg = await vd.get_cfg(eid)
    vs = []
    names = await vd._names_now()        # 导出前按此刻的受管制品名单再判一遍（名单后来才变的草稿不导出金额）
    for i in ids[:500]:
        doc = await biz_store.store().get(vd.KIND, eid, int(i))
        if doc:
            vs.append(vd.view(vd.rejudge(doc, names)))
    res = build(vs, fmt, cfg)
    now = datetime.now(UTC).isoformat()
    for i in res["ids"]:
        doc = await biz_store.store().get(vd.KIND, eid, int(i))
        if doc:
            await biz_store.store().update(vd.KIND, eid, doc["id"], {"status": "exported",
                                                                     "data": {**(doc.get("data") or {}), "exported_at": now,
                                                                              "exported_fmt": fmt}})
    vd._audit("voucher_exported", eid=eid, fmt=fmt, n=len(res["ids"]), skipped=len(res["skipped"]))
    return res


__all__ = ["FORMATS", "VERIFY_NOTE", "build", "export", "exportable", "formats_view"]
