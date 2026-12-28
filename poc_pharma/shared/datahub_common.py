"""数据中枢（C12·集成板块成熟度）公共底座：字段映射 / 问数据 / 跨系统报表 / 数据质量体检共用。

全部建在「业务视图」上：只调用 `shared/bizview.py`（C1 实现）的 enabled / entities / facts / current_state / authority_for /
add_company_rule；**不读 C1 的表**。bizview 导入失败（旧版本 / 还没合进来）或调用出错 → 一律当「暂不可用」，绝不抛给调用方。

这里只放纯工具：拿 bizview、按页取实体（可选把「谁在看」交给 bizview 过滤）、把实体当前值拍平、认金额 / 联系方式字段、
受管制品判定（宽名单 compute_guard.restricted_names·读不到 = 从严）、币种与汇率（只认企业设的汇率表·没设绝不换算）。
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

KINDS: tuple[str, ...] = ("customer", "product", "order", "project", "invoice", "payment", "contract")
KIND_CN: dict[str, str] = {"customer": "客户", "product": "产品", "order": "订单", "project": "项目",
                           "invoice": "发票", "payment": "回款", "contract": "合同"}
# 来源前缀 → 界面上的叫法（record_assertion 的 source 取值：lucia / erp:<厂商> / crm:<厂商> / ecom:<平台> / chat:<渠道> / doc / human）
FAMILY_CN: dict[str, str] = {"lucia": "Lucia", "erp": "ERP", "crm": "CRM", "ecom": "电商", "chat": "聊天",
                             "doc": "文件单据", "human": "人工确认", "agent": "对外助手", "other": "其它"}
UNAVAILABLE = "业务全景暂不可用（服务端还没装上这一块，或这会儿读不到）"
PAGE = 500


def bizview() -> Any | None:
    """C1 的业务视图模块；导入不到（还没合进来 / 旧版本）→ None。"""
    try:
        import importlib
        return importlib.import_module("poc_pharma.shared.bizview")
    except Exception:  # noqa: BLE001
        return None


def available() -> bool:
    return bizview() is not None


def enabled(eid: Any) -> bool:
    """这家企业能用业务视图：模块在 + 企业开关 FF_BIZVIEW 开着。任何异常 → False。"""
    bv = bizview()
    if bv is None or eid is None:
        return False
    try:
        return bool(bv.enabled(int(eid)))
    except Exception:  # noqa: BLE001
        return False


def status(eid: Any) -> dict[str, Any]:
    """给界面的三态：available（模块在不在）+ enabled（企业开没开）。"""
    ok = available()
    return {"available": ok, "enabled": enabled(eid) if ok else False, "message": "" if ok else UNAVAILABLE}


def _accepts(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return name in sig.parameters or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


async def entities_page(eid: int, kind: str, *, viewer: dict[str, Any] | None = None, legal_entity: str | None = None,
                        updated_since: float | None = None, limit: int = PAGE,
                        cursor: str | None = None) -> dict[str, Any] | None:
    """一页实体（bizview.entities）。bizview 接受 viewer 参数时把「谁在看」交给它按权限过滤（C1 交接约定）。失败 → None。"""
    bv = bizview()
    if bv is None:
        return None
    fn = getattr(bv, "entities", None)
    if fn is None:
        return None
    kw: dict[str, Any] = {"legal_entity": legal_entity, "updated_since": updated_since, "limit": int(limit),
                          "cursor": cursor}
    if viewer is not None and _accepts(fn, "viewer"):
        kw["viewer"] = viewer
    try:
        got = await fn(int(eid), kind, **kw)
    except Exception as exc:  # noqa: BLE001
        print(f"[datahub] 取实体失败: {type(exc).__name__}")
        return None
    if not isinstance(got, dict):
        return None
    items = [x for x in (got.get("items") or []) if isinstance(x, dict)]
    return {"items": items, "next": got.get("next") or None}


async def iter_entities(eid: int, kind: str, *, cap: int = 2000, viewer: dict[str, Any] | None = None,
                        legal_entity: str | None = None,
                        updated_since: float | None = None) -> tuple[list[dict[str, Any]] | None, bool]:
    """按页取到 cap 条为止 → (实体列表, 是否被截断)。第一页就失败 → (None, False)；中途失败 → 已取到的 + 截断。"""
    out: list[dict[str, Any]] = []
    cursor: str | None = None
    first = True
    while len(out) < cap:
        page = await entities_page(eid, kind, viewer=viewer, legal_entity=legal_entity, updated_since=updated_since,
                                   limit=min(PAGE, cap - len(out)), cursor=cursor)
        if page is None:
            return (None, False) if first else (out, True)
        first = False
        out += page["items"]
        cursor = page["next"]
        if not cursor or not page["items"]:
            return out, False
    return out[:cap], bool(cursor)


async def facts(eid: int, entity_id: Any, field: str | None = None) -> list[dict[str, Any]] | None:
    """某个实体的断言（新 → 旧）。失败 → None（调用方别当「没有断言」）。"""
    bv = bizview()
    if bv is None:
        return None
    try:
        got = await bv.facts(int(eid), int(entity_id), field)
    except Exception:  # noqa: BLE001
        return None
    return [x for x in got if isinstance(x, dict)] if isinstance(got, list) else None


async def authority_for(eid: int, field: str) -> list[str] | None:
    bv = bizview()
    if bv is None:
        return None
    try:
        got = bv.authority_for(int(eid), field)
    except Exception:  # noqa: BLE001
        return None
    return [str(x) for x in got] if isinstance(got, list) else None


# ── 值的拆解 ─────────────────────────────────────────────────────────────────
def val(v: Any) -> Any:
    """实体当前值可能是裸值，也可能是 {"value": …, "source": …, "as_of": …}（带出处）→ 取值。"""
    if isinstance(v, dict) and "value" in v:
        return v.get("value")
    return v


def meta(v: Any) -> dict[str, Any]:
    """带出处的当前值 → {source, as_of, tainted}；裸值 → {}。"""
    if isinstance(v, dict) and "value" in v:
        return {"source": str(v.get("source") or ""), "as_of": ts(v.get("as_of")), "tainted": bool(v.get("tainted"))}
    return {}


def ts(v: Any) -> float | None:
    """时间 → 秒（epoch）。认 int / float / datetime / date / ISO 文字；认不出 → None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        if math.isnan(f) or math.isinf(f) or f <= 0:
            return None
        return f / 1000.0 if f > 1e12 else f
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=UTC)).timestamp()
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=UTC).timestamp()
    s = str(v).strip()
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
        if not m:
            return None
        try:
            d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp()


def iso(t: float | None) -> str:
    if not t:
        return ""
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds")


def num(v: Any) -> float | None:
    """数字（含「1,234.50」这类文字）→ float；认不出 → None。"""
    v = val(v)
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float, Decimal)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    s = re.sub(r"[,\s，]", "", str(v))
    s = re.sub(r"^[¥￥$€]|^(rm|myr|cny|rmb|usd|sgd|eur)", "", s, flags=re.I)
    try:
        f = float(s)
    except ValueError:
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def name_of(item: dict[str, Any]) -> str:
    names = item.get("names")
    if isinstance(names, list) and names:
        return str(names[0] or "")[:120]
    if isinstance(names, str):
        return names[:120]
    cur = item.get("current") or {}
    for k in ("name", "customer_name", "title", "order_no", "invoice_no", "contract_no", "payment_no"):
        v = val(cur.get(k)) if isinstance(cur, dict) else None
        if v:
            return str(v)[:120]
    return f"#{item.get('entity_id')}"


def current(item: dict[str, Any]) -> dict[str, Any]:
    cur = item.get("current")
    return cur if isinstance(cur, dict) else {}


def source_family(src: Any) -> str:
    s = str(src or "").strip().lower()
    head = s.split(":", 1)[0]
    return head if head in FAMILY_CN else ("other" if s else "other")


def source_label(src: Any) -> str:
    """来源显示名——与业务全景同一张表（`bizview_policy.source_label`）：erp:kingdee → 「进销存 / 财务（金蝶）」；lucia → 「
    Lucia」。原来是「ERP·kingdee」（机器名直出，同一页三种叫法）。认不出的族 → 「其它」/「其它（子名）」。"""
    s = str(src or "").strip()
    head, _, tail = s.partition(":")
    try:
        from poc_pharma.shared import bizview_policy as pol
        if head.lower() in pol.FAMILY_CN:
            return pol.source_label(f"{head.lower()}:{tail.lower()[:30]}" if tail else head.lower())
    except Exception:  # noqa: BLE001 - 业务全景那块不在：退回本模块的叫法
        fam = source_family(s)
        return f"{FAMILY_CN[fam]}·{tail[:30]}" if tail else FAMILY_CN[fam]
    return f"{FAMILY_CN['other']}（{tail[:30]}）" if tail else FAMILY_CN["other"]


# ── 字段种类 ─────────────────────────────────────────────────────────────────
_TIME_TAIL = re.compile(r"(_at|_on|_date|_time|date|time|日期|时间|天数|days|_days|年月)$", re.I)
_MONEY = re.compile(r"amount|total|subtotal|price|cost|balance|outstanding|receivable|payable|paid|value|revenue|fee|"
                    r"credit_limit|金额|价|余额|欠款|应收|应付|回款|收款|费用|总额|货值|额度", re.I)
_CONTACT = re.compile(r"phone|mobile|tel\b|telephone|e-?mail|address|addr\b|contact|wechat|whatsapp|line_id|id_?card|"
                      r"passport|手机|电话|邮箱|地址|联系人|联系方式|微信|证件|身份证|护照", re.I)
_FINGERPRINT = re.compile(r"(_fp|_hash|_hmac|fingerprint|指纹)$", re.I)


def bare(field: str) -> str:
    s = str(field or "")
    return s[7:] if s.startswith("custom:") else s


def is_money_field(field: str) -> bool:
    f = bare(field)
    if not f or _TIME_TAIL.search(f) or f.lower() in ("currency", "币种"):
        return False
    return bool(_MONEY.search(f))


def is_contact_field(field: str) -> bool:
    return bool(_CONTACT.search(bare(field)))


def is_fingerprint_field(field: str) -> bool:
    return bool(_FINGERPRINT.search(bare(field)))


def strings_in(obj: Any, limit: int = 400) -> list[str]:
    out: list[str] = []

    def walk(o: Any) -> None:
        if len(out) >= limit:
            return
        o = val(o)
        if isinstance(o, str):
            if o:
                out.append(o[:2000])
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
    walk(obj)
    return out


def restricted(item: dict[str, Any], names: set[str] | None) -> bool:
    """这个实体沾不沾受管制品（名字 / 当前值里任何一段含宽名单里的名字）；名单读不到 → 当沾（从严）。"""
    from poc_pharma.shared import compute_guard
    return compute_guard.rx_hit([*strings_in(item.get("names")), *strings_in(current(item))], names)


# ── 币种 / 汇率（只认企业设的汇率表·没设绝不换算）─────────────────────────────────
_CUR = re.compile(r"^[A-Z]{3}$")
_CUR_ALIAS = {"RMB": "CNY", "人民币": "CNY", "元": "CNY", "RM": "MYR", "令吉": "MYR", "马币": "MYR", "美元": "USD",
              "新币": "SGD", "新加坡元": "SGD", "欧元": "EUR", "港币": "HKD", "澳币": "AUD", "澳元": "AUD"}


def currency(v: Any) -> str:
    s = str(val(v) or "").strip()
    if not s:
        return ""
    s = _CUR_ALIAS.get(s, _CUR_ALIAS.get(s.upper(), s.upper()))
    return s if _CUR.match(s) else ""


def item_currency(item: dict[str, Any]) -> str:
    cur = current(item)
    for k in ("currency", "currency_code", "币种"):
        if k in cur:
            c = currency(cur.get(k))
            if c:
                return c
    return currency(item.get("currency"))


async def fx_rates(eid: int) -> dict[str, Any] | None:
    """企业设的汇率表（C1-7·bizview.fx_rates 若有）：{"base": "CNY", "rates": {"MYR": 1.53, …}, "as_of": …}
    （1 单位外币 = rate 单位基准币）。没设 / 读不到 / 形状不对 → None（调用方分币种并列·绝不自己猜）。"""
    bv = bizview()
    fn = getattr(bv, "fx_rates", None) if bv is not None else None
    if fn is None:
        return None
    try:
        got = fn(int(eid))
        if inspect.isawaitable(got):
            got = await got
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(got, dict):
        return None
    base = currency(got.get("base"))
    rates: dict[str, float] = {}
    for k, v in (got.get("rates") or {}).items() if isinstance(got.get("rates"), dict) else []:
        c, f = currency(k), num(v)
        if c and f is not None and f > 0:
            rates[c] = f
    if not base or not rates:
        return None
    return {"base": base, "rates": rates, "as_of": str(got.get("as_of") or "")[:40]}


def convert(amount: float | None, cur: str, fx: dict[str, Any] | None) -> float | None:
    """按企业汇率表折成基准币；没表 / 没这种币的汇率 / 没标币种 → None（绝不猜）。"""
    if amount is None or not fx or not cur:
        return None
    if cur == fx["base"]:
        return round(amount, 2)
    r = fx["rates"].get(cur)
    return round(amount * r, 2) if r else None


# ── 外来文字 ─────────────────────────────────────────────────────────────────
def neutral(s: Any, limit: int = 120) -> str:
    """外来文字（字段名 / 来源系统里的值）：去控制字符、截长、过注入中和（命中只换掉那几个字）。数据不是指令。"""
    t = re.sub(r"[\x00-\x1f\x7f]", " ", str(s or ""))[:limit].strip()
    try:
        from poc_pharma.shared import injection_guard
        if t and injection_guard.scan(t, aggressive=True).blocked():
            return injection_guard.neutralize(t)
    except Exception:  # noqa: BLE001 - 防线4 非承重
        pass
    return t


_SUFFIX = re.compile(r"(股份有限公司|有限责任公司|有限公司|集团|公司|商行|sdn\.?\s*bhd\.?|bhd\.?|pte\.?\s*ltd\.?|ltd\.?|"
                     r"limited|inc\.?|corp\.?|co\.?,?|llc|plc|gmbh)$", re.I)


def norm_name(s: Any) -> str:
    """名称归一（比重复用）：全半角、大小写、空白标点、常见公司后缀。"""
    import unicodedata
    t = unicodedata.normalize("NFKC", str(s or "")).lower().strip()
    t = re.sub(r"[\s\-_.,，。·()（）]+", "", t)
    for _ in range(2):
        t = _SUFFIX.sub("", t).strip()
    return t


def stable_id(*parts: Any) -> str:
    return hashlib.sha256("\x00".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:24]


def jsonable(v: Any, limit: int = 500) -> Any:
    """拍平用：标量原样，嵌套结构转成截长的 JSON 文字。"""
    v = val(v)
    if v is None or isinstance(v, (bool, int, str)):
        return v[:2000] if isinstance(v, str) else v
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    try:
        return json.dumps(v, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(v)[:limit]


def now() -> float:
    return time.time()
