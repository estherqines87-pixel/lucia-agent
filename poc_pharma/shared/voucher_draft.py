"""凭证起草（C8-5·只起草不记账）：根据确认过的单据识别结果（发票）/ 收款对账里配上的流水 / 订单，起草凭证草稿
（科目建议 + 借贷 + 摘要），导出成会计软件能导入的文件（shared/voucher_export）——**永远不直接写进任何会计软件**，
会计在自己的软件里导入、确认、入账。

规矩：
  · **借贷与金额全部由规则算**（金额只来自单据 / 流水 / 订单原值·AI 碰不到）：
      销项发票（我方是销售方）：借 应收账款—买方 = 价税合计；贷 主营业务收入 = 金额；贷 销项税额 = 税额
      进项发票（我方是购买方）：借 库存商品 / 费用 = 金额；借 进项税额 = 税额；贷 应付账款—卖方 = 价税合计
      收款（对账配上的收入流水）：借 银行存款；贷 应收账款—客户
      订单确认收入（可选来源）：借 应收账款—客户；贷 主营业务收入（订单没有税额 → 按总额记、注明请核对）
    金额 + 税额 ≠ 价税合计 / 税额没认出来 → 按价税合计记一行并写明「请核对」；借贷不平 → 不许导出。
  · **AI 只在规则判断不了的地方、在固定科目里选一个**：进项发票的品名对不上本企业产品 → 费用科目待定；
    人点「AI 建议科目」才请 AI 从 库存商品 / 原材料 / 管理费用 / 销售费用 / 财务费用 里选（只给品名与卖方·不给金额），标「AI 建议」。
  · 价格红线：单据里有受管制品类（识别时金额已藏成「【依规不显示】」/ 此刻宽名单命中）→ 这张凭证不出金额、不进导出，
    请会计按原始单据在自己的软件里录。收款流水配的是含受管制品的电商订单 → 同样不出金额。
  · 权限：能力「凭证起草」（capability_policy·出厂老板 + 经理·老板可按人 / 按角色开）；权限管控关着时只老板 + 经理。
  · 总开关 FF_VOUCHER_DRAFT（企业级·出厂开）。存 biz_docs（kind = voucher·ref = 来源·同一来源只起草一次）。
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from poc_pharma.shared import byline
from poc_pharma.shared import insights_core as core

FLAG = "FF_VOUCHER_DRAFT"
KIND = "voucher"
CFG_KIND = "voucher_cfg"
TOOL = "voucher_draft"
AGENT = "voucher"
SOURCES = ("invoices", "receipts", "orders")
SOURCE_CN = {"invoices": "确认过的发票", "receipts": "对账配上的收款", "orders": "订单（确认收入）"}
EXPENSE_KEYS = ("inventory", "materials", "exp_admin", "exp_selling", "exp_finance")
_REV_STATUS = frozenset({"shipped", "delivered", "completed", "paid"})
_TOL = Decimal("0.01")

# 科目：key → (中文名, English)
ACCOUNTS: dict[str, tuple[str, str]] = {
    "bank": ("银行存款", "Bank"), "ar": ("应收账款", "Accounts receivable"), "ap": ("应付账款", "Accounts payable"),
    "revenue": ("主营业务收入", "Sales revenue"), "vat_out": ("应交税费—应交增值税（销项税额）", "Output tax"),
    "vat_in": ("应交税费—应交增值税（进项税额）", "Input tax"), "inventory": ("库存商品", "Inventory"),
    "materials": ("原材料", "Raw materials"), "exp_admin": ("管理费用", "Administrative expenses"),
    "exp_selling": ("销售费用", "Selling expenses"), "exp_finance": ("财务费用", "Finance costs"),
    "suspense": ("待定科目（请核对）", "Suspense (to be confirmed)"),
}
# 科目编码出厂参考（各企业的明细科目编码不同·在「科目对照」里改成本企业的；待定科目永远没有编码＝不许导出）
STANDARDS: dict[str, dict[str, Any]] = {
    "cn_cas": {"name": "企业会计准则", "codes": {"bank": "1002", "ar": "1122", "ap": "2202", "revenue": "6001",
                                            "vat_out": "2221", "vat_in": "2221", "inventory": "1405", "materials": "1403",
                                            "exp_admin": "6602", "exp_selling": "6601", "exp_finance": "6603"}},
    "cn_small": {"name": "小企业会计准则", "codes": {"bank": "1002", "ar": "1122", "ap": "2202", "revenue": "5001",
                                              "vat_out": "2221", "vat_in": "2221", "inventory": "1405", "materials": "1403",
                                              "exp_admin": "5602", "exp_selling": "5601", "exp_finance": "5603"}},
    # DATEV SKR03（常见缺省·不同行业 / 税率的自动科目差别很大·导入前请税务顾问核对）
    "de_skr03": {"name": "DATEV SKR03", "codes": {"bank": "1200", "ar": "1400", "ap": "1600", "revenue": "8400",
                                                 "vat_out": "1776", "vat_in": "1576", "inventory": "3400", "materials": "3000",
                                                 "exp_admin": "4900", "exp_selling": "4600", "exp_finance": "2100"}},
    # 其它（马来西亚 SQL Account / AutoCount、Xero、QuickBooks…）：科目表是各企业自己建的，出厂不给编码，按本企业的填
    "custom": {"name": "自定义（按本企业科目表填写编码）", "codes": {}},
}

MSG = {
    "off": "凭证起草已关闭（老板可在「员工与权限」的开关里打开）",
    "perm": "你的账号没有「凭证起草」这项能力（出厂只有老板和经理能用，老板可以在「员工与权限」里开给别人）",
    "not_found": "没有这张凭证草稿",
    "state": "这张凭证现在不能改（可能已放弃）",
    "unbalanced": "借贷不平，请改到借方合计 = 贷方合计",
    "bad_line": "每一行都要有科目、借或贷、大于 0 的金额",
    "hidden": "这张凭证涉及受管制品类，金额依规不显示，请按原始单据在会计软件里录",
    "bad_standard": "没有这个科目体系",
}
NOTE_RX = "单据里有受管制品类，金额依规不显示，这张凭证不进导出，请按原始单据在会计软件里录。"
NOTE_TAX = "税额没识别出来，按价税合计记了一行，请核对。"
NOTE_MISMATCH = "金额 + 税额 ≠ 价税合计，按价税合计记了一行，请核对。"
NOTE_SUSPENSE = "品名对不上本企业的产品，费用科目待定：请选一个，或点「AI 建议科目」。"
NOTE_DIRECTION = "认不出我方是这张发票的买方还是卖方，没有起草借贷：请在单据识别里核对购买方 / 销售方名称。"
NOTE_ORDER_TAX = "订单没有税额信息，按订单总额记了收入，请核对。"


def _now() -> datetime:
    return datetime.now(UTC)


def enabled(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return True


def can_use(user: dict[str, Any]) -> bool:
    """能不能用凭证起草：老板永远能；权限管控开着 → 按能力「凭证起草」判（出厂经理有·老板可开给别人）；
    关着 → 只老板 + 经理（经营数据可见范围）。判不了 → 不能。运行时绝不调任何通讯录接口。"""
    role = str(user.get("role") or "")
    if role == "boss":
        return True
    try:
        from poc_pharma.shared import operator_context, rbac
    except Exception:  # noqa: BLE001
        return False
    if not rbac._enabled():
        return role == "manager"
    tok_w = operator_context.current_web_uid.set(str(user.get("user_id") or ""))
    tok_o = operator_context.current_operator.set(str(user.get("open_id") or ""))
    try:
        return bool(rbac.can_use(TOOL))
    except Exception:  # noqa: BLE001
        return False
    finally:
        operator_context.current_web_uid.reset(tok_w)
        operator_context.current_operator.reset(tok_o)


ROLE_DEFAULT = ("boss", "manager")     # 出厂谁有「凭证起草」（侧栏与以某人视角看的兜底口径·前端 MENU_CAPS 同一份）


def can_use_for(eid: Any, uid: Any, role: str) -> bool:
    """同 `can_use`，但判的是**某个账号**（「以某人的视角看」的页面表用）：不依赖当前请求的身份上下文、不带本对话的临时破例。
    老板永远能；权限管控关着 → 只老板 + 经理；开着 → 老板给这个人 / 这个角色的设置优先，没设按角色出厂表。判不了 → 不能。"""
    role = str(role or "")
    if role == "boss":
        return True
    try:
        from poc_pharma.shared import capability_policy, rbac
        if not rbac._enabled():
            return role == "manager"
        v = capability_policy.decide_for(eid, int(uid), role, TOOL)
        if v is not None:
            return bool(v)
        base = rbac.ROLE_TOOLS.get(role, rbac.ROLE_TOOLS["default"])
        return base == rbac._ALL or TOOL in base
    except Exception:  # noqa: BLE001
        return False


# ═══════════════════════════ 科目对照 ═══════════════════════════
async def get_cfg(eid: Any) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    try:
        docs = await biz_store.store().list(CFG_KIND, eid, limit=1)
    except Exception:  # noqa: BLE001
        docs = []
    d = dict((docs[0].get("data") if docs else None) or {})
    std = str(d.get("standard")) if d.get("standard") in STANDARDS else "cn_cas"
    codes = {**STANDARDS[std]["codes"], **{k: str(v)[:20] for k, v in (d.get("codes") or {}).items() if k in ACCOUNTS}}
    codes.pop("suspense", None)
    names = {k: str(v)[:60] for k, v in (d.get("names") or {}).items() if k in ACCOUNTS and str(v).strip()}
    return {"standard": std, "codes": codes, "names": names, "voucher_word": str(d.get("voucher_word") or "记")[:4],
            "xero_tax_rate": str(d.get("xero_tax_rate") or "Tax Exempt")[:40],
            "datev": {"consultant": str((d.get("datev") or {}).get("consultant") or "")[:7],
                      "client": str((d.get("datev") or {}).get("client") or "")[:5],
                      "fy_start": str((d.get("datev") or {}).get("fy_start") or "0101")[:4],
                      "account_len": int((d.get("datev") or {}).get("account_len") or 4)},
            "_id": docs[0]["id"] if docs else None}


async def set_cfg(eid: Any, user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    cur = await get_cfg(eid)
    std = str(body.get("standard") or cur["standard"])
    if std not in STANDARDS:
        raise ValueError(MSG["bad_standard"])
    codes = {k: str(v).strip()[:20] for k, v in (body.get("codes") or {}).items() if k in ACCOUNTS and k != "suspense"}
    names = {k: str(v).strip()[:60] for k, v in (body.get("names") or {}).items() if k in ACCOUNTS}
    datev = dict(cur["datev"])
    for k in ("consultant", "client", "fy_start"):
        if k in (body.get("datev") or {}):
            datev[k] = "".join(ch for ch in str(body["datev"][k]) if ch.isdigit())[: {"consultant": 7, "client": 5, "fy_start": 4}[k]]
    if "account_len" in (body.get("datev") or {}):
        try:
            datev["account_len"] = max(4, min(8, int(body["datev"]["account_len"])))
        except (TypeError, ValueError):
            pass
    data = {"standard": std, "codes": codes if "codes" in body else
            {k: v for k, v in cur["codes"].items() if v != STANDARDS[cur["standard"]]["codes"].get(k)},
            "names": names if "names" in body else cur["names"],
            "voucher_word": str(body.get("voucher_word") or cur["voucher_word"])[:4],
            "xero_tax_rate": str(body.get("xero_tax_rate") or cur["xero_tax_rate"])[:40], "datev": datev,
            **byline.stamp(user), "at": _now().isoformat()}
    if cur["_id"]:
        await biz_store.store().update(CFG_KIND, eid, cur["_id"], {"data": data})
    else:
        await biz_store.store().insert(CFG_KIND, eid, data, status="active")
    return await get_cfg(eid)


def lang_of(cfg: dict[str, Any]) -> str:
    """摘要 / 科目名用哪种语言：中国会计准则 → 中文；其它（DATEV / 自定义给 Xero、QuickBooks、马来西亚软件）→ 英文
    （DATEV 文件是 Windows-1252 编码·写不了汉字）。"""
    return "zh" if str(cfg.get("standard") or "cn_cas").startswith("cn_") else "en"


def account_name(key: str, cfg: dict[str, Any]) -> str:
    return str(cfg.get("names", {}).get(key) or ACCOUNTS.get(key, (key, key))[0 if lang_of(cfg) == "zh" else 1])


SUMMARY = {
    "zh": {"sales": "销售发票 {no} {party}", "purchase": "采购发票 {no} {party}", "unknown": "发票 {no}",
           "receipt": "收到{party}货款", "receipt_no": "收到{party}货款（订单 {no}）", "revenue": "确认收入 {party}（订单 {no}）"},
    "en": {"sales": "Sales invoice {no} {party}", "purchase": "Purchase invoice {no} {party}", "unknown": "Invoice {no}",
           "receipt": "Payment from {party}", "receipt_no": "Payment from {party} (order {no})",
           "revenue": "Revenue {party} (order {no})"},
}


def summary_for(kind: str, lang: str, *, no: str = "", party: str = "") -> str:
    t = SUMMARY.get(lang, SUMMARY["zh"])[kind]
    return " ".join(t.format(no=no or "", party=party or ("客户" if lang == "zh" else "customer")).split())


# ═══════════════════════════ 规则：来源 → 借贷（纯函数）═══════════════════════════
def _line(side: str, key: str, amount: Decimal | None, aux: str = "") -> dict[str, Any]:
    return {"side": side, "key": key, "aux": aux[:60], "amount": core.money(amount) if amount is not None else None}


def balanced(lines: list[dict[str, Any]]) -> bool:
    dr = sum((Decimal(x["amount"]) for x in lines if x.get("side") == "debit" and x.get("amount")), Decimal(0))
    cr = sum((Decimal(x["amount"]) for x in lines if x.get("side") == "credit" and x.get("amount")), Decimal(0))
    return bool(lines) and dr > 0 and abs(dr - cr) < _TOL and all(x.get("amount") for x in lines)


def from_invoice(fields: dict[str, str], items: list[dict[str, str]], me: str, product_names: set[str],
                 hidden: bool, lang: str = "zh") -> dict[str, Any]:
    """一张确认过的发票 → 凭证草稿（direction = sales / purchase / unknown）。"""
    from poc_pharma.shared import insights_data as idata
    from poc_pharma.shared import tabular
    buyer, seller = fields.get("buyer_name", ""), fields.get("seller_name", "")
    if idata.same_party(seller, me) and not idata.same_party(buyer, me):
        direction, party = "sales", buyer
    elif idata.same_party(buyer, me) and not idata.same_party(seller, me):
        direction, party = "purchase", seller
    else:
        direction, party = "unknown", seller or buyer
    no = fields.get("invoice_no", "")
    d = idata._date(fields.get("issue_date"))
    out: dict[str, Any] = {"date": d.isoformat() if d else "", "direction": direction, "lines": [], "notes": [],
                           "hidden": hidden, "party": party}
    out["summary"] = summary_for(direction, lang, no=no, party=party)
    if direction == "unknown":
        out["notes"].append(NOTE_DIRECTION)
        return out
    if hidden:
        out["notes"].append(NOTE_RX)
        keys = (("ar", "revenue", "vat_out") if direction == "sales" else ("suspense", "vat_in", "ap"))
        sides = (("debit", "credit", "credit") if direction == "sales" else ("debit", "debit", "credit"))
        out["lines"] = [_line(s, k, None, party if k in ("ar", "ap") else "") for s, k in zip(sides, keys, strict=True)]
        return out
    total, amt, tax = (tabular.money(fields.get("total")), tabular.money(fields.get("amount")), tabular.money(fields.get("tax")))
    if total is None and amt is not None and tax is not None:
        total = amt + tax
    if total is None or total <= 0:
        out["notes"].append(NOTE_TAX)
        return out
    split = amt is not None and tax is not None and abs(amt + tax - total) < _TOL
    if not split:
        out["notes"].append(NOTE_TAX if (amt is None or tax is None) else NOTE_MISMATCH)
    if direction == "sales":
        out["lines"] = [_line("debit", "ar", total, party)]
        out["lines"] += ([_line("credit", "revenue", amt), _line("credit", "vat_out", tax)] if split and tax
                         else [_line("credit", "revenue", amt if split else total)])
    else:
        names = [core.norm_name(it.get("name")) for it in items if it.get("name")]
        exp = "inventory" if names and all(n in product_names for n in names) else "suspense"
        if exp == "suspense":
            out["notes"].append(NOTE_SUSPENSE)
        out["lines"] = ([_line("debit", exp, amt), _line("debit", "vat_in", tax)] if split and tax
                        else [_line("debit", exp, amt if split else total)])
        out["lines"].append(_line("credit", "ap", total, party))
    out["items"] = [str(it.get("name") or "")[:60] for it in items if it.get("name")][:20]
    return out


def from_receipt(customer: str, amount: Decimal, when: date | None, order_no: str, hidden: bool,
                 lang: str = "zh") -> dict[str, Any]:
    out: dict[str, Any] = {"date": when.isoformat() if when else "", "direction": "receipt", "party": customer, "hidden": hidden,
           "summary": summary_for("receipt_no" if order_no else "receipt", lang, no=order_no, party=customer), "notes": [],
           "lines": [_line("debit", "bank", None if hidden else amount), _line("credit", "ar", None if hidden else amount, customer)]}
    if hidden:
        out["notes"].append(NOTE_RX)
    return out


def from_order(customer: str, amount: Decimal, when: date | None, order_no: str, lang: str = "zh") -> dict[str, Any]:
    return {"date": when.isoformat() if when else "", "direction": "revenue", "party": customer, "hidden": False,
            "summary": summary_for("revenue", lang, no=order_no, party=customer), "notes": [NOTE_ORDER_TAX],
            "lines": [_line("debit", "ar", amount, customer), _line("credit", "revenue", amount)]}


# ═══════════════════════════ 起草（读数据 → 规则 → 存）═══════════════════════════
async def _product_names(eid: Any) -> set[str]:
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant
        p: list[Any] = []
        frag = tenant.tenant_and(eid, p)
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(f"SELECT product_name FROM products WHERE TRUE{frag} LIMIT 50000", *p)
        return {core.norm_name(r["product_name"]) for r in rows}
    except Exception:  # noqa: BLE001
        return set()


def _in_range(d: str, since: date, until: date) -> bool:
    try:
        x = date.fromisoformat(d)
    except ValueError:
        return True                     # 日期没认出来：照样起草（会计核对）
    return since <= x <= until


async def candidates(eid: Any, sources: tuple[str, ...], since: date, until: date,
                     lang: str = "zh") -> list[tuple[str, dict[str, Any]]]:
    """各来源 → [(来源键, 凭证草稿)]（还没去重）。"""
    from poc_pharma.shared import compute_guard
    from poc_pharma.shared import insights_data as idata
    names = await idata.restricted_names()
    out: list[tuple[str, dict[str, Any]]] = []
    if "invoices" in sources:
        me = await idata.enterprise_name(eid)
        prods = await _product_names(eid)
        from poc_pharma.shared import doc_fields as dfm
        for d in await idata.confirmed_docs(eid, ("invoice",), limit=1000):
            res = d["result"]
            f = idata.doc_fields(res)
            items = idata.doc_items(res)
            texts = [str(v) for v in f.values()] + [str(v) for it in items for v in it.values()] + [d.get("source") or ""]
            masked = any(str(fl.get("value") or "") == dfm.PLACEHOLDER for fl in res.get("fields") or []) or any(
                str(c.get("value") or "") == dfm.PLACEHOLDER for r in res.get("items") or [] for c in r.get("cells") or [])
            hidden = bool(res.get("rx_hit")) or masked or compute_guard.rx_hit(texts, names)
            v = from_invoice(f, items, me, prods, hidden, lang)
            if _in_range(v["date"], since, until):
                v["source"], v["source_label"] = "invoices", f"发票识别 #{d['id']}"
                out.append((f"doc:{d['id']}", v))
    if "receipts" in sources or "orders" in sources:
        data = await idata.load(eid, until)
        orders = {o["ref"]: o for o in data["orders"]}
        if "receipts" in sources:
            for p in data["payments"]:
                o = orders.get(p["order_ref"]) or {}
                if not p.get("paid_date") or not (since <= p["paid_date"] <= until):
                    continue
                hidden = str(p["order_ref"]).startswith("ecom:") and compute_guard.rx_hit([str(o.get("item_text") or "")], names)
                v = from_receipt(str(o.get("customer") or ""), p["amount"], p["paid_date"], str(o.get("no") or ""), hidden, lang)
                v["source"], v["source_label"] = "receipts", "收款对账"
                v["rx_ctx"] = str(o.get("item_text") or "")[:400]     # 这张单的商品（只留着给 rejudge 判·界面不出）
                out.append((f"recon:{p['order_ref']}", v))
        if "orders" in sources:
            for o in data["orders"]:
                if o["source"] != "lucia" or o["status"] not in _REV_STATUS or o.get("amount") is None or o["date"] is None:
                    continue
                if not (since <= o["date"] <= until):
                    continue
                v = from_order(o["customer"], o["amount"], o["date"], o["no"], lang)
                v["source"], v["source_label"] = "orders", "订单"
                out.append((f"order:{o['no']}", v))
    return out


def _attach(v: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    for ln in v.get("lines") or []:
        ln["code"] = "" if ln["key"] == "suspense" else str(cfg["codes"].get(ln["key"]) or "")
        ln["name"] = account_name(ln["key"], cfg)
    v["balanced"] = balanced(v.get("lines") or [])
    return v


async def draft_from_sources(eid: Any, user: dict[str, Any], *, sources: tuple[str, ...] = ("invoices", "receipts"),
                             since: date | None = None, until: date | None = None) -> dict[str, Any]:
    """起草一批（同一来源只起草一次·放弃过的不再起草）。返回 {created, skipped_existing, hidden, unbalanced}。"""
    from poc_pharma.shared import biz_store
    srcs = tuple(s for s in sources if s in SOURCES) or ("invoices", "receipts")
    until = until or _now().date()
    since = since or (until - timedelta(days=31))
    cfg = await get_cfg(eid)
    have = {str(d.get("ref")) for d in await biz_store.store().list(KIND, eid, limit=2000)}
    created = existing = hidden = unbalanced = 0
    for ref, v in await candidates(eid, srcs, since, until, lang_of(cfg)):
        if ref[:80] in have:
            existing += 1
            continue
        v = _attach(v, cfg)
        v.update(**byline.stamp(user), at=_now().isoformat(), ai=False)
        await biz_store.store().insert(KIND, eid, v, status="draft", ref=ref[:80],
                                       owner_uid=int(user.get("user_id") or 0) or None)
        have.add(ref[:80])
        created += 1
        hidden += 1 if v.get("hidden") else 0
        unbalanced += 0 if v["balanced"] or v.get("hidden") else 1
    _audit("voucher_drafted", eid=eid, created=created, sources=list(srcs))
    return {"created": created, "skipped_existing": existing, "hidden": hidden, "unbalanced": unbalanced,
            "since": since.isoformat(), "until": until.isoformat(), "sources": list(srcs)}


def rejudge(doc: dict[str, Any], names: set[str] | None) -> dict[str, Any]:
    """名单后来才变（记录项）：隐藏标记是起草那一刻定的，之后老板才把品类列进红线的不会重判。读 / 改 / 导出之前按**此刻**的受
    管制品名单再判一遍：名单读不到，或这张凭证的往来单位 / 摘要 / 商品里有名单上的名字→ 当作「涉及受管制品」（金额不出、
    不能改、不能导出）。只会更严；已经隐藏的原样；不改库里存的草稿。"""
    from poc_pharma.shared import compute_guard
    d = doc.get("data") or {}
    if d.get("hidden"):
        return doc
    texts = [str(d.get("party") or ""), str(d.get("summary") or ""), str(d.get("rx_ctx") or ""),
             *[str(x) for x in (d.get("items") or [])], *[str(ln.get("aux") or "") for ln in (d.get("lines") or [])]]
    if not compute_guard.rx_hit(texts, names):
        return doc
    nd = {**d, "hidden": True, "lines": [{**ln, "amount": None} for ln in (d.get("lines") or [])],
          "notes": [*[n for n in (d.get("notes") or []) if n != NOTE_RX], NOTE_RX]}
    return {**doc, "data": nd}


async def _names_now() -> set[str] | None:
    from poc_pharma.shared import insights_data as idata
    return await idata.restricted_names()


def view(doc: dict[str, Any]) -> dict[str, Any]:
    d = doc.get("data") or {}
    return {"id": doc["id"], "ref": doc.get("ref"), "status": doc.get("status"),
            **{k: d.get(k) for k in ("date", "direction", "party", "summary", "lines", "notes", "hidden", "balanced", "ai",
                                     "source", "source_label", "by", "at", "exported_at", "exported_fmt", "items")},
            # 署名的账号号：只给 byline.show() 现查用，show() 用完即去掉、不出接口
            **({"by_uid": d["by_uid"]} if d.get("by_uid") is not None else {})}


async def shown[V: (dict[str, Any], list[dict[str, Any]])](v: V) -> V:
    """视图（一张或一组）出接口前过一遍署名（shared/byline）。"""
    await byline.show(v)
    return v


async def list_vouchers(eid: Any, status: str = "") -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    st = (status,) if status in ("draft", "exported", "discarded") else ("draft", "exported")
    names = await _names_now()
    return await shown([view(rejudge(x, names)) for x in await biz_store.store().list(KIND, eid, status=st, limit=500)])


async def get(eid: Any, vid: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(KIND, eid, int(vid))
    if not doc:
        raise LookupError(MSG["not_found"])
    return dict(rejudge(dict(doc), await _names_now()))


async def edit(eid: Any, user: dict[str, Any], vid: int, lines: list[dict[str, Any]], summary: str | None = None) -> dict[str, Any]:
    """会计改科目 / 借贷 / 金额 / 摘要（改完必须借贷平衡；受管制品那张不许填金额）。"""
    from poc_pharma.shared import biz_store
    doc = await get(eid, vid)
    if doc.get("status") not in ("draft", "exported"):
        raise ValueError(MSG["state"])
    d = dict(doc.get("data") or {})
    if d.get("hidden"):
        raise ValueError(MSG["hidden"])
    cfg = await get_cfg(eid)
    clean = []
    for ln in lines[:40]:
        key, side = str(ln.get("key") or ""), str(ln.get("side") or "")
        amt = core._dec(ln.get("amount"))
        if key not in ACCOUNTS or side not in ("debit", "credit") or amt is None or amt <= 0:
            raise ValueError(MSG["bad_line"])
        clean.append(_line(side, key, amt, str(ln.get("aux") or "")))
    if not balanced(clean):
        raise ValueError(MSG["unbalanced"])
    d["lines"] = clean
    if summary is not None:
        d["summary"] = str(summary).strip()[:120]
    d["notes"] = [n for n in d.get("notes") or [] if n not in (NOTE_SUSPENSE, NOTE_TAX, NOTE_MISMATCH)]
    d.update(**byline.stamp(user, "edited_by"), at=_now().isoformat(), ai=False)
    d = _attach(d, cfg)
    await biz_store.store().update(KIND, eid, doc["id"], {"status": "draft", "data": d})
    return await shown(view(await get(eid, vid)))


async def discard(eid: Any, vid: int) -> None:
    from poc_pharma.shared import biz_store
    doc = await get(eid, vid)
    await biz_store.store().update(KIND, eid, doc["id"], {"status": "discarded"})


async def suggest(eid: Any, vids: list[int]) -> dict[str, Any]:
    """AI 在固定费用科目里选一个（只给品名与卖方·不给金额）。调用方先过积分闸、钉好计费。选不出 → 不动。"""
    import json

    from poc_pharma.shared import biz_llm, biz_store
    cfg = await get_cfg(eid)
    done = 0
    for vid in vids[:20]:
        doc = await biz_store.store().get(KIND, eid, int(vid))
        if not doc or doc.get("status") != "draft":
            continue
        d = dict(doc.get("data") or {})
        if d.get("hidden") or not any(ln.get("key") == "suspense" for ln in d.get("lines") or []):
            continue
        material, _t = biz_llm.as_material(json.dumps({"卖方": d.get("party"), "品名": d.get("items") or []}, ensure_ascii=False))
        system = ("你是会计助手。根据采购发票的卖方和品名，从这几个科目里选一个最合适的：" +
                  "；".join(f"{k}={ACCOUNTS[k][0]}" for k in EXPENSE_KEYS) +
                  "。拿不准就选 exp_admin。输出 JSON：{\"key\": \"科目代号\", \"why\": \"一句话理由（不超过 40 字）\"}。")
        res = await biz_llm.structure(eid, system, material, purpose=AGENT, max_tokens=200, tag="invoice")
        key = str((res or {}).get("key") or "")
        if key not in EXPENSE_KEYS:
            continue
        for ln in d["lines"]:
            if ln["key"] == "suspense":
                ln["key"] = key
        why = str((res or {}).get("why") or "")[:60]
        d["notes"] = [n for n in d.get("notes") or [] if n != NOTE_SUSPENSE] + [f"费用科目是 AI 建议的（{ACCOUNTS[key][0]}·{why}），请核对。"]
        d["ai"] = True
        d = _attach(d, cfg)
        await biz_store.store().update(KIND, eid, doc["id"], {"data": d})
        done += 1
    return {"suggested": done}


def _audit(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


# ═══════════════════════════ Atlas 的工具（对话里说一句起草）═══════════════════════════
VOUCHER_TOOL_SCHEMA: dict[str, Any] = {
    "name": TOOL,
    "description": (
        "按规则起草凭证草稿（科目 + 借贷 + 摘要）：来源是确认过的发票识别结果、收款对账里配上的流水、（可选）订单确认收入。"
        "只出凭证草稿、不入账，永远不写进任何会计软件；起草好的在「凭证草稿」页预览、改、导出成会计软件能导入的文件。"
        "对用户说的时候一律叫「凭证草稿」。"
        "同一张单据只起草一次。仅当老板 / 经理说「起草凭证 / 做凭证 / 把发票做成凭证」时调用。"
        "不要用于：查销售额（analyze_sales）、月结（finance_monthly_close）、对账（finance_ledger_reconcile）。"
        "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
    ),
    "input_schema": {"type": "object", "properties": {
        "since": {"type": "string", "description": "开始日期 YYYY-MM-DD（不传 = 最近 31 天）"},
        "until": {"type": "string", "description": "结束日期 YYYY-MM-DD（不传 = 今天）"},
        "sources": {"type": "array", "items": {"type": "string", "enum": list(SOURCES)},
                    "description": "来源：invoices=发票 / receipts=收款 / orders=订单确认收入（不传 = 发票 + 收款）"},
    }},
}


async def voucher_draft_tool(since: str = "", until: str = "", sources: list[str] | None = None, **_: Any) -> dict[str, Any]:
    from poc_pharma.shared import operator_context, rbac, tenant
    if not rbac.sees_factory_price():
        return {"error": "凭证起草只给老板和经理（出厂口径）"}
    eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    if not enabled(eid):
        return {"error": MSG["off"]}

    def _d(s: str) -> date | None:
        try:
            return date.fromisoformat(str(s or "").strip()[:10]) if s else None
        except ValueError:
            return None
    r = await draft_from_sources(eid, {"name": "Atlas（对话里起草）"}, sources=tuple(sources or ()) or ("invoices", "receipts"),
                                 since=_d(since), until=_d(until))
    r["note"] = "只出了凭证草稿，没有入账，也没有写进任何会计软件；到「凭证草稿」页核对科目、改好后导出给会计导入。"
    return r


__all__ = ["ACCOUNTS", "FLAG", "KIND", "MSG", "SOURCES", "STANDARDS", "TOOL", "VOUCHER_TOOL_SCHEMA", "balanced", "can_use",
           "draft_from_sources", "edit", "enabled", "from_invoice", "from_order", "from_receipt", "get_cfg", "list_vouchers",
           "set_cfg", "suggest", "view", "voucher_draft_tool"]
