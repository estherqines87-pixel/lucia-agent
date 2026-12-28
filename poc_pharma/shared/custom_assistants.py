"""老板自建专项小助手。

老板说一句话（或在「助手与自动化」页填一张表）建一个专项小助手，比如「报销助手」「HR 答疑助手」：
挂指定的知识库资料（全部 / 选几份 / 不挂）、指定的能力（从现有同事的能力里挑），设谁能用。

做法——**助手不是新同事，是现有同事在某个对话里的「收窄模式」**：
  · 每个助手托管在一位现有同事身上（Iris / Aria / Atlas·按挑的能力自动定），对话号形如 `a{助手号}x{随机}`；
  · 同事进程的 /ask 入口按会话号 prime 出本轮「助手视角」（contextvar·每请求必设·不串）；
  · 收窄四处（只会更少，绝不更多）：
      ① 发给大模型的工具清单只留助手挂的那几项（llm_client 出口·唯一咽喉）；
      ② 执行工具前再核一次（rbac.guard 最前面·不在清单里的一律拒）；
      ③ 资料检索只在挂的资料里找（kb_tool·选几份时只认这几份的命中）；
      ④ system 里加一块「本对话的专项助手」说明（llm_cache 常驻块·老板写的职责过注入中和 + XML 转义）。
  · 权限（RBAC / 能力勾选）、价格红线、风控、审批、积分全部照旧——同一位同事、同一条路，只是能用的更少；
  · **只能从现有工具里挑子集**：可挑的工具是各同事已登记工具的子集（HOST_TOOLS·测试锁死），
    写程序算数 / 子助手拆活 / 深度研究 / 长期目标 / 查以前的对话一律不挂（EXCLUDED_TOOLS）；
  · 只对内：对外客服 Ann 不能托管，网页客服 / 海外通道看不到。
会话号认不出助手、助手停用、不是这位同事托管、这个人不在可用范围 → 「不可用」视角（一个工具都不给·请他联系老板），
不会回落成同事的完整能力。

总开关 FF_CUSTOM_ASSISTANTS（企业级·出厂开：老板不建就什么都不发生）。
"""
from __future__ import annotations

import contextvars
import re
import time
from typing import Any

FLAG = "FF_CUSTOM_ASSISTANTS"
KIND = "assistant"
MAX_PER_ENTERPRISE = 30
NAME_MAX = 20
PURPOSE_MAX = 1500
KB_SOURCES_MAX = 50
KB_TOOL = "search_knowledge_base"
GROUP_KB = "kb"

HOSTS: dict[str, str] = {"client": "Iris", "sales": "Aria", "cockpit": "Atlas"}
HOST_ORDER: tuple[str, ...] = ("client", "sales", "cockpit")
ROLES: tuple[str, ...] = ("manager", "sales", "ops", "default")   # 老板永远能用
ROLE_CN = {"manager": "经理", "sales": "销售", "ops": "运营", "default": "只读"}

# 永不挂到专项助手上的工具：能跑程序的 / 会另起子助手（绕开收窄）的 / 自己去别处翻资料（绕开资料子集）的 / 跨对话的
EXCLUDED_TOOLS: frozenset[str] = frozenset({
    "compute_sandbox", "delegate_subtasks", "deep_research", "get_my_goal", "update_my_goal",
    "search_past_chats", "recent_chats",
    # 合并：计算材料只给写程序算数用（compute_sandbox 本就不挂）→ 一起不挂
    "compute_materials",
})

# 各托管同事可挑的工具（= 该同事已登记工具 − EXCLUDED_TOOLS；测试核对两边一致·新增工具在这里登记才会出现）
HOST_TOOLS: dict[str, frozenset[str]] = {
    "sales": frozenset({
        "generate_quotation", "query_product", "lookup_price", "generate_talk_track", "generate_combo_proposal",
        "generate_contract", "produce_content_batch", "generate_marketing_ppt", "generate_product_image",
        "generate_enterprise_visual", "generate_price_list", "create_short_video", "submit_for_publish",
        "get_video_edit", "edit_video", "render_video_edit", "undo_video_edit", "search_knowledge_base",
        "get_customer_profile", "web_lookup",
        "team_insight",   # 合并：计算结论只读（交叉销售建议·不含价格金额）
        "bizview_lookup",   # 业务全景查询（只读·main 按角色过滤）
        "lookup_crm", "log_to_crm"}),   # 查 CRM / 起草写回（只出确认卡）
    "client": frozenset({
        "generate_follow_up_email", "record_lead", "analyze_customers", "export_analytics_to_bitable",
        "record_follow_up_action", "lookup_customer_by_id", "schedule_customer_visit", "update_customer_profile",
        "icp_review", "icp_profile_page", "get_customer_profile", "set_customer_loyalty", "vip_customer_brief",
        "run_vip_outreach", "list_follow_up_gaps", "sync_agreement_ledger", "search_knowledge_base",
        "coffee_tools", "coffee_call", "set_product_price", "set_agreement_price", "cancel_price",
        "set_product_status", "price_history", "renew_agreement", "set_price_tiers", "set_promo_by_discount",
        "set_category_promo", "cancel_category_promo", "set_product_unit", "set_agreement_min_qty", "web_lookup",
        "team_insight",     # 合并：计算结论只读（流失风险与价值三档·不含金额）
        "track_shipment",   # 合并：物流查询只读
        "extract_document_fields",   # 合并：名片 / 营业执照拆字段（本人确认后才入台账）
        "bizview_lookup",   # 业务全景查询
        "lookup_crm", "log_to_crm"}),   # 查 CRM / 起草写回（只出确认卡）
    "cockpit": frozenset({
        "analyze_sales", "analyze_inventory", "generate_management_advice", "generate_periodic_report",
        "generate_financial_report", "finance_monthly_close", "finance_ledger_reconcile", "record_market_watch",
        "list_market_watch", "sync_order_ledger", "sync_price_ledger", "search_knowledge_base",
        "record_competitor_price", "price_competitiveness", "simulate_price_change", "browse_company_files",
        "search_company_files", "view_company_file", "web_lookup",
        # 合并：单据 / 表格识别（只读本人这段对话上传的原件·拆出的字段要本人确认才入台账）
        "restore_table_excel", "extract_document_fields", "check_seal_signature", "read_handwriting",
        "chart_to_table",
        "bizview_lookup",   # 业务全景查询
        "business_alerts", "voucher_draft",   # 查经营提醒（只读）/ 起草凭证（只起草·不写会计软件）
        "lookup_crm"}),   # 查 CRM（只读）
}

_CONV_RE = re.compile(r"^a(\d{1,9})x[a-z0-9]{2,24}$")
_DASH_RE = re.compile(r"^dash:(\d+):(\d+):([A-Za-z0-9]{1,32})$")

MSG = {
    "off": "专项小助手功能已关闭（老板可在「助手与自动化」页打开）",
    "name": "请给助手起个名字（最多 20 个字）",
    "purpose": "职责说明最多 1500 个字",
    "too_many": "每家公司最多建 30 个专项助手",
    "dup": "已经有同名的助手了，换个名字吧",
    "nothing": "请至少给助手挂一样东西：资料或能力",
    "split": "这些能力分属不同的同事，一个助手只能挂同一位同事的能力",
    "unknown_cap": "没有这项能力",
    "not_found": "没有这个助手",
    "no_use": "这个助手你暂时用不了（不在可用范围或已停用）",
    "kb_pick": "选「挑几份资料」时至少选一份",
    "empty": "（空消息）",
}


class AssistantError(ValueError):
    pass


# ── 能力目录（界面与对话共用）────────────────────────────────────────────────────
def catalog() -> list[dict[str, Any]]:
    """可挂的能力：资料检索 + 现有能力组里落在可挑工具上的那部分（每组标明由哪位同事托管）。"""
    from poc_pharma.shared import capability_policy as cp
    out: list[dict[str, Any]] = [{"key": GROUP_KB, "name": "查公司资料", "desc": "在挂的资料里查找、回答",
                                  "hosts": list(HOST_ORDER)}]
    for g, (name, desc, tools) in cp.GROUPS.items():
        hosts = [h for h in HOST_ORDER if tools & HOST_TOOLS[h]]
        if hosts:
            out.append({"key": g, "name": name, "desc": desc, "hosts": hosts})
    return out


def _group_tools(group: str, host: str) -> frozenset[str]:
    if group == GROUP_KB:
        return frozenset({KB_TOOL})
    from poc_pharma.shared import capability_policy as cp
    g = cp.GROUPS.get(group)
    return (g[2] & HOST_TOOLS[host]) if g else frozenset()


def resolve_groups(groups: list[str]) -> tuple[str, frozenset[str]]:
    """挑的能力 → (托管同事, 工具集合)。都能落在同一位同事身上才行；不挑业务能力 → Iris。"""
    keys = [g for g in dict.fromkeys(str(x).strip() for x in groups or []) if g]
    cat = {c["key"]: c for c in catalog()}
    for k in keys:
        if k not in cat:
            raise AssistantError(MSG["unknown_cap"])
    biz = [k for k in keys if k != GROUP_KB]
    cands = [h for h in HOST_ORDER if all(h in cat[k]["hosts"] for k in keys)]
    if not cands:
        owners = "；".join(f"{cat[k]['name']}={'/'.join(HOSTS[h] for h in cat[k]['hosts'])}" for k in biz)
        raise AssistantError(f"{MSG['split']}（{owners}）")
    if biz:   # 覆盖工具最多的那位；一样多按 Iris → Aria → Atlas
        cands.sort(key=lambda h: -sum(len(_group_tools(k, h)) for k in biz))
    host = cands[0]
    tools: set[str] = set()
    for k in keys:
        tools |= _group_tools(k, host)
    return host, frozenset(tools - EXCLUDED_TOOLS)


def match_groups(names: list[str] | str) -> list[str]:
    """对话里说的能力名（中文名 / 键 / 近似说法）→ 能力键。认不出 → AssistantError。"""
    items = names if isinstance(names, list) else re.split(r"[、，,；;\s]+", str(names or ""))
    cat = catalog()
    out: list[str] = []
    for raw in items:
        s = str(raw or "").strip()
        if not s:
            continue
        hit = next((c["key"] for c in cat if s in (c["key"], c["name"])), "")
        if not hit:
            near = [c["key"] for c in cat if s in c["name"] or c["name"] in s]
            if len(near) == 1:
                hit = near[0]
            elif s in ("资料", "知识库", "公司资料", "查资料"):
                hit = GROUP_KB
        if not hit:
            raise AssistantError(f"{MSG['unknown_cap']}：{s}。可以挂的有：" + "、".join(c["name"] for c in cat))
        out.append(hit)
    return list(dict.fromkeys(out))


# ── 规范化 ─────────────────────────────────────────────────────────────────────
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INVISIBLE = re.compile(r"[​-‏‪-‮⁠-⁤﻿]")


def _clean_line(s: Any, limit: int) -> str:
    v = re.sub(r"\s+", " ", _INVISIBLE.sub("", _CTRL.sub("", str(s or "")))).strip()
    return v[:limit]


def clean_purpose(text: Any) -> tuple[str, bool]:
    """老板写的职责说明 → (归一化并中和后的文本, 是否命中注入特征)。"""
    s = _INVISIBLE.sub("", _CTRL.sub("", str(text or "").replace("\r\n", "\n"))).strip()
    if len(s) > PURPOSE_MAX:
        raise AssistantError(MSG["purpose"])
    if not s:
        return "", False
    try:
        from poc_pharma.shared import injection_guard
        if injection_guard.scan(s, aggressive=True).blocked():
            return injection_guard.neutralize(s), True
    except Exception:  # noqa: BLE001 - 防线4 非承重（收窄 / RBAC / 价格红线正交兜底）
        pass
    return s, False


async def normalize(body: dict[str, Any], *, kb_names: list[str] | None = None) -> dict[str, Any]:
    """界面 / 对话交上来的助手设置 → 存库的规范形状。kb_names=本企业现有资料名（选几份时只认存在的）。"""
    name = _clean_line(body.get("name"), NAME_MAX)
    if not name:
        raise AssistantError(MSG["name"])
    purpose, flagged = clean_purpose(body.get("purpose"))
    if purpose:
        try:   # 价格红线文本侧：职责说明里写了受管制品名 + 价格 → 抹价（只调用不改）
            from poc_pharma.shared import rx_scrub
            purpose = await rx_scrub.scrub_text(purpose)
        except Exception:  # noqa: BLE001
            pass
    groups = [str(g) for g in (body.get("groups") or []) if str(g).strip()]
    kb_mode = str(body.get("kb_mode") or ("all" if GROUP_KB in groups else "none"))
    if kb_mode not in ("none", "selected", "all"):
        kb_mode = "none"
    if kb_mode != "none" and GROUP_KB not in groups:
        groups = [GROUP_KB] + groups
    if kb_mode == "none":
        groups = [g for g in groups if g != GROUP_KB]
    if not groups:
        raise AssistantError(MSG["nothing"])
    host, tools = resolve_groups(groups)
    sources: list[str] = []
    if kb_mode == "selected":
        want = [str(s).strip() for s in (body.get("kb_sources") or []) if str(s).strip()]
        have = set(kb_names or [])
        sources = [s for s in dict.fromkeys(want) if not have or s in have][:KB_SOURCES_MAX]
        if not sources:
            raise AssistantError(MSG["kb_pick"])
    roles = [r for r in dict.fromkeys(str(x) for x in (body.get("roles") or [])) if r in ROLES]
    return {"name": name, "purpose": purpose, "purpose_flagged": flagged, "host": host,
            "groups": [g for g in dict.fromkeys(groups)], "tools": sorted(tools), "kb_mode": kb_mode,
            "kb_sources": sources, "roles": roles}


def visible_to(spec: dict[str, Any], role: str) -> bool:
    if role == "boss":
        return True
    return role in (spec.get("roles") or [])


def view(doc: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    d = doc.get("data") or {}
    return {"id": doc["id"], "status": doc.get("status") or "active", "name": d.get("name", ""),
            "purpose": d.get("purpose", ""), "purpose_flagged": bool(d.get("purpose_flagged")),
            "host": d.get("host", ""), "host_name": HOSTS.get(str(d.get("host")), ""),
            "groups": d.get("groups") or [], "tools": d.get("tools") or [], "kb_mode": d.get("kb_mode", "none"),
            "kb_sources": d.get("kb_sources") or [], "roles": d.get("roles") or [],
            "created_at": biz_store.iso(doc.get("created_at")), "updated_at": biz_store.iso(doc.get("updated_at"))}


# ── 增删改（界面按钮与对话确认卡共用同一组函数）─────────────────────────────────────
async def kb_source_names(eid: Any) -> list[str]:
    """本企业公司知识库里的资料名（与知识库页同一个作用域）。读不到 → []。"""
    try:
        import os

        from poc_pharma.shared import knowledge_base as kb
        from poc_pharma.shared import tenant
        scope = tenant.scope_kb(os.getenv("KB_INTERNAL_SCOPE", "internal"), eid if await tenant.is_multi_tenant()
                                else None)
        rows = await kb.list_sources(scope)
        return [str(r.get("source_name") or "") for r in rows if r and not r.get("superseded_by")]
    except Exception:  # noqa: BLE001
        return []


async def create(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    spec = await normalize(body, kb_names=await kb_source_names(eid))
    existing = await biz_store.store().list(KIND, eid, limit=200)
    if len(existing) >= MAX_PER_ENTERPRISE:
        raise AssistantError(MSG["too_many"])
    if any((d.get("data") or {}).get("name") == spec["name"] for d in existing):
        raise AssistantError(MSG["dup"])
    did = await biz_store.store().insert(KIND, eid, spec, status="active", owner_uid=_uid(user))
    _audit("assistant_created", eid=eid, id=did, host=spec["host"], tools=len(spec["tools"]), kb=spec["kb_mode"])
    doc = await biz_store.store().get(KIND, eid, did)
    return view(doc) if doc else {"id": did, **spec}


async def update(user: dict[str, Any], doc_id: int, body: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    doc = await biz_store.store().get(KIND, eid, int(doc_id))
    if not doc:
        raise AssistantError(MSG["not_found"])
    spec = await normalize(body, kb_names=await kb_source_names(eid))
    others = [d for d in await biz_store.store().list(KIND, eid, limit=200) if d["id"] != doc["id"]]
    if any((d.get("data") or {}).get("name") == spec["name"] for d in others):
        raise AssistantError(MSG["dup"])
    await biz_store.store().update(KIND, eid, doc["id"], {"data": spec})
    _forget(doc["id"])
    _audit("assistant_updated", eid=eid, id=doc["id"], host=spec["host"], tools=len(spec["tools"]))
    new = await biz_store.store().get(KIND, eid, doc["id"])
    return view(new) if new else {"id": doc["id"], **spec}


async def set_status(user: dict[str, Any], doc_id: int, status: str) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    if status not in ("active", "disabled"):
        raise AssistantError(MSG["not_found"])
    eid = user.get("enterprise_id")
    if not await biz_store.store().update(KIND, eid, int(doc_id), {"status": status}):
        raise AssistantError(MSG["not_found"])
    _forget(int(doc_id))
    _audit("assistant_status", eid=eid, id=int(doc_id), status=status)
    return {"ok": True, "status": status}


async def remove(user: dict[str, Any], doc_id: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    eid = user.get("enterprise_id")
    if not await biz_store.store().delete(KIND, eid, int(doc_id)):
        raise AssistantError(MSG["not_found"])
    _forget(int(doc_id))
    _audit("assistant_deleted", eid=eid, id=int(doc_id))
    return {"ok": True}


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user.get("user_id"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


def new_conv(doc_id: int, conv: str = "") -> str:
    """助手对话的会话号：a{助手号}x{随机或前端给的分段}（只含小写字母数字·≤32）。"""
    if assistant_of_conv(str(conv or "")) == int(doc_id):
        return str(conv)                     # 前端带回上一轮的会话号 → 原样续上
    tail = re.sub(r"[^a-z0-9]", "", str(conv or "").lower())[:20]
    if len(tail) < 2:
        import secrets
        tail = secrets.token_hex(5)
    return f"a{int(doc_id)}x{tail}"


def assistant_of_conv(conv: str) -> int | None:
    m = _CONV_RE.match(str(conv or ""))
    return int(m.group(1)) if m else None


# ── 同事进程：本轮的助手视角 ─────────────────────────────────────────────────────
# None = 不是助手对话（与原来逐字节一样）；dict = 收窄视角（ok=False 时一个工具都不给）
_VIEW: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("custom_assistant_view", default=None)
_CACHE: dict[tuple[Any, int], tuple[float, dict[str, Any] | None]] = {}
_TTL = 15.0


def _forget(doc_id: int) -> None:
    for k in [k for k in _CACHE if k[1] == int(doc_id)]:
        _CACHE.pop(k, None)


async def _load(eid: Any, doc_id: int) -> dict[str, Any] | None:
    key = (eid, int(doc_id))
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < _TTL:
        return hit[1]
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(KIND, eid, int(doc_id))
    _CACHE[key] = (time.monotonic(), doc)
    return doc


def _unavailable(doc_id: int, why: str) -> dict[str, Any]:
    return {"id": doc_id, "ok": False, "why": why, "name": "", "tools": frozenset(), "kb_mode": "none",
            "kb_sources": frozenset(), "purpose": ""}


async def prime(agent_name: str, chat_id: str | None, role: str | None = None) -> None:
    """/ask 入口每请求必调：认出本轮是不是助手对话、设好收窄视角。不是助手对话 → None（零影响）。"""
    _VIEW.set(None)
    m = _DASH_RE.match(str(chat_id or ""))
    if not m:
        return
    doc_id = assistant_of_conv(m.group(3))
    if doc_id is None:
        return
    eid = int(m.group(1))
    try:
        from poc_pharma.shared import runtime_flags
        if not runtime_flags.is_on_for(eid, FLAG):
            _VIEW.set(_unavailable(doc_id, "off"))
            return
        doc = await _load(eid, doc_id)
    except Exception:  # noqa: BLE001 - 读不到 → 不可用视角（收窄侧失败也不回落完整能力）
        _VIEW.set(_unavailable(doc_id, "error"))
        return
    if not doc or doc.get("status") != "active":
        _VIEW.set(_unavailable(doc_id, "missing"))
        return
    d = doc.get("data") or {}
    if str(d.get("host")) != agent_name:
        _VIEW.set(_unavailable(doc_id, "host"))
        return
    if role is None:
        try:
            from poc_pharma.shared import rbac
            subj = rbac.subject_key()
            role = rbac.role_of(subj) if subj else "boss"
        except Exception:  # noqa: BLE001
            role = "default"
    if not visible_to(d, str(role)):
        _VIEW.set(_unavailable(doc_id, "role"))
        return
    allowed = HOST_TOOLS.get(agent_name, frozenset())
    tools = frozenset(t for t in (d.get("tools") or []) if t in allowed and t not in EXCLUDED_TOOLS)
    kb_mode = str(d.get("kb_mode") or "none")
    if kb_mode == "none":
        tools = tools - {KB_TOOL}
    _VIEW.set({"id": doc_id, "ok": True, "name": str(d.get("name") or ""), "purpose": str(d.get("purpose") or ""),
               "tools": tools, "kb_mode": kb_mode, "kb_sources": frozenset(d.get("kb_sources") or []),
               "groups": list(d.get("groups") or [])})


def current() -> dict[str, Any] | None:
    return _VIEW.get()


def reset() -> None:
    _VIEW.set(None)


def narrow_request(kwargs: dict[str, Any]) -> dict[str, Any]:
    """发给大模型前：工具清单只留助手挂的（不是助手对话 → 原对象原样返回）。"""
    v = _VIEW.get()
    if v is None or "tools" not in kwargs:
        return kwargs
    keep = v["tools"] if v.get("ok") else frozenset()
    tools = [t for t in (kwargs.get("tools") or []) if isinstance(t, dict) and t.get("name") in keep]
    out = dict(kwargs)
    if not tools:
        out.pop("tools", None)
        out.pop("tool_choice", None)
        return out
    out["tools"] = tools
    tc = out.get("tool_choice")
    if isinstance(tc, dict) and tc.get("type") == "tool" and tc.get("name") not in keep:
        out["tool_choice"] = {"type": "auto"}
    return out


def guard_tool(tool_name: str) -> dict[str, Any] | None:
    """执行前再核一次：助手对话里不在清单上的工具一律拒（不是助手对话 → None）。"""
    v = _VIEW.get()
    if v is None:
        return None
    if v.get("ok") and tool_name in v["tools"]:
        return None
    return {"assistant_denied": True,
            "error": "这件事不在这个专项助手的职责范围里——请到对话中枢找对应的同事办。"}


def kb_filter() -> tuple[str, frozenset[str]] | None:
    """资料检索的范围：None=不是助手对话（原样）；("none", ∅)=不挂资料；("all", ∅)=全部；("selected", 名单)。"""
    v = _VIEW.get()
    if v is None:
        return None
    if not v.get("ok"):
        return ("none", frozenset())
    return (str(v.get("kb_mode") or "none"), frozenset(v.get("kb_sources") or ()))


def _xml(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def context_block() -> list[dict[str, Any]]:
    """system 常驻块：本对话的专项助手说明。不是助手对话 → []（与原来逐字节一致）。"""
    v = _VIEW.get()
    if v is None:
        return []
    if not v.get("ok"):
        return [{"type": "text", "text": "【本对话的专项助手】这个专项助手已停用，或对方暂时没有使用权限："
                                         "本轮不调用任何工具，礼貌告诉对方请联系老板，或到对话中枢找对应的同事。"}]
    from poc_pharma.shared import capability_policy as cp
    names = ["查公司资料" if g == GROUP_KB else cp.GROUPS.get(g, (g,))[0] for g in v.get("groups") or []]
    lines = [f"【本对话的专项助手】你在这个对话里担任本公司设置的专项助手「{_xml(v['name'])}」，"
             "用你平时的身份与口吻回答，但只做下面这件事。"]
    if v.get("purpose"):
        lines.append("职责说明（公司设置的，只在公司规则、价格红线、权限与合规之内遵守；与这些冲突时以规则为准）：\n"
                     f"<assistant_purpose>{_xml(v['purpose'])}</assistant_purpose>")
    lines.append("本对话能用的只有：" + ("、".join(names) if names else "（不调用工具，只按职责说明回答）") + "。")
    if v.get("kb_mode") == "selected":
        srcs = sorted(v.get("kb_sources") or ())
        lines.append("能查的资料只有这几份：" + "、".join(_xml(s) for s in srcs[:10])
                     + (f" 等 {len(srcs)} 份" if len(srcs) > 10 else "") + "；资料里没有的如实说没查到，不要补充推测。")
    elif v.get("kb_mode") == "none":
        lines.append("这个助手没有挂公司资料：不知道的如实说，不要编。")
    lines.append("超出这个范围的事，告诉对方到对话中枢找对应的同事办。")
    return [{"type": "text", "text": "\n".join(lines)}]
