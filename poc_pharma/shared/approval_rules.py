"""C6-4 审批规则积木 + C6-6 会签（讨论定的「配置式，不是自由搭流程」第 ③ 层）。

老板设「条件 → 动作」：
- 条件只许固定五种（同一条规则里几样都要满足）：金额区间 / 客户类别 / 产品类别 / 发起人所在部门（含下级部门）/ 单子类型；
- 动作只许三种：**指定审批人**（交给这位批·他额度够就能终审，不够就同意后交老板）/ **追加一级**（这位先过目·只能同意并上送或驳回）/
  **需要会签**（这几位**依次**都同意才往下走·任一驳回即整单驳回·谁批了谁没批写进回执）。

硬规矩：
- **永不下放类与受管制品不受规则影响**：删除账户 / 对外发布 / 红线类单（org_route.never_delegate 第一行就回 legacy）；
  单子里出现受管制品类名（宽名单 `compute_guard.restricted_names`·读不到当出现＝从严）或风控第一行（合规核验）→ 这张单不看规则；
- **规则只会加人、换人，不会少要老板**：最后一级永远是额度覆盖的人或老板层；追加 / 会签的人一律只能「同意并上送」；指
  定的人不在组织里 / 已停用 / 离开 → 交老板（宁严）；会签人里有发起人本人 → 跳过他（自己不能批自己）；
- **没设规则 = 逐字节同原来**（org_route.plan 不进这里·锁对拍）；规则在建单那一刻按「事实」算一次，事实记在审批步的 power 里
  （`rf`），组织变动 / 规则改动后的重算用同一份事实（不重新读库），在途单跟着最新规则走；
- 规则要先有组织架构（审批人得在组织里）。认不出发起人 / 发起人是老板 → 不看规则（与原来一样只老板批）。
应急总闸 `FF_APPROVAL_RULES`（env·默认开）：关 = 规则一律不算（数据保留）；组织架构总闸 FF_ORG_POLICY 关同样不算。
"""
from __future__ import annotations

import re
from typing import Any

ACTIONS: dict[str, str] = {"assign": "指定审批人", "add_level": "追加一级", "countersign": "需要会签"}
KINDS: dict[str, str] = {"deal": "报价 / 合同 / 成交", "price": "改价", "gift": "客情花费",
                         "outbound": "对外发送（邮件 / 短信）", "other": "其它审批"}
COND_KEYS = ("amount_min", "amount_max", "customer_class", "product_class", "dept_ids", "kinds")
MAX_SIGNERS = 10
MSG: dict[str, str] = {
    "no_org": "先设组织架构：规则里的审批人得在组织里",
    "bad_action": "动作只能是 指定审批人 / 追加一级 / 需要会签",
    "need_cond": "请至少选一个条件（金额区间 / 客户类别 / 产品类别 / 部门 / 单子类型）",
    "bad_amount": "金额要是不小于 0 的数，而且下限不能大于上限",
    "bad_dept": "选的部门不在组织里",
    "bad_kind": "不认识的单子类型",
    "bad_class": "类别写得不对（每项最多 40 个字、最多 10 项）",
    "one_approver": "指定审批人 / 追加一级只能选一位",
    "signers": f"会签要选 2 到 {MAX_SIGNERS} 位不同的人",
    "bad_approver": "选的审批人不在组织里，或账号已停用",
    "boss_only_assign": "老板永远在最后一级，追加一级 / 会签里不用选老板",
    "no_rule": "没有这条规则",
    "name_long": "规则名太长了（最多 80 个字）",
}
_COMPLIANCE_MARK = "合规核验"


def policy_on() -> bool:
    from poc_pharma.shared.feature_flags import ff
    if not ff("APPROVAL_RULES", True):
        return False
    try:
        from poc_pharma.shared import org
        return bool(org.policy_on())
    except Exception:  # noqa: BLE001
        return False


def enabled_rules(eid: int | None) -> list[dict[str, Any]]:
    if eid is None or not policy_on():
        return []
    try:
        from poc_pharma.shared import governance
        return [r for r in governance.rules(eid) if r.get("enabled")]
    except Exception:  # noqa: BLE001
        return []


def active(eid: int | None) -> bool:
    return bool(enabled_rules(eid))


def ever_had_rules(eid: int | None) -> bool:
    """这家企业设过规则没有（含停用的）——审批步回执要不要看会签用（没设过 = 一句库都不多读）。"""
    if eid is None:
        return False
    try:
        from poc_pharma.shared import governance
        return bool(governance.rules(eid))
    except Exception:  # noqa: BLE001
        return False


# ── 事实（建单那一刻算一次）──────────────────────────────────────────────────────────────────
def ticket_kind(agent: str, measure: dict[str, Any] | None) -> str:
    item = str((measure or {}).get("item") or "")
    if item == "deal_amount":
        return "deal"
    if item in ("discount_pct", "price_change_pct"):
        return "price"
    if item == "gift_spend":
        return "gift"
    a = str(agent or "").strip().lower()
    if a in ("price_page", "client"):
        return "price"
    if a == "outbound":
        return "outbound"
    if a == "sales":
        return "deal"
    return "other"


def amount_of(task: str, measure: dict[str, Any] | None) -> float | None:
    """单子的金额（元）：额度类单的数（成交 / 客情）> 原话里带货币写法的最大金额（与风控同一套写法·不看动作词与大额线）。认不出 → None。"""
    m = measure or {}
    if str(m.get("item") or "") in ("deal_amount", "gift_spend"):
        try:
            v = float(m.get("value") or 0) if m.get("value") is not None else -1.0
            if v == v and v >= 0:
                return v
        except (TypeError, ValueError):
            pass
    try:
        from poc_pharma.shared import risk_control
        top = 0.0
        for pat, mult in risk_control._AMOUNT_PATTERNS:
            for mm in pat.finditer(str(task or "")):
                try:
                    top = max(top, float(mm.group(1).replace(",", "")) * mult)
                except ValueError:
                    continue
        return top if top > 0 else None
    except Exception:  # noqa: BLE001
        return None


def sync_facts(agent: str, task: str, reason: str, measure: dict[str, Any] | None) -> dict[str, Any]:
    return {"v": 1, "kind": ticket_kind(agent, measure), "amount": amount_of(task, measure), "cust": [], "prod": [],
            "restricted": _COMPLIANCE_MARK in str(reason or "")}


def _uses(rules: list[dict[str, Any]], key: str) -> bool:
    return any((r.get("cond") or {}).get(key) for r in rules)


async def facts_for(eid: int | None, *, agent: str, task: str, reason: str,
                    measure: dict[str, Any] | None) -> dict[str, Any] | None:
    """建单时调：这家企业没有生效的规则 → None（一句库都不读）。否则算这张单的事实（受管制品类 = 宽名单整份判·读不到当有）。"""
    rules = enabled_rules(eid)
    if not rules:
        return None
    f = sync_facts(agent, task, reason, measure)
    try:
        from poc_pharma.shared import compute_guard
        names = await compute_guard.restricted_names()
        if compute_guard.rx_hit(str(task or ""), names):
            f["restricted"] = True
    except Exception:  # noqa: BLE001 - 判不了 = 当涉及受管制品（不看规则·走原来的路）
        f["restricted"] = True
    if f["restricted"]:
        return f
    if _uses(rules, "customer_class") or _uses(rules, "product_class"):
        cust, prod = await _classes(eid, str(task or ""))
        f["cust"], f["prod"] = cust, prod
    return f


async def _classes(eid: int | None, task: str) -> tuple[list[str], list[str]]:
    """原话里出现的本企业客户 / 产品 → 客户类别（类型 / 等级 / VIP）与产品类别。只读；读不到 → 空（类别条件不命中）。"""
    if not task:
        return [], []
    try:
        from poc_pharma.db.db_client import get_connection
        from poc_pharma.shared.tenant import tenant_and
        cust: set[str] = set()
        prod: set[str] = set()
        async with get_connection() as conn:
            p1: list[Any] = [task]
            f1 = tenant_and(eid, p1)
            for r in await conn.fetch("SELECT customer_type, tier, is_vip FROM customers WHERE char_length(customer_name) >= 2 "
                                      f"AND strpos($1, customer_name) > 0{f1} LIMIT 20", *p1):
                for v in (r["customer_type"], r["tier"]):
                    if v:
                        cust.add(str(v).strip())
                if r["is_vip"]:
                    cust.add("VIP")
            p2: list[Any] = [task]
            f2 = tenant_and(eid, p2)
            for r in await conn.fetch("SELECT category FROM products WHERE char_length(product_name) >= 2 "
                                      f"AND strpos($1, product_name) > 0{f2} LIMIT 20", *p2):
                if r["category"]:
                    prod.add(str(r["category"]).strip())
        return sorted(cust), sorted(prod)
    except Exception:  # noqa: BLE001
        return [], []


async def class_index(eid: int | None) -> tuple[list[tuple[str, list[str]]], list[tuple[str, str]]]:
    """规则试算用：本企业全部客户（名字 → 类别）与产品（名字 → 类别）一次读出，再在内存里逐张单匹配（不逐单查库）。读不到 → 空。"""
    try:
        from poc_pharma.db.db_client import get_connection
        from poc_pharma.shared.tenant import tenant_and
        cust: list[tuple[str, list[str]]] = []
        prod: list[tuple[str, str]] = []
        async with get_connection() as conn:
            p1: list[Any] = []
            f1 = tenant_and(eid, p1)
            for r in await conn.fetch("SELECT customer_name, customer_type, tier, is_vip FROM customers "
                                      f"WHERE char_length(customer_name) >= 2{f1} LIMIT 20000", *p1):
                cl = [str(v).strip() for v in (r["customer_type"], r["tier"]) if v] + (["VIP"] if r["is_vip"] else [])
                cust.append((str(r["customer_name"]), cl))
            p2: list[Any] = []
            f2 = tenant_and(eid, p2)
            for r in await conn.fetch("SELECT product_name, category FROM products "
                                      f"WHERE char_length(product_name) >= 2{f2} LIMIT 20000", *p2):
                if r["category"]:
                    prod.append((str(r["product_name"]), str(r["category"]).strip()))
        return cust, prod
    except Exception:  # noqa: BLE001
        return [], []


def classes_from_index(idx: tuple[list[tuple[str, list[str]]], list[tuple[str, str]]],
                       task: str) -> tuple[list[str], list[str]]:
    cust = sorted({c for name, cl in idx[0] if name and name in task for c in cl})
    prod = sorted({cat for name, cat in idx[1] if name and name in task})
    return cust, prod


def stored_facts(steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    """在途单建单时记下的事实（任何一步的 power.rf）。没有 → None（这张单建单时没有规则·重算也不看规则）。"""
    from poc_pharma.shared.org_policy import jsonb_dict
    for s in steps:
        pw = s.get("power")
        pw = pw if isinstance(pw, dict) else jsonb_dict(pw)
        if pw and isinstance(pw.get("rf"), dict):
            return dict(pw["rf"])
    return None


# ── 匹配与套用（同步·零 IO）─────────────────────────────────────────────────────────────────
def dept_chain(snap: dict[str, Any], requester_uid: int) -> set[int]:
    """发起人主部门及其所有上级部门。"""
    pid = snap["uid_pid"].get(int(requester_uid))
    out: set[int] = set()
    if pid is None:
        return out
    cur = snap["people"][pid].get("dept_id")
    while cur is not None and int(cur) in snap["depts"] and int(cur) not in out and len(out) < 25:
        out.add(int(cur))
        par = snap["depts"][int(cur)].get("parent_id")
        cur = int(par) if par is not None else None
    return out


def matches(rule: dict[str, Any], facts: dict[str, Any], depts: set[int]) -> bool:
    c = rule.get("cond") or {}
    if c.get("amount_min") is not None or c.get("amount_max") is not None:
        a = facts.get("amount")
        if not isinstance(a, (int, float)):
            return False
        if c.get("amount_min") is not None and a < float(c["amount_min"]):
            return False
        if c.get("amount_max") is not None and a > float(c["amount_max"]):
            return False
    if c.get("customer_class") and not set(c["customer_class"]) & set(facts.get("cust") or []):
        return False
    if c.get("product_class") and not set(c["product_class"]) & set(facts.get("prod") or []):
        return False
    if c.get("dept_ids") and not {int(x) for x in c["dept_ids"]} & depts:
        return False
    if c.get("kinds") and str(facts.get("kind") or "") not in c["kinds"]:
        return False
    return True


def matching(eid: int | None, facts: dict[str, Any] | None, snap: dict[str, Any],
             requester_uid: int) -> list[dict[str, Any]] | None:
    """建单 / 重算时给 org_route.plan：None = 这张单不看规则（没有生效的规则 / 没有事实 / 涉及受管制品）；
    [] = 看了，但一条都没命中（步骤里照样记下事实，规则改了以后在途单能跟上）。"""
    if facts is None or facts.get("restricted"):
        return None
    rules = enabled_rules(eid)
    if not rules:
        return None
    depts = dept_chain(snap, requester_uid)
    return [r for r in rules if matches(r, facts, depts)]


def apply(snap: dict[str, Any], steps: list[dict[str, Any]], matched: list[dict[str, Any]], facts: dict[str, Any], *,
          requester_uid: int, measure: dict[str, Any] | None) -> list[dict[str, Any]]:
    """把命中的规则套到算好的审批链上。steps 最后一级 = 能终审的人或老板层（None）。返回新的步骤（每步 power 带事实与规则标记）。"""
    from poc_pharma.shared import org_route
    boss = set(snap.get("boss_uids") or ())
    approvers: list[int | None] = [s["approver_uid"] for s in steps]
    tag: dict[int, dict[str, Any]] = {}
    review: dict[int, dict[str, Any]] = {}

    def valid(u: int) -> bool:
        return org_route.uid_counts(snap, u)

    a = next((r for r in matched if r.get("action") == "assign"), None)
    if a is not None:
        u = (a.get("approver_uids") or [None])[0]
        if u is None or int(u) in boss:
            approvers = [None]
        elif int(u) == int(requester_uid) or not valid(int(u)):
            approvers = [None]                       # 指定的人就是发起人 / 不在组织里 / 停用 → 交老板（宁严）
        else:
            u = int(u)
            approvers = [u] if org_route.covers(snap, u, measure) else [u, None]
            tag[u] = a
    body = list(approvers[:-1])
    final = approvers[-1]
    for r in matched:
        if r.get("action") not in ("add_level", "countersign"):
            continue
        for raw in r.get("approver_uids") or []:
            u = int(raw)
            if u in boss or u == int(requester_uid):
                continue
            if not valid(u):
                final = None                         # 指定要过目的人不在了 → 最后交老板
                continue
            if final is not None and u == final:
                final = None                         # 他要会签 / 过目，就不再当终审人 → 终审交老板
            if u not in body:
                body.append(u)
            review.setdefault(u, r)
    out: list[dict[str, Any]] = []
    for u in body + [final]:
        pw = org_route.power(snap, u, measure) if u is not None else None
        m: dict[str, Any] = dict(pw or {})
        rr = review.get(u) if u is not None else None
        if rr is not None:
            m.update(rule=int(rr["rule_id"]), rule_name=str(rr.get("name") or ""), kind=str(rr["action"]),
                     review_only=True)
        elif u is not None and u in tag:
            m.update(rule=int(tag[u]["rule_id"]), rule_name=str(tag[u].get("name") or ""), kind="assign")
        m["rf"] = facts
        out.append({"approver_uid": u, "power": m})
    return out


def review_only(step: dict[str, Any] | None) -> bool:
    """这一步是不是规则加的「只过目」（追加一级 / 会签）：只能同意并上送或驳回，不能终审。"""
    if not step:
        return False
    from poc_pharma.shared.org_policy import jsonb_dict
    pw = step.get("power")
    pw = pw if isinstance(pw, dict) else jsonb_dict(pw)
    return bool(pw and pw.get("review_only"))


def step_kind(step: dict[str, Any]) -> tuple[str, str] | None:
    from poc_pharma.shared.org_policy import jsonb_dict
    pw = step.get("power")
    pw = pw if isinstance(pw, dict) else jsonb_dict(pw)
    if pw and pw.get("kind") in ACTIONS:
        return str(pw["kind"]), str(pw.get("rule_name") or "")
    return None


_DECISION_CN = {"forwarded": "已同意", "approved": "已同意", "rejected": "驳回", "timeout_up": "超时未处理（已自动上送）",
                "skipped": "没轮到", "pending": "还没处理", "reassigned": "已改派", "auto_quota": "额度内通过"}


def countersign_summary(steps: list[dict[str, Any]], name_of: Any) -> str:
    """会签那几步谁批了谁没批（回执用）。没有会签步 → 空串。"""
    parts = []
    for s in sorted(steps, key=lambda x: int(x.get("step_no") or 0)):
        k = step_kind(s)
        if not k or k[0] != "countersign":
            continue
        who = name_of(s.get("approver_uid"))
        parts.append(f"{who} {_DECISION_CN.get(str(s.get('decision') or 'pending'), '还没处理')}")
    return ("会签：" + "；".join(parts)) if parts else ""


# ── 校验（老板新增 / 修改规则）──────────────────────────────────────────────────────────────
def _str_list(v: Any) -> list[str]:
    from poc_pharma.shared.governance import GovError
    if v in (None, "", []):
        return []
    if not isinstance(v, list) or len(v) > 10:
        raise GovError(MSG["bad_class"])
    out = []
    for x in v:
        s = re.sub(r"\s+", " ", str(x or "")).strip()
        if not s or len(s) > 40:
            raise GovError(MSG["bad_class"])
        if s not in out:
            out.append(s)
    return out


def validate(rule: dict[str, Any], snap: dict[str, Any] | None) -> dict[str, Any]:
    from poc_pharma.shared import org_route
    from poc_pharma.shared.governance import GovError
    if not snap or not (snap.get("people") or snap.get("depts")):
        raise GovError(MSG["no_org"])
    action = str(rule.get("action") or "")
    if action not in ACTIONS:
        raise GovError(MSG["bad_action"])
    raw_c = rule.get("cond")
    c: dict[str, Any] = dict(raw_c) if isinstance(raw_c, dict) else {}
    cond: dict[str, Any] = {}
    for k in ("amount_min", "amount_max"):
        v = c.get(k)
        if v is None or v == "":
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise GovError(MSG["bad_amount"])
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise GovError(MSG["bad_amount"]) from None
        if not (f == f) or f < 0 or f > 1e12:
            raise GovError(MSG["bad_amount"])
        cond[k] = round(f, 2)
    if "amount_min" in cond and "amount_max" in cond and cond["amount_min"] > cond["amount_max"]:
        raise GovError(MSG["bad_amount"])
    for k in ("customer_class", "product_class"):
        lst = _str_list(c.get(k))
        if lst:
            cond[k] = lst
    if c.get("dept_ids"):
        try:
            ds = sorted({int(x) for x in c["dept_ids"]})
        except (TypeError, ValueError):
            raise GovError(MSG["bad_dept"]) from None
        if any(d not in snap["depts"] or snap["depts"][d].get("archived_at") is not None for d in ds):
            raise GovError(MSG["bad_dept"])
        cond["dept_ids"] = ds
    if c.get("kinds"):
        ks = [str(x) for x in c["kinds"]] if isinstance(c["kinds"], list) else []
        if not ks or any(k not in KINDS for k in ks):
            raise GovError(MSG["bad_kind"])
        cond["kinds"] = sorted(set(ks))
    if not cond:
        raise GovError(MSG["need_cond"])
    try:
        ap = [int(x) for x in (rule.get("approver_uids") or [])]
    except (TypeError, ValueError):
        raise GovError(MSG["bad_approver"]) from None
    boss = set(snap.get("boss_uids") or ())
    if action in ("assign", "add_level"):
        if len(ap) != 1:
            raise GovError(MSG["one_approver"])
    elif len(set(ap)) != len(ap) or not (2 <= len(ap) <= MAX_SIGNERS):
        raise GovError(MSG["signers"])
    for u in ap:
        if u in boss:
            if action != "assign":
                raise GovError(MSG["boss_only_assign"])
            continue
        if not org_route.uid_counts(snap, u):
            raise GovError(MSG["bad_approver"])
    name = re.sub(r"\s+", " ", str(rule.get("name") or "")).strip()
    if len(name) > 80:
        raise GovError(MSG["name_long"])
    try:
        sort_no = max(0, min(9999, int(rule.get("sort_no") or 0)))
    except (TypeError, ValueError):
        sort_no = 0
    return {"name": name or ACTIONS[action], "cond": cond, "action": action, "approver_uids": ap, "sort_no": sort_no,
            "enabled": bool(rule.get("enabled", True))}


def describe(rule: dict[str, Any], snap: dict[str, Any] | None) -> str:
    """一句人话：「金额 ≥ ¥50,000 且 单子类型是 报价 / 合同 / 成交 → 需要会签：张三、李四」。"""
    from poc_pharma.shared import org_route
    c = rule.get("cond") or {}
    parts = []
    if c.get("amount_min") is not None:
        parts.append(f"金额 ≥ ¥{float(c['amount_min']):,.0f}")
    if c.get("amount_max") is not None:
        parts.append(f"金额 ≤ ¥{float(c['amount_max']):,.0f}")
    if c.get("customer_class"):
        parts.append("客户类别是 " + " / ".join(c["customer_class"]))
    if c.get("product_class"):
        parts.append("产品类别是 " + " / ".join(c["product_class"]))
    if c.get("dept_ids") and snap:
        from poc_pharma.shared import org
        parts.append("部门是 " + " / ".join("·".join(org.dept_path(snap, int(d))) or f"#{d}" for d in c["dept_ids"]))
    if c.get("kinds"):
        parts.append("单子类型是 " + " / ".join(KINDS.get(k, k) for k in c["kinds"]))
    boss = set((snap or {}).get("boss_uids") or ())
    who = "、".join("老板" if int(u) in boss else org_route.name_of(snap, int(u)) for u in rule.get("approver_uids") or [])
    return f"{' 且 '.join(parts)} → {ACTIONS.get(str(rule.get('action')), '')}：{who}"


__all__ = ["ACTIONS", "KINDS", "MSG", "active", "amount_of", "apply", "countersign_summary", "describe", "enabled_rules",
           "facts_for", "matches", "matching", "policy_on", "review_only", "stored_facts", "sync_facts", "ticket_kind",
           "validate"]
