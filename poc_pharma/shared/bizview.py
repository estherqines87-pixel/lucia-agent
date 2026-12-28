"""统一业务视图。

同一个客户 / 产品 / 订单 / 项目 / 合同 / 发票 / 回款在 Lucia、ERP、CRM、电商、聊天、单据里各有一份——这里把它们认成同一个
（bizview_match），把每个来源「谁在什么时候说了什么」**只追加**地记成断言，再按「我们的底线 > 企业自己的规矩」算出当前值
（bizview_policy），业务状态按凭证算（bizview_flows）。每个结论都带「为什么」（采用了哪条、为什么没采用另一条）。

**接口签名是 共同约定**（C2 冲突识别 / C3 CRM / C4 ERP / C6 一句话改规矩 / C7 AI 买家前台 / C11 全渠道串联都按它调用）：
  enabled / record_assertion / resolve_entity / facts / current_state / authority_for / add_company_rule+ forget /
  void_assertions / fingerprint / refresh_rules / list_rules / disable_rule / settings 一组（第 9 节）。所有入口**绝不
  抛到调用方**（record_assertion / resolve_entity / facts / current_state / forget 失败返回 None / 空 / 0）；
  add_company_rule 不合规时抛 RuleError（人话）、不是老板抛 PermissionError——这是给确认卡用的。

铁律：
  - 价格红线：金额 / 价格类断言里只要涉及受管制品（宽名单 compute_guard.restricted_names；**读不到名单 = 一律抹**），存的时候就抹掉
    （值存 null + masked）；文字里品名 + 价格同现照 compute_guard.guard_texts 抹；价格红线文件一字不改，只调用。
  - 个人信息（手机 / 邮箱 / 渠道里的用户编号 / 地址 / 联系人）只存 HMAC 指纹 + field_crypto 加密（没加密钥匙就不存原文），界面只给打码。
  - 外来内容是数据不是指令：聊天（chat:*）与外部 AI 买家（agent:*）恒打污染标记；所有外部来源的文字过 injection_guard（命中即中和）。
    **客户聊天里的一句话永远不能成为金额 / 价格 / 状态 / 审批结论的依据**（底线·企业规矩也抬不上去）。
  - 运行时认人只用自己的表，绝不调任何通讯录接口。
开关 FF_BIZVIEW（企业级·出厂开：没有数据时什么都不显示、什么都不做）。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any

from poc_pharma.shared import bizview_flows as flows
from poc_pharma.shared import bizview_match as m
from poc_pharma.shared import bizview_policy as pol
from poc_pharma.shared.bizview_store import MemStore, PgStore, TooManyError
from poc_pharma.shared.price_patterns import masked as _rx_masked

FLAG = "FF_BIZVIEW"
ENTITY_KINDS = m.KINDS
SOURCES = pol.SOURCES
RuleError = pol.RuleError
PARENT_HINTS = ("customer", "order", "contract", "project", "product", "invoice")
CHANNELS = ("whatsapp", "wecom_external", "telegram", "line", "zalo", "messenger", "instagram", "email", "sms",
            "kefu_web", "ecom", "feishu", "dingtalk", "slack", "teams", "storefront")
PH = "【依规不显示】"
_FIELD_RE = re.compile(r"^[a-z][a-z0-9_:]{0,47}$")
_CUSTOM_RE = re.compile(r"^custom:[^\x00-\x1f\x7f]{1,72}$")   # 对不上统一模型的原字段名照存（C12 约定）
_LE_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_CUR_RE = re.compile(r"^[A-Z]{3}$")
_store: Any = PgStore()


def use_memory() -> MemStore:
    """单测 / 别的路测试：换成内存替身（返回它，测试可直接看 state）。"""
    global _store
    st = MemStore()
    _store = st
    _RULES.clear()
    _SETTINGS.clear()
    _NAMES["at"] = 0.0
    _DERIVED.clear()
    return st


def use_postgres() -> None:
    global _store
    _store = PgStore()
    _RULES.clear()
    _SETTINGS.clear()
    _DERIVED.clear()


def set_store(s: Any) -> None:
    global _store
    _store = s


def enabled(eid: int) -> bool:
    """企业级开关 FF_BIZVIEW（出厂开）。开关读不出 → 按出厂（开）。"""
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid) if eid is not None else None, FLAG))
    except Exception:  # noqa: BLE001
        return True


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


# ── 指纹（HMAC·field_crypto 同一把钥匙派生·按企业隔开）──────────────────────────────────
def fingerprint(kind: str, raw: Any, *, eid: int | None = None) -> str | None:
    """手机 / 邮箱 / 渠道身份 → HMAC 指纹（64 位十六进制）。kind ∈ phone / email / channel（channel 的 raw 写「渠道|用户编号」）。
    没配 CONVO_ENC_KEY（派生不出钥匙）或认不出 → None（调用方据此不存、不按它认人）。实现在 shared/pii_fp（C11 渠道 /
    C7 买家前台 / C3 CRM 同一套·算法与这里原来的一致·规范化换成带国家号表的那版）。"""
    from poc_pharma.shared import pii_fp
    return pii_fp.fingerprint(kind, raw, eid=eid)


def _mask_pii(field: str, raw: str) -> str:
    s = str(raw or "")
    d = re.sub(r"\D", "", s)
    if "@" in s:
        loc, _, dom = s.partition("@")
        return (loc[:1] or "*") + "***@" + dom
    if len(d) >= 7 and len(d) >= len(s.replace(" ", "")) * 0.6:
        return d[:3] + "****" + d[-4:]
    return (s[:1] + "***") if s else ""


# ── 价格红线名单（宽名单·60 秒缓存·读不到 = None 不缓存）──────────────────────────────────
_NAMES: dict[str, Any] = {"at": 0.0, "names": None}


async def _rx_names() -> set[str] | None:
    if _NAMES["names"] is not None and time.time() - float(_NAMES["at"]) < 60:
        return set(_NAMES["names"])
    try:
        from poc_pharma.shared import compute_guard
        names = await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001
        names = None
    if names is not None:
        _NAMES.update(at=time.time(), names=set(names))
    return names


# ── 企业规矩 / 设置缓存（同步读：authority_for）──────────────────────────────────────
_RULES: dict[int, tuple[float, list[dict[str, Any]]]] = {}
_SETTINGS: dict[int, tuple[float, dict[str, Any]]] = {}
_TTL = 30.0


async def refresh_rules(eid: int, *, force: bool = False) -> list[dict[str, Any]]:
    """把企业规矩读进进程缓存（authority_for 是同步的、只读缓存）。facts / current_state 会顺手调；别的路先 await 它再调 authority_for。"""
    e = int(eid or 0)
    hit = _RULES.get(e)
    if hit and not force and time.time() - hit[0] < _TTL:
        return hit[1]
    try:
        async with _store.session() as s:
            rows = await s.list_rules(e, "active")
        rules = []
        for r in rows:
            try:
                rules.append({**json.loads(r["rule_json"]), "id": int(r["id"])})
            except (TypeError, ValueError):
                continue
        _RULES[e] = (time.time(), rules)
        return rules
    except Exception:  # noqa: BLE001 - 读不到：保留旧缓存（没有就当没设·平台底线照常）
        return hit[1] if hit else []


def _cached_rules(eid: int) -> list[dict[str, Any]]:
    hit = _RULES.get(int(eid or 0))
    return hit[1] if hit else []


def authority_for(eid: int, field: str, *, kind: str | None = None) -> list[str]:
    """该字段的权威来源顺序（排前面的优先）= 平台默认（底线）+ 企业规矩（只能在底线之内调）。同步·只读缓存。
    返回的是来源写法（"lucia" / "erp:*" / "erp:kingdee" / "doc" …）；不在里面的来源 = 只当信号。"""
    field = pol.field_from_words(field)     # 卡片上问「现在以谁为准」时给的是老板原话
    cls = pol.field_class(field)
    base = pol.PLATFORM_AUTHORITY[cls]
    rs = [r for r in _cached_rules(eid) if r.get("type") == "authority" and (not r.get("kind") or r.get("kind") == kind)]
    cls_rules = [r for r in rs if r.get("field") == cls and r.get("field") in pol.PLATFORM_AUTHORITY]
    field_rules = [r for r in rs if r.get("field") == field and r.get("field") not in pol.PLATFORM_AUTHORITY]
    order = pol.apply_authority(base, cls_rules + field_rules)
    return [p for p in order if pol.allowed(cls, p)]   # 底线再兜一次：企业规矩库里就算被改坏，聊天也进不来


def _applied_rules(eid: int, field: str, kind: str | None) -> list[dict[str, Any]]:
    cls = pol.field_class(field)
    return [r for r in _cached_rules(eid) if r.get("type") == "authority" and (not r.get("kind") or r.get("kind") == kind)
            and r.get("field") in (field, cls)]


async def add_company_rule(eid: int, rule: dict[str, Any], *, by_uid: int) -> int:
    """企业规矩（如「项目状态以验收单为准」）。只老板（库里核角色）；不合规（想把聊天抬成金额依据等）→ RuleError（人话）。
    同一项 / 同一步已有规矩 → 旧的标「已被替换」、新的生效。返回新规矩编号。"""
    if not enabled(eid):
        raise RuleError("业务全景已关闭（老板可在「员工与权限」里打开）")
    norm = pol.validate_rule(rule, step_kinds=flows.all_step_doc_kinds())
    if not await _is_boss(eid, by_uid):
        raise PermissionError("只有老板能改企业规矩")
    e = int(eid or 0)
    async with _store.session() as s:
        for r in await s.list_rules(e, "active"):
            try:
                old = json.loads(r["rule_json"])
            except (TypeError, ValueError):
                continue
            same = old.get("type") == norm["type"] and old.get("kind", "") == norm.get("kind", "") and (
                old.get("field") == norm.get("field") if norm["type"] == "authority" else old.get("step") == norm.get("step"))
            if same:
                await s.set_rule_status(e, int(r["id"]), "replaced")
        rid = int(await s.insert_rule(e, json.dumps(norm, ensure_ascii=False), int(by_uid)))
    await refresh_rules(e, force=True)
    _audit("bizview_rule_added", eid=e, uid=int(by_uid), rule_id=rid, type=norm["type"])
    return rid


async def disable_rule(eid: int, rule_id: int, *, by_uid: int) -> bool:
    if not await _is_boss(eid, by_uid):
        raise PermissionError("只有老板能改企业规矩")
    async with _store.session() as s:
        ok = bool(await s.set_rule_status(int(eid or 0), int(rule_id), "off"))
    await refresh_rules(eid, force=True)
    if ok:
        _audit("bizview_rule_disabled", eid=int(eid or 0), uid=int(by_uid), rule_id=int(rule_id))
    return ok


async def list_rules(eid: int) -> list[dict[str, Any]]:
    rules = await refresh_rules(eid, force=True)
    labels = {s["key"]: s["label"] for f in flows.flows_for_industry().values() for s in f["steps"]}
    return [{**r, "text": pol.describe_rule(r, labels)} for r in rules]


async def _is_boss(eid: int, uid: int | None) -> bool:
    if uid is None:
        return False
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow("SELECT role, status, enterprise_id FROM app_users WHERE user_id=$1", int(uid))
    except Exception:  # noqa: BLE001 - 判不了 = 不是（宁严）
        return False
    return bool(row and row["role"] == "boss" and (row["status"] or "active") == "active"
                and member_of(row["enterprise_id"], eid))


def member_of(account_eid: Any, eid: Any) -> bool:
    """这个账号算不算这家企业的人：多租户下账号的企业号必须有、且与这家相等——原来「账号没有企业号」或「这家是 0 号」一律算是
    = 没有企业号的账号在多租户下是每一家的老板 / 成员。单租户照旧（本库即本企业：没有企业号的老账号也算）。判不了是不
    是多租户 → 当是（从严）。"""
    try:
        from poc_pharma.shared import tenant
        multi = bool(tenant.is_multi_tenant_sync())
    except Exception:  # noqa: BLE001
        multi = True
    if multi:
        return account_eid is not None and bool(eid) and int(account_eid) == int(eid)
    return account_eid is None or not eid or int(account_eid) == int(eid or 0)


# ── 集团多主体 / 币种 / 汇率（C1-7）─────────────────────────────────────────────────
DEFAULT_SETTINGS: dict[str, Any] = {"legal_entities": [], "source_map": {}, "default_entity": "", "base_currency": "",
                                    "fx": {"rates": {}, "as_of": ""}}


async def get_settings(eid: int) -> dict[str, Any]:
    e = int(eid or 0)
    hit = _SETTINGS.get(e)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    try:
        async with _store.session() as s:
            st = await s.get_settings(e)
    except Exception:  # noqa: BLE001
        return hit[1] if hit else json.loads(json.dumps(DEFAULT_SETTINGS))
    merged = {**json.loads(json.dumps(DEFAULT_SETTINGS)), **(st or {})}
    _SETTINGS[e] = (time.time(), merged)
    return merged


def validate_settings(data: dict[str, Any]) -> dict[str, Any]:
    """主体列表 / 来源映射 / 本位币 / 汇率表 → 规范形状（不合规 → RuleError·人话）。汇率只按企业填的算，绝不自己猜。"""
    if not isinstance(data, dict):
        raise RuleError("设置格式不对")
    les = []
    seen: set[str] = set()
    for x in (data.get("legal_entities") or [])[:31]:
        if not isinstance(x, dict):
            raise RuleError("主体格式不对")
        k = str(x.get("key") or "").strip().lower()
        nm = re.sub(r"\s+", " ", str(x.get("name") or "")).strip()[:40]
        cur = str(x.get("currency") or "").strip().upper()
        if not _LE_RE.match(k) or len(k) > 24:
            raise RuleError("主体代号只能用小写字母、数字、下划线（最多 24 个）")
        if k in seen:
            raise RuleError(f"主体代号重复：{k}")
        if not nm:
            raise RuleError("请填主体名称")
        if cur and not _CUR_RE.match(cur):
            raise RuleError("币种请写三位代码，如 CNY / MYR / USD")
        seen.add(k)
        les.append({"key": k, "name": nm, "country": re.sub(r"\s+", " ", str(x.get("country") or "")).strip()[:40],
                    "currency": cur})
    if len(les) > 30:
        raise RuleError("主体最多 30 个")
    smap: dict[str, str] = {}
    for p, k in list((data.get("source_map") or {}).items())[:51]:
        p, k = str(p).strip(), str(k).strip().lower()
        if not pol.valid_pattern(p) or pol.family(p) in ("chat", "agent", "ai", "human"):
            raise RuleError(f"这个来源不能映射到主体：{p[:40]}")
        if k not in seen:
            raise RuleError(f"来源「{p[:40]}」映射到了不存在的主体「{k[:24]}」")
        smap[p] = k
    if len(smap) > 50:
        raise RuleError("来源映射最多 50 条")
    de = str(data.get("default_entity") or "").strip().lower()
    if de and de not in seen:
        raise RuleError("默认主体不在主体列表里")
    base = str(data.get("base_currency") or "").strip().upper()
    if base and not _CUR_RE.match(base):
        raise RuleError("本位币请写三位代码，如 CNY")
    fx = data.get("fx") or {}
    rates: dict[str, float] = {}
    for c, v in list((fx.get("rates") or {}).items())[:51]:
        c = str(c).strip().upper()
        if not _CUR_RE.match(c):
            raise RuleError("汇率表里的币种请写三位代码")
        try:
            fv = float(v)
        except (TypeError, ValueError):
            raise RuleError(f"{c} 的汇率不是数字") from None
        if not (0 < fv < 1e6):
            raise RuleError(f"{c} 的汇率不合理")
        rates[c] = fv
    if rates and not base:
        raise RuleError("填了汇率就要先定本位币（汇率 = 1 单位外币折合多少本位币）")
    return {"legal_entities": les, "source_map": smap, "default_entity": de, "base_currency": base,
            "fx": {"rates": rates, "as_of": str(fx.get("as_of") or "").strip()[:20]}}


async def save_settings(eid: int, data: dict[str, Any], *, by_uid: int) -> dict[str, Any]:
    norm = validate_settings(data)
    if not await _is_boss(eid, by_uid):
        raise PermissionError("只有老板能改集团主体与汇率")
    e = int(eid or 0)
    async with _store.session() as s:
        await s.put_settings(e, norm, int(by_uid))
    _SETTINGS.pop(e, None)
    _audit("bizview_settings_saved", eid=e, uid=int(by_uid), entities=len(norm["legal_entities"]),
           rates=len(norm["fx"]["rates"]))
    return norm


def _le_for(st: dict[str, Any], source: str, explicit: str | None) -> str:
    if explicit:
        k = str(explicit).strip().lower()
        return k if _LE_RE.match(k) else ""
    smap = st.get("source_map") or {}
    if source in smap:
        return str(smap[source])
    for p, k in smap.items():
        if pol.matches(source, p):
            return str(k)
    return str(st.get("default_entity") or "")


def _le_currency(st: dict[str, Any], le: str) -> str:
    for x in st.get("legal_entities") or []:
        if x.get("key") == le:
            return str(x.get("currency") or "")
    return ""


# ── 线索 → 探针 ────────────────────────────────────────────────────────────────
def _probe(eid: int, kind: str, source: str, hints: dict[str, Any]) -> tuple[m.Probe, str]:
    h = hints if isinstance(hints, dict) else {}
    name = re.sub(r"\s+", " ", str(h.get("name") or "")).strip()[:200]
    keys: set[tuple[str, str]] = set()
    for k in ("lucia_id", "contract_no", "invoice_no", "tracking_no", "tax_id"):
        v = m.norm_code(h.get(k))
        if v:
            keys.add((k, v))
    # 按来源隔开的编号默认归「记这条断言的来源」；引用别的系统里的编号（如 Lucia 对账记录指向某个电商订单）写 scope
    scope = str(h.get("scope") or "")
    scope = scope if pol.valid_source(scope) else source
    for k in m.SCOPED_KEYS:
        v = m.norm_code(h.get(k))
        if v:
            keys.add((k, m.scoped_value(scope, v)))
    for k, fk in (("phone", "phone_fp"), ("email", "email_fp")):
        if h.get(fk) and m.is_fp(h.get(fk)):
            keys.add((fk, str(h[fk])))
        elif h.get(k):
            fp = fingerprint(k, h.get(k), eid=eid)
            if fp:
                keys.add((fk, fp))
    # 客户的两个别名线索：全渠道 / 审批 / 侧边栏用 `customer_id`（Lucia 客户名册里的客户编号 = 后台同步用的系统编号）、CRM
    # 同步与回写用 `crm`（「<厂商>:<那家 CRM 里的客户编号>」）。原来这两个键这里不认——线索里没有名字时，每记一条断言就新建
    # 一个没名字的客户，同一个对象的说法碎在几个实体上（读出口「按整个实体判」判不到一起）。只认客户类；Lucia 的编号本来就
    # 全企业唯一，CRM 的编号按「crm:<厂商>」归户（不同 CRM、进销存、Lucia 的同号对象不会并到一起）。
    if kind == "customer":
        cid = m.norm_code(h.get("customer_id"))
        if cid and not any(t == "lucia_id" for t, _ in keys):
            keys.add(("lucia_id", cid))
        prov, _, ext = str(h.get("crm") or "").partition(":")
        ext, crm_src = m.norm_code(ext), f"crm:{prov}"
        if ext and pol.valid_source(crm_src) and not any(t == "customer_code" and v.startswith(crm_src + "|") for t, v in keys):
            keys.add(("customer_code", m.scoped_value(crm_src, ext)))
    if h.get("channel_fp") and m.is_fp(h.get("channel_fp")):
        keys.add(("channel_fp", str(h["channel_fp"])))
    elif h.get("channel") and h.get("channel_uid"):
        fp = fingerprint("channel", f"{h['channel']}|{h['channel_uid']}", eid=eid)
        if fp:
            keys.add(("channel_fp", fp))
    nm_for_norm = name + (f" {h.get('spec')}" if kind == "product" and h.get("spec") else "")
    p = m.Probe(kind=kind, name=name, norm=m.norm_name(nm_for_norm), core=m.core_name(nm_for_norm), keys=keys)
    display = name
    if not display:
        code = next((raw for t, v in sorted(keys) if t not in m.FP_KEYS for raw in [v.split("|", 1)[-1]]), "")
        display = f"{m.KIND_CN.get(kind, kind)} {code}" if code else f"{m.KIND_CN.get(kind, kind)}（{pol.source_label(source)}）"
    return p, display[:200]


async def _probe_of(s: Any, eid: int, ent: dict[str, Any]) -> m.Probe:
    root = await s.root(eid, int(ent["id"]))
    fam = await s.family(eid, root)
    rows = await s.keys_of(eid, fam)
    keys = {(k["key_type"], k["key_value"]) for k in rows}
    # 名下的编号全是对方自己报的（linked_by='claimed'）= 只凭自报线索建起来的记录（没有编号的不算）
    weak = bool(rows) and all(str(k.get("linked_by") or "") == CLAIMED_BY for k in rows)
    return m.Probe(kind=ent["kind"], name=ent["display_name"], norm=ent["norm_name"], core=ent["core_name"], keys=keys,
                   claimed=weak)


async def _add_keys(s: Any, eid: int, kind: str, target: int, probe: m.Probe, source: str, by: str = "auto") -> None:
    fam = await s.family(eid, target)
    have = {(k["key_type"], k["key_value"]) for k in await s.keys_of(eid, fam)}
    crm = pol.family(source) == "crm"
    for k, v in sorted(probe.keys - have):
        if k in m.CONFLICT_GLOBAL and any(t == k for t, _ in have):
            continue                                   # 已经有另一个税号 / 合同号… → 不往上加（加了会让两条线索打架）
        if k in m.SCOPED_KEYS:
            src = v.split("|", 1)[0]
            if any(t == k and hv.split("|", 1)[0] == src for t, hv in have):
                continue                               # 同一系统里已经有另一个编号
        # R5：CRM 来源带来的手机 / 邮箱指纹 = CRM 联系人资料里填的（谁都能填）→ 记成 crm_contact，不当硬编号（见 _resolve）
        await s.add_key(eid, target, kind, k, v, source, CRM_CONTACT_BY if crm and k in _FP_SELF else by)


CLAIMED_BY = "claimed"       # bizview_links.linked_by：这个编号是按对方自报的线索登记的（其余是 auto / 人工）
# （「这一版就修」）：**CRM 里填的联系方式只当「对方自报」**。CRM 联系人的手机 / 邮箱是 CRM 里任何有权限的人都能填的——
# 员工把别人客户的手机号填成自己那条公司的联系人，原来这个号码就成了那条公司的硬编号：之后这个号码的聊天往来、询盘、电
# 商订单都认到他那条公司上，他作为那条公司在 CRM 里的负责人看得到。现在：
#   · CRM 来源登记的手机 / 邮箱指纹记成 linked_by='crm_contact'（存量里「linked_by='auto' 且来源是 crm:*」的同样算·不用改库）；
#   · 别的来源凭这个号码进来，**不算对上**：照常按自己的线索认（没别的线索就另记一条），号码改登记到这次认到 / 新建的那条名下，
#     并提一条「待确认」（把握 CRM_CONTACT_SCORE < 自动线·原因 CRM_CONTACT_NOTE）——老板 / 经理确认是同一位客户后才连上，
#     之后同一个号码自动认（它已经登记在那条实体上，合并后两条是同一位）；
#   · 可信来源（_FP_CONFIRM：进销存 / Lucia 自己的客户名册与订单 / 人工确认）把同一个号码登记在**同一位**客户名下 → 转正成硬编号；
#   · CRM 联系人的号码对上了别的客户名下**已登记**的号码 → 不算对上（这条 CRM 资料照旧记在它自己的公司上），只提一条待确认；
#   · 对方自报的线索（聊天 / 询盘）已经认到了一位已有客户时，不动别人名下的 CRM 登记、也不据此提合并（F2 的口径）。
CRM_CONTACT_BY = "crm_contact"
CRM_CONTACT_SCORE = m.CLAIMED_NAME_CAP
CRM_CONTACT_NOTE = "手机号 / 邮箱和 CRM 里填的联系人对得上（CRM 里填的联系方式，没核实过）"
_FP_SELF = frozenset({"phone_fp", "email_fp"})
_FP_CONFIRM = frozenset({"erp", "lucia", "human"})


def _crm_contact_link(row: dict[str, Any]) -> bool:
    by = str(row.get("linked_by") or "")
    return by == CRM_CONTACT_BY or (by == "auto" and pol.family(str(row.get("source") or "")) == "crm")


async def _soft_fp(s: Any, eid: int, ent: int, key_type: str, key_value: str) -> bool:
    """这把手机 / 邮箱指纹是不是**只由 CRM 联系人资料登记的**（不算硬编号）。"""
    for row in await s.keys_of(eid, [int(ent)]):
        if row.get("key_type") == key_type and row.get("key_value") == key_value:
            return _crm_contact_link(row)
    return False


async def _settle_soft(s: Any, eid: int, kind: str, target: int, soft: list[tuple[int, str, str, bool]], source: str,
                       claimed: bool, fresh: bool) -> None:
    """没算数的手机 / 邮箱指纹（见 _resolve 的 soft）在这次认定之后怎么处置。target = 这次认到 / 新建的实体；fresh = 是这次新建的。"""
    if not soft:
        return
    troot = await s.root(eid, target)
    fam = pol.family(source)
    for r, k, v, by_crm in soft:
        if r == troot:
            if by_crm and not claimed and fam in _FP_CONFIRM:    # 可信来源把同一个号码登记在同一位客户名下 → 转正
                await s.rebind_key(eid, kind, k, v, None, source, "auto")
            continue
        if fam == "crm":                                          # 这批指纹本身就是 CRM 联系人资料：不抢别人的登记
            if not by_crm:                                        # 对上了别的客户名下已登记的号码 → 只提一条待确认
                await s.add_pending(eid, kind, troot, r, CRM_CONTACT_SCORE, CRM_CONTACT_NOTE)
            continue
        if claimed and not fresh:                                 # 自报线索认到了已有客户：不动别人名下的登记、不提合并（F2 ③）
            continue
        await s.rebind_key(eid, kind, k, v, int(target), source, CLAIMED_BY if claimed else "auto")
        await s.add_pending(eid, kind, troot, r, CRM_CONTACT_SCORE, CRM_CONTACT_NOTE)


def _claimed(source: str, hints: Any) -> bool:
    """这批线索是不是**对方自己报的、没人核实过**（attack /）：来源是客户聊天 / 外部 AI 买家（chat:* / agent:*），或调用方在
    线索里标了 `claimed`（询盘 / 预约里对方留的称呼与联系方式、渠道里的昵称…·omni_link 在带联系方式的事件与认渠道身份
    时标）。自报线索的口径见 _resolve。"""
    return pol.family(source) in pol.SIGNAL_ONLY or bool(isinstance(hints, dict) and hints.get("claimed"))


async def _resolve(s: Any, eid: int, kind: str, source: str, probe: m.Probe, display: str, *,
                   create: bool, claimed: bool = False) -> tuple[int | None, float, list[tuple[int, float, list[str]]]]:
    """claimed=True（自报线索·见 _claimed）时比平常多三道：
      ① 名称只出「待确认」候选（把握封顶 bizview_match.CLAIMED_NAME_CAP < 自动线）——全名一样也不自动认成现有客户，
         这次带来的手机 / 邮箱 / 渠道身份指纹因此不会登记到那位客户名下（记在新建的那条上·linked_by='claimed'，等老板 / 经理点认）；
      ② 自报的联系方式 / 编号**同时对上两位不同的客户** → 这批说法自相矛盾，不认（只读返回认不出、写入时这条不记）；
      ③ 不据自报线索提「这两条已有记录可能是同一个」（外部人拿两家公开的电话 + 邮箱就能造出来）。
    硬编号（含已登记的手机 / 邮箱 / 渠道身份指纹）对上一位客户照旧直接认——那是原有口径，没动。
    反方向（claimed=False 的我方来源按名称找候选）：候选是「只凭自报线索建起来的记录」（_probe_of 的 claimed）→ 同样只当待确认
    候选，不自动并过去，也不挡着别的同名候选自动连。
    **CRM 里填的联系方式只当自报**——只由 CRM 联系人资料登记的手机 / 邮箱指纹不算对上（不进 hits / said），CRM 联系人资
    料带来的指纹对上谁名下的号码也不算对上；认定之后的处置（改登记 / 转正 / 提待确认）在 _settle_soft，口径见
    CRM_CONTACT_BY 上面那段说明。"""
    by = CLAIMED_BY if claimed else "auto"
    crm = pol.family(source) == "crm"
    hits: list[int] = []
    said: list[int] = []          # 除渠道身份（平台给的·不是对方填的）以外的编号对上的实体
    # R5：手机 / 邮箱指纹对上了、但**不算数**的（根, 类型, 值, 那把登记是不是 CRM 联系人资料登记的）——两种：
    # 那把登记只来自 CRM 联系人资料（谁来都不算对上）；这批线索本身是 CRM 联系人资料（对上谁名下的号码都不算对上）。
    soft: list[tuple[int, str, str, bool]] = []
    for k, v in sorted(probe.keys):
        e = await s.find_key(eid, kind, k, v)
        if e is not None:
            r = await s.root(eid, e)
            if k in _FP_SELF:
                by_crm = await _soft_fp(s, eid, e, k, v)
                if by_crm or crm:
                    soft.append((r, k, v, by_crm))
                    continue
            if r not in hits:
                hits.append(r)
            if k != "channel_fp" and r not in said:
                said.append(r)
    if claimed and len(said) > 1:
        return None, 0.0, []
    if hits:
        target = min(hits)
        if create:
            for other in hits:
                if other != target and not claimed:
                    await s.add_pending(eid, kind, target, other, 0.95, "不同编号分别对到了这两条记录，可能是同一个")
            await _add_keys(s, eid, kind, target, probe, source, by)
            await _maybe_name(s, eid, target, probe, display)
            await _settle_soft(s, eid, kind, target, soft, source, claimed, False)
        return target, 1.0, []
    scored: dict[int, tuple[float, list[str]]] = {}
    weak: dict[int, tuple[float, list[str]]] = {}     # 候选本身只凭自报线索建的：只当待确认候选（不参与、也不挡自动连）
    if kind in m.NAME_KINDS and probe.core:
        for c in await s.name_candidates(eid, kind, probe.core):
            cp = await _probe_of(s, eid, c)
            sc, why = m.score_pair(probe, cp)
            if claimed or cp.claimed:
                sc, why = m.cap_claimed(sc, why)
            r = await s.root(eid, int(c["id"]))
            bucket = weak if (cp.claimed and not claimed) else scored
            if sc > bucket.get(r, (-1.0, []))[0]:
                bucket[r] = (sc, why)
    auto, review = m.decide([(i, sc, why) for i, (sc, why) in scored.items()])
    extra = sorted(((i, sc, why) for i, (sc, why) in weak.items() if sc >= m.REVIEW and i not in scored),
                   key=lambda x: -x[1])[:5]
    if auto is not None:
        if create:
            await _add_keys(s, eid, kind, auto, probe, source, by)
            for cid, sc, why in extra:
                await s.add_pending(eid, kind, auto, cid, sc, "；".join(why))
            await _settle_soft(s, eid, kind, auto, soft, source, claimed, False)
        return auto, scored[auto][0], []
    review = sorted([*review, *extra], key=lambda x: -x[1])[:5]
    # R5：只凭 CRM 里填的联系方式对上的那位 → 只当「待确认」候选（CRM 联系人资料自己对上别人名下已登记的号码同理）
    named = {cid for cid, _sc, _why in review}
    soft_rev = [(r, CRM_CONTACT_SCORE, [CRM_CONTACT_NOTE])
                for r in dict.fromkeys(r for r, _k, _v, by_crm in soft if by_crm != crm) if r not in named]
    if not create:
        review = sorted([*review, *soft_rev], key=lambda x: -x[1])[:5]
        return None, (review[0][1] if review else 0.0), review
    new = await s.create_entity(eid, kind, display, probe.norm, probe.core)
    await _add_keys(s, eid, kind, new, probe, source, by)
    for cid, sc, why in review:
        await s.add_pending(eid, kind, cid, new, sc, "；".join(why))
    await _settle_soft(s, eid, kind, new, soft, source, claimed, True)
    return new, 1.0, sorted([*review, *soft_rev], key=lambda x: -x[1])[:5]


async def _maybe_name(s: Any, eid: int, target: int, probe: m.Probe, display: str) -> None:
    if not probe.name:
        return
    ent = await s.get_entity(eid, target)
    if ent and not ent.get("norm_name"):
        await s.set_name(eid, target, display, probe.norm, probe.core)


async def resolve_entity(eid: int, kind: str, hints: dict[str, Any]) -> dict[str, Any]:
    """只读：这些线索对得上哪个实体。{"entity_id": int|None, "confidence": float, "candidates": [{entity_id, name, score, reasons}]}。
    同一 channel + channel_uid（或同一手机 / 邮箱指纹、同一编号）第二次出现 → 直接命中已连的实体（confidence 1.0）。
    中把握只给候选、不替人连；不建实体（建实体只在 record_assertion 里）。关着 / 出错 → entity_id None。"""
    out: dict[str, Any] = {"entity_id": None, "confidence": 0.0, "candidates": []}
    if kind not in m.KINDS or not enabled(eid):
        return out
    try:
        src = str((hints or {}).get("source") or "lucia")
        src = src if pol.valid_source(src) else "lucia"
        probe, display = _probe(int(eid or 0), kind, src, hints or {})
        async with _store.session() as s:
            e, conf, review = await _resolve(s, int(eid or 0), kind, src, probe, display, create=False,
                                             claimed=_claimed(src, hints))
            cands = []
            for cid, sc, why in review:
                ent = await s.get_entity(int(eid or 0), cid)
                cands.append({"entity_id": cid, "name": (ent or {}).get("display_name", ""), "score": sc, "reasons": why})
        return {"entity_id": e, "confidence": conf if e is not None else (review[0][1] if review else 0.0),
                "candidates": cands}
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] resolve 失败: {type(exc).__name__}")
        return out


# ── 断言 ───────────────────────────────────────────────────────────────────────
def _scan_text(t: str) -> tuple[str, bool]:
    try:
        from poc_pharma.shared import injection_guard
        v = injection_guard.scan(t, aggressive=True)
        if v.blocked():
            return injection_guard.neutralize(t), True
    except Exception:  # noqa: BLE001 - 防线 4 非承重
        pass
    return t, False


def _walk_strings(obj: Any, fn: Any, depth: int = 0) -> Any:
    if depth > 6:
        return obj
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, list):
        return [_walk_strings(x, fn, depth + 1) for x in obj[:200]]
    if isinstance(obj, dict):
        return {str(k)[:60]: _walk_strings(v, fn, depth + 1) for k, v in list(obj.items())[:100]}
    return obj


def _strings(obj: Any, depth: int = 0) -> list[str]:
    if depth > 6:
        return []
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, list):
        return [s for x in obj[:200] for s in _strings(x, depth + 1)]
    if isinstance(obj, dict):
        return [s for v in list(obj.values())[:100] for s in _strings(v, depth + 1)]
    return []


def _money(v: Any) -> tuple[Any, str]:
    """金额值 → (规范化后的值, 值里带的币种)。数字 / 「1,234.50」/ {"amount":…, "currency":…}；认不出就原样（文字）。"""
    cur = ""
    if isinstance(v, dict):
        cur = str(v.get("currency") or "").strip().upper()
        v = v.get("amount", v.get("value"))
    if v is None or isinstance(v, bool):
        return v, cur
    try:
        d = Decimal(str(v).replace(",", "").replace("，", "").strip())
        if d.is_finite():
            return format(d.normalize(), "f") if d == d.to_integral() else str(d), cur
    except (InvalidOperation, ValueError):
        pass
    return str(v)[:200], cur


def _dumps(v: Any) -> str:
    s = json.dumps(v, ensure_ascii=False, default=str, sort_keys=True)
    return s if len(s) <= 4000 else json.dumps({"truncated": s[:3800]}, ensure_ascii=False)


_REJECTED: dict[tuple[int, str, str], int] = {}      # (企业, 来源, 哪里不合规) → 这个进程里拒收了多少条


def _rejected(eid: int, source: str, why: str, field: str) -> None:
    """参数不合规被拒收的断言留个动静：原来直接返回空、什么都不记——CRM 商机编号带大写字母 / 横杠时整条商机字段被拒、商机根本
    没进业务全景，直到有人逐条对才发现。照现有的留痕出口（_audit）记；同一个「企业 × 来源 × 原因」只在第 1 / 10 / 100
    / 1000… 条时记一次（一轮同步几十万条不刷屏），带累计条数与字段名的形状（长度 + 前 40 个字符）。"""
    key = (int(eid or 0), str(source or "")[:40], why)
    n = _REJECTED[key] = _REJECTED.get(key, 0) + 1
    if len(_REJECTED) > 2000:
        _REJECTED.clear()
    if n in (1, 10, 100) or n % 1000 == 0:
        _audit("bizview_assertion_rejected", eid=key[0], source=key[1], why=why, n=n,
               field_len=len(field or ""), field_head=str(field or "")[:40])


async def record_assertion(eid: int, *, source: str, source_ref: str, entity_kind: str, entity_key: dict[str, Any],
                           field: str, value: Any, as_of: float | None = None, evidence: dict[str, Any] | None = None,
                           confidence: float | None = None, tainted: bool = False, by_uid: int | None = None,
                           legal_entity: str | None = None, currency: str | None = None,
                           entity_id: int | None = None) -> int | None:
    """「谁在什么时候说了什么」只追加地记一条。失败 / 关着 / 参数不合规 → None，绝不抛。
    entity_key：能对上实体的线索（name / spec / lucia_id / code / order_no / customer_code / product_code / sku / project_code /
    payment_ref / contract_no / invoice_no / tracking_no / tax_id / phone / email / phone_fp / email_fp / channel + channel_uid /
    channel_fp），以及归属：customer / order / contract / project / product / invoice → 子线索字典（如订单带 {"customer": {...}}）。
    legal_entity / currency（C1-7·关键字·默认 None）：所属主体（不给就按企业设的「来源 → 主体」映射）/ 金额的币种。
    entity_id（关键字·默认 None）/ entity_key={"entity_id": 编号}：已经知道是哪个实体（如 C2 负责人确认后写一条 human 断言）
    → 直接记在它上面、不再认人；这个实体不在本企业或类型对不上 → None。entity_key 里的归属线索照样建关系。
    写进新的一条后通知冲突识别（C2 的 bizview_conflicts.note_change·没有 / 出错就忽略）。
    同一实体同一字段同一来源同一出处、值没变 → 不重复写，返回上一条的编号。"""
    try:
        if not enabled(eid):
            return None
        e = int(eid or 0)
        src = str(source or "")
        fld = str(field or "").strip()
        bad = "source" if not pol.valid_source(src) else "kind" if entity_kind not in m.KINDS \
            else "field" if not (_FIELD_RE.match(fld) or _CUSTOM_RE.match(fld)) else ""
        if bad:
            _rejected(e, src, bad, fld)
            return None
        hints = dict(entity_key or {}) if isinstance(entity_key, dict) else {}
        if entity_id is None and "entity_id" in hints:     # C2：entity_key 只给 {"entity_id": 编号} = 直接认这个实体
            try:
                entity_id = int(hints.pop("entity_id"))
            except (TypeError, ValueError):
                return None
        names = await _rx_names()
        st = await get_settings(e)
        notes: list[tuple[int, int, str]] = []
        async with _store.session() as s:
            aid = await _record(s, e, src, str(source_ref or "")[:160], entity_kind, hints, fld, value,
                                as_of, evidence, confidence, tainted, by_uid, legal_entity, currency, names, st,
                                entity_id=entity_id, notes=notes)
        await _flush_notes(notes)          # 出了库会话再通知冲突识别（它要另借连接·不占着一条再借一条）
        return aid
    except _NoEntityError:
        return None
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 记断言失败: {type(exc).__name__}")
        return None


class _NoEntityError(LookupError):
    pass


async def _record(s: Any, eid: int, src: str, ref: str, kind: str, hints: dict[str, Any], field: str, value: Any,
                  as_of: float | None, evidence: dict[str, Any] | None, confidence: float | None, tainted: bool,
                  by_uid: int | None, legal_entity: str | None, currency: str | None, names: set[str] | None,
                  st: dict[str, Any], *, entity_id: int | None = None,
                  notes: list[tuple[int, int, str]] | None = None) -> int:
    """notes：给了 → 「有新说法」的通知先记在这个清单里，调用方**出了库会话之后** `_flush_notes(notes)`（通知冲突识别要另借一
    条连接：占着会话再借，并发写到连接池大小会全部卡死）；不给 = 当场通知（与原来一样）。"""
    fam = pol.family(src)
    tainted = bool(tainted) or fam in pol.SIGNAL_ONLY
    external = fam not in ("lucia", "human")
    probe, display = _probe(eid, kind, src, hints)
    async with s.txn(eid, kind):
        if entity_id is not None:
            ent = await s.root(eid, int(entity_id))
            known = await s.get_entity(eid, ent)
            if not known or known["kind"] != kind:
                raise _NoEntityError()
        else:
            got, _conf, _rev = await _resolve(s, eid, kind, src, probe, display, create=True,
                                              claimed=_claimed(src, hints))
            if got is None:
                raise _NoEntityError()
            ent = got
        for pk in PARENT_HINTS:
            ph = hints.get(pk)
            if pk != kind and isinstance(ph, dict) and ph:
                pp, pd = _probe(eid, pk, src, ph)
                if pp.keys or pp.core:
                    pid, _c, _r = await _resolve(s, eid, pk, src, pp, pd, create=True,
                                                 claimed=_claimed(src, hints) or _claimed(src, ph))
                    if pid is not None and pid != ent:
                        await s.add_relation(eid, ent, pid, pk, src)
    cls = pol.field_class(field)
    # 外来文字：注入中和（命中即打污染标记）
    if external and isinstance(value, (str, list, dict)):
        flag = {"hit": False}

        def _sc(t: str) -> str:
            out, hit = _scan_text(t)
            flag["hit"] = flag["hit"] or hit
            return out
        value = _walk_strings(value, _sc)
        tainted = tainted or flag["hit"]
    ev = dict(evidence or {}) if isinstance(evidence, dict) else {}
    if external and ev:
        ev = _walk_strings(ev, lambda t: _scan_text(t)[0])
    # 价格红线：判定上下文 = 实体名 + 归属线索名 + 值里的文字 + 凭证文字
    ctx = [probe.name, str(hints.get("category") or ""), str(hints.get("spec") or ""),
           *[str((hints.get(pk) or {}).get("name") or "") for pk in PARENT_HINTS if isinstance(hints.get(pk), dict)],
           *_strings(hints.get("items")), *_strings(value), *_strings(ev)]
    masked = False
    if _rx_masked(value):   # 上游（单据识别 / 导入预览）已经按价格红线抹过的值：照样记成「已抹」（E6：中 / 英 / 马三种占位都认）
        value, masked = None, True
    value_fp = ""
    cur = ""
    from poc_pharma.shared import compute_guard
    if cls in pol.MONEY_CLASSES:
        value, vcur = _money(value)
        cur = (currency or "").strip().upper() if _CUR_RE.match((currency or "").strip().upper()) else vcur
        if names is None or compute_guard.rx_hit(ctx, names):
            value, masked = None, masked or value is not None
    elif cls == "pii":
        raw = "" if value is None else str(value)[:300]
        kind_fp = "email" if "@" in raw else "phone" if m.norm_phone(raw) else ""
        value_fp = (fingerprint(kind_fp, raw, eid=eid) if kind_fp else None) or ""   # 地址 / 姓名这类没有指纹，只加密存
        value = None
        try:
            from poc_pharma.shared import field_crypto
            if raw and field_crypto.encryption_on():
                value = {"enc": field_crypto.encrypt(raw), "mask": _mask_pii(field, raw)}
            elif raw:
                value = {"mask": _mask_pii(field, raw)}
        except Exception:  # noqa: BLE001
            value = {"mask": _mask_pii(field, raw)} if raw else None
    else:
        if names is None or compute_guard.rx_hit(ctx, names):
            before = _dumps(value)
            value = _walk_strings(value, lambda t: compute_guard.guard_texts([t], names, context=ctx)[0][0])
            masked = masked or _dumps(value) != before
    if ev and (names is None or compute_guard.rx_hit(ctx, names)):
        ev = _walk_strings(ev, lambda t: compute_guard.guard_texts([t], names, context=ctx)[0][0])
    le = _le_for(st, src, legal_entity)
    if cls in pol.MONEY_CLASSES and not cur:
        evc = str(ev.get("currency") or "").strip().upper()
        cur = evc if _CUR_RE.match(evc) else (_le_currency(st, le) or str(st.get("base_currency") or ""))
    vj = _dumps(value)
    ev_enc = ""
    if ev:
        from poc_pharma.shared import field_crypto
        ev_enc = field_crypto.encrypt(_dumps(ev))
    fam_ids = await s.family(eid, await s.root(eid, ent))
    last = await s.last_assertion(eid, fam_ids, field, src, ref)
    if last and last["value_json"] == vj and last["value_fp"] == value_fp and bool(last["masked"]) == masked \
            and (last.get("legal_entity") or "") == le and (last.get("currency") or "") == cur \
            and bool(last["tainted"]) == tainted:
        return int(last["id"])
    conf = None if confidence is None else max(0.0, min(1.0, float(confidence)))
    aid = int(await s.insert_assertion({
        "enterprise_id": eid, "entity_id": ent, "source": src, "source_ref": ref, "field": field, "value_json": vj,
        "value_fp": value_fp or "", "evidence_enc": ev_enc, "as_of": float(as_of) if as_of else None, "confidence": conf,
        "tainted": tainted, "masked": masked, "by_uid": int(by_uid) if by_uid is not None else None,
        "legal_entity": le, "currency": cur[:8]}))
    await s.touch(eid, ent)
    if kind == "product":
        _DERIVED.pop(eid, None)      # 产品有新记录（分类 / 名称可能变了）→ 读出口「业务全景自己知道的受管制品」下次重算
    if notes is None:
        await _note_change(eid, ent, field)
    else:
        notes.append((eid, ent, field))
    return aid


async def _flush_notes(notes: list[tuple[int, int, str]]) -> None:
    """把攒下的「有新说法」通知发出去（同一个对象只通知一次——冲突识别按对象排队、不看是哪个字段）。发完清空；绝不抛。"""
    seen: set[tuple[int, int]] = set()
    todo, notes[:] = list(notes), []
    for e, ent, field in todo:
        if (e, ent) not in seen:
            seen.add((e, ent))
            await _note_change(e, ent, field)


async def _note_change(eid: int, entity_id: int, field: str) -> None:
    """新断言写进去了 → 告诉冲突识别（C2·shared/bizview_conflicts.note_change）。没有这个模块 / 它出错 → 一律忽略，绝不影响写入。"""
    try:
        import importlib
        mod = importlib.import_module("poc_pharma.shared.bizview_conflicts")
        fn = getattr(mod, "note_change", None)
        if fn is not None:
            await fn(eid, entity_id, field)
    except Exception:  # noqa: BLE001
        pass


async def void_assertions(eid: int, *, source: str, source_ref_prefix: str, reason: str = "",
                          by_uid: int | None = None) -> int:
    """作废一批断言（C4 撤销导入批次用）：只打作废标记、不删。返回作废了几条；出错 → 0。前缀至少 3 个字。"""
    try:
        if not pol.valid_source(source) or len(str(source_ref_prefix or "")) < 3:
            return 0
        async with _store.session() as s:
            n = int(await s.void(int(eid or 0), source, str(source_ref_prefix), str(reason or "撤销")[:120]))
        _audit("bizview_void", eid=int(eid or 0), source=source, n=n, uid=by_uid)
        return n
    except Exception:  # noqa: BLE001
        return 0


async def forget(eid: int, *, entity_id: int | None = None, source_ref_prefix: str | None = None, by: str = "") -> int:
    """删客户 / 删账号 / 保留期到期时连带删断言（真删·只删不改）。返回删了几条断言；出错 → 0，不抛。
    entity_id：删这个实体（含人确认合并进来的）的全部断言，连同它的编号 / 指纹、归属关系、待确认记录、实体本身
    （它名下的订单等子实体保留，只断开归属）。source_ref_prefix：删出处以它开头的断言（至少 3 个字，防误删全部）。"""
    try:
        e = int(eid or 0)
        n = 0
        async with _store.session() as s:
            if entity_id is not None:
                root = await s.root(e, int(entity_id))
                fam = await s.family(e, root)
                if await s.get_entity(e, root) is None:
                    return 0
                n += await s.delete_assertions(e, fam, None)
                await s.delete_entities(e, fam)
            if source_ref_prefix is not None and len(str(source_ref_prefix)) >= 3:
                n += await s.delete_assertions(e, None, str(source_ref_prefix))
                await s.delete_digests(e, str(source_ref_prefix))
        _audit("bizview_forget", eid=e, n=n, by=str(by or "")[:40], mode="entity" if entity_id is not None else "prefix")
        return n
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 删断言失败: {type(exc).__name__}")
        return 0


# ── 读出口的价格红线复核─────────────────────────────
# 原来只在「存的那一刻」、只按「这一条断言自己带的线索」判一次，之后谁读都信库里的 masked 标记。于是：
#   · 红线名单 / 品类后来才变的，已存的价格永久留着（R2）；
#   · 同一个订单 / 产品上另一条不带商品线索的断言（对账回款、库存货值），金额照出（R3）；
#   · 只在进销存里维护的受管制品，宽名单（只认 Lucia 自己的产品表）不认它的名字，销售单的行项目单价照出（Y1）。
# 现在所有读出口（facts / current_state / timeline / entities——界面、同事工具、/v1、冲突识别、问数据、报表都经它们）
# 在把断言交出去之前共用这一道：按**此刻**的名单、按**整个实体**再判一遍，只会更严——
#   名单读不到 → 钱类全部占位、自由文字里的数字全抹；
#   实体沾受管制品（实体名 / 别名 / 编号、它的商品 / 分类 / 行项目等非聊天字段、它上面已有存成「已抹」的记录、
#     上面两层归属的产品 / 订单 / 合同 / 发票）
#     → 这个实体上的钱类 / 价格 / 成本一律占位，自由文字抹价格与数字，字典值里钱字眼的键占位——对老板 / 经理也一样
#     （与价格管理页「受管制品价格对老板也恒不显示」同口径）；
#   没沾 → 逐字节原样。
# 存的时候那一道照旧（纵深）；价格红线文件一字不改，只调用 compute_guard。
_READ_TTL = 2.0                     # 读出口的名单最多用这么久的缓存（批量读一轮只读一次·老板刚加的红线词 2 秒内生效）
_DERIVED_TTL = 60.0
_DERIVED: dict[int, tuple[float, int, frozenset[str] | None]] = {}      # None = 那一次没取全（按读不到处理）
_MARKS_LIMIT = 100_000              # 派生名单取产品资料：每句最多这么多行，超了不用半份
_MARK_FIELDS = sorted(f for f, c in pol.FIELD_CLASS.items() if c == "identity")
_CTX_LIMIT = 20000
_PARENT_KINDS = frozenset({"product", "order", "contract", "invoice"})   # 往上看这几类归属（发票 / 回款 → 订单 → 产品）
_HUB_KINDS = frozenset({"customer", "project"})   # 这两类上挂着大量往来记录：只拿基本信息 / 自定义字段判，不拿事件文字判
_FREE_CLASSES = frozenset({"text", "terms", "approval"})
_EV_KEEP = frozenset({"doc_kind", "ref", "currency", "type", "period", "date", "step"})   # 凭证里的结构字段（不是自由文字）
_EV_UNSURE = ("unreadable", "items_cut", "truncated")    # 凭证读不全的三种标记：解不开 / 商品名没放全 / 整份超长被截断
_EV_LOST: dict[str, Any] = {"unreadable": True}          # 凭证存了但解不开（换了钥匙 / 数据坏了）——原来当成「没有凭证」
_NUMERIC = re.compile(r"^[\s\d.,，:：/\-+%]*$")
# 挂在客户 / 项目上的「子对象」字段：<类>:<编号>:<字段>（CRM 商机 deal:77:amount / deal:77:name…·custom:* 自定义列不算）
_SUB_FIELD = re.compile(r"^((?!custom:)[a-z][a-z0-9_]{0,15}:[a-z0-9_]{1,24}):[a-z0-9_]{1,24}$")


_ITEMS_MAX, _ITEM_LEN, _ITEMS_CHARS = 50, 200, 2400     # 凭证整份封顶 4000 字（_dumps）·商品名这一栏留在 2400 字以内


def evidence_items(evidence: dict[str, Any] | None, item_names: Any) -> dict[str, Any] | None:
    """把这条断言牵涉的商品名（只有品名 / 规格 / 编号·**不带任何价格数字**）留一份在凭证的 `items` 里——读出口按此刻名单再判时
    的线索。放不下（太多 / 太长）→ 标 `items_cut`，读出口按命中处理。凭证里已经有 items 的不覆盖；没有商品名 → 原样。
    全渠道那一侧（omni_link._with_items）是同一个写法（地基不在时它也要能跑·有对拍锁）。"""
    names = [n.strip() for n in (str(x or "") for x in (item_names or ())) if n.strip()]
    if not names:
        return evidence
    ev = dict(evidence or {})
    if "items" in ev:
        return ev
    kept: list[str] = []
    used, cut = 0, False
    for n in names:
        if len(kept) >= _ITEMS_MAX or used + min(len(n), _ITEM_LEN) > _ITEMS_CHARS:
            cut = True
            break
        cut = cut or len(n) > _ITEM_LEN
        kept.append(n[:_ITEM_LEN])
        used += len(kept[-1])
    ev["items"] = kept
    if cut:
        ev["items_cut"] = True
    return ev


def _ctx_strings(v: Any) -> list[str]:
    """值里的文字（纯数字 / 日期样子的不算——金额本身不是「品名」，也免得编号是纯数字的名单项撞上金额）。"""
    return [t for t in _strings(v) if t and not _NUMERIC.match(t)]


def _ctx_field(kind: str, field: str, source: str) -> bool:
    """这条断言的文字算不算「这个实体是什么」的判定依据。聊天 / 外部 AI / AI 摘要只是信号（底线：它们定不了金额，也不拿它们
    把整个实体判成受管制）；客户 / 项目上挂着的往来事件（沟通摘要、询盘、会议…）不算——那一条自己的文字照样单独判。"""
    if pol.family(source) in ("chat", "agent", "ai"):
        return False
    cls = pol.field_class(field)
    if cls == "pii":
        return False
    if kind in _HUB_KINDS:
        return cls == "identity" or field.startswith("custom:")
    return True


async def _read_names_wide() -> set[str] | None:
    if time.time() - float(_NAMES["at"]) > _READ_TTL:
        _NAMES["at"] = 0.0
    return await _rx_names()


async def _derived_names(s: Any, eid: int, names: set[str]) -> frozenset[str]:
    """业务全景自己知道的受管制品（Y1）：产品实体的名称 / 分类 / 其它非钱字段里有宽名单上的名字（如进销存商品档案的分类
    「麻醉类」）→ 这个产品的名称、别名、编号也当受管制名用（只在读出口判定里用·不写回任何名单）。"""
    from poc_pharma.shared import compute_guard
    sig = hash(frozenset(names))
    c = _DERIVED.get(eid)
    if c and c[1] == sig and time.time() - c[0] < _DERIVED_TTL:
        if c[2] is None:                 # 上一次取产品资料超了上限（没取全）：这段时间内不重复去取，照样按读不到处理
            raise TooManyError("product_marks")
        return c[2]
    fn = getattr(s, "product_marks", None)
    if fn is None:
        return frozenset()
    try:
        # 只取判定用得上的字段（基本信息 + 自定义列）；任何一句超过上限 = 没取全 → 抛（read_names 按「名单读不到」从严·
        # 原来三句各自悄悄截断，漏掉的受管制品认不出来 = 放松方向）
        rows = await fn(eid, _MARKS_LIMIT, _MARK_FIELDS)
    except TooManyError:
        _DERIVED[eid] = (time.time(), sig, None)
        raise
    generic = f"{m.KIND_CN.get('product', '产品')}（"
    up: dict[int, int] = {}
    label: dict[int, set[str]] = {}
    text: dict[int, list[str]] = {}
    for r in rows:
        i = int(r["entity_id"])
        t, v = str(r.get("field") or ""), r.get("value")
        if t == "__merged__":
            up[i] = int(v)
        elif t == "__name__":
            nm = str(v or "").strip()
            if len(nm) >= 2 and not nm.startswith(generic):      # 没有名字时系统起的「产品（某来源）」不当品名用
                label.setdefault(i, set()).add(nm)
            text.setdefault(i, []).append(nm)
        elif t == "__key__":
            raw = str(v or "").split("|", 1)[-1].strip()
            if len(raw) >= 3:
                label.setdefault(i, set()).add(raw)
            text.setdefault(i, []).append(raw)
        elif _ctx_field("product", t, str(r.get("source") or "")) and (pol.field_class(t) == "identity" or t.startswith("custom:")):
            # 只拿基本信息（名称 / 分类 / 规格…）与原样保留的自定义列判——备注里顺口提到别的受管制品，不把这个品的名字也变成受管制名
            try:
                text.setdefault(i, []).extend(_ctx_strings(json.loads(r.get("value_json") or "null")))
            except ValueError:
                pass

    def _root(i: int) -> int:
        for _ in range(20):
            if i not in up:
                return i
            i = up[i]
        return i
    fam_text: dict[int, list[str]] = {}
    fam_label: dict[int, set[str]] = {}
    for i in set(text) | set(label):
        r0 = _root(i)
        fam_text.setdefault(r0, []).extend(text.get(i, []))
        fam_label.setdefault(r0, set()).update(label.get(i, set()))
    upper = {n.upper() for n in names}
    out: set[str] = set()
    for r0, ts in fam_text.items():
        if compute_guard.any_rx(ts, names) or any(t.upper() in upper for t in ts):
            out |= fam_label.get(r0, set())
    res = frozenset(out - names)
    _DERIVED[eid] = (time.time(), sig, res)
    return res


_UNREAD: Any = object()


async def read_names(eid: int, s: Any = None, wide: Any = _UNREAD) -> set[str] | None:
    """读出口用的受管制名单 = 此刻的宽名单 ∪ 业务全景自己知道的受管制品的名称与编号。读不到 → None（调用方从严）。wide：调用
    方**进库会话之前**已经读好的宽名单（`await _read_names_wide()`·None = 读不到）。**已经占着库会话（给了 s）的调用方
    必须传它**——读宽名单自己要向同一个连接池再借一条连接，占着一条再借一条，并发到连接池大小时每个请求都占着一条、都在
    等第二条，全部卡死。派生名单那一步用的就是 s，不另借。"""
    names = await _read_names_wide() if wide is _UNREAD else wide
    if names is None:
        return None
    try:
        if s is not None:
            return set(names) | await _derived_names(s, int(eid or 0), names)
        async with _store.session() as s2:
            return set(names) | await _derived_names(s2, int(eid or 0), names)
    except Exception as exc:  # noqa: BLE001 - 读不到 = 从严
        print(f"[bizview] 读受管制品名单失败（按读不到处理）: {type(exc).__name__}")
        return None


class _ReadGuard:
    """一次读（一个实体 / 一页实体 / 一段时间线）共用：名单只读一次，各实体「沾不沾受管制品」的结论记着不重算。

    （性能·判定一条不少）：这个对象里记着的东西**只在这一次读之内有效**（每次读新建一个·不跨请求、不跨名单版本）：
      · 调用方已经取到的家族 / 实体行 / 编号 / 归属（know / preload）——不再各查一遍；一页 / 一段时间线的编号与归属合成两句取；
      · 一段文字「含不含名单上的名字」的结论（any_rx·同一页里状态、品名大量重复）；
      · 抹数字的函数（mask·原来每抹一段文字都按整份名单重建一次）。
    结论与逐个现查、逐段现判完全相同（有对拍锁）。"""

    _TXT_CACHE_LEN = 200         # 更长的文字（备注全文…）不记结论：重复的可能小，免得这一次读里占内存

    def __init__(self, s: Any, eid: int, names: set[str] | None) -> None:
        self.s, self.eid, self.names = s, eid, names
        self.upper = {n.upper() for n in names} if names else set()
        self._own: dict[int, tuple[bool, str]] = {}
        self._hit: dict[int, bool] = {}
        self._fam: dict[int, list[int]] = {}
        self._ent: dict[int, dict[str, Any] | None] = {}
        self._keys: dict[int, list[dict[str, Any]]] = {}       # 根 → 家族名下的编号
        self._rels: dict[int, list[dict[str, Any]]] = {}       # 根 → 家族的归属关系（往上）
        self._roots: dict[int, int] = {}
        self._sub: dict[int, set[str]] = {}                    # 根 → 这个实体上沾受管制品的子对象（「deal:77」…）
        self._member: dict[int, int] = {}                      # 家族成员 → 根
        self._txt: dict[str, bool] = {}
        self._masker: Any = None
        self._by_first: dict[str, tuple[str, ...]] | None = None

    def know(self, root: int, *, fam: list[int] | None = None, ent: dict[str, Any] | None = None) -> None:
        """调用方已经取到的：这个根的家族、这个根自己的实体行。"""
        if fam is not None:
            self._fam.setdefault(int(root), [int(i) for i in fam])
        if ent is not None:
            self._ent.setdefault(int(root), ent)

    async def preload(self, fams: dict[int, list[int]]) -> None:
        """一批实体（根 → 家族）的编号与归属一次取好：与逐个实体各查一次取到的行完全相同，只是合成两句。"""
        todo = {int(r): [int(i) for i in f] for r, f in fams.items() if int(r) not in self._keys or int(r) not in self._rels}
        for r, f in todo.items():
            self._fam.setdefault(r, f)
        if not todo:
            return
        member = {i: r for r, f in todo.items() for i in f}
        keys: dict[int, list[dict[str, Any]]] = {r: [] for r in todo}
        rels: dict[int, list[dict[str, Any]]] = {r: [] for r in todo}
        for k in await self.s.keys_of(self.eid, sorted(member)):
            keys[member[int(k["entity_id"])]].append(k)
        for p in await self.s.parents(self.eid, sorted(member)):
            rels[member[int(p["child_id"])]].append(p)
        for r in todo:
            self._keys.setdefault(r, keys[r])
            self._rels.setdefault(r, rels[r])

    def keys(self, root: int) -> list[dict[str, Any]] | None:
        """这个根名下的编号（preload / 判过之后才有；没有 → None，调用方自己查）。"""
        return self._keys.get(int(root))

    async def _family(self, root: int) -> list[int]:
        if root not in self._fam:
            self._fam[root] = list(await self.s.family(self.eid, root))
        return self._fam[root]

    async def _entity(self, i: int) -> dict[str, Any] | None:
        if i not in self._ent:
            self._ent[i] = await self.s.get_entity(self.eid, i)
        return self._ent[i]

    async def _keys_of(self, root: int, fam: list[int]) -> list[dict[str, Any]]:
        if root not in self._keys:
            self._keys[root] = list(await self.s.keys_of(self.eid, fam))
        return self._keys[root]

    async def _parents(self, root: int) -> list[dict[str, Any]]:
        if root not in self._rels:
            self._rels[root] = list(await self.s.parents(self.eid, await self._family(root)))
        return self._rels[root]

    async def _root(self, i: int) -> int:
        if i not in self._roots:
            self._roots[i] = int(await self.s.root(self.eid, i))
        return self._roots[i]

    def _has(self, t: str) -> bool:
        """= compute_guard.has_rx(t, 名单)（「名单上任一个名字是 t 的子串」）。名单按首字分好组，只比首字在 t 里出现过的那些名字——
        一个名字是 t 的子串，它的首字必然在 t 里，所以结论与逐个名字比完全相同（有随机对拍锁）；名单两万个名字时不用每段文字比两万次。"""
        if self._by_first is None:
            groups: dict[str, list[str]] = {}
            for n in self.names or ():
                groups.setdefault(n[:1], []).append(n)
            self._by_first = {k: tuple(v) for k, v in groups.items()}
        idx = self._by_first
        if "" in idx:                 # 名单里有空串（不该有）：按 has_rx 的原口径，任何非空文字都算命中
            return True
        return any(n in t for ch in set(t) for n in idx.get(ch, ()))

    def any_rx(self, texts: list[str]) -> bool:
        """= compute_guard.any_rx(texts, 名单)；每段文字的结论这一次读之内记着（同一段文字、同一份名单，结论不会变）。"""
        seen = self._txt
        if not self.names:
            return False
        for t in texts:
            if not isinstance(t, str) or not t:
                continue
            h: bool | None = self._has(t) if len(t) > self._TXT_CACHE_LEN else seen.get(t)
            if h is None:
                h = seen[t] = self._has(t)
            if h:
                return True
        return False

    def mask(self, text: Any) -> str:
        """= compute_guard.mask_price(text, 名单)；抹数字的函数这一次读只建一次。"""
        from poc_pharma.shared import compute_guard
        t = str(text or "")
        if not t:
            return t
        if self._masker is None:
            self._masker = compute_guard._num_masker(self.names, PH)
        return str(self._masker(compute_guard._price_pat().sub(PH, t)))

    async def _own_hit(self, root: int, rows: list[dict[str, Any]] | None = None) -> tuple[bool, str]:
        """这个实体自己（含合并进来的）沾不沾 → (沾, 类型)。rows = 调用方已经取到的全部断言（没给 / 可能没取全就另取）。"""
        if root in self._own:
            return self._own[root]
        s, e = self.s, self.eid
        fam = await self._family(root)
        kind = ""
        texts: list[str] = []
        for i in fam:
            ent = await self._entity(i)
            if ent:
                if i == root or not kind:
                    kind = str(ent.get("kind") or "")
                texts.append(str(ent.get("display_name") or ""))
        hit = False
        for k in await self._keys_of(root, fam):
            if k["key_type"] not in m.FP_KEYS and str(k["key_value"]).split("|", 1)[-1].upper() in self.upper:
                hit = True
        if not hit:
            live: list[dict[str, Any]]
            if rows is None or len(rows) >= 2000:
                fn = getattr(s, "ctx_rows", None)
                rows = await fn(e, fam, _CTX_LIMIT) if fn is not None else await s.assertions(e, fam, None, limit=_CTX_LIMIT)
                if len(rows or []) >= _CTX_LIMIT:
                    hit = True                                  # 太多、没取全 → 判不了 = 从严
                fn2 = getattr(s, "masked_live", None)
                if kind in _HUB_KINDS:
                    live = []                                   # 客户 / 项目不用「已抹记录 → 整体沾」这一条（见下），不查
                else:
                    live = await fn2(e, fam) if fn2 is not None else _live_masked(rows or [])
            else:
                live = _live_masked(rows)
            # 这个订单 / 产品 / 发票…上已经有一条存的时候就按价格红线抹掉的记录（当时的线索里有受管制品——线索本身不存，如订单金额
            # 那条带着商品清单）→ 整个实体算沾：同一实体上别的、线索里没带商品的金额也不出。客户 / 项目不这么算（挂的记录太杂）。
            if kind not in _HUB_KINDS and any(_ctx_field(kind, str(a.get("field") or ""), str(a.get("source") or "")) for a in live):
                hit = True
            subs: dict[str, list[str]] = {}
            for a in rows or []:
                if hit:
                    break
                fld, src_ = str(a.get("field") or ""), str(a.get("source") or "")
                sub = _SUB_FIELD.match(fld)
                if a.get("voided_at") or not (sub or _ctx_field(kind, fld, src_)):
                    continue
                try:
                    found = _ctx_strings(json.loads(a.get("value_json") or "null"))
                except ValueError:
                    continue
                if sub and pol.family(src_) not in ("chat", "agent", "ai"):
                    subs.setdefault(sub.group(1), []).extend(found)     # 同一个商机的名称 / 阶段 / 备注…放在一起判
                if _ctx_field(kind, fld, src_):
                    texts.extend(found)
            hit = hit or self.any_rx(texts)
            if not hit:
                self._sub[root] = {p for p, ts in subs.items() if self.any_rx(ts)}
        for i in fam:
            self._member[i] = root
        self._own[root] = (hit, kind)
        return hit, kind

    async def hit(self, root: int, rows: list[dict[str, Any]] | None = None) -> bool:
        """这个实体沾不沾受管制品（名单读不到 = 沾）。自己不沾 → 再看上面两层归属里的产品 / 订单 / 合同 / 发票。"""
        if self.names is None:
            return True
        root = int(root)
        if root in self._hit:
            return self._hit[root]
        got, _kind = await self._own_hit(root, rows)
        seen, level = {root}, [root]
        for _ in range(2):
            if got or not level:
                break
            nxt: list[int] = []
            rels: list[dict[str, Any]] = []
            for r in level:
                rels.extend(await self._parents(r))
            for rel in rels:
                if str(rel.get("rel") or "") not in _PARENT_KINDS:      # 归属到客户 / 项目的不往上看（那两类不拿来判）
                    continue
                pr = await self._root(int(rel["parent_id"]))
                if pr in seen:
                    continue
                seen.add(pr)
                ph, pk = await self._own_hit(pr)
                if pk in _PARENT_KINDS:
                    got = got or ph
                    nxt.append(pr)
            level = nxt
        self._hit[root] = got
        return got

    def view(self, v: dict[str, Any], ent_hit: bool) -> dict[str, Any]:
        """一条断言（_view 的结果）出门前按价格红线处理。没命中 → 原样返回同一个对象。"""
        cls, f, names = v.get("class"), str(v.get("field") or ""), self.names
        if cls == "pii":
            return v
        value, ev = v.get("value"), v.get("evidence") or {}
        # 凭证里留着这条事件牵涉的商品名（全渠道回款 / 订单状态 / 报价单 / 合同·单据识别的发票）——那是判定线索。凭证解不开、被
        # 截断、或商品名没放全（_EV_UNSURE）→ 线索不全 = 按命中处理（读不到从严）。
        unsure = any(ev.get(k) for k in _EV_UNSURE)
        # 挂在客户 / 项目上的子对象（CRM 商机 deal:<编号>:…）：客户整体不因为一个商机就算沾，但**同一个商机**的各个字段一起判——
        # 商机名称里有受管制品名 → 这个商机的金额 / 阶段等也按命中处理（⚪8：原来金额那条自己的文字里没有品名、照出）。
        sub = _SUB_FIELD.match(f)
        sub_hit = sub is not None and sub.group(1) in self._sub.get(self._member.get(int(v.get("entity_id") or 0), -1), ())
        if not (names is None or ent_hit or unsure or sub_hit
                or self.any_rx([*_ctx_strings(value), *_ctx_strings(ev)])):
            return v
        out = v
        if pol.is_money_field(f, cls):
            if value is not None and value != PH:
                out = {**out, "value": PH, "masked": True}
        elif value is not None and value != PH:
            nv = _mask_tree(value, names, cls in _FREE_CLASSES, plain=pol.plain_name(f), mask=self.mask)
            if nv != value:
                out = {**out, "value": nv, "masked": True}
        if ev:
            nev = {k: (x if k in _EV_KEEP else _walk_strings(x, self.mask)) for k, x in ev.items()}
            if nev != ev:
                out = {**out, "evidence": nev}
        return out


def _live_masked(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """这些断言里「存的时候已抹、且没被同一出处更新的记录取代」的那些（内存里算·与存储层 masked_live 同口径）。"""
    latest: dict[tuple[str, str, str], dict[str, Any]] = {}
    for a in rows:
        if a.get("voided_at") or "source_ref" not in a:
            continue
        k = (str(a.get("field")), str(a.get("source")), str(a.get("source_ref")))
        if k not in latest or int(a.get("id") or 0) > int(latest[k].get("id") or 0):
            latest[k] = a
    return [a for a in latest.values() if a.get("masked")]


def _mask_tree(v: Any, names: set[str] | None, free: bool, money: bool = False, depth: int = 0, *,
               plain: bool = False, mask: Any = None) -> Any:
    """沾受管制品的实体上，不是钱类字段的值：钱字眼的键（price / amount / 合计…）下面的一律占位；自由文字类（文字说明 /
    条款 / 审批）每段文字抹价格写法与裸数字（品名里的数字、规格数字、紧贴字母的编号保留·compute_guard.mask_price）；
    数量 / 日期 / 编号样子的字段或键（plain）只抹价格写法——数量照常给。"""
    from poc_pharma.shared import compute_guard
    if v is None or isinstance(v, bool) or depth > 6:
        return v
    if isinstance(v, dict):
        return {k: _mask_tree(x, names, free, money or pol.money_name(k), depth + 1, plain=pol.plain_name(k), mask=mask)
                for k, x in v.items()}
    if isinstance(v, list):
        return [_mask_tree(x, names, free, money, depth + 1, plain=plain, mask=mask) for x in v]
    if money:
        return PH if v != "" else v
    if isinstance(v, str) and free:
        if plain:
            return str(compute_guard._price_pat().sub(PH, v))
        return mask(v) if mask is not None else compute_guard.mask_price(v, names)   # mask = 同一份名单建好的同一个抹法
    if free and not plain and isinstance(v, (int, float)):
        return PH          # 自由文字类字段里的裸数字（「custom:实收 = 7766」这种认不出名字的）：沾受管制品的实体上一律不出
    return v


async def restricted_entities(eid: int, entity_ids: Any) -> set[int]:
    """这些实体里，此刻沾受管制品的那些（名单读不到 / 出错 = 全部算沾）。给不直接读断言、但要展示这些实体上的数字的出口用
    （冲突单里早先存下的各方说法…）。一次调用共用一份名单与归属结论。"""
    ids = sorted({int(i) for i in (entity_ids or []) if i is not None})
    if not ids:
        return set()
    try:
        e = int(eid or 0)
        out: set[int] = set()
        wide = await _read_names_wide()               # 先读名单、再进库会话（不占着连接再借连接·见 read_names）
        async with _store.session() as s:
            names = await read_names(e, s, wide)
            if names is None:
                return set(ids)
            g = _ReadGuard(s, e, names)
            for i in ids:
                if await g.hit(await s.root(e, i)):
                    out.add(i)
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 判实体是否受管制失败（按受管制处理）: {type(exc).__name__}")
        return set(ids)


async def entity_restricted(eid: int, entity_id: int) -> bool:
    return int(entity_id) in await restricted_entities(eid, [entity_id])


# ── 读 ─────────────────────────────────────────────────────────────────────────
def _view(a: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(a.get("value_json") or "null")
    except ValueError:
        value = None
    cls = pol.field_class(a["field"])
    if cls == "pii":
        value = (value or {}).get("mask") if isinstance(value, dict) else None
    elif a["field"] == "owner" and isinstance(value, dict):
        # CRM 负责人说法带着那位用户的编号 / 名字 / 邮箱（认人用·bizview_owners 直接读账本）。读出口照旧只给一段显示文字（名字·
        # 没有就编号）——邮箱不从这里出去，只在「CRM 负责人对应」页给老板 / 经理看。
        value = str(value.get("name") or value.get("id") or "")
    ev: dict[str, Any] = {}
    if a.get("evidence_enc"):
        try:
            from poc_pharma.shared import field_crypto
            raw = field_crypto.decrypt(a["evidence_enc"])
            ev = json.loads(raw) if raw.startswith("{") else _EV_LOST
            ev = ev if isinstance(ev, dict) else _EV_LOST
        except Exception:  # noqa: BLE001
            ev = _EV_LOST
        ev = dict(ev)
    return {"id": int(a["id"]), "entity_id": int(a["entity_id"]), "source": a["source"],
            "source_label": pol.source_label(a["source"]), "source_ref": a.get("source_ref") or "", "field": a["field"],
            "field_label": pol.field_label(a["field"]), "class": cls, "value": PH if a.get("masked") else value,
            "masked": bool(a.get("masked")), "tainted": bool(a.get("tainted")), "as_of": a.get("as_of"),
            "recorded_at": a.get("recorded_at"), "confidence": a.get("confidence"), "by_uid": a.get("by_uid"),
            "legal_entity": a.get("legal_entity") or "", "currency": a.get("currency") or "",
            "value_fp": a.get("value_fp") or "", "evidence": ev, "voided": bool(a.get("voided_at")),
            "void_reason": a.get("void_reason") or ""}


async def facts(eid: int, entity_id: int, field: str | None = None) -> list[dict[str, Any]]:
    """该实体（含人确认合并进来的）的断言，新 → 旧；带出处 / 时间 / 证据 / 污染标记 / 主体 / 币种。不含已作废的。出错 → []。"""
    try:
        e = int(eid or 0)
        await refresh_rules(e)
        wide = await _read_names_wide()               # 先读名单、再进库会话（见 read_names）
        async with _store.session() as s:
            root = await s.root(e, int(entity_id))
            fam = await s.family(e, root)
            rows = await s.assertions(e, fam, field, limit=2000)
            g = _ReadGuard(s, e, await read_names(e, s, wide))
            g.know(root, fam=fam)
            hit = await g.hit(root, rows if field is None else None)
        return [g.view(_view(a), hit) for a in rows]
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 读断言失败: {type(exc).__name__}")
        return []


def _ts(f: dict[str, Any]) -> float:
    return float(f.get("as_of") or f.get("recorded_at") or 0)


def _date(f: dict[str, Any]) -> str:
    t = _ts(f)
    return time.strftime("%m-%d", time.localtime(t)) if t else ""


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a["class"] == "pii":
        return bool(a["value_fp"]) and a["value_fp"] == b["value_fp"]
    if a["masked"] or b["masked"]:
        return bool(a["masked"]) == bool(b["masked"])
    if a["class"] in pol.MONEY_CLASSES:
        try:
            return Decimal(str(a["value"])) == Decimal(str(b["value"])) and (a["currency"] or "") == (b["currency"] or "")
        except (InvalidOperation, ValueError):
            pass
    norm = flows._norm
    return norm(json.dumps(a["value"], ensure_ascii=False, sort_keys=True, default=str)) == \
        norm(json.dumps(b["value"], ensure_ascii=False, sort_keys=True, default=str))


def _pick(eid: int, field: str, kind: str | None, items: list[dict[str, Any]]) -> dict[str, Any]:
    cls = pol.field_class(field)
    order = authority_for(eid, field, kind=kind)
    labels = [pol.SOURCES.get(p, pol.source_label(p)) for p in order]
    ranked: list[tuple[int, dict[str, Any]]] = []
    signals: list[tuple[None, dict[str, Any]]] = []
    for f in items:
        r = pol.rank_of(order, f["source"])
        if r is None:
            signals.append((None, f))
        else:
            ranked.append((r, f))
    ranked.sort(key=lambda x: (x[0], -_ts(x[1]), -(x[1]["confidence"] or 0), -x[1]["id"]))
    rules = _applied_rules(eid, field, kind)
    rule_txt = "；".join(r.get("note") or pol.describe_rule(r) for r in rules)
    out: dict[str, Any] = {"field": field, "field_label": pol.field_label(field), "class": cls,
                           "class_label": pol.CLASS_CN.get(cls, cls), "authority": order, "rules": [r.get("id") for r in rules],
                           "value": None, "masked": False, "currency": "", "legal_entity": "", "source": None,
                           "source_label": "", "as_of": None, "assertion_id": None, "others": [], "signals": []}
    if ranked:
        top = ranked[0][1]
        why = f"采用{top['source_label']}{(' ' + _date(top)) if _date(top) else ''}的记录：「{out['class_label']}」以" \
              f"{' > '.join(labels[:4])}为准" + (f"（企业规矩：{rule_txt}）" if rule_txt else "（平台默认）")
        out.update(value=top["value"], masked=top["masked"], currency=top["currency"], legal_entity=top["legal_entity"],
                   source=top["source"], source_label=top["source_label"], as_of=top["as_of"], assertion_id=top["id"],
                   tainted=top["tainted"], why=why)
        for r, f in ranked[1:]:
            if f["source"] == top["source"]:
                wn = f"同一来源较早的记录，已被{_date(top) or '更新'}的记录取代"
            elif r == ranked[0][0]:
                wn = "与采用的那条同一档来源，但时间更早"
            else:
                wn = f"{f['source_label']}排在{top['source_label']}之后（「{out['class_label']}」的依据顺序：{' > '.join(labels[:5])}）"
            out["others"].append({"assertion_id": f["id"], "source": f["source"], "source_label": f["source_label"],
                                  "value": f["value"], "currency": f["currency"], "as_of": f["as_of"],
                                  "differs": not _same(top, f), "why_not": wn})
    else:
        out["why"] = f"还没有能当「{out['class_label']}」依据的来源（只有聊天 / 外部说法）" if signals else "还没有记录"
    for _r, f in signals:
        fam = pol.family(f["source"])
        if fam in ("chat", "agent"):
            wn = f"{'客户聊天' if fam == 'chat' else '外部 AI 买家'}只当信号，不能作为「{out['class_label']}」的依据"
        elif fam == "ai":
            wn = f"AI 生成的摘要不能作为「{out['class_label']}」的依据"
        elif not pol.allowed(cls, f["source"]):
            wn = f"{f['source_label']}不能作为「{out['class_label']}」的依据（平台底线）"
        else:
            wn = f"企业规矩不再参考{f['source_label']}"
        out["signals"].append({"assertion_id": f["id"], "source": f["source"], "source_label": f["source_label"],
                               "value": f["value"], "as_of": f["as_of"], "tainted": f["tainted"], "why_not": wn})
    return out


def _consolidate(sub: dict[str, dict[str, Any]], st: dict[str, Any]) -> dict[str, Any]:
    """合并视图：分币种合计；只有企业设了本位币且每个币种都有汇率才换算合计——绝不自己猜汇率。"""
    by_cur: dict[str, Decimal] = {}
    hidden = 0
    for r in sub.values():
        if r.get("masked"):
            hidden += 1
            continue
        try:
            v = Decimal(str(r.get("value")))
        except (InvalidOperation, ValueError):
            continue
        by_cur[r.get("currency") or ""] = by_cur.get(r.get("currency") or "", Decimal(0)) + v
    base = str(st.get("base_currency") or "")
    rates = (st.get("fx") or {}).get("rates") or {}
    out: dict[str, Any] = {"by_currency": {k or "?": str(v) for k, v in by_cur.items()}, "converted": None,
                           "base_currency": base, "fx_as_of": (st.get("fx") or {}).get("as_of") or ""}
    missing = [c or "（币种未知）" for c in by_cur if not (c and (c == base or c in rates))]
    if base and by_cur and not missing:
        tot = sum((v if c == base else v * Decimal(str(rates[c])) for c, v in by_cur.items()), Decimal(0))
        out["converted"] = str(tot.quantize(Decimal("0.01")))
        out["note"] = f"按企业设的汇率表换算成 {base}"
    else:
        out["note"] = ("没设本位币和汇率，按币种分列（不自己猜汇率）" if not base else
                       f"{'、'.join(missing)} 没有汇率，按币种分列（不自己猜汇率）") if by_cur else ""
    if hidden:
        out["note"] = (out.get("note") or "") + f"；{hidden} 个主体的金额依规不显示，没计入"
    return out


def _deal_labels(fields: dict[str, Any]) -> None:
    """挂在客户上的 CRM 商机字段给人看的叫法：字段名里的那一段是数字编号或编号换成的短记号（crm_model.deal_seg），界面上原来
    直接显示字段名（「deal:77:amount」）。改成「商机「年度续约」的金额」——商机名称取这位客户身上这个商机名称字段**此刻
    给这位查看人的值**（已经过读出口复核·被抹掉的名称不用，退回「商机的金额」）。只改 field_label，字段名与值不动。"""
    names: dict[str, str] = {}
    for k, r in fields.items():
        sub = pol.deal_sub(k)
        if sub and k.endswith(":name") and not k.startswith("custom:"):
            v = r.get("value") if isinstance(r, dict) else None
            if isinstance(v, str) and v.strip() and PH not in v:
                names[sub[0]] = re.sub(r"[\x00-\x1f\x7f]", "", v).strip()
    for k, r in fields.items():
        label = pol.deal_label(k, names)
        if label and isinstance(r, dict):
            r["field_label"] = label


def _compute_state(e: int, ent: dict[str, Any], rows: list[dict[str, Any]], brief: dict[str, Any], st: dict[str, Any],
                   legal_entity: str | None, guard: Any = None, hit: bool = False) -> dict[str, Any]:
    fs = [_view(a) for a in rows]
    if guard is not None:          # 读出口价格红线复核：先按此刻名单 / 整个实体处理每条断言，再挑当前值（others / 信号 / 合计随之）
        fs = [guard.view(f, hit) for f in fs]
    default_le = str(st.get("default_entity") or "")
    if legal_entity:
        fs = [f for f in fs if (f["legal_entity"] or default_le) == legal_entity]
    kind = ent["kind"]
    by_field: dict[str, list[dict[str, Any]]] = {}
    for f in fs:
        by_field.setdefault(f["field"], []).append(f)
    fields: dict[str, Any] = {}
    for field, items in by_field.items():
        les = {f["legal_entity"] or default_le for f in items}
        if len(les) > 1 and not legal_entity:
            sub = {le or "": _pick(e, field, kind, [f for f in items if (f["legal_entity"] or default_le) == le]) for le in les}
            cls = pol.field_class(field)
            res: dict[str, Any] = {"field": field, "field_label": pol.field_label(field), "class": cls,
                                   "by_legal_entity": sub, "value": None, "assertion_id": None,
                                   "why": "不同主体各有一份，按主体分列（不是冲突）"}
            if cls in pol.MONEY_CLASSES:
                res["consolidated"] = _consolidate(sub, st)
            fields[field] = res
        else:
            fields[field] = _pick(e, field, kind, items)
    _deal_labels(fields)
    flow_out = None
    ch = flows.choose_flow(kind, {f["source"] for f in fs})
    if ch:
        name, fl = ch
        ev_rules = [r for r in _cached_rules(e) if r.get("type") == "evidence" and (not r.get("kind") or r.get("kind") == kind)]
        fl2 = flows.apply_evidence_rules(fl, ev_rules)
        flow_out = {"name": name, "label": fl2.get("label", ""), **flows.evaluate(fl2, fs)}
    les_all = sorted({f["legal_entity"] or default_le for f in fs} - {""})
    return {"entity": brief, "fields": fields, "flow": flow_out, "legal_entities": les_all,
            "legal_entity": legal_entity or "", "rules": [r.get("id") for r in _cached_rules(e)]}


async def current_state(eid: int, entity_id: int, *, legal_entity: str | None = None) -> dict[str, Any]:
    """按「底线 > 企业规矩」算出的当前值 + 为什么（每个字段带采用的出处、没采用的为什么），以及凭证驱动的业务流程步骤。
    legal_entity（C1-7·关键字）：只看某个主体；不给 = 合并视图——同一字段不同主体各有一份时按主体分列（`by_legal_entity`），
    金额另给 `consolidated`（分币种合计 / 按企业汇率换算）。出错 / 不存在 → {}。"""
    try:
        e = int(eid or 0)
        await refresh_rules(e)
        st = await get_settings(e)
        wide = await _read_names_wide()               # 先读名单、再进库会话（见 read_names）
        async with _store.session() as s:
            root = await s.root(e, int(entity_id))
            ent = await s.get_entity(e, root)
            if not ent:
                return {}
            fam = await s.family(e, root)
            rows = await s.assertions(e, fam, None, limit=2000)
            g = _ReadGuard(s, e, await read_names(e, s, wide))
            g.know(root, fam=fam, ent=ent)
            await g.preload({root: fam})                     # 编号 / 归属取一次：摘要（_brief）与价格红线复核共用
            brief = await _brief(s, e, ent, fam=fam, keys=g.keys(root))
            hit = await g.hit(root, rows)
        return _compute_state(e, ent, rows, brief, st, legal_entity, g, hit)
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 算当前状态失败: {type(exc).__name__}")
        return {}


_COMPACT = ("value", "currency", "masked", "source", "as_of", "assertion_id", "legal_entity")


def _compact(r: dict[str, Any]) -> dict[str, Any]:
    if "by_legal_entity" in r:
        out: dict[str, Any] = {"by_legal_entity": {k: _compact(v) for k, v in r["by_legal_entity"].items()}}
        if r.get("consolidated"):
            out["consolidated"] = r["consolidated"]
        return out
    return {k: r.get(k) for k in _COMPACT}


def strip_money(state: dict[str, Any], *, own: bool = False) -> dict[str, Any]:
    """给看不了经营数据的人（老板 / 经理之外）：金额 / 价格类字段换成占位（值、其它来源、信号、合并合计都去掉）。
    own=True（D2-1·这是他自己负责的客户或其名下的订单等·且企业开关开着）→ 白名单里的金额（订单额 / 应收 / 回款 /
    商机金额…·`bizview_policy.staff_money_ok`）照实给、连同各来源不一致的说法；价格类 / 成本 / 税额照旧占位；
    跨主体的合并合计不给（汇总口径）。名字带成本 / 毛利 / 出厂价等字眼的字段不管哪一类都占位。"""
    def _hide(r: dict[str, Any]) -> dict[str, Any]:
        r = {**r, "value": BIZ_ONLY, "masked": True, "others": [], "signals": [], "consolidated": None}
        if "by_legal_entity" in r:
            r["by_legal_entity"] = {k: _hide({**v, "class": "money"}) for k, v in r["by_legal_entity"].items()}
        return r

    def _parts(f: str, r: dict[str, Any]) -> dict[str, Any]:
        # 值是字典的字段（进销存行项目 {品名, 数量, 单价, 金额}、报价事件 {合计…}）里钱字眼的键换成占位——原来整个字段算「文字类」，
        # 开关关着员工也看得到单价、报价合计。品名 / 数量这些不是钱的照留。
        def _v(x: Any) -> Any:
            return pol.staff_parts(f, x, own, BIZ_ONLY)
        out = r
        if _v(r.get("value")) is not r.get("value"):
            out = {**out, "value": _v(r.get("value"))}
        for k in ("others", "signals"):
            items = r.get(k) or []
            new = [({**o, "value": _v(o.get("value"))} if _v(o.get("value")) is not o.get("value") else o) for o in items]
            if any(a is not b for a, b in zip(new, items)):
                out = {**out, k: new}
        if "by_legal_entity" in r:
            out = {**out, "by_legal_entity": {le: _parts(f, v) for le, v in r["by_legal_entity"].items()}}
        return out

    def _one(r: dict[str, Any]) -> dict[str, Any]:
        f = str(r.get("field") or "")
        if pol.staff_never(f):
            return _hide(r)
        if pol.is_money_field(f, r.get("class")):
            if own and pol.staff_money_ok(f):
                return {**r, "consolidated": None} if r.get("consolidated") else r
            return _hide(r)
        return _parts(f, r)
    out = dict(state)
    out["fields"] = {k: _one(v if v.get("field") else {**v, "field": k}) for k, v in (state.get("fields") or {}).items()}
    return out


def _no_quote(ev: Any) -> dict[str, Any]:
    """去掉凭据里的原话 / 备注（值换成占位时一并去掉·不然占位了原话照出）。"""
    return {k: v for k, v in ev.items() if k not in ("quote", "note")} if isinstance(ev, dict) else {}


def strip_events(events: list[dict[str, Any]], *, own: bool = False) -> list[dict[str, Any]]:
    """时间线给老板 / 经理之外的人：与 strip_money 同一口径（own = 自己负责的客户 → 白名单金额照实给）。
    金额那一格换成占位的同时，这条记录带的**原话 / 备注**（evidence.quote / note）一并去掉——原来值占位了，「期末应收
    4321 元」「这单总价 50000 元」这样的原话照出。"""
    out = []
    for e in events:
        f = str(e.get("field") or "")
        money = pol.is_money_field(f, e.get("class"))
        if pol.staff_never(f) or (money and not (own and pol.staff_money_ok(f))):
            e = {**e, "value": BIZ_ONLY, "masked": True, "evidence": _no_quote(e.get("evidence"))}
        elif not money:                      # Y2：字典值里钱字眼的键（行项目单价 / 报价合计…）换成占位
            nv = pol.staff_parts(f, e.get("value"), own, BIZ_ONLY)
            if nv is not e.get("value"):     # 里面有一格换成了占位 → 原话 / 备注同样不出（与上一支同口径·合并时补）
                e = {**e, "value": nv, "evidence": _no_quote(e.get("evidence"))}
        out.append(e)
    return out


def _flat(v: Any) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)


def guard_staff(state: dict[str, Any], events: list[dict[str, Any]], names: set[str] | None
                ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """价格红线（D2-1 这个新出口·读的时候再核一遍）：给员工看的金额，按**此刻**的受管制品名单再判——名单读不到 → 金额全部占位；
    这条记录所属的实体（名称 / 别名 / 商品 / 品类等非金额字段）或金额那一格的文字里有名单上的名字 → 这一格占位。
    存的时候已经按当时的名单抹过；这里补的是「后来才列进名单」与「名单这会儿读不到」两种情况。只会更严。"""
    from poc_pharma.shared import compute_guard

    def _is_money(f: str, cls: Any) -> bool:
        return pol.is_money_field(f, cls)
    ent = state.get("entity") or {}
    base = [str(ent.get("name") or ""), *[str(a) for a in (ent.get("aliases") or [])]]
    fields = state.get("fields") or {}
    ctx_state = base + [_flat(r.get("value"))[:400] for k, r in fields.items()
                        if not _is_money(str(r.get("field") or k), r.get("class")) and r.get("value") not in (None, BIZ_ONLY)]
    by_ent: dict[Any, list[str]] = {}
    for e in events:
        if not _is_money(str(e.get("field") or ""), e.get("class")) and e.get("value") not in (None, BIZ_ONLY):
            by_ent.setdefault(e.get("entity_id"), []).append(_flat(e.get("value"))[:400])
    for e in events:
        ab = e.get("about") or {}
        if ab.get("name"):
            by_ent.setdefault(e.get("entity_id"), []).append(str(ab["name"]))

    def _hit(ctx: list[str], value: Any) -> bool:
        return names is None or bool(compute_guard.rx_hit([*ctx, _flat(value)], names))

    def _field(k: str, r: dict[str, Any]) -> dict[str, Any]:
        f = str(r.get("field") or k)
        if not _is_money(f, r.get("class")) or r.get("value") == BIZ_ONLY:
            return r
        if "by_legal_entity" in r:
            sub = {le: _field(k, {**v, "field": f, "class": r.get("class")}) for le, v in r["by_legal_entity"].items()}
            return {**r, "by_legal_entity": sub}
        vals = [r.get("value"), *[o.get("value") for o in (r.get("others") or [])], *[x.get("value") for x in (r.get("signals") or [])]]
        if any(_hit(ctx_state, v) for v in vals if v is not None):
            return {**r, "value": compute_guard.PLACEHOLDER, "masked": True, "others": [], "signals": [], "consolidated": None}
        return r
    out_state = dict(state)
    out_state["fields"] = {k: _field(k, r) for k, r in fields.items()}
    out_events = []
    for e in events:
        if _is_money(str(e.get("field") or ""), e.get("class")) and e.get("value") not in (None, BIZ_ONLY) \
                and _hit(base + by_ent.get(e.get("entity_id"), []), e.get("value")):
            e = {**e, "value": compute_guard.PLACEHOLDER, "masked": True}
        out_events.append(e)
    return out_state, out_events


async def staff_view(eid: int, user: dict[str, Any], entity_id: int, state: dict[str, Any],
                     events: list[dict[str, Any]] | None = None, *, own: bool | None = None, names: Any = _UNREAD
                     ) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    """老板 / 经理之外的人看一个实体：→ (状态, 时间线, 这是不是他能看金额的客户)。三个出口（界面 / 同事工具 / 批量取）共用。
    own 不给 = 这里现判（money_can_see）；批量取时调用方用 money_roots 一次算好范围再传进来（不逐个实体重算）。names：
    调用方已经读好的宽名单（None = 读不到·从严）。批量取在库会话里逐个实体调这里——不给的话每个实体都要向连接池再借一条
    连接去读名单（占着一条再借一条）；不给 = 这里现读（与原来一样）。"""
    from poc_pharma.shared import compute_guard
    if own is None:
        own = await money_can_see(eid, user, entity_id)
    st, ev = strip_money(state, own=own), strip_events(events or [], own=own)
    if own:
        if names is _UNREAD:
            try:
                names = await compute_guard.restricted_names()
            except Exception:  # noqa: BLE001
                names = None
        st, ev = guard_staff(st, ev, names)
    return st, ev, own


BIZ_ONLY = "（经营数据·老板 / 经理可见）"


async def entities(eid: int, kind: str, *, legal_entity: str | None = None, updated_since: float | None = None,
                   limit: int = 500, cursor: str | None = None, viewer: dict[str, Any] | None = None) -> dict[str, Any]:
    """批量取实体及其当前值（C12 报表 / 数据质量 / 问数据用）：按「最近有动静」从旧到新翻页。
    → {"items": [{entity_id, kind, names, legal_entity: [主体…], current: {字段: {value, currency, masked, source, as_of,
       assertion_id, legal_entity} 或 {by_legal_entity, consolidated}}, flow: {current, gaps, closed}|None, updated_at}],
       "next": 下一页游标 | None}。
    权限：viewer=None → 不过滤（调用方是后台程序、自己负责只给有权的人看）；给了 viewer（登录用户字典）→ 老板 / 经理全部，
    其他人只出自己负责的客户及其名下的，金额 / 价格类换成占位。关着 / 出错 → {"items": [], "next": None}。"""
    empty: dict[str, Any] = {"items": [], "next": None}
    try:
        if kind not in m.KINDS or not enabled(eid):
            return empty
        e = int(eid or 0)
        lim = max(1, min(int(limit or 500), 1000))
        after_us, after_id = int(float(updated_since or 0) * 1_000_000), 0
        if cursor:
            try:
                a, b = str(cursor).split("|", 1)
                after_us, after_id = int(a), int(b)
            except ValueError:
                return empty
        vis = await visible_roots(e, viewer) if viewer is not None else None
        biz = viewer is None or viewer.get("role") in ("boss", "manager")
        mroots = None if biz else await money_roots(e, viewer or {})     # D2-1：员工能看金额的范围（整页只算一次）
        await refresh_rules(e)
        st = await get_settings(e)
        items: list[dict[str, Any]] = []
        nxt = None
        wide = await _read_names_wide()               # 先读名单、再进库会话（见 read_names）；员工那一道（staff_view）也用这一份
        async with _store.session() as s:
            rows = await s.page(e, kind, after_us, after_id, lim + 1)
            more = len(rows) > lim
            g = _ReadGuard(s, e, await read_names(e, s, wide))   # 整页共用：名单读一次，归属（同一个客户 / 产品）的结论不重算
            shown = [ent for ent in rows[:lim] if vis is None or int(ent["id"]) in vis]
            fams = {int(ent["id"]): await s.family(e, int(ent["id"])) for ent in shown}
            for ent in shown:
                g.know(int(ent["id"]), ent=ent)
            await g.preload(fams)                                # 这一页的编号 / 归属合成两句取（原来每个实体各查一次）
            for ent in shown:
                fam = fams[int(ent["id"])]
                arows = await s.assertions(e, fam, None, limit=2000)
                brief = await _brief(s, e, ent, fam=fam, keys=g.keys(int(ent["id"])))
                state = _compute_state(e, ent, arows, brief, st, legal_entity, g, await g.hit(int(ent["id"]), arows))
                if legal_entity and not state["legal_entities"]:
                    continue
                if not biz:
                    state, _ev, _own = await staff_view(e, viewer or {}, int(ent["id"]), state,
                                                        own=mroots is None or int(ent["id"]) in mroots, names=wide)
                fl = state.get("flow")
                items.append({"entity_id": int(ent["id"]), "kind": ent["kind"],
                              "names": [n for n in [brief["name"], *brief["aliases"]] if n],
                              "legal_entity": state["legal_entities"],
                              "current": {k: _compact(v) for k, v in state["fields"].items()},
                              "flow": {"name": fl["name"], "current": fl["current"], "gaps": fl["gaps"], "closed": fl["closed"]}
                              if fl else None, "updated_at": ent.get("updated_at")})
            if more and rows[:lim]:
                last = rows[lim - 1]
                nxt = f"{int(last.get('upd_us') or 0)}|{int(last['id'])}"
        return {"items": items, "next": nxt}
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 批量取实体失败: {type(exc).__name__}")
        return empty


async def _brief(s: Any, eid: int, ent: dict[str, Any], *, fam: list[int] | None = None,
                 keys: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """fam / keys：调用方已经取到的家族与名下编号（不给 = 这里现查·与原来一样）。"""
    fam = await s.family(eid, int(ent["id"])) if fam is None else fam
    key_rows = await s.keys_of(eid, fam) if keys is None else keys
    keys = []
    for k in key_rows:
        t = k["key_type"]
        row: dict[str, Any] = {"type": t, "label": m.KEY_CN.get(t, t)}
        if t in m.FP_KEYS:
            val = "（已记录·只存指纹）"
        else:
            src, _, raw = str(k["key_value"]).partition("|")
            val = f"{raw}（{pol.source_label(src)}）" if raw else str(k["key_value"])
            if raw:   # 编号与来源分开给（界面各自过词典；value 照旧整串，老前端不受影响）
                row.update({"code": raw, "source_label": pol.source_label(src)})
        keys.append({**row, "value": val})
    aliases = []
    for i in fam:
        if i != int(ent["id"]):
            a = await s.get_entity(eid, i)
            if a and a.get("display_name") and a["display_name"] != ent["display_name"]:
                aliases.append(a["display_name"])
    return {"id": int(ent["id"]), "kind": ent["kind"], "kind_label": m.KIND_CN.get(ent["kind"], ent["kind"]),
            "name": ent.get("display_name") or "", "aliases": aliases[:10], "owner_uid": ent.get("owner_uid"),
            "keys": keys[:30], "merged_ids": [i for i in fam if i != int(ent["id"])], "updated_at": ent.get("updated_at")}


# ── 查询 / 时间线 / 可见范围（接口与同事工具共用）──────────────────────────────────────
async def _channel_owned(eid: int, user: dict[str, Any]) -> set[int]:
    """C11 全渠道记下的负责人：员工在 WhatsApp / 企业微信等渠道里接待过的客户（omni_link.visible_entities）。原来业务全景只认
    C1 自己的负责人（老板指定 / Lucia 订单上的销售），渠道里一直在跟的员工看不到这位客户。C1 跑在内存库（单测）而渠道
    没切内存 → 不跨库读（不碰真库）；读不到 / 超时 → 空集（只是少看到，不会多看到）。"""
    if isinstance(_store, MemStore) and os.getenv("OMNI_STORE", "") != "memory":
        return set()
    try:
        from poc_pharma.shared import omni_link
        got = await asyncio.wait_for(omni_link.visible_entities(int(eid), user), timeout=3)
    except Exception:  # noqa: BLE001
        return set()
    return {int(x) for x in (got or ())}


STAFF_MONEY_FLAG = "FF_BIZVIEW_STAFF_MONEY"


def staff_money_on(eid: int | None) -> bool:
    """企业级开关 FF_BIZVIEW_STAFF_MONEY（出厂开＝选择）：员工能看自己负责客户的金额（只看不改）。开关读不出 → 当关（金额这件
    事从严）。"""
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid) if eid is not None else None, STAFF_MONEY_FLAG, default=True))
    except Exception:  # noqa: BLE001
        return False


async def _assigned(eid: int, user: dict[str, Any]) -> set[int]:
    """询盘分配给这个人的客户（C11 记的·via=inquiry）。只是在渠道里接待过的不算。读不到 → 空集。"""
    if isinstance(_store, MemStore) and os.getenv("OMNI_STORE", "") != "memory":
        return set()
    try:
        from poc_pharma.shared import omni_link
        got = await asyncio.wait_for(omni_link.assigned_entities(int(eid), user), timeout=3)
    except Exception:  # noqa: BLE001
        return set()
    return {int(x) for x in (got or ())}


async def _crm_owned(eid: int, uid: int) -> set[int]:
    try:
        from poc_pharma.shared import bizview_owners
        return {int(x) for x in await asyncio.wait_for(bizview_owners.crm_owned(int(eid), int(uid)), timeout=5)}
    except Exception:  # noqa: BLE001
        return set()


async def _owner_inputs(e: int, user: dict[str, Any]) -> tuple[int, str, set[int]]:
    """认负责人要用到的、不在本模块库里的那几样（**先于**打开本模块的库会话取好——不在持有连接时再去拿别的连接）：
    → (账号号 | 0, 能按姓名认订单销售时的姓名 | "", CRM 负责人是他 ∪ 询盘分配给他的实体编号)。"""
    try:
        uid = int(user.get("user_id") or 0)
    except (TypeError, ValueError):
        return 0, "", set()
    if not uid:
        return 0, "", set()
    name = str(user.get("name") or "")
    if name:      # 订单上的销售是按姓名对的：算「负责人」（牵涉金额）时这个姓名必须在本公司在用的成员里唯一（重名都不算·读不到从严）
        try:
            from poc_pharma.shared import bizview_owners
            if not await asyncio.wait_for(bizview_owners.name_is_unique(e, uid, name), timeout=5):
                name = ""
        except Exception:  # noqa: BLE001
            name = ""
    return uid, name, await _crm_owned(e, uid) | await _assigned(e, user)


async def _owner_roots(s: Any, e: int, inputs: tuple[int, str, set[int]]) -> set[int]:
    uid, name, extra = inputs
    if not uid:
        return set()
    cand = set(await s.owned_ids(e, uid, name)) | extra
    out: set[int] = set()
    for i in cand:
        r = await s.root(e, i)
        ent = await s.get_entity(e, r)
        if not ent or ent.get("kind") != "customer":
            continue
        boss_pick = ent.get("owner_uid")
        if boss_pick is None or int(boss_pick) == uid:        # 老板 / 经理指定了别人 → 自动认的候选不算
            out.add(r)
    return out


async def owner_roots(eid: int, user: dict[str, Any]) -> set[int]:
    """这个人**负责**的客户（根编号·D2-2）：老板 / 经理指定的优先（指定了别人，自动认的就不算）；没指定 → 自动认的候选：
    Lucia 订单上的销售是他本人 / CRM 同步来的负责人是他（按本系统绑定或姓名邮箱对应·对不上不认）/ 询盘分配给了他。
    只是在渠道里接待过不算负责人。老板 / 经理不用它（他们本来就看全部）。出错 → 空集。"""
    try:
        e = int(eid or 0)
        inputs = await _owner_inputs(e, user)
        async with _store.session() as s:
            return await _owner_roots(s, e, inputs)
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 认负责人失败: {type(exc).__name__}")
        return set()


async def responsible_uid(eid: int, entity_id: int) -> int | None:
    """这个对象归**哪一个人**负责（「信息不一致」找人问用·F2：原来冲突识别按另一种形状取负责人，接到真的业务全景上永远认不出）。
    对象是客户 → 这位客户；订单 / 项目 / 合同 / 发票等 → 它直接所属的客户。老板 / 经理指定的优先；没指定 → CRM 同步来
    的负责人对到的账号（bizview_owners·绑定或姓名邮箱对应）。没有所属客户 / 对不到人 / 对到不止一个人→ None（调用方去
    问老板）。询盘改派、订单上的销售照旧只决定「谁看得到」，不在这里反查。出错 → None。"""
    try:
        e = int(eid or 0)
        async with _store.session() as s:
            root = await s.root(e, int(entity_id))
            ent = await s.get_entity(e, root)
            if not ent:
                return None
            custs = [root] if ent.get("kind") == "customer" else []
            if not custs:
                for p in await s.parents(e, await s.family(e, root)):
                    pr = await s.root(e, int(p["parent_id"]))
                    pe = await s.get_entity(e, pr)
                    if pe and pe.get("kind") == "customer" and pr not in custs:
                        custs.append(pr)
            picked = {c: (await s.get_entity(e, c) or {}).get("owner_uid") for c in custs}
        uids: set[int] = set()
        for c, o in picked.items():
            if o is not None:
                uids.add(int(o))
                continue
            from poc_pharma.shared import bizview_owners
            cand = await asyncio.wait_for(bizview_owners.crm_owner_uids(e, c), timeout=5)
            if len(cand) != 1:
                return None
            uids |= cand
        return next(iter(uids)) if len(uids) == 1 else None
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 找对象负责人失败: {type(exc).__name__}")
        return None


async def _with_children(s: Any, e: int, roots: set[int]) -> set[int]:
    out = set(roots)
    for r in list(roots):
        fam = await s.family(e, r)
        for c in await s.children(e, fam):
            out.add(await s.root(e, int(c["child_id"])))
    return out


async def visible_roots(eid: int, user: dict[str, Any]) -> set[int] | None:
    """这个人能看哪些实体（根编号）。老板 / 经理 → None（全部）；其他人 → 自己负责的客户（老板 / 经理指定的负责人，
    或 Lucia 订单上的销售是他本人，或 CRM 负责人 / 询盘分配是他〔D2-2〕）及其名下的订单 / 项目等。运行时只查自己的表。"""
    if user.get("role") in ("boss", "manager"):
        return None
    e = int(eid or 0)
    try:
        uid = int(user.get("user_id") or 0)
    except (TypeError, ValueError):
        return set()
    chan = await _channel_owned(e, user)     # 渠道里接待过的客户（C11 记的负责人）也算「自己负责的」
    inputs = await _owner_inputs(e, user)    # D2-2：先于库会话取好
    async with _store.session() as s:
        owned = set(await s.owned_ids(e, uid, str(user.get("name") or ""))) | chan
        roots: set[int] = set()
        for i in owned:
            roots.add(await s.root(e, i))
        roots |= await _owner_roots(s, e, inputs)    # D2-2：CRM 负责人 / 询盘分配自动认的候选（指定了别人的不在里面）
        return await _with_children(s, e, roots)


async def money_roots(eid: int, user: dict[str, Any]) -> set[int] | None:
    """这个人能看**金额**的实体（根编号·D2-1）：老板 / 经理 → None（全部）；其他人 → 开关开着时 = 他负责的客户
    （owner_roots）及其名下的订单 / 发票等；开关关着 / 读不出 → 空集。只是接待过、或老板指定了别人负责的客户不在里面。"""
    if user.get("role") in ("boss", "manager"):
        return None
    e = int(eid or 0)
    if not staff_money_on(e):
        return set()
    try:
        inputs = await _owner_inputs(e, user)
        async with _store.session() as s:
            return await _with_children(s, e, await _owner_roots(s, e, inputs))
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 算金额可见范围失败: {type(exc).__name__}")
        return set()


async def money_can_see(eid: int, user: dict[str, Any], entity_id: int) -> bool:
    vis = await money_roots(eid, user)
    if vis is None:
        return True
    if not vis:
        return False
    try:
        async with _store.session() as s:
            return await s.root(int(eid or 0), int(entity_id)) in vis
    except Exception:  # noqa: BLE001
        return False


async def money_filter(eid: int, user: dict[str, Any], entity_ids: list[int]) -> set[int]:
    """一批实体里这个人能看金额的那些（原编号·一次算好范围·列表页用）。老板 / 经理 → 全部；出错 → 空集。"""
    ids = {int(i) for i in entity_ids}
    vis = await money_roots(eid, user)
    if vis is None:
        return ids
    if not vis or not ids:
        return set()
    try:
        async with _store.session() as s:
            return {i for i in ids if await s.root(int(eid or 0), i) in vis}
    except Exception:  # noqa: BLE001
        return set()


async def designated_owner(eid: int, source: str, source_ref: str) -> tuple[int | None, int | None]:
    """从某来源的一条记录（出处）找到它记在哪位客户上、老板 / 经理给这位客户指定的负责人 → (客户根编号 | None, 指定的账号 | None)。
    查 CRM 的同事工具用（D2-1：CRM 里的客户在业务全景里被指定了负责人 → 以指定的为准）。出错 / 找不到 → (None, None)。"""
    try:
        e = int(eid or 0)
        async with _store.session() as s:
            ent = await s.entity_by_ref(e, source, source_ref)
            if ent is None:
                return None, None
            root = await s.root(e, ent)
            row = await s.get_entity(e, root)
            o = (row or {}).get("owner_uid")
            return root, (int(o) if o is not None else None)
    except Exception:  # noqa: BLE001
        return None, None


_BORN_SCAN = 500      # 判「这位客户是不是因这条记录才有的」最多看这么多条断言；更多 = 不是刚建的线索


async def born_from(eid: int, source: str, source_ref: str, *, same: Any = ()) -> str:
    """某来源的一条记录（出处）所在的客户，是不是**因这条记录才有的**（询盘改派用）。只读。same：同一件事的另外几条记录 [(来
    源, 出处)]——AI 买家前台进来的询盘，前台自己也记一条（先后不定），它排在最前面同样算。返回："new" 是——①这条记录是这
    位客户（整个合并族）身上最早的一条 ②名下的编号全是对方自报登记的（没有任何系统 / 人工登记的编号）
                 ③没有挂着「可能和另一条是同一个」的待确认；
      "existing" 这位客户先于这条记录就在了（凭手机 / 邮箱指纹对上的老客户、合并进了老客户），或名下已有系统登记的编号；
      "maybe"    还挂着待确认（对方自报的名称 / CRM 里填的联系方式和另一条对得上、没人确认过），或记录太多看不到最早那条；
      "unknown"  没记过这条 / 读不出 / 出错。
    调用方只有拿到 "new" 才当新客户，其余一律按「对上了老客户」处理（从严）。"""
    try:
        e = int(eid or 0)
        async with _store.session() as s:
            ent = await s.entity_by_ref(e, str(source or ""), str(source_ref or ""))
            if ent is None:
                return "unknown"
            fam = await s.family(e, await s.root(e, int(ent)))
            rows = await s.assertions(e, fam, None, _BORN_SCAN + 1, True)
            if not rows:
                return "unknown"
            if len(rows) > _BORN_SCAN:
                return "maybe"
            first = min(rows, key=lambda a: int(a["id"]))
            mine = {(str(source or ""), str(source_ref or "")), *((str(a), str(b)) for a, b in (same or ()))}
            if (str(first.get("source") or ""), str(first.get("source_ref") or "")) not in mine:
                return "existing"
            if any(str(k.get("linked_by") or "") != CLAIMED_BY for k in await s.keys_of(e, fam)):
                return "existing"
            if await s.pending_of(e, fam):
                return "maybe"
            return "new"
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 判新客户失败: {type(exc).__name__}")
        return "unknown"


async def forget_user(uid: int) -> int:
    """删账号（D2-2）：老板 / 经理把他指定成负责人的那些客户，把指定清掉（否则「指定的优先」会让这位客户一直挂在一个不存在的人
    名下、自动认的候选都不算）。幂等；出错 0、不抛（补删循环会再来）。"""
    try:
        async with _store.session() as s:
            n = int(await s.clear_owner(int(uid)) or 0)
        if n:
            _audit("bizview_owner_cleared", n=n)
        return n
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 删账号清负责人指定失败(补删循环会再来): {type(exc).__name__}")
        return 0


async def can_see(eid: int, user: dict[str, Any], entity_id: int) -> bool:
    vis = await visible_roots(eid, user)
    if vis is None:
        return True
    async with _store.session() as s:
        return await s.root(int(eid or 0), int(entity_id)) in vis


def _looks_phone(q: str) -> bool:
    d = re.sub(r"\D", "", q)
    return len(d) >= 7 and len(d) >= len(re.sub(r"[\s\-+()]", "", q)) * 0.8


async def search(eid: int, q: str, *, kinds: list[str] | None = None, limit: int = 20,
                 visible: set[int] | None = None, legal_entity: str | None = None) -> list[dict[str, Any]]:
    """按名称 / 编号 / 手机 / 邮箱找实体（q 空 = 最近有动静的）。visible 给了就只出这些根编号。出错 → []。"""
    try:
        e = int(eid or 0)
        ks = [k for k in (kinds or []) if k in m.KINDS]
        qs = str(q or "").strip()[:100]
        lim = max(1, min(int(limit or 20), 100))
        st = await get_settings(e) if legal_entity else {}     # 进库会话之前读好（它自己也要借连接）
        async with _store.session() as s:
            rows: list[dict[str, Any]] = []
            if qs and (_looks_phone(qs) or "@" in qs):
                fp = fingerprint("email" if "@" in qs else "phone", qs, eid=e)
                if fp:
                    for kd in (ks or list(m.KINDS)):
                        hit = await s.find_key(e, kd, "email_fp" if "@" in qs else "phone_fp", fp)
                        if hit is not None:
                            ent = await s.get_entity(e, hit)
                            if ent:
                                rows.append(ent)
            if not rows:
                rows = await s.search(e, m.norm_name(qs), m.norm_code(qs), ks, lim * 3) if qs else await s.recent(e, ks, lim * 3)
            out, seen = [], set()
            for r in rows:
                root = await s.root(e, int(r["id"]))
                if root in seen or (visible is not None and root not in visible):
                    continue
                seen.add(root)
                ent = r if root == int(r["id"]) else await s.get_entity(e, root)
                if not ent:
                    continue
                if legal_entity:
                    fam = await s.family(e, root)
                    rows_a = await s.assertions(e, fam, None, limit=500)
                    if not any((a.get("legal_entity") or st.get("default_entity") or "") == legal_entity for a in rows_a):
                        continue
                out.append(await _brief(s, e, ent))
                if len(out) >= lim:
                    break
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 搜索失败: {type(exc).__name__}")
        return []


async def timeline(eid: int, entity_id: int, *, limit: int = 200, legal_entity: str | None = None) -> list[dict[str, Any]]:
    """时间线：这个实体（含合并进来的）+ 名下子实体（订单 / 项目…）的全部断言，按发生时间新 → 旧。出错 → []。"""
    try:
        e = int(eid or 0)
        st = await get_settings(e)
        wide = await _read_names_wide()               # 先读名单、再进库会话（见 read_names）
        async with _store.session() as s:
            root = await s.root(e, int(entity_id))
            fam = await s.family(e, root)
            ids = set(fam)
            names: dict[int, dict[str, Any]] = {}
            root_of: dict[int, int] = dict.fromkeys(fam, root)
            fams: dict[int, list[int]] = {root: list(fam)}
            ents: dict[int, dict[str, Any]] = {}
            for c in await s.children(e, fam):
                cr = await s.root(e, int(c["child_id"]))
                if cr not in fams:
                    fams[cr] = list(await s.family(e, cr))
                    ent = await s.get_entity(e, cr)
                    if ent:
                        ents[cr] = ent
                ent = ents.get(cr)
                for i in fams[cr]:
                    ids.add(i)
                    root_of[i] = cr
                    if ent:
                        names[i] = {"id": cr, "kind": ent["kind"], "kind_label": m.KIND_CN.get(ent["kind"], ""),
                                    "name": ent["display_name"]}
            rows = await s.assertions(e, sorted(ids), None, limit=max(1, min(int(limit), 1000)))
            # 读出口价格红线复核：每条按它所属的实体判（判定依据另取那个实体的全部非钱字段——不受这里「最近 N 条」窗口的限制）
            g = _ReadGuard(s, e, await read_names(e, s, wide))
            in_window = {root_of.get(int(a["entity_id"]), int(a["entity_id"])) for a in rows}
            for r, f in fams.items():                            # 上面已经取到的家族 / 实体行交给复核（不再各查一遍）
                g.know(r, fam=f, ent=ents.get(r))
            await g.preload({r: fams[r] for r in in_window if r in fams})    # 窗口里这些实体的编号 / 归属合成两句取
            hits = {r: await g.hit(r) for r in in_window}
        out = []
        de = str(st.get("default_entity") or "")
        for a in rows:
            v = g.view(_view(a), hits.get(root_of.get(int(a["entity_id"]), int(a["entity_id"])), True))
            if legal_entity and (v["legal_entity"] or de) != legal_entity:
                continue
            v["about"] = names.get(v["entity_id"])
            out.append(v)
        out.sort(key=lambda f: -_ts(f))
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 读时间线失败: {type(exc).__name__}")
        return []


# ── 待确认的实体对齐 ─────────────────────────────────────────────────────────────
async def list_pending(eid: int, *, status: str = "pending", limit: int = 50) -> list[dict[str, Any]]:
    try:
        e = int(eid or 0)
        async with _store.session() as s:
            rows = await s.list_pending(e, status if status in ("pending", "merged", "split", "") else "pending",
                                        max(1, min(int(limit), 200)))
            out = []
            for p in rows:
                a = await s.get_entity(e, int(p["entity_a"]))
                b = await s.get_entity(e, int(p["entity_b"]))
                if not a or not b:
                    continue
                out.append({"id": int(p["id"]), "kind": p["kind"], "kind_label": m.KIND_CN.get(p["kind"], ""),
                            "score": float(p["score"] or 0), "reasons": p.get("reasons") or "", "status": p["status"],
                            "a": await _brief(s, e, a), "b": await _brief(s, e, b), "created_at": p.get("created_at")})
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 读待确认失败: {type(exc).__name__}")
        return []


class PendingError(ValueError):
    pass


async def decide_pending(eid: int, pending_id: int, action: str, *, by_uid: int | None) -> dict[str, Any]:
    """一键合并（merge）/ 拆开（split）。合并 = 新的那条并进老的（之后两边的编号、名字都认到同一个实体）；
    两边编号冲突（两个不同税号 / 同一系统里两个编号）→ 不让合并（PendingError·人话）。拆开 = 以后不再提这一对。"""
    e = int(eid or 0)
    if action not in ("merge", "split"):
        raise PendingError("只能合并或拆开")
    async with _store.session() as s:
        p = await s.get_pending(e, int(pending_id))
        if not p:
            raise PendingError("这条待确认记录不存在")
        if p["status"] != "pending":
            raise PendingError("这条已经处理过了")
        a, b = await s.root(e, int(p["entity_a"])), await s.root(e, int(p["entity_b"]))
        if action == "merge" and a != b:
            ea, eb = await s.get_entity(e, a), await s.get_entity(e, b)
            if not ea or not eb:
                raise PendingError("有一边已经不存在了")
            sc, why = m.score_pair(await _probe_of(s, e, ea), await _probe_of(s, e, eb))
            if sc == 0 and why and ("不同" in why[0]):
                raise PendingError(f"两边{why[0]}，不能合并")
            keep, gone = sorted((a, b))
            await s.set_merged(e, gone, keep)
        if not await s.decide_pending(e, int(pending_id), "merged" if action == "merge" else "split", by_uid):
            raise PendingError("这条刚被处理过了，请刷新")
    _audit("bizview_pending_decided", eid=e, id=int(pending_id), action=action, uid=by_uid)
    return {"ok": True, "id": int(pending_id), "action": action}



# ── 给 C12 数据中枢的三个口子（按这个形状探测·原来没有 = 一律降级）──
async def fx_rates(eid: int) -> dict[str, Any] | None:
    """企业设的汇率表：{"base": 基准币, "rates": {币种: 1 单位外币折多少基准币}, "as_of": …}。没设基准币或没汇率 → None（调用方分币种并列·绝不猜）。"""
    st = await get_settings(eid)
    base = str(st.get("base_currency") or "").strip().upper()
    rates = dict((st.get("fx") or {}).get("rates") or {})
    if not base or not rates:
        return None
    return {"base": base, "rates": rates, "as_of": str((st.get("fx") or {}).get("as_of") or "")}


async def pending_candidates(eid: int, *, kind: str = "customer", limit: int = 50) -> list[dict[str, Any]]:
    """实体对齐「中把握」待确认的那几对（= 业务全景「待确认」里的）：[{"a", "b", "confidence", "a_name", "b_name", "pending_id"}]。"""
    out: list[dict[str, Any]] = []
    for p in await list_pending(eid, limit=max(1, min(int(limit), 200))):
        if kind and p.get("kind") != kind:
            continue
        a, b = p.get("a") or {}, p.get("b") or {}
        if a.get("id") is None or b.get("id") is None:
            continue
        out.append({"a": int(a["id"]), "b": int(b["id"]), "confidence": float(p.get("score") or 0.0),
                    "a_name": str(a.get("name") or ""), "b_name": str(b.get("name") or ""), "pending_id": int(p["id"])})
    return out


async def decide_pair(eid: int, a: int, b: int, decision: str, *, by_uid: int | None) -> bool:
    """按「哪两个实体」处理待确认（C12 数据体检用·它只知道两边的编号）：找到这一对的待确认记录 → decide_pending。
    没有这一对的待确认记录 / 编号冲突不让合并 → False（调用方回「请到业务全景的待确认里处理」）。"""
    want = {int(a), int(b)}
    for p in await list_pending(eid, limit=200):
        ids = {int((p.get("a") or {}).get("id") or -1), int((p.get("b") or {}).get("id") or -1)}
        if ids == want:
            try:
                await decide_pending(eid, int(p["id"]), decision, by_uid=by_uid)
            except PendingError:
                return False
            return True
    return False

async def unmerge(eid: int, entity_id: int, *, by_uid: int | None) -> dict[str, Any]:
    """撤销人确认过的合并：这个实体从它并进去的那个里拆出来，这一对以后不再提。"""
    e = int(eid or 0)
    async with _store.session() as s:
        ent = await s.get_entity(e, int(entity_id))
        if not ent or not ent.get("merged_into"):
            raise PendingError("这个实体没有被合并过")
        into = int(ent["merged_into"])
        await s.set_merged(e, int(entity_id), None)
        await s.mark_pair(e, ent["kind"], int(entity_id), into, "split", by_uid)
    _audit("bizview_unmerged", eid=e, id=int(entity_id), uid=by_uid)
    return {"ok": True, "id": int(entity_id)}


async def set_owner(eid: int, entity_id: int, owner_uid: int | None, *, by_uid: int | None) -> dict[str, Any]:
    e = int(eid or 0)
    async with _store.session() as s:
        root = await s.root(e, int(entity_id))
        if not await s.get_entity(e, root):
            raise PendingError("这个实体不存在")
        await s.set_owner(e, root, int(owner_uid) if owner_uid else None)
    # 留痕记上指定给了谁（账号号·不是姓名手机号）——这一下等于把这位客户的金额给了一个账号，事后要查得到；取消指定记 None
    _audit("bizview_owner_set", eid=e, id=root, uid=by_uid, to_uid=int(owner_uid) if owner_uid else None)
    return {"ok": True, "id": root}


def meta() -> dict[str, Any]:
    """界面用：来源 / 字段类别 / 平台默认权威顺序 / 流程定义 / 凭证种类。"""
    return {"sources": pol.SOURCES, "classes": pol.CLASS_CN, "fields": pol.FIELD_CN, "kinds": m.KIND_CN,
            "platform_authority": {k: list(v) for k, v in pol.PLATFORM_AUTHORITY.items()},
            "flows": {k: {"label": f.get("label", ""), "steps": [{"key": s["key"], "label": s["label"]} for s in f["steps"]]}
                      for k, f in flows.flows_for_industry().items()},
            "doc_kinds": flows.DOC_KIND_CN}


__all__ = ["CHANNELS", "ENTITY_KINDS", "FLAG", "PendingError", "RuleError", "SOURCES", "STAFF_MONEY_FLAG", "add_company_rule",
           "authority_for", "born_from", "designated_owner", "forget_user", "guard_staff", "money_can_see", "money_filter", "money_roots", "owner_roots",
           "staff_money_on", "staff_view", "strip_events",
           "can_see", "current_state", "decide_pending", "disable_rule", "enabled", "entities", "entity_restricted", "evidence_items", "restricted_entities",
           "facts",
           "fingerprint", "forget", "read_names",
           "get_settings", "list_pending", "list_rules", "meta", "record_assertion", "refresh_rules", "resolve_entity",
           "save_settings", "search", "set_owner", "timeline", "unmerge", "use_memory", "use_postgres", "validate_settings",
           "strip_money", "visible_roots", "void_assertions"]
