"""ICP 客户画像调研（客户画像调研升级」批·对标 customer-research）。

把客户画像从「记录型」升级成「调研型」：
- **A/B/C 分级标准显性化**（grade_customer·纯代码判定·每一分都给理由，不靠 LLM 拍脑袋）；
- **icp_review**：全量画像打分 → 分布 + A 级客群共性（机构类型/品类偏好/决策人角色众数）+
  建议优先跟进名单（B 级高分=最像 A 的潜力户·机会池按此排序联动）；
- **icp_profile_page**：把 A 级共性拼装成「理想客户画像(ICP)页」落知识库（internal scope·
  走 tenant.scope_kb 企业命名空间·后续检索/主题页蒸馏自然可用）。

价格红线正交：只用画像维度字段 + 订单**单据级总额**（无行项目无单价·与财务报表同口径）。
权限：画像数据沿用既有口径（Iris 工具·RBAC 归客户组）。全程 fail-open。
"""
from __future__ import annotations

from collections import Counter
from typing import Any

# ── 分级标准（显性化·改标准=改这里·测试锁住行为）─────────────────
_STAGE_PTS = {"稳定": 40, "成交复购": 40, "试单": 25, "接触": 10, "意向": 10, "意向洽谈": 10,
              "陌生": 0, "流失风险": -10}
_TYPE_PTS = {"连锁": 20, "区域连锁": 20, "经销商": 12, "分销": 12, "单体": 8, "单体门店": 8, "诊所": 8}
_SENS_PTS = {"低": 5, "中": 3}
_REV_TIERS = ((50000, 30, "近90天成交≥5万"), (10000, 18, "近90天成交≥1万"), (1, 8, "近90天有成交"))
_A_MIN, _B_MIN = 70, 40


def grade_customer(profile: dict[str, Any], revenue_90d: float = 0.0) -> dict[str, Any]:
    """单客户 A/B/C 分级（确定性·带逐项理由）。"""
    score = 0
    reasons: list[str] = []
    stage = str(profile.get("cooperation_stage") or "")
    for k, v in _STAGE_PTS.items():
        if k and k in stage:
            score += v
            reasons.append(f"合作阶段「{stage}」{'+' if v >= 0 else ''}{v}")
            break
    itype = str(profile.get("institution_type") or "")
    for k, v in _TYPE_PTS.items():
        if k and k in itype:
            score += v
            reasons.append(f"机构类型「{itype}」+{v}")
            break
    for floor, pts, label in _REV_TIERS:
        if revenue_90d >= floor:
            score += pts
            reasons.append(f"{label}+{pts}")
            break
    sens = str(profile.get("price_sensitivity") or "")
    if sens in _SENS_PTS:
        score += _SENS_PTS[sens]
        reasons.append(f"价格敏感度「{sens}」+{_SENS_PTS[sens]}")
    grade = "A" if score >= _A_MIN else "B" if score >= _B_MIN else "C"
    return {"grade": grade, "score": score, "reasons": reasons}


async def _load_data() -> tuple[list[dict[str, Any]], dict[str, float], Any]:
    """画像全量 + 客户近90天单据级成交额映射。失败 → ([], {}, eid)。"""
    from poc_pharma.db.db_client import get_connection
    from poc_pharma.shared import operator_context, tenant
    eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    profiles: list[dict[str, Any]] = []
    rev: dict[str, float] = {}
    try:
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT customer_name, institution_type, category_pref, price_sensitivity, "
                "decision_maker, cooperation_stage FROM customer_profiles "
                "WHERE enterprise_id IS NOT DISTINCT FROM $1 LIMIT 500", eid)
            profiles = [dict(r) for r in rows]
            p: list[Any] = []
            frag = tenant.tenant_and(eid, p, alias="o.")
            rrows = await conn.fetch(
                "SELECT c.customer_name nm, COALESCE(SUM(o.total_amount),0) amt "
                "FROM orders o JOIN customers c ON c.customer_id=o.customer_id "
                "WHERE o.order_date >= now() - interval '90 days'" + frag
                + " GROUP BY c.customer_name", *p)
            rev = {str(r["nm"]): float(r["amt"]) for r in rrows}
    except Exception:  # noqa: BLE001
        pass
    return profiles, rev, eid


def _traits(graded: list[dict[str, Any]]) -> dict[str, Any]:
    """A 级客群共性（众数统计·ICP 的骨架）。"""
    a = [g for g in graded if g["grade"] == "A"]
    def top(key: str, n: int = 3) -> list[str]:
        c = Counter(str(g["profile"].get(key) or "").strip() for g in a)
        c.pop("", None)
        return [k for k, _ in c.most_common(n)]
    return {"a_count": len(a), "institution_types": top("institution_type"),
            "category_prefs": top("category_pref"), "decision_makers": top("decision_maker"),
            "stages": top("cooperation_stage")}


async def icp_review(limit: int = 200) -> dict[str, Any]:
    """全量画像打分：分布 + A 级共性 + 建议优先跟进（B 级高分·机会池排序联动口径）。"""
    profiles, rev, _eid = await _load_data()
    if not profiles:
        return {"ok": True, "graded": 0,
                "note": "画像库还没有客户——先让 Iris 录几条客户画像，再做 ICP 调研"}
    graded = []
    for p in profiles[:max(1, int(limit))]:
        g = grade_customer(p, rev.get(str(p.get("customer_name") or ""), 0.0))
        graded.append({**g, "customer_name": p.get("customer_name"), "profile": p})
    dist = Counter(g["grade"] for g in graded)
    follow = sorted((g for g in graded if g["grade"] == "B"),
                    key=lambda g: -g["score"])[:10]
    return {
        "ok": True, "graded": len(graded),
        "distribution": {"A": dist.get("A", 0), "B": dist.get("B", 0), "C": dist.get("C", 0)},
        "icp_traits": _traits(graded),
        "priority_follow_up": [{"customer_name": g["customer_name"], "score": g["score"],
                                "reasons": g["reasons"]} for g in follow],
        "grades": [{"customer_name": g["customer_name"], "grade": g["grade"],
                    "score": g["score"], "reasons": g["reasons"]} for g in graded],
        "note": "分级标准是显性规则（阶段/机构/近90天成交/敏感度逐项计分），A≥70 B≥40",
    }


async def icp_profile_page() -> dict[str, Any]:
    """生成「理想客户画像(ICP)页」并落知识库（internal scope·企业命名空间）。"""
    review = await icp_review()
    if not review.get("graded"):
        return {"ok": False, "error": review.get("note", "画像数据不足")}
    tr = review["icp_traits"]
    d = review["distribution"]
    lines = [
        "# 理想客户画像（ICP）· 自动生成",
        f"样本：画像库 {review['graded']} 家（A {d['A']} / B {d['B']} / C {d['C']}）。",
        f"A 级客群共性：机构类型 {('、'.join(tr['institution_types']) or '样本不足')}；"
        f"品类偏好 {('、'.join(tr['category_prefs']) or '样本不足')}；"
        f"决策人角色 {('、'.join(tr['decision_makers']) or '样本不足')}。",
        "分层方法论：按 合作阶段 / 机构类型 / 近90天成交额 / 价格敏感度 逐项计分，"
        f"A≥{_A_MIN} 分（成交主力·优先服务），B≥{_B_MIN} 分（最像 A 的潜力户·优先跟进），其余 C（维持触达）。",
        "优先跟进建议（B 级高分）：" + ("、".join(
            f"{x['customer_name']}({x['score']}分)" for x in review["priority_follow_up"]) or "暂无"),
        "使用方式：新线索先对照 A 级共性初筛；机会池按本页匹配度排序；画像字段缺失请 Iris 补录。",
    ]
    body = "\n\n".join(lines)
    try:
        from poc_pharma.shared import rx_scrub
        from poc_pharma.shared.rx_filter import filter_rx_price
        body = await rx_scrub.scrub_text(filter_rx_price(body, ""))
    except Exception:  # noqa: BLE001
        pass
    stored = False
    try:
        from poc_pharma.shared import knowledge_base, tenant
        _profiles, _rev, eid = await _load_data()
        # scope 必须与检索/上传端同口径：单租户客户机两端都用裸 internal
        # （kb_tool._internal_scope、dashboard _kb_scope 皆然），无条件 scope_kb 会让
        # 画像页落进 internal:{eid} 这个没人读的 scope，「检索可复用」成空头承诺。
        scope = tenant.scope_kb("internal", eid) if await tenant.is_multi_tenant() else "internal"
        await knowledge_base.ingest_document(
            scope, "理想客户画像(ICP)·自动生成", body, kind="icp", uploaded_by="Iris")
        stored = True
    except Exception:  # noqa: BLE001 - 落库失败不吞正文，如实回报
        pass
    return {"ok": True, "page": body, "stored_to_kb": stored,
            "note": "已存入知识库，检索「理想客户画像」可复用" if stored
            else "知识库暂不可写，本页正文已给出（可稍后重试落库）"}
