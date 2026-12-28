"""业务全景·凭证驱动的业务状态（纯函数·只许标准库）。

通用流程「签约 → 交付 → 验收 → 开票 → 回款」：每一步规定**什么算凭证**，当前走到哪一步按凭证算，不靠谁说了算。
  - 验收 = 签字验收单 / 客户书面确认（单据来源，或负责人登记时注明了凭证）；电商平台上买家「确认收货」也算；
    ERP / Lucia / CRM 只写了「已验收」而没有凭证 → 「系统记为已验收，但缺验收凭证」（声称·不算走到）；
  - 开票 = 发票记录（Lucia / 进销存财务 / 发票单据）；回款 = 流水 / 对账记录（进销存财务 / 电商平台收款 / 银行回单·对账单）；
  - 交付 = 系统里的发货 / 交付记录、送货单、快递单；签约 = 合同（单据）或业务系统的签约记录。
  - 状态字「完成 / completed」落在「交付」这一步（ERP 的「完成」通常是交付完成，不等于客户验收过）；
  - 客户聊天、外部 AI 买家说的「还没验收」「已经付了」只当信号，列出来、不改步骤。
流程定义是**数据**（FLOWS）：行业包按 JINNANG_INDUSTRY 覆盖（INDUSTRY_FLOWS / register_industry_flow），企业规矩只能把某一步要的凭证收窄；
每一步留着 `expect_days`（预期天数·C2 冲突识别 / 到期追凭证用·出厂 None）。
"""
from __future__ import annotations

import copy
import os
import re
import unicodedata
from typing import Any

from poc_pharma.shared import bizview_policy as pol

DOC_KIND_CN: dict[str, str] = {
    "contract": "签字合同", "acceptance_form": "签字验收单", "customer_confirmation": "客户书面确认",
    "delivery_note": "送货单", "express": "快递单", "invoice": "发票", "bank_slip": "银行回单 / 流水",
    "statement": "对账单", "business_license": "营业执照", "business_card": "名片",
}

# 每步：key / label / fields（哪些字段说的是这一步）/ proof（什么算凭证：来源 + 可选的凭证种类）/ expect_days
FLOWS: dict[str, dict[str, Any]] = {
    "b2b": {
        "label": "签约 → 交付 → 验收 → 开票 → 回款", "kinds": ["project", "contract", "order"],
        "steps": [
            {"key": "signed", "label": "签约", "fields": ["signed_at"], "expect_days": None, "voucher": "签字的合同",
             "proof": [{"source": "doc", "doc_kinds": ["contract"]}, {"source": "lucia"}, {"source": "erp:*"},
                       {"source": "crm:*"}, {"source": "human", "doc_kinds": ["contract"]}]},
            {"key": "delivered", "label": "交付", "fields": ["delivered_at", "shipped_at"], "expect_days": None, "voucher": "交付记录或发货单",
             "proof": [{"source": "lucia"}, {"source": "erp:*"}, {"source": "ecom:*"}, {"source": "logistics:*"},
                       {"source": "doc", "doc_kinds": ["delivery_note", "express"]},
                       {"source": "human", "doc_kinds": ["delivery_note", "express"]}]},
            {"key": "accepted", "label": "验收", "fields": ["accepted_at"], "expect_days": 7, "voucher": "验收单或客户书面确认",
             "proof": [{"source": "doc", "doc_kinds": ["acceptance_form", "customer_confirmation"]},
                       {"source": "human", "doc_kinds": ["acceptance_form", "customer_confirmation"]},
                       {"source": "ecom:*"}]},
            {"key": "invoiced", "label": "开票", "fields": ["invoiced_at", "invoice_no"], "expect_days": 7, "voucher": "发票",
             "proof": [{"source": "lucia"}, {"source": "erp:*"}, {"source": "doc", "doc_kinds": ["invoice"]},
                       {"source": "human", "doc_kinds": ["invoice"]}]},
            {"key": "paid", "label": "回款", "fields": ["paid_at", "payment_ref"], "expect_days": 30, "voucher": "银行流水或回款记录",
             "proof": [{"source": "lucia"}, {"source": "erp:*"}, {"source": "ecom:*"}, {"source": "bank:*"},
                       {"source": "doc", "doc_kinds": ["bank_slip", "statement"]},
                       {"source": "human", "doc_kinds": ["bank_slip", "statement"]}]},
        ],
    },
    # 电商订单：先付款再发货，买家确认收货＝验收（平台记录本身就是买家的确认）
    "ecom": {
        "label": "付款 → 发货 → 确认收货", "kinds": ["order"],
        "steps": [
            {"key": "paid", "label": "付款", "fields": ["paid_at"], "expect_days": None,
             "proof": [{"source": "ecom:*"}, {"source": "lucia"}, {"source": "erp:*"}]},
            {"key": "delivered", "label": "发货", "fields": ["shipped_at", "delivered_at"], "expect_days": None,
             "proof": [{"source": "ecom:*"}, {"source": "lucia"}, {"source": "erp:*"},
                       {"source": "doc", "doc_kinds": ["express", "delivery_note"]}]},
            {"key": "accepted", "label": "确认收货", "fields": ["accepted_at"], "expect_days": None,
             "proof": [{"source": "ecom:*"}, {"source": "doc", "doc_kinds": ["customer_confirmation"]},
                       {"source": "human", "doc_kinds": ["customer_confirmation"]}]},
        ],
    },
}
# 每步「做完了 / 没做完」的说法（C2 冲突识别解析状态用·原在 bizview_flow.GENERIC_FLOW·搬来与流程同一处维护）。C1 自己的
# status_step 仍用下面的 STATUS_STEP / NEG_STEP（含 CRM / 电商状态码）——两套解析各管各的，数据都在这个文件里。
STATUS_PHRASES: dict[str, dict[str, list[str]]] = {
    "signed": {
        "done": [
            "已签约", "签约完成", "合同已签", "已签合同", "已签订", "签了合同", "signed", "contracted", "contract signed",
            "ditandatangani",
        ],
        "not": [
            "未签约", "没签约", "还没签", "未签合同", "没签合同", "待签约", "not signed", "unsigned", "belum ditandatangani",
        ],
    },
    "delivered": {
        "done": [
            "已交付", "交付完成", "项目完成", "已完成", "完成了", "已发货", "已送达", "已到货", "已完工", "完工", "delivered", "completed",
            "shipped", "done", "finished", "selesai", "dihantar",
        ],
        "not": [
            "未交付", "没交付", "还没交付", "未发货", "没发货", "还没发货", "未完成", "没完成", "还没完成", "进行中", "施工中", "未完工",
            "not delivered", "in progress", "not completed", "not shipped", "not done", "not finished",
            "not yet delivered", "belum selesai", "belum dihantar",
        ],
    },
    "accepted": {
        "done": [
            "已验收", "验收通过", "验收完成", "完成验收", "验收合格", "已确认收货", "客户已确认", "客户已签收", "已签收", "accepted", "signed off",
            "acceptance confirmed", "diterima",
        ],
        "not": [
            "未验收", "没验收", "还没验收", "未完成验收", "没完成验收", "还没完成验收", "验收未通过", "验收不通过", "待验收", "待整改", "整改中", "没通过验收",
            "not accepted", "acceptance pending", "pending acceptance", "rejected", "belum diterima",
        ],
    },
    "invoiced": {
        "done": [
            "已开票", "发票已开", "开票完成", "已开发票", "invoiced", "invoice issued", "invois dikeluarkan",
        ],
        "not": [
            "未开票", "没开票", "还没开票", "待开票", "not invoiced", "belum diinvois",
        ],
    },
    "paid": {
        "done": [
            "已回款", "已付款", "已收款", "款已到", "已结清", "已到账", "paid", "payment received", "settled", "dibayar",
        ],
        "not": [
            "未回款", "没回款", "还没回款", "未付款", "没付款", "还没付款", "未收款", "待付款", "欠款", "逾期", "unpaid", "overdue",
            "outstanding", "belum dibayar",
        ],
    },
}


# 行业包覆盖：{行业包名: {流程名: 流程}}（按 env JINNANG_INDUSTRY 取；没有 = 用通用的）
INDUSTRY_FLOWS: dict[str, dict[str, dict[str, Any]]] = {}

# 状态字 → 步骤（归一后包含即算）。顺序有讲究：先认更具体的（「已验收」先于「完成」）。
STATUS_STEP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("signed", ("closedwon",)),          # CRM「Closed Won」= 成交，别被下面的 closed 吃掉
    ("closed", ("交易关闭", "已关闭", "已取消", "取消", "closed", "cancelled", "canceled", "refunded", "退款成功", "voided",
                "closedlost", "lost")),
    ("paid", ("已回款", "回款完成", "已收款", "收款完成", "已付款", "已支付", "付款完成", "paid", "settled", "已结清")),
    ("invoiced", ("已开票", "开票完成", "invoiced", "billed")),
    ("accepted", ("已验收", "验收通过", "验收完成", "确认收货", "已收货", "accepted", "signedoff")),
    ("delivered", ("交付完成", "已交付", "已发货", "发货", "运输中", "已完成", "完成", "shipped", "fulfilled", "intransit",
                   "delivered", "completed", "done", "finished")),
    ("signed", ("已签约", "签约", "已成交", "成交", "closedwon", "won", "signed")),
)
# 否定说法（先认）：「未验收 / 还没付款 / unpaid」→ 对应步骤的否定
NEG_STEP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("accepted", ("未验收", "没验收", "没有验收", "尚未验收", "还没验收", "还未验收", "验收不通过", "验收未通过", "拒收",
                  "notaccepted", "rejected")),
    ("paid", ("未付款", "未回款", "未收款", "没付款", "没回款", "没收到款", "还没付", "尚未付款", "待付款", "unpaid", "notpaid",
              "pendingpayment")),
    ("invoiced", ("未开票", "没开票", "尚未开票", "notinvoiced", "uninvoiced")),
    ("delivered", ("未发货", "没发货", "尚未发货", "未交付", "没交付", "notdelivered", "undelivered", "notshipped",
                   "unfulfilled")),
    ("signed", ("未签约", "没签约", "notsigned", "unsigned")),
)
# 「待验收」= 已交付、等验收
PENDING_STEP: tuple[tuple[str, tuple[str, ...]], ...] = (("delivered", ("待验收", "awaitingacceptance")),)


def _norm(s: Any) -> str:
    return re.sub(r"[\s_\-]+", "", unicodedata.normalize("NFKC", str(s or "")).casefold())


def status_step(value: Any, *, source: str = "") -> tuple[str, bool] | None:
    """状态字 → (步骤, 是否否定)。认不出 → None。先认否定（「未验收」「unpaid」），再认「待验收」（= 已交付），再认肯定。
    电商的 completed / 交易成功 = 买家确认收货（验收）。"""
    s = _norm(value)
    if not s:
        return None
    for step, words in NEG_STEP:
        if any(_norm(w) in s for w in words):
            return step, True
    for step, words in PENDING_STEP:
        if any(_norm(w) in s for w in words):
            return step, False
    if pol.family(source) == "ecom" and any(w in s for w in ("completed", "交易成功", "已完成", "确认收货")):
        return "accepted", False
    for step, words in STATUS_STEP:
        if any(_norm(w) in s for w in words):
            return step, False
    return None


def flows_for_industry() -> dict[str, dict[str, Any]]:
    ind = os.getenv("JINNANG_INDUSTRY", "").strip()
    over = INDUSTRY_FLOWS.get(ind) or {}
    return {**FLOWS, **over}


def register_industry_flow(industry: str, name: str, flow: dict[str, Any]) -> None:
    """行业包登记一套流程（校验过才收）。"""
    validate_flow(flow)
    INDUSTRY_FLOWS.setdefault(str(industry), {})[str(name)] = copy.deepcopy(flow)


def validate_flow(flow: dict[str, Any]) -> None:
    steps = flow.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("流程至少要一步")
    keys = [s.get("key") for s in steps]
    if len(set(keys)) != len(keys) or not all(isinstance(k, str) and k for k in keys):
        raise ValueError("步骤 key 要唯一")
    for s in steps:
        for p in s.get("proof") or []:
            if not pol.valid_pattern(p.get("source")) or pol.family(p.get("source", "")) in pol.SIGNAL_ONLY | {"ai"}:
                raise ValueError("凭证来源不合规（聊天 / 外部 AI / AI 摘要不能当凭证）")
        if s.get("expect_days") is not None and not isinstance(s.get("expect_days"), (int, float)):
            raise ValueError("expect_days 要是数字")



def status_flow(flow: dict[str, Any], *, key: str = "generic", name: str = "通用业务流程") -> dict[str, Any]:
    """一套流程 → C2 冲突识别 / 追凭证用的形状（每步 key / name / voucher / expect_days / done / not）。原来自己抄了一份流程
    地图（步骤名、凭证、预期天数各写一遍）→ 改成从这里生成，行业包只覆盖这一处。voucher 没写 → 用这一步凭证种类的中文
    名拼；done / not 没写 → 用 STATUS_PHRASES 里同 key 的。"""
    out_steps: list[dict[str, Any]] = []
    for st in flow.get("steps") or []:
        k = str(st.get("key") or "")
        kinds = [d for p in st.get("proof") or [] for d in (p.get("doc_kinds") or [])]
        voucher = st.get("voucher") or "或".join(dict.fromkeys(DOC_KIND_CN.get(d, d) for d in kinds)) or "凭证"
        ph = STATUS_PHRASES.get(k) or {}
        out_steps.append({"key": k, "name": st.get("label") or k, "voucher": voucher, "expect_days": st.get("expect_days"),
                          "done": list(st.get("done") or ph.get("done") or []),
                          "not": list(st.get("not") or ph.get("not") or [])})
    return {"key": key, "name": name, "kinds": list(flow.get("kinds") or []), "steps": out_steps}

def step_doc_kinds(flow: dict[str, Any]) -> dict[str, set[str]]:
    """每一步平台认的凭证种类（企业 evidence 规矩只能在这里面收窄）。"""
    out: dict[str, set[str]] = {}
    for s in flow.get("steps") or []:
        kinds: set[str] = set()
        for p in s.get("proof") or []:
            kinds |= set(p.get("doc_kinds") or [])
        out[s["key"]] = kinds
    return out


def all_step_doc_kinds() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for f in flows_for_industry().values():
        for k, v in step_doc_kinds(f).items():
            out.setdefault(k, set()).update(v)
    return out


def apply_evidence_rules(flow: dict[str, Any], rules: list[dict[str, Any]]) -> dict[str, Any]:
    """企业 evidence 规矩：某一步只认这几种凭证 → 只留带这些凭证种类的 proof（种类取交集）；不带凭证种类的 proof 去掉。
    收窄后某一步一条 proof 都不剩 → 这条规矩对这套流程不生效（保持平台口径，宁可不收窄也不让一步永远走不到）。"""
    f = copy.deepcopy(flow)
    for r in rules:
        if r.get("type") != "evidence":
            continue
        req = set(r.get("require") or [])
        for s in f["steps"]:
            if s["key"] != r.get("step"):
                continue
            narrowed = []
            for p in s.get("proof") or []:
                ks = set(p.get("doc_kinds") or []) & req
                if ks:
                    narrowed.append({**p, "doc_kinds": sorted(ks)})
            if narrowed:
                s["proof"] = narrowed
                s["rule_applied"] = True
    return f


def choose_flow(kind: str, sources: set[str], flows: dict[str, dict[str, Any]] | None = None) -> tuple[str, dict[str, Any]] | None:
    """实体类型 + 它出现过的来源 → 用哪套流程。电商平台上的订单 → 电商流程；客户 / 产品不走流程。"""
    fl = flows or flows_for_industry()
    if kind == "order" and any(pol.family(s) == "ecom" for s in sources) and "ecom" in fl:
        return "ecom", fl["ecom"]       # 电商平台上的订单（对账流水 / 快递单补进来的也算这一单）
    for name, f in fl.items():
        if name == "ecom":
            continue
        if kind in (f.get("kinds") or []):
            return name, f
    return None


def _truthy(v: Any) -> bool:
    if v is None or v is False:
        return False
    if isinstance(v, str):
        return bool(v.strip()) and _norm(v) not in ("false", "0", "no", "否", "未", "none", "null")
    return bool(v)


def _indicates(step: dict[str, Any], a: dict[str, Any]) -> tuple[bool, bool] | None:
    """这条断言说的是不是这一步：(是, 否定)；不相干 → None。"""
    f = a.get("field")
    v = a.get("value")
    if f in (step.get("fields") or []):
        if isinstance(v, bool) and not v:
            return True, True
        if isinstance(v, str):
            ss = status_step(v, source=a.get("source", ""))
            if ss and ss[0] == step["key"] and ss[1]:
                return True, True
        return (True, False) if _truthy(v) else None
    if f in ("status", "stage"):
        ss = status_step(v, source=a.get("source", ""))
        if ss and ss[0] == step["key"]:
            return True, ss[1]
    return None


def _proof_ok(step: dict[str, Any], a: dict[str, Any]) -> bool:
    ev = a.get("evidence") or {}
    dk = str(ev.get("doc_kind") or "")
    for p in step.get("proof") or []:
        if not pol.matches(a.get("source", ""), p.get("source", "")):
            continue
        kinds = p.get("doc_kinds")
        if kinds and dk not in kinds:
            continue
        return True
    return False


def _ts(a: dict[str, Any]) -> float:
    return float(a.get("as_of") or a.get("recorded_at") or 0)


def evaluate(flow: dict[str, Any], assertions: list[dict[str, Any]]) -> dict[str, Any]:
    """按凭证算每一步：done（有凭证）/ claimed（系统或人说了、缺规定凭证）/ disputed（有凭证但之后又有凭证级的否定）/ todo。
    返回 {steps:[…], current, current_label, gaps:[…], closed, why}。assertions 已去掉作废的。"""
    steps_out: list[dict[str, Any]] = []
    closed = None
    for a in assertions:
        if a.get("field") in ("status", "stage"):
            ss = status_step(a.get("value"), source=a.get("source", ""))
            if ss and ss[0] == "closed" and not ss[1] and pol.family(a.get("source", "")) not in pol.SIGNAL_ONLY | {"ai"}:
                if closed is None or _ts(a) > _ts(closed):
                    closed = a
    for st in flow.get("steps") or []:
        proofs: list[dict[str, Any]] = []
        claims: list[dict[str, Any]] = []
        signals: list[dict[str, Any]] = []
        negs: list[dict[str, Any]] = []
        for a in assertions:
            ind = _indicates(st, a)
            if ind is None:
                continue
            fam = pol.family(a.get("source", ""))
            if fam in pol.SIGNAL_ONLY or fam == "ai":
                signals.append(a)
                continue
            _yes, neg = ind
            ok = _proof_ok(st, a)
            if neg:
                if ok:
                    negs.append(a)
                else:
                    signals.append(a)
                continue
            (proofs if ok else claims).append(a)
        latest_proof = max(proofs, key=_ts) if proofs else None
        latest_neg = max(negs, key=_ts) if negs else None
        if latest_proof and latest_neg and _ts(latest_neg) > _ts(latest_proof):
            state = "disputed"
        elif latest_proof:
            state = "done"
        elif latest_neg:
            state = "disputed"
        elif claims:
            state = "claimed"
        else:
            state = "todo"
        need = [DOC_KIND_CN.get(k, k) for p in st.get("proof") or [] for k in (p.get("doc_kinds") or [])]
        need_src = [pol.SOURCES.get(p["source"], pol.source_label(p["source"])) for p in st.get("proof") or []
                    if not p.get("doc_kinds")]
        why = _step_why(st, state, latest_proof, claims, latest_neg, signals, need, need_src)
        steps_out.append({"key": st["key"], "label": st["label"], "state": state, "expect_days": st.get("expect_days"),
                          "proof_ids": [a["id"] for a in proofs if a.get("id") is not None],
                          "claim_ids": [a["id"] for a in claims if a.get("id") is not None],
                          "signal_ids": [a["id"] for a in signals if a.get("id") is not None],
                          "dispute_ids": [a["id"] for a in negs if a.get("id") is not None],
                          "at": _ts(latest_proof) if latest_proof else None, "why": why,
                          "needs": list(dict.fromkeys(need + need_src))})
    done_idx = [i for i, s in enumerate(steps_out) if s["state"] == "done"]
    cur = steps_out[max(done_idx)] if done_idx else None
    gaps = [s for i, s in enumerate(steps_out) if done_idx and i < max(done_idx) and s["state"] != "done"]
    if closed:
        why = f"已关闭（{pol.source_label(closed.get('source', ''))}记为「{str(closed.get('value'))[:20]}」）"
    elif cur:
        why = f"凭证已到「{cur['label']}」这一步"
        if gaps:
            why += "；但前面" + "、".join(f"「{g['label']}」" for g in gaps) + "还缺凭证"
    else:
        claimed = [s for s in steps_out if s["state"] == "claimed"]
        why = "还没有任何一步有凭证" + (f"（系统里写了「{claimed[-1]['label']}」但缺凭证）" if claimed else "")
    return {"steps": steps_out, "current": cur["key"] if cur else None, "current_label": cur["label"] if cur else "",
            "gaps": [g["key"] for g in gaps], "closed": bool(closed), "why": why}


def _step_why(st: dict[str, Any], state: str, proof: dict[str, Any] | None, claims: list[dict[str, Any]],
              neg: dict[str, Any] | None, signals: list[dict[str, Any]], need: list[str], need_src: list[str]) -> str:
    lab = st["label"]
    if state == "done" and proof:
        dk = (proof.get("evidence") or {}).get("doc_kind")
        what = DOC_KIND_CN.get(str(dk), "") if dk else ""
        out = f"「{lab}」有凭证：{pol.source_label(proof.get('source', ''))}" + (f"（{what}）" if what else "")
    elif state == "disputed" and neg:
        out = f"「{lab}」有凭证级的否定说法：{pol.source_label(neg.get('source', ''))}记为「{str(neg.get('value'))[:30]}」"
    elif state == "claimed" and claims:
        c = max(claims, key=_ts)
        req = "、".join(dict.fromkeys(need + need_src)) or "规定的凭证"
        out = f"{pol.source_label(c.get('source', ''))}记为「{lab}」，但没有{req}，不算走到这一步"
    else:
        req = "、".join(dict.fromkeys(need + need_src)) or "凭证"
        out = f"「{lab}」还没有凭证（要：{req}）"
    if signals:
        out += f"；另有 {len(signals)} 条聊天 / 外部说法只当信号"
    return out


__all__ = ["DOC_KIND_CN", "FLOWS", "INDUSTRY_FLOWS", "STATUS_PHRASES", "STATUS_STEP", "status_flow", "all_step_doc_kinds", "apply_evidence_rules",
           "choose_flow", "evaluate", "flows_for_industry", "NEG_STEP", "register_industry_flow", "status_step", "step_doc_kinds",
           "validate_flow"]
