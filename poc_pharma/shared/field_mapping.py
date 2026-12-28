"""C12-1 自定义字段映射（集成板块成熟度）。

企业在 CRM / ERP 里自己加的字段，连接器按 `field="custom:<原字段名>"` 原样写进业务视图的断言（不丢）。这里把它们
对到统一模型的字段上，或者保留为「企业自定义属性」（业务全景里显示、可筛选）：
  · 发现：连接器写断言之前调 `map_field(eid, source, raw_field)`——没映射过的当场登记成「待确认」；另外每天从业务视图里
    扫一遍已有的 custom: 断言（bizview.entities + facts·有上限）补登记。
  · AI 建议：后台用快模型给待确认的字段出建议（**只看字段名 + 少量去标识的样本特征**：数字一律只给「数字 / 带小数」、
    长文字只给字数、电话邮箱证件号只给类别、短的枚举值要在 3 条以上记录里出现过、像人名的丢掉、含受管制品名的丢掉，
    受管制品名单读不到就一个枚举值都不送）；按积分扣、记后台（积分明细「字段整理」）、每家企业每天封顶；开关 FF_FIELD_MAP_SUGGEST（出厂开）。
  · 生效：**只有老板 / 有「导入」授权的管理员确认才生效**（AI 建议永远不会自己变成映射）；映射表按「企业 + 来源」。
存储：共用表 biz_docs（kind="field_map"·一条 = 一个来源里的一个字段·ref = 来源 + 字段名的指纹）——不新建表、不加迁移。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
from collections import Counter
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

FLAG = "FF_FIELD_MAP_SUGGEST"
KIND = "field_map"
PURPOSE = "field_mapping"
LIVE = ("pending", "mapped", "custom")
ENUM_MIN = 3            # 枚举值至少在这么多条记录里出现过才会送去给建议（单条记录里的值可能是个人信息）
ENUM_SEND = 4           # 每个字段最多送几个枚举值
SHAPE_KEEP = 8
ENUM_KEEP = 16

MSG = {
    "not_found": "这个字段不在了（可能已被清理），请刷新后再试。",
    "bad_target": "这个统一字段不在可选范围里，请从列表里选。",
    "bad_action": "不认识的操作。",
    "label": "自定义属性的显示名最多 20 个字。",
    "busy": "刚刚有人改过这个字段，请刷新后再试。",
    "unavailable": "业务全景暂不可用，字段映射先用不了。",
}

# 统一模型的字段（平台默认·每类实体能对上的字段）——业务视图（C1）提供自己的字段表时以它为准（bizview.FIELDS）
TARGETS: dict[str, dict[str, str]] = {
    "customer": {"name": "客户名称", "customer_code": "客户编号", "tier": "客户等级", "segment": "客户分类",
                 "key_account": "是否重点客户", "industry": "行业", "country": "国家 / 地区", "province": "省份 / 州",
                 "city": "城市", "owner": "负责人", "status": "客户状态", "credit_limit": "信用额度",
                 "payment_terms": "账期", "tax_id": "税号", "phone": "电话", "email": "邮箱", "address": "地址",
                 "created_at": "建档时间", "last_contact_at": "最近联系时间", "legal_entity": "所属主体"},
    "product": {"name": "产品名称", "sku": "产品编号", "category": "品类", "spec": "规格", "unit": "单位",
                "brand": "品牌", "barcode": "条码", "status": "产品状态", "price": "售价"},
    "order": {"order_no": "订单号", "order_date": "下单日期", "amount": "订单金额", "currency": "币种",
              "status": "订单状态", "customer": "客户", "sales_person": "销售员", "channel": "下单渠道",
              "delivery_date": "交货日期", "payment_status": "付款状态", "legal_entity": "所属主体"},
    "project": {"name": "项目名称", "status": "项目状态", "step": "流程阶段", "owner": "项目负责人",
                "customer": "客户", "amount": "项目金额", "currency": "币种", "start_date": "开始日期",
                "delivery_date": "交付日期", "acceptance_date": "验收日期"},
    "invoice": {"invoice_no": "发票号", "invoice_date": "开票日期", "due_date": "到期日", "amount": "发票金额",
                "outstanding": "未收金额", "currency": "币种", "status": "发票状态", "customer": "客户",
                "legal_entity": "所属主体"},
    "payment": {"payment_no": "回款单号", "paid_at": "回款日期", "amount": "回款金额", "currency": "币种",
                "method": "付款方式", "customer": "客户", "invoice_no": "对应发票号"},
    "contract": {"contract_no": "合同号", "signed_at": "签约日期", "amount": "合同金额", "currency": "币种",
                 "start_date": "开始日期", "end_date": "结束日期", "status": "合同状态", "customer": "客户",
                 "payment_terms": "付款条件"},
}


class MappingError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def catalog() -> dict[str, dict[str, str]]:
    """每类实体可对的统一字段 {kind: {字段: 中文名}}。业务视图有自己的字段表（bizview.FIELDS）→ 合进来、它的叫法优先。"""
    out = {k: dict(v) for k, v in TARGETS.items()}
    from poc_pharma.shared import datahub_common as dc
    bv = dc.bizview()
    extra = getattr(bv, "FIELDS", None) if bv is not None else None
    if isinstance(extra, dict):
        for kind, fields in extra.items():
            if kind in dc.KINDS and isinstance(fields, dict):
                for f, label in fields.items():
                    if isinstance(f, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,39}", f):
                        out.setdefault(kind, {})[f] = str(label or f)[:20]
    return out


def target_label(target: str) -> str:
    for fields in catalog().values():
        if target in fields:
            return fields[target]
    return target


def targets_for(kinds: list[str]) -> dict[str, str]:
    cat = catalog()
    ks = [k for k in kinds if k in cat] or list(cat)
    out: dict[str, str] = {}
    for k in ks:
        out.update(cat[k])
    return out


# ── 规范化 ───────────────────────────────────────────────────────────────────
_SRC = re.compile(r"^[a-z0-9_.:-]{1,40}$")


def norm_source(source: Any) -> str | None:
    s = str(source or "").strip().lower()
    return s if _SRC.match(s) else None


def norm_raw(raw: Any) -> str | None:
    s = str(raw or "")
    if s.startswith("custom:"):
        s = s[7:]
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s).strip()[:80]
    return s or None


def ref_of(source: str, raw: str) -> str:
    return hashlib.sha256(f"{source}\x00{raw}".encode()).hexdigest()[:40]


def _store() -> Any:
    from poc_pharma.shared import biz_store
    return biz_store.store()


# ── 样本特征（去标识）──────────────────────────────────────────────────────────
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_URL = re.compile(r"^(https?://|www\.)", re.I)
_DIGITS = re.compile(r"\d{4,}")
_PHONEISH = re.compile(r"^\+?[\d\s\-()]{7,20}$")
_DATEISH = re.compile(r"^\d{4}[-/.年]\d{1,2}([-/.月]\d{1,2})?")
_CJK_NAME = re.compile(r"^[一-鿿]{2,3}$")
_LATIN_NAME = re.compile(r"^[A-Z][a-z]+(\s[A-Z][a-z.]+){1,2}$")


def describe(sample: Any) -> tuple[str | None, str | None]:
    """一个样本值 → (特征, 可当枚举的短值或 None)。数字永远只给特征（不送具体数）；电话 / 邮箱 / 证件 / 网址只给类别。"""
    from poc_pharma.shared import datahub_common as dc
    v = dc.val(sample)
    if v is None or v == "":
        return None, None
    if isinstance(v, bool):
        return "是 / 否", None
    if isinstance(v, (list, tuple, dict)):
        return "多个值", None
    n = dc.num(v)
    if n is not None and not (isinstance(v, str) and _DATEISH.match(v.strip())):
        if isinstance(v, str) and _PHONEISH.match(v.strip()) and len(re.sub(r"\D", "", v)) >= 7 and "." not in v:
            return "电话号码", None
        frac = n != int(n) or (isinstance(v, str) and bool(re.search(r"\.\d", v)))
        return ("数字·带小数" if frac else "数字·整数"), None
    s = str(v).strip()
    if dc.ts(s) is not None and _DATEISH.match(s):
        return "日期", None
    if _EMAIL.match(s):
        return "邮箱地址", None
    if _URL.match(s):
        return "网址", None
    from poc_pharma.shared import compute_mask
    if any(compute_mask.detect_text(s).values()) or (_PHONEISH.match(s) and len(re.sub(r"\D", "", s)) >= 7):
        return "电话或证件号", None
    if len(s) > 12:
        return f"文字·约{(len(s) // 10 + 1) * 10}字", None
    if _DIGITS.search(s) or _CJK_NAME.match(s) or _LATIN_NAME.match(s):
        return "短文字", None
    return "短文字", s


# ── 映射表缓存（map_field 要快：连接器每写一条断言都可能问一次）──────────────────────────
_TTL = 60.0
_CACHE: dict[int, tuple[float, dict[tuple[str, str], dict[str, Any]]]] = {}
_BUF: dict[tuple[int, str, str], dict[str, Any]] = {}
_FLUSHED: dict[tuple[int, str, str], float] = {}
_LOCK = asyncio.Lock()


def invalidate(eid: Any = None) -> None:
    if eid is None:
        _CACHE.clear()
    else:
        _CACHE.pop(int(eid), None)


async def _table(eid: int) -> dict[tuple[str, str], dict[str, Any]]:
    hit = _CACHE.get(eid)
    if hit and time.monotonic() - hit[0] < _TTL:
        return hit[1]
    docs = await _store().list(KIND, eid, status=LIVE, limit=2000)
    tbl: dict[tuple[str, str], dict[str, Any]] = {}
    for d in docs:
        data = d.get("data") or {}
        s, r = str(data.get("source") or ""), str(data.get("raw_field") or "")
        if s and r:
            tbl[(s, r)] = {"id": int(d["id"]), "status": str(d.get("status") or ""),
                           "target": data.get("target"), "label": data.get("label")}
    _CACHE[eid] = (time.monotonic(), tbl)
    return tbl


async def map_field(eid: int, source: str, raw_field: str, *, kind: str | None = None,
                    sample: Any = None) -> str | None:
    """连接器写断言之前问：这个来源的这个自建字段，企业确认过对到哪个统一字段？
    → 统一字段名（已映射）/ None（没映射、待确认、或企业选了「保留为自定义」——照旧写 custom:<原字段名>）。
    没见过的字段顺手登记成「待确认」（kind / sample 可选：实体类型与一个样本值·只记去标识特征）。永不抛。"""
    s, r = norm_source(source), norm_raw(raw_field)
    if eid is None or not s or not r:
        return None
    try:
        hit = (await _table(int(eid))).get((s, r))
    except Exception:  # noqa: BLE001 - 读不到映射表 → 当没映射（连接器照旧写 custom:）
        hit = None
    if hit is None or hit["status"] == "pending":
        try:
            await observe(int(eid), s, r, kind=kind, sample=sample)
        except Exception:  # noqa: BLE001
            pass
        return None
    if hit["status"] == "mapped" and hit.get("target"):
        return str(hit["target"])
    return None


async def resolve_field(eid: int, source: str, field: str) -> str:
    """读的一侧（业务全景算当前值 / 报表 / 问数据）：custom:<字段> 已映射 → 统一字段名；否则原样。"""
    if not str(field or "").startswith("custom:"):
        return field
    got = await map_field(eid, source, field)
    return got or field


async def custom_label(eid: int, source: str, field: str) -> str | None:
    """「保留为自定义」的显示名（没设过 → None）。"""
    s, r = norm_source(source), norm_raw(field)
    if not s or not r:
        return None
    try:
        hit = (await _table(int(eid))).get((s, r))
    except Exception:  # noqa: BLE001
        return None
    if hit and hit["status"] == "custom":
        return str(hit.get("label") or r)
    return None


def _buf_add(key: tuple[int, str, str], kind: str | None, sample: Any) -> dict[str, Any]:
    if len(_BUF) > 5000:
        _BUF.clear()
    b = _BUF.setdefault(key, {"kinds": set(), "shapes": Counter(), "enums": Counter(), "n": 0})
    if kind:
        from poc_pharma.shared import datahub_common as dc
        if kind in dc.KINDS:
            b["kinds"].add(kind)
    b["n"] += 1
    if sample is not None:
        shape, enum = describe(sample)
        if shape:
            b["shapes"][shape] += 1
        if enum:
            b["enums"][enum] += 1
    return b


def _merge_counts(old: dict[str, Any] | None, new: Counter[str], keep: int) -> dict[str, int]:
    c: Counter[str] = Counter({str(k): int(v) for k, v in (old or {}).items() if isinstance(v, (int, float))})
    c.update(new)
    return dict(c.most_common(keep))


async def observe(eid: int, source: str, raw_field: str, *, kind: str | None = None, sample: Any = None,
                  force: bool = False) -> None:
    """登记 / 累计一个自建字段（同一字段每进程最多 10 分钟写一次库·新字段当场写）。"""
    s, r = norm_source(source), norm_raw(raw_field)
    if not s or not r:
        return
    key = (int(eid), s, r)
    b = _buf_add(key, kind, sample)
    last = _FLUSHED.get(key)
    if not force and last is not None and time.monotonic() - last < _int_env("FIELD_MAP_FLUSH_SEC", 600, 0, 86400):
        return
    async with _LOCK:
        _FLUSHED[key] = time.monotonic()
        _BUF.pop(key, None)
        await _flush(int(eid), s, r, b)


async def _flush(eid: int, s: str, r: str, b: dict[str, Any]) -> None:
    from poc_pharma.shared import biz_store
    from poc_pharma.shared import datahub_common as dc
    st = _store()
    ref = ref_of(s, r)
    now = dc.iso(dc.now())
    rows = await st.list(KIND, eid, ref=ref, limit=1)
    if not rows:
        data = {"source": s, "raw_field": r, "kinds": sorted(b["kinds"]), "shapes": dict(b["shapes"].most_common(SHAPE_KEEP)),
                "enums": biz_store.seal(dict(b["enums"].most_common(ENUM_KEEP))), "seen": int(b["n"]),
                "first_seen": now, "last_seen": now, "suggestion": None, "target": None, "label": None}
        got = await st.insert_capped(KIND, eid, ref, 1, LIVE, data, status="pending")
        if got is not None:
            invalidate(eid)
            return
        rows = await st.list(KIND, eid, ref=ref, limit=1)
        if not rows:
            return
    doc = rows[0]
    data = dict(doc.get("data") or {})
    data["kinds"] = sorted(set(data.get("kinds") or []) | b["kinds"])
    data["shapes"] = _merge_counts(data.get("shapes"), b["shapes"], SHAPE_KEEP)
    data["enums"] = biz_store.seal(_merge_counts(biz_store.unseal(data.get("enums"), {}), b["enums"], ENUM_KEEP))
    data["seen"] = int(data.get("seen") or 0) + int(b["n"])
    data["last_seen"] = now
    await st.update(KIND, eid, int(doc["id"]), {"data": data})


# ── 界面：清单 / 确认 ───────────────────────────────────────────────────────────
def _view(doc: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import datahub_common as dc
    d = doc.get("data") or {}
    sug = d.get("suggestion") if isinstance(d.get("suggestion"), dict) else None
    tgt = str(d.get("target") or "")
    kinds = [k for k in (d.get("kinds") or []) if k in dc.KINDS]
    return {"id": int(doc["id"]), "status": str(doc.get("status") or ""), "source": str(d.get("source") or ""),
            "source_label": dc.source_label(d.get("source")), "raw_field": dc.neutral(d.get("raw_field"), 80),
            "kinds": kinds, "kinds_cn": [dc.KIND_CN[k] for k in kinds],
            "shapes": [k for k, _n in sorted((d.get("shapes") or {}).items(), key=lambda kv: -int(kv[1] or 0))][:4],
            "seen": int(d.get("seen") or 0), "last_seen": str(d.get("last_seen") or ""),
            "target": tgt or None, "target_label": target_label(tgt) if tgt else "",
            "label": d.get("label") or None,
            "suggestion": ({"target": sug.get("target"), "target_label": target_label(str(sug.get("target")))
                            if sug.get("target") not in (None, "custom") else "",
                            "kind": "custom" if sug.get("target") == "custom" else ("unsure" if not sug.get("target") else "map"),
                            "label": sug.get("label") or "", "why": sug.get("why") or "", "at": sug.get("at") or ""}
                           if sug else None),
            "decided_at": str(d.get("decided_at") or "")}


async def listing(eid: int) -> dict[str, Any]:
    docs = await _store().list(KIND, eid, status=LIVE, limit=2000)
    items = [_view(d) for d in docs]
    return {"items": items, "catalog": {k: [{"key": f, "label": lb} for f, lb in v.items()] for k, v in catalog().items()},
            "counts": {s: sum(1 for x in items if x["status"] == s) for s in LIVE}}


async def decide(eid: int, doc_id: int, *, action: str, target: str | None = None, label: str | None = None,
                 by_uid: int | None = None) -> dict[str, Any]:
    """老板 / 授权管理员确认：map（对到统一字段）/ custom（保留为自定义属性·可起显示名）/ reset（改回待确认）。
    AI 建议只是建议——这里是唯一让映射生效的地方。"""
    from poc_pharma.shared import datahub_common as dc
    st = _store()
    doc = await st.get(KIND, eid, int(doc_id))
    if doc is None or doc.get("status") not in LIVE:
        raise MappingError("not_found", MSG["not_found"], 404)
    data = dict(doc.get("data") or {})
    before = str(doc.get("status") or "")
    if action == "map":
        allowed = targets_for(list(data.get("kinds") or []))
        if not target or target not in allowed:
            raise MappingError("bad_target", MSG["bad_target"])
        data.update(target=target, label=None)
        status = "mapped"
    elif action == "custom":
        lab = dc.neutral(label if label is not None else data.get("raw_field"), 40)
        if len(lab) > 20:
            raise MappingError("label", MSG["label"])
        data.update(target=None, label=lab or dc.neutral(data.get("raw_field"), 20))
        status = "custom"
    elif action == "reset":
        data.update(target=None, label=None)
        status = "pending"
    else:
        raise MappingError("bad_action", MSG["bad_action"])
    data.update(decided_by=by_uid, decided_at=dc.iso(dc.now()))
    ok = await st.update(KIND, eid, int(doc_id), {"status": status, "data": data}, expect_status=before)
    if not ok:
        raise MappingError("busy", MSG["busy"], 409)
    invalidate(eid)
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("field_map_decided", eid=eid, uid=by_uid, action=action, status=status,
                     target=data.get("target") or "", source=str(data.get("source") or "")[:40])
    except Exception:  # noqa: BLE001
        pass
    return _view({"id": doc_id, "status": status, "data": data})


async def custom_attributes(eid: int) -> list[dict[str, Any]]:
    """「保留为自定义」的属性（业务全景显示 / 筛选用）：[{id, source, raw_field, field: "custom:原名", label, kinds}]。"""
    docs = await _store().list(KIND, eid, status=("custom",), limit=2000)
    out = []
    for d in docs:
        v = _view(d)
        out.append({"id": v["id"], "source": v["source"], "source_label": v["source_label"], "raw_field": v["raw_field"],
                    "field": "custom:" + str((d.get("data") or {}).get("raw_field") or ""), "label": v["label"] or v["raw_field"],
                    "kinds": v["kinds"]})
    return out


async def filter_values(eid: int, doc_id: int, *, value: str = "", viewer: dict[str, Any] | None = None,
                        per_kind: int | None = None) -> dict[str, Any] | None:
    """按「保留为自定义」的属性筛选实体（业务全景里可筛选）：
    不带 value → 各取值出现几次（前 30 个）；带 value → 取值里含这几个字的实体（最多 200 条）。
    值来自外部系统（中和后显示·是数据不是指令）；金额类属性在沾受管制品的实体上一律不显示（名单读不到 = 都不显示）。
    属性不在 / 不是自定义 → None。"""
    from poc_pharma.shared import compute_guard
    from poc_pharma.shared import datahub_common as dc
    doc = await _store().get(KIND, eid, int(doc_id))
    if doc is None or doc.get("status") != "custom":
        return None
    data = doc.get("data") or {}
    raw = str(data.get("raw_field") or "")
    field = "custom:" + raw
    money = dc.is_money_field(raw)
    names = await compute_guard.restricted_names() if money else set()
    kinds = [k for k in (data.get("kinds") or []) if k in dc.KINDS] or list(dc.KINDS)
    cap = per_kind or _int_env("DATAHUB_FILTER_PER_KIND", 3000, 1, 20000)
    want = str(value or "").strip().lower()
    counts: Counter[str] = Counter()
    hits: list[dict[str, Any]] = []
    truncated = False
    for kind in kinds:
        items, trunc = await dc.iter_entities(eid, kind, cap=cap, viewer=viewer)
        truncated = truncated or trunc
        for it in items or []:
            cur = dc.current(it)
            if field not in cur:
                continue
            v = dc.val(cur.get(field))
            if money and dc.restricted(it, names):
                shown: Any = None
            else:
                shown = dc.neutral(dc.jsonable(v), 60) if not isinstance(v, (int, float)) or isinstance(v, bool) else v
            key = "（依规不显示）" if shown is None else str(shown)
            counts[key] += 1
            if want and shown is not None and want in str(shown).lower() and len(hits) < 200:
                hits.append({"entity_id": it.get("entity_id"), "kind": kind, "kind_cn": dc.KIND_CN[kind],
                             "name": dc.neutral(dc.name_of(it), 60), "value": shown})
        await asyncio.sleep(0)
    out: dict[str, Any] = {"label": data.get("label") or raw, "field": field, "truncated": truncated,
                           "values": [{"value": k, "count": n} for k, n in counts.most_common(30)]}
    if want:
        out["items"] = hits
    return out


# ── 发现：扫业务视图里已有的 custom: 断言（每天一次·有上限）─────────────────────────────
async def discover(eid: int, *, per_kind: int | None = None) -> int:
    """→ 登记 / 累计了几个字段。读不到业务视图 → 0。"""
    from poc_pharma.shared import datahub_common as dc
    if not dc.enabled(eid):
        return 0
    cap = per_kind or _int_env("FIELD_MAP_DISCOVER_PER_KIND", 200, 1, 5000)
    seen: set[tuple[str, str]] = set()
    for kind in dc.KINDS:
        items, _trunc = await dc.iter_entities(eid, kind, cap=cap)
        for it in items or []:
            fs = await dc.facts(eid, it.get("entity_id"))
            for f in fs or []:
                field = str(f.get("field") or "")
                if not field.startswith("custom:"):
                    continue
                s, r = norm_source(f.get("source")), norm_raw(field)
                if not s or not r:
                    continue
                key = (int(eid), s, r)
                _buf_add(key, kind, f.get("value"))
                seen.add((s, r))
            await asyncio.sleep(0)
    for s, r in seen:
        b = _BUF.pop((int(eid), s, r), None)
        if b is not None:
            async with _LOCK:
                _FLUSHED[(int(eid), s, r)] = time.monotonic()
                await _flush(int(eid), s, r, b)
    return len(seen)


# ── AI 建议（后台·按积分·每天封顶）──────────────────────────────────────────────────
def suggest_on(eid: int) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(int(eid), FLAG)
    except Exception:  # noqa: BLE001
        return False


SYSTEM = content_text("business.field_mapping_sys")


def _catalog_text() -> str:
    lines = []
    for kind, fields in catalog().items():
        from poc_pharma.shared import datahub_common as dc
        lines.append(f"{dc.KIND_CN.get(kind, kind)}：" + "、".join(f"{f}（{lb}）" for f, lb in fields.items()))
    return "\n".join(lines)


async def _material(docs: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """待确认字段 → 送给模型的资料（字段名中和 + 受管制名命中只抹数字 + 样本只给特征与合格的枚举值）。"""
    from poc_pharma.shared import biz_store, compute_guard
    from poc_pharma.shared import datahub_common as dc
    names = await compute_guard.restricted_names()
    lines: list[str] = []
    used: list[dict[str, Any]] = []
    for i, d in enumerate(docs, start=1):
        data = d.get("data") or {}
        raw = dc.neutral(data.get("raw_field"), 80)
        (raw,), _hit = compute_guard.guard_texts([raw], names)
        enums = biz_store.unseal(data.get("enums"), {}) or {}
        ok_enums: list[str] = []
        if names is not None:
            for v, n in sorted(enums.items(), key=lambda kv: -int(kv[1] or 0)):
                if int(n or 0) < ENUM_MIN or len(ok_enums) >= ENUM_SEND:
                    continue
                v2 = dc.neutral(v, 24)
                if not v2 or compute_guard.rx_hit([v2], names) or v2 != str(v).strip():
                    continue
                ok_enums.append(v2)
        shapes = [k for k, _n in sorted((data.get("shapes") or {}).items(), key=lambda kv: -int(kv[1] or 0))][:4]
        kinds = "、".join(dc.KIND_CN.get(k, k) for k in (data.get("kinds") or [])) or "不确定"
        line = f"{i}. 来源：{dc.source_label(data.get('source'))}｜实体：{kinds}｜字段名：{raw}｜样本特征：{'、'.join(shapes) or '无'}"
        if ok_enums:
            line += f"｜常见取值：{' / '.join(ok_enums)}"
        lines.append(line)
        used.append(d)
    return "\n".join(lines), used


_CALLS: dict[str, int] = {}


async def _take_call(eid: int) -> bool:
    """每家企业每天最多 FIELD_MAP_DAILY_CALLS 次建议调用（缓存库计数·不在就按本进程计）。"""
    from poc_pharma.shared import clock
    cap = _int_env("FIELD_MAP_DAILY_CALLS", 4, 0, 100)
    if cap <= 0:
        return False
    day = clock.now_local().strftime("%Y%m%d")
    key = f"datahub:fm:calls:{int(eid)}:{day}"
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        n = int(await r.incr(key))
        await r.expire(key, 2 * 86400)
        return n <= cap
    except Exception:  # noqa: BLE001
        if len(_CALLS) > 1000:
            _CALLS.clear()
        _CALLS[key] = _CALLS.get(key, 0) + 1
        return _CALLS[key] <= cap


async def _points_ok(eid: int) -> bool:
    """积分门槛：客户机看中央余额（低水位让路·中央另有 402 兜底）；托管企业看本机积分态（硬停就不建议）。"""
    try:
        from poc_pharma.shared import points
        if points.is_projection_client():
            from poc_pharma.shared import bg_quota
            return bool(await bg_quota.background_allowed(PURPOSE))
        return bool((await points.points_state(int(eid))).get("ok", True))
    except Exception:  # noqa: BLE001 - 查不到 → 这轮不花钱
        return False


_CLIENT: dict[str, Any] = {}


def _client() -> Any:
    c = _CLIENT.get("c")
    if c is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        c = AsyncAnthropic(internal=True, max_retries=1, api_key=os.getenv("ANTHROPIC_API_KEY", ""),
                           default_headers={"X-QK-Purpose": PURPOSE})
        _CLIENT["c"] = c
    return c


def _default_model() -> str:
    from poc_pharma.shared import brain_tiers
    return os.getenv("FIELD_MAP_MODEL", "").strip() or brain_tiers.LITE55


async def _ask(eid: int, material: str) -> dict[str, Any] | None:
    """一次建议调用（计费钉到这家企业·记后台）。失败 → None（绝不抛）。"""
    from poc_pharma.shared import biz_llm, kb_tool, usage_tracker
    tok = kb_tool.current_chat_id.set(f"dash:{int(eid)}:sys")
    btok = usage_tracker.mark_background()
    try:
        from poc_pharma.shared.llm_cache import log_cache_usage
        from poc_pharma.shared.model_compat import light_kwargs
        from poc_pharma.shared.model_registry import follow_assigned_for
        model = await follow_assigned_for(int(eid), _default_model())
        resp = await _client().messages.create(
            model=model, max_tokens=2500, system=SYSTEM.format(catalog=_catalog_text()),
            messages=[{"role": "user", "content": f"<fields>\n{material}\n</fields>"}],
            **light_kwargs(model, timeout=90.0))
        log_cache_usage(resp, "field_mapping")
        raw = "".join(getattr(b, "text", "") for b in getattr(resp, "content", []) or [])
        return biz_llm.parse_json(raw)
    except Exception as exc:  # noqa: BLE001
        try:
            from poc_pharma.shared.observability import log_decision
            log_decision("field_map_suggest_failed", eid=eid, err=type(exc).__name__)
        except Exception:  # noqa: BLE001
            pass
        return None
    finally:
        usage_tracker.unmark_background(btok)
        kb_tool.current_chat_id.reset(tok)


async def suggest(eid: int, *, batch: int | None = None) -> int:
    """给还没有建议的待确认字段出一批建议 → 写了几条建议。开关关 / 积分不够 / 到了每天上限 / 没东西 → 0。"""
    from poc_pharma.shared import datahub_common as dc
    from poc_pharma.shared import rx_scrub
    if not suggest_on(eid) or not dc.enabled(eid):
        return 0
    n = batch or _int_env("FIELD_MAP_BATCH", 30, 1, 60)
    st = _store()
    docs = [d for d in await st.list(KIND, eid, status=("pending",), limit=500, newest_first=False)
            if not (d.get("data") or {}).get("suggestion") and int((d.get("data") or {}).get("suggest_tries") or 0) < 2][:n]
    if not docs:
        return 0
    if not await _points_ok(eid) or not await _take_call(eid):
        return 0
    material, used = await _material(docs)
    res = await _ask(eid, material)
    items = (res or {}).get("items") if isinstance(res, dict) else None
    got: dict[int, dict[str, Any]] = {}
    for x in items if isinstance(items, list) else []:
        if isinstance(x, dict) and isinstance(x.get("i"), int) and 1 <= x["i"] <= len(used):
            got[x["i"]] = x
    wrote = 0
    for i, d in enumerate(used, start=1):
        data = dict(d.get("data") or {})
        data["suggest_tries"] = int(data.get("suggest_tries") or 0) + 1
        x = got.get(i)
        if x is not None:
            tgt = str(x.get("target") or "")
            allowed = targets_for(list(data.get("kinds") or []))
            target: str | None = tgt if tgt in allowed or tgt == "custom" else None
            why = await rx_scrub.scrub_text(dc.neutral(x.get("why"), 60))
            data["suggestion"] = {"target": target, "label": dc.neutral(x.get("label"), 20) if target == "custom" else "",
                                  "why": why, "at": dc.iso(dc.now())}
            wrote += 1
        await st.update(KIND, eid, int(d["id"]), {"data": data}, expect_status="pending")
    return wrote


# ── 后台循环（main 生命周期）────────────────────────────────────────────────────
async def _eids() -> list[int]:
    from poc_pharma.shared import tenant
    if not tenant.is_multi_tenant_sync():
        e = await tenant.own_eid()
        return [int(e)] if e is not None else []
    # 审计 tenant ⚪b：只跑在用的企业——原来遍历 enterprises 全表、不看状态，已停用 / 暂停 / 待开通的企业也会被拿去跑字段映
    # 射建议（调 AI、积分记到那家名下）和数据体检；巡检测试企业与演示 / 练习企业同样跳过。数据体检共用这份名单。
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch("SELECT enterprise_id FROM enterprises WHERE status='active' "
                                "ORDER BY enterprise_id LIMIT 2000")
    try:
        from poc_pharma.shared import synthetic
        skip = set(await synthetic.eids())
    except Exception:  # noqa: BLE001
        skip = set()
    return [int(r["enterprise_id"]) for r in rows if int(r["enterprise_id"]) not in skip]


_LAST_DISCOVER: dict[int, float] = {}


async def tick() -> dict[str, int]:
    from poc_pharma.shared import datahub_common as dc
    out = {"discovered": 0, "suggested": 0}
    if not dc.available():
        return out
    for eid in await _eids():
        if not dc.enabled(eid):
            continue
        last = _LAST_DISCOVER.get(eid, 0.0)
        if time.monotonic() - last > 86400 or not last:
            _LAST_DISCOVER[eid] = time.monotonic()
            try:
                out["discovered"] += await discover(eid)
            except Exception as exc:  # noqa: BLE001
                print(f"[field_mapping] 发现失败: {type(exc).__name__}")
        try:
            out["suggested"] += await suggest(eid)
        except Exception as exc:  # noqa: BLE001
            print(f"[field_mapping] 建议失败: {type(exc).__name__}")
    return out


async def loop() -> None:
    """每 FIELD_MAP_TICK_SEC（默认 6 小时）一趟；=0 关（应急）。"""
    every = _int_env("FIELD_MAP_TICK_SEC", 21600, 0, 86400 * 7)
    if every <= 0:
        return
    await asyncio.sleep(600)
    while True:
        t0 = time.monotonic()
        try:
            await tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[field_mapping] 这一趟失败: {type(exc).__name__}")
        await asyncio.sleep(max(300.0, every - (time.monotonic() - t0)))
