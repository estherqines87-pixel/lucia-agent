"""功能使用度：每家客户实例哪些功能在用、近 30 天用了多少次——**只按功能名计数**，随「使用情况上报」一起报给服务方。

为什么：服务方要判断「哪些功能真有人用就加深、没人用就收起」。私有化客户机的数据不在中央，只能客户机自己数好报上来。
口径（与 `health_beacon` 同一套·`signals` 去标识红线同一原则）：
  · 功能名单是**写死的**（`FEATURES`·中央收到时按同一张表再清洗一遍）——报上去的键只可能是这张表里的英文代号；
  · 次数一律**按档位**（`health_beacon.BUCKETS`：0 / 1-2 / 3-5 / … / 1000+），不报精确数；
  · 只数次数，四个来源都是现成的计数表、只读：AI 用量表按用途（`vendor_usage.agent`·不读 operator 列）、查毒记录按上传入口
    （`file_scan_log.source`·不读文件名）、匿名统计按工具名（`flywheel_signals.tool`·本来就只有计数）、审批单张数；
  · **不带任何内容、文件名、人名、账号、客户、价格**；读不到的来源 → 那几项不报（缺 = 「统计不到」，绝不当成 0）；
    匿名统计关着（`FF_DATA_FLYWHEEL=0`）→ 按工具数的那几项不报（那张表本来就是空的）。
开关：跟「使用情况上报」同一个企业级开关 `FF_HEALTH_BEACON`（老板可关·关了整份都不报）。绝不抛。
"""
from __future__ import annotations

from typing import Any

WINDOW_DAYS = 30

# (代号, 中文名, [(来源, (值…)), …])·来源 ∈ agent（AI 用量表用途）/ upload（查毒记录上传入口）/ tool（匿名统计工具名）/ table（固定 SQL）
FEATURES: tuple[tuple[str, str, tuple[tuple[str, tuple[str, ...]], ...]], ...] = (
    ("colleague_chat", "AI 同事对话", (("agent", ("orchestrator", "sales", "client", "cockpit", "secretary")),)),
    ("kefu", "对外 AI 客服", (("agent", ("concierge",)),)),
    ("deep_research", "深度研究", (("agent", ("research", "deep_research", "deep_research_web")),)),
    ("web_lookup", "联网查询", (("agent", ("web_lookup",)),)),
    ("translate", "翻译", (("agent", ("i18n", "translate")),)),
    ("auto_memory", "自动记忆", (("agent", ("memory",)),)),
    ("weekly_brief", "经营周报", (("agent", ("weekly_brief",)),)),
    ("argus_qa", "安全值守问答", (("agent", ("argus",)),)),
    ("kb_upload", "知识库上传", (("upload", ("kb",)),)),
    ("kb_search", "查知识库", (("tool", ("search_knowledge_base",)),)),
    ("chat_files", "对话里传文件", (("upload", ("chat", "feishu", "wecom", "channel")),)),
    ("quotation", "报价单", (("tool", ("generate_quotation",)),)),
    ("contract", "起草合同", (("tool", ("generate_contract",)),)),
    ("marketing_ppt", "营销演示", (("tool", ("generate_marketing_ppt",)),)),
    ("product_image", "产品图", (("tool", ("generate_product_image", "generate_enterprise_visual")),)),
    ("price_change", "改价", (("tool", ("set_product_price", "set_agreement_price", "cancel_price", "set_price_tiers",
                                         "set_promo_by_discount", "set_category_promo")),)),
    ("price_import", "价格导入", (("upload", ("price",)),)),
    ("customer_follow", "客户跟进", (("tool", ("record_follow_up_action", "generate_follow_up_email", "list_follow_up_gaps",
                                              "schedule_customer_visit")),)),
    ("biz_analysis", "经营分析", (("tool", ("analyze_sales", "analyze_inventory", "generate_management_advice",
                                           "generate_periodic_report", "generate_financial_report")),)),
    ("compute", "写程序算数", (("tool", ("compute_sandbox",)),)),
    ("content_media", "内容中心素材", (("upload", ("content",)),)),
    ("short_video", "做短视频", (("tool", ("create_short_video", "edit_video", "render_video_edit")),)),
    ("content_writing", "内容创作", (("agent", ("content",)),)),
    ("resume", "简历筛选", (("upload", ("resume",)),)),
    ("doc_vision", "单据识别", (("upload", ("doc",)),)),
    ("face_meeting", "线下面谈", (("upload", ("meeting",)),)),
    ("photo_check", "拍照识别", (("upload", ("photo_item", "site_check")),)),
    ("img_search", "以图搜图", (("upload", ("img_search",)),)),
    ("call_qa", "通话质检", (("upload", ("call_qa",)),)),
    ("org_import", "组织导入", (("upload", ("org",)),)),
    ("erp_import", "进销存导入", (("upload", ("erp",)),)),
    ("ecom_import", "电商订单导入", (("upload", ("ecom",)),)),
    ("recon", "收款对账", (("upload", ("recon",)),)),
    ("track_shipment", "查快递物流", (("tool", ("track_shipment",)),)),
    ("past_chats", "查以前的对话", (("tool", ("search_past_chats", "recent_chats")),)),
    ("company_files", "公司文件", (("tool", ("browse_company_files", "search_company_files", "view_company_file")),)),
    ("approvals", "审批", (("table", ("approvals",)),)),
)
FEATURE_KEYS: tuple[str, ...] = tuple(k for k, _n, _s in FEATURES)
NAMES: dict[str, str] = {k: n for k, n, _s in FEATURES}

# 固定 SQL（只数张数·不选任何内容列）
_TABLE_SQL = {
    "approvals": f"SELECT COUNT(*) FROM approval_requests WHERE created_at >= NOW() - INTERVAL '{WINDOW_DAYS} days'",
}
_SQL = {
    "agent": f"SELECT agent AS k, COALESCE(SUM(calls), 0) AS n FROM vendor_usage "
             f"WHERE day >= CURRENT_DATE - {WINDOW_DAYS - 1} AND agent = ANY($1::text[]) GROUP BY agent",
    "upload": f"SELECT source AS k, COUNT(*) AS n FROM file_scan_log "
              f"WHERE created_at >= NOW() - INTERVAL '{WINDOW_DAYS} days' AND source = ANY($1::text[]) GROUP BY source",
    "tool": f"SELECT tool AS k, COALESCE(SUM(count), 0) AS n FROM flywheel_signals "
            f"WHERE day >= CURRENT_DATE - {WINDOW_DAYS - 1} AND tool = ANY($1::text[]) GROUP BY tool",
}


def _values(kind: str) -> list[str]:
    out: list[str] = []
    for _k, _n, srcs in FEATURES:
        for kd, vals in srcs:
            if kd == kind:
                out += [v for v in vals if v not in out]
    return out


def _flywheel_on() -> bool:
    try:
        from poc_pharma.shared import signals
        return bool(signals.enabled())
    except Exception:  # noqa: BLE001
        return False


async def _counts(conn: Any) -> dict[str, dict[str, int] | None]:
    """四个来源各查一次（只读·按代号聚合）。读不到 → 该来源 None（那几项不报）。"""
    got: dict[str, dict[str, int] | None] = {}
    for kind, sql in _SQL.items():
        if kind == "tool" and not _flywheel_on():
            got[kind] = None
            continue
        try:
            rows = await conn.fetch(sql, _values(kind))
            got[kind] = {str(r["k"]): int(r["n"] or 0) for r in rows}
        except Exception:  # noqa: BLE001 表还没建 / 读不到：这一类不报
            got[kind] = None
    tbl: dict[str, int] = {}
    ok = True
    for name, sql in _TABLE_SQL.items():
        try:
            tbl[name] = int(await conn.fetchval(sql) or 0)
        except Exception:  # noqa: BLE001
            ok = False
    got["table"] = tbl if ok else None
    return got


def tally(counts: dict[str, dict[str, int] | None]) -> dict[str, str]:
    """各来源的计数 → {功能代号: 档位}（纯函数·锁测试直接测）。任一来源读不到 → 用到它的功能不报。"""
    from poc_pharma.shared.health_beacon import bucket
    out: dict[str, str] = {}
    for key, _n, srcs in FEATURES:
        total, known = 0, True
        for kind, vals in srcs:
            src = counts.get(kind)
            if src is None:
                known = False
                break
            total += sum(int(src.get(v, 0) or 0) for v in vals)
        if known:
            out[key] = bucket(total)
    return out


def clean(raw: Any) -> dict[str, str]:
    """上报体里的 features：只留名单里的代号、只留档位取值；别的一律丢（客户机发出前、中央收到时都过这一道）。"""
    from poc_pharma.shared.health_beacon import BUCKETS
    if not isinstance(raw, dict):
        return {}
    return {k: str(raw[k]) for k in FEATURE_KEYS if k in raw and raw[k] in BUCKETS}


async def collect() -> dict[str, str]:
    """本实例近 30 天各功能用了多少次（档位）。读不到库 → {}（整份不报）。绝不抛。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            return clean(tally(await _counts(conn)))
    except Exception:  # noqa: BLE001
        return {}


__all__ = ["FEATURES", "FEATURE_KEYS", "NAMES", "WINDOW_DAYS", "clean", "collect", "tally"]
