"""毛利审批闸（价格补充）——报价单/合同出单前的最后一道钱闸。

任一行成交价低于出厂价、或毛利率 (单价-出厂)/单价 < QUOTE_MIN_MARGIN_PCT（默认 0=只看「低于出厂价」）：
- 老板发起 → 照出单，但回执带 `margin_warnings`（老板能看底价，明细含数字）；
- 其他人发起（含认不出角色/系统调用）→ **不出单**，返回 {"status": "needs_approval", …} 并建审批单
  （沿用 approval_gate.submit·老板批准后 resume_after_approval 原句重发 → 本闸先 consume_approved
  核销放行一次 → 出单）。审批单任务句**不带任何金额**（出厂价只给老板/经理·#3）。
价格红线正交：受管制品类在 lookup_price 已是 None 价、不会进到这里；本模块只碰非管制品的成交价与出厂价。
不改 lookup_price。
"""
from __future__ import annotations

import os
from typing import Any


def _min_margin_pct() -> float:
    try:
        return max(0.0, float(os.getenv("QUOTE_MIN_MARGIN_PCT", "0") or 0))
    except ValueError:
        return 0.0


def _f(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def check_margin(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """纯函数：每行 {name, unit_price, factory} → 违规清单 [{name, label, detail}]。

    label 只有两种人话（不含数字·可进审批单）；detail 含数字（只给老板）。
    factory 缺失/非数 → 该行跳过（没有底价就没法判·不冤枉）。
    """
    min_pct = _min_margin_pct()
    out: list[dict[str, Any]] = []
    for ln in lines:
        unit, fac = _f(ln.get("unit_price")), _f(ln.get("factory"))
        if unit is None or fac is None:
            continue
        name = str(ln.get("name") or "")
        if unit < fac:
            out.append({"name": name, "label": "成交价低于出厂价",
                        "detail": f"{name}：成交价 {unit:,.2f} 低于出厂价 {fac:,.2f}"})
            continue
        if min_pct > 0 and unit > 0:
            pct = (unit - fac) / unit * 100
            if pct < min_pct:
                out.append({"name": name, "label": "毛利率低于下限",
                            "detail": f"{name}：毛利率 {pct:.1f}% 低于下限 {min_pct:g}%"})
    return out


def _role() -> tuple[str, str]:
    try:
        from poc_pharma.shared import rbac
        subj = rbac.subject_key()
        return subj, (rbac.role_of(subj) if subj else "")
    except Exception:  # noqa: BLE001
        return "", ""


def _chat_id() -> str:
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        return current_chat_id.get() or ""
    except Exception:  # noqa: BLE001
        return ""


async def margin_gate(lines: list[dict[str, Any]], *, doc_label: str, customer_id: str,
                      customer_name: str, agent: str = "sales") -> tuple[dict[str, Any] | None, list[str]]:
    """返回 (拦截回执|None, 老板可见警告列表)。

    拦截回执非 None 时调用方**不出单**、原样返回它；None 时照出单（老板时附 warnings）。
    任何意外异常 → fail-open 返回 (None, [])：毛利闸是附加门，绝不让报价/合同因它崩掉。
    """
    try:
        issues = check_margin(lines)
        if not issues:
            return None, []
        _, role = _role()
        if role == "boss":
            return None, [i["detail"] for i in issues]
        labels = "、".join(sorted({i["label"] for i in issues}))
        names = "、".join(i["name"] for i in issues)
        who = f"{customer_id}（{customer_name}）" if customer_id else customer_name
        task = f"【{doc_label}审批】给客户 {who}出{doc_label}：{names}（{labels}）"
        chat_id = _chat_id()
        from poc_pharma.shared import approval_gate
        _ok = await approval_gate.consume_approved(chat_id, task)
        # 放行窗命中（grace）不再直接当放行——必须是刚批的那张单的同一句话
        if _ok and (not _ok.get("grace") or await approval_gate.grace_matches(chat_id, task)):
            return None, []                               # 老板刚批过·续办这一次
        base = {"status": "needs_approval", "doc": doc_label,
                "margin_issues": [{"name": i["name"], "label": i["label"]} for i in issues]}
        if os.getenv("APPROVAL_GATE", "1") == "0":        # 单测/显式关门 → 不建单也不放行
            return {**base, "reply": f"本单有产品{labels}，{doc_label}须经老板审批；当前审批门已关闭，请老板本人来出单。"}, []
        if not chat_id:   # 没有来源会话的单批了也续办不了、没人可回执（同 attach_approval_ticket 口径·不建单）
            return {**base, "reply": f"本单有产品{labels}，{doc_label}须经老板审批；这次请求认不出来源会话，"
                                     "没法提交审批单——请在对话里重新发起，或请老板本人来出单。"}, []
        try:
            # 建单时一并记下发起人网页身份（submit 从本次请求取）：批准后续办按本人身份走权限与底价裁剪组织架构：低于出厂价 / 毛利
            # 下限 = 价格红线（永不下放）→ 标红线类，永远只老板批（不按上级走）
            ticket = await approval_gate.submit(chat_id, agent, task, f"{doc_label}毛利须经老板审批",
                                                measure={"item": "margin_redline"})
        except approval_gate.NoEnterpriseError:
            return {**base, "reply": f"本单有产品{labels}，{doc_label}须经老板审批。{approval_gate.NO_ENTERPRISE_HINT}"}, []
        except Exception as exc:  # noqa: BLE001
            return {**base, "status": "error",
                    "reply": f"本单有产品{labels}，须经老板审批，但审批单没建起来（{type(exc).__name__}），请稍后再试。"}, []
        return {**base, "ticket": ticket,
                "reply": (f"本单有产品{labels}（{names}），{doc_label}须经老板审批后才能出；"
                          f"已提交审批单 #{ticket}，老板批准后我会自动继续办，不用再发一遍。")}, []
    except Exception as exc:  # noqa: BLE001
        print(f"[margin_gate] 毛利闸异常(放行·不拦单): {type(exc).__name__}")
        return None, []
