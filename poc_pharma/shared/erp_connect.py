"""进销存 / 财务软件官方接口只读适配器（C4-4 / C4-7 + 追加的运维与大数据量）。

**永远只读**：每个适配器只有「查」——HTTP 方法只有 GET 与官方明说是查询的 POST（NetSuite SuiteQL、金蝶云星空
ExecuteBillQuery / 登录），锁测试核对本文件里不出现任何写接口名。凭证没配 = 「即将开放」，一个请求都不发。

两种接法：
  · **授权中转**（Xero / QuickBooks Online / NetSuite）：我方在中央持有一个应用（client secret 只在中央 `gateway/erp_broker.py`），
    老板在官方授权页授权 → 中央换令牌后交给本机（`field_crypto` 加密存·没配 CONVO_ENC_KEY 拒存）→ 刷新经中央无状态代理
    （只认登记在本企业名下的刷新令牌）→ 取数由本机直接调官方接口。中央没配这家的应用凭证 → 即将开放。
  · **客户自己的接口凭证直连**（金蝶云·星空 / K/3 Cloud——云上地址或客户内网地址都行·我们装在客户内网是优势）：凭证只存本机
    （加密）。这类接口细节本批没能在线核对官方原文 → 出厂只登记，**陪跑核实后**设 `ERP_DIRECT_PILOT=1` 才点亮。
  · 用友（U8 / T+ / YonSuite）、金蝶精斗云 / 星辰、管家婆云 ERP：本批没核到可照着写的官方接口细节 → 只登记、写清楚现状，
    先用导出文件导入。

同步引擎（所有适配器共用）：按「更新时间 / 游标」增量拉、分页、遇 429 按 Retry-After 退避（最多 ERP_SYNC_MAX_RETRY 次，
还不行就停在当前页、下一轮从断点接着拉）、首次全量也是分页后台跑、断点存在缓存库可续跑；每拉一页就按导出文件导入同一套记法
记进业务全景（`erp_batches.ingest_chunk`·一个种类一次同步 = 一个批次·可撤销）。没成功的那一页不推进水位线。
运维：令牌快过期 / 刷新失败 → 提前提醒老板（Argus 私信 + 通知中心·每家每天最多一条）；平台改接口（HTTP 410、标准弃用响应头
Deprecation / Sunset、Warning 299、回包里的「已弃用 / 不再支持」）→ 记进系统页提示（go_live.system_notes）并提醒；
每个来源记「数据截至几点」（最后一次成功拉到的时间）；同步日志 = 批次列表（失败的点「立即同步」从断点重跑）。
托管（中央多租户）不开放：只在客户独立实例上可用。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

# ── 登记 ──────────────────────────────────────────────────────────────────
KIND_SET = ("customers", "products", "sales", "inventory", "receivables")


@dataclass(frozen=True)
class Spec:
    key: str
    name: str
    vendor: str                                   # erp_vendors 的键（记进业务全景的来源 = erp:<家>）
    mode: str                                     # broker / direct / none
    kinds: tuple[str, ...] = ()
    fields: tuple[tuple[str, str, bool], ...] = ()   # direct：(字段, 名称, 是否机密)
    verified: bool = False                        # 接口细节已按官方文档核过（没核过的 direct 要陪跑开关才点亮）
    note: str = ""                                # 现状一句话（客户可见）
    docs: tuple[str, ...] = field(default_factory=tuple)


SPECS: dict[str, Spec] = {s.key: s for s in (
    Spec("xero", "Xero", "xero", "broker", ("customers", "products", "sales", "receivables"),
         note="官方授权（OAuth 2.0）·只读：联系人 / 商品 / 销售发票 / 应收",
         docs=("https://developer.xero.com/documentation/guides/oauth2/auth-flow",
               "https://developer.xero.com/faq/granular-scopes",
               "https://developer.xero.com/documentation/guides/oauth2/limits")),
    Spec("qbo", "QuickBooks Online", "qbo", "broker", ("customers", "products", "sales", "receivables"),
         note="官方授权（OAuth 2.0）·只读：客户 / 商品 / 发票 / 应收",
         docs=("https://developer.intuit.com/app/developer/qbo/docs/develop/authentication-and-authorization/oauth-2.0",
               "https://developer.intuit.com/app/developer/qbo/docs/learn/explore-the-quickbooks-online-api/data-queries")),
    Spec("netsuite", "NetSuite", "netsuite", "broker", ("customers", "products", "receivables"),
         note="官方 REST（OAuth 2.0 授权码）·只读：客户 / 商品 / 应收（要填 NetSuite 账户号）",
         docs=("https://docs.oracle.com/en/cloud/saas/netsuite/ns-online-help/",)),
    Spec("kingdee_k3cloud", "金蝶云·星空 / K/3 Cloud（含私有部署）", "kingdee", "direct",
         ("products", "customers", "sales", "inventory", "receivables"),
         fields=(("base_url", "服务器地址（云上地址或公司内网地址，例：http://192.168.1.10/k3cloud/）", False),
                 ("acct_id", "数据中心 ID", False), ("username", "集成用户名", False), ("app_id", "应用 ID", False),
                 ("app_secret", "应用密钥", True), ("lcid", "语言代码（默认 2052）", False)),
         note="WebAPI·客户自己在系统里做「第三方系统登录授权」拿到的应用 ID / 密钥·只调查询接口",
         docs=("https://openapi.open.kingdee.com/",)),
    Spec("yonyou_u8", "用友 U8 / U8+（本地）", "yonyou", "none",
         note="官方接口（U8 开放平台 / EAI）的接入细节本批没能核对官方原文：先登记，首个客户陪跑时核实后接；现在请用导出文件。"),
    Spec("yonyou_tplus", "畅捷通 T+ / T+Cloud", "yonyou", "none",
         note="走畅捷通开放平台，要我方先入驻并上架应用（待办）：现在请用导出文件。"),
    Spec("yonyou_yonsuite", "用友 YonSuite（BIP）", "yonyou", "none",
         note="用友开放平台自建应用接口（取令牌签名与业务查询路径）本批没能核对官方原文：先登记，陪跑核实后接；现在请用导出文件。"),
    Spec("kingdee_jdy", "金蝶精斗云 / 云·星辰", "kingdee", "none",
         note="金蝶云·星辰 / 精斗云开放平台要我方先入驻（待核实）：现在请用导出文件。"),
    Spec("grasp_cloud", "管家婆云 ERP", "grasp", "none",
         note="没查到可核对的公开开放接口文档（待核实）：现在请用导出文件。"),
)}
ENC_MSG = "本机没有配置加密密钥，不能保存官方接口的令牌（请联系服务商配置后再连接）。"


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(_env(name) or default)))
    except ValueError:
        return default


def pilot_on() -> bool:
    return _env("ERP_DIRECT_PILOT") == "1"


def _hosted() -> bool:
    try:
        from poc_pharma.shared import tenant
        return bool(tenant.is_multi_tenant_sync())
    except Exception:  # noqa: BLE001
        return False


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


# ── 本机连接与令牌（加密存·没钥匙拒存）────────────────────────────────────────────
def _encryption_ready() -> bool:
    try:
        from poc_pharma.shared import field_crypto
        return bool(field_crypto.encryption_on())
    except Exception:  # noqa: BLE001
        return False


async def save_conn(eid: int, key: str, record: dict[str, Any], secrets: dict[str, Any]) -> None:
    from poc_pharma.shared import field_crypto
    if not _encryption_ready():
        raise PermissionError(ENC_MSG)
    blob = field_crypto.encrypt(json.dumps(secrets))
    if not blob.startswith("enc:"):
        raise PermissionError(ENC_MSG)
    await (await _redis()).hset(f"erpconn:{int(eid)}", key, json.dumps({"rec": record, "sec": blob}, ensure_ascii=False))


async def load_conn(eid: int, key: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """→ (公开记录, 机密)；没连 / 解不开 → None。机密只在本模块里用来调官方接口，绝不回给界面、不进日志。"""
    from poc_pharma.shared import field_crypto
    try:
        raw = await (await _redis()).hget(f"erpconn:{int(eid)}", key)
        d = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(d, dict):
        return None
    sec_txt = field_crypto.decrypt(str(d.get("sec") or ""))
    try:
        sec = json.loads(sec_txt)
    except ValueError:
        return None
    return (d.get("rec") or {}), (sec if isinstance(sec, dict) else {})


async def update_rec(eid: int, key: str, **fields: Any) -> None:
    got = await load_conn(eid, key)
    if not got:
        return
    rec, sec = got
    rec.update(fields)
    await save_conn(eid, key, rec, sec)


async def drop_conn(eid: int, key: str) -> None:
    r = await _redis()
    await r.hdel(f"erpconn:{int(eid)}", key)
    await r.delete(f"erpsync:{int(eid)}:{key}")


# ── 同步状态（断点 / 水位线 / 数据截至）──────────────────────────────────────────
async def sync_state(eid: int, key: str) -> dict[str, dict[str, Any]]:
    try:
        raw = await (await _redis()).hgetall(f"erpsync:{int(eid)}:{key}") or {}
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        k = k.decode() if isinstance(k, (bytes, bytearray)) else str(k)
        try:
            out[k] = json.loads(v)
        except (TypeError, ValueError):
            continue
    return out


async def _put_state(eid: int, key: str, kind: str, st: dict[str, Any]) -> None:
    await (await _redis()).hset(f"erpsync:{int(eid)}:{key}", kind, json.dumps(st, ensure_ascii=False))


# ── 运维：系统页提示 / 提醒老板 ────────────────────────────────────────────────
_HEALTH: dict[tuple[int, str], str] = {}


def health_notes() -> list[str]:
    """本进程记下的官方接口异常（平台改接口 / 授权失效）——go_live.system_notes 读它（系统页顶部提示·纯本地·不碰库）。"""
    if _hosted():
        return []
    return list(dict.fromkeys(_HEALTH.values()))[:6]


async def _notify(eid: int, key: str, kind: str, text: str) -> None:
    """提醒老板（Argus 私信 + 通知中心）·同一家同一类每天最多一条。"""
    try:
        r = await _redis()
        if not await r.set(f"erpconn:nt:{int(eid)}:{key}:{kind}:{int(time.time()) // 86400}", "1", nx=True, ex=90000):
            return
        from poc_pharma.shared import argus_notify
        await argus_notify.deliver(int(eid), text, severity="中")
    except Exception:  # noqa: BLE001
        pass


_DEPRECATION_WORDS = ("deprecated", "no longer supported", "is not supported", "unsupported version", "sunset",
                      "has been retired", "已弃用", "不再支持", "已停用", "接口已下线")


def api_change(status: int, body: Any, headers: Any) -> str:
    """按官方错误码与标准弃用提示认「平台改接口了」：HTTP 410 / 响应头 Deprecation（RFC 9745）· Sunset（RFC 8594）·
    Warning 299 / 回包里写着已弃用、不再支持。→ 原因类别（gone / deprecation / ""）。"""
    h = {str(k).lower(): str(v) for k, v in dict(headers or {}).items()}
    if status == 410:
        return "gone"
    if "deprecation" in h or "sunset" in h or h.get("warning", "").startswith("299"):
        return "deprecation"
    text = json.dumps(body, ensure_ascii=False).lower()[:4000] if body else ""
    if status >= 400 and any(w in text for w in _DEPRECATION_WORDS):
        return "deprecation"
    return ""


async def _flag_api_change(eid: int, key: str, why: str) -> None:
    name = SPECS[key].name
    text = (f"{name} 的官方接口提示已弃用或已变更（{why}）：这一类数据先停止同步，等服务方适配后再恢复；导出文件导入不受影响。"
            if why != "auth" else f"{name} 的授权已失效：请老板在「渠道与数据 → 数据导入 → 官方接口」里重新连接。")
    _HEALTH[(int(eid), key)] = text
    await _notify(eid, key, "api_change" if why != "auth" else "auth", text)


def clear_health(eid: int, key: str) -> None:
    _HEALTH.pop((int(eid), key), None)


# ── HTTP（令牌只放请求头·网址与回包绝不打日志）────────────────────────────────────
class HttpResult:
    def __init__(self, status: int, body: Any, headers: dict[str, str]) -> None:
        self.status, self.body, self.headers = status, body, headers


async def _http(method: str, url: str, *, headers: dict[str, str] | None = None, params: dict[str, Any] | None = None,
                json_body: Any = None, client: Any = None, timeout: float = 30.0) -> HttpResult:
    import httpx
    own = client is None
    c = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    try:
        r = await c.request(method, url, headers=headers, params=params, json=json_body)
        try:
            body: Any = r.json()
        except ValueError:
            body = {}
        return HttpResult(r.status_code, body, {k.lower(): v for k, v in r.headers.items()})
    except Exception as exc:  # noqa: BLE001
        print(f"[erp_connect] 请求失败: {type(exc).__name__}")
        return HttpResult(0, {}, {})
    finally:
        if own:
            await c.aclose()


def _retry_after(res: HttpResult, attempt: int) -> float:
    try:
        v = float(res.headers.get("retry-after") or 0)
    except ValueError:
        v = 0.0
    return min(60.0, v if v > 0 else 2.0 ** attempt)


# ── 内网地址校验（客户自己的接口凭证直连）────────────────────────────────────────
def check_base_url(url: str) -> str:
    """http / https；主机不能是本机回环 / 链路本地（云主机元数据地址）/ 0.0.0.0；内网地址允许（系统装在客户内网）。→ 规范化地址；不行抛 ValueError。"""
    u = urlparse(str(url or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise ValueError("服务器地址要以 http:// 或 https:// 开头，且不能带用户名密码")
    host = u.hostname.lower()
    if host in ("localhost", "metadata.google.internal") or host.endswith(".localhost"):
        raise ValueError("服务器地址不能是本机")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise ValueError("服务器地址不能是本机或链路本地地址")
    except ValueError as exc:
        if "服务器地址" in str(exc):
            raise
    path = u.path if u.path.endswith("/") else (u.path + "/")
    return f"{u.scheme}://{u.netloc}{path}"


# ── 适配器 ─────────────────────────────────────────────────────────────────
@dataclass
class Page:
    records: list[dict[str, Any]]
    next: str | None = None                 # 下一页游标（None = 这一类拉完了）
    watermark: float | None = None          # 这一页里最新的更新时间
    status: int = 200
    raw: Any = None
    headers: dict[str, str] = field(default_factory=dict)


def _xero_date(v: Any) -> float | None:
    m = re.match(r"/Date\((\d+)", str(v or ""))
    return int(m.group(1)) / 1000.0 if m else None


def _iso(v: Any) -> float | None:
    from datetime import datetime
    s = str(v or "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _custom(d: dict[str, Any], skip: set[str], prefix: str = "") -> dict[str, Any]:
    """对不上统一字段的标量字段原样带上（custom:<字段名>·嵌套只展开一层）。"""
    out: dict[str, Any] = {}
    for k, v in (d or {}).items():
        if k in skip or v in (None, "", [], {}):
            continue
        if isinstance(v, (str, int, float, bool)):
            out[f"custom:{prefix}{k}"] = str(v)[:200]
        elif isinstance(v, dict) and not prefix:
            for k2, v2 in v.items():
                if isinstance(v2, (str, int, float, bool)) and v2 not in ("", None):
                    out[f"custom:{k}.{k2}"] = str(v2)[:200]
    return out


class Adapter:
    """一家一个适配器：fetch(kind, since, cursor) → 一页统一字段记录。只读。"""
    key = ""
    page_size = 100

    def __init__(self, rec: dict[str, Any], sec: dict[str, Any]) -> None:
        self.rec, self.sec = rec, sec

    async def fetch(self, kind: str, since: float | None, cursor: str | None, client: Any) -> Page:
        raise NotImplementedError


class XeroAdapter(Adapter):
    """Xero Accounting API（只读）：Contacts / Items / Invoices（Type=="ACCREC"）·分页 page=N（每页 100）·
    增量 = If-Modified-Since 请求头·限流 429 带 Retry-After（官方：每租户每分钟 60 次）。"""
    key = "xero"
    API = "https://api.xero.com/api.xro/2.0"

    def _headers(self, since: float | None) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.sec.get('token', '')}", "xero-tenant-id": str(self.rec.get("tenant_id") or ""),
             "Accept": "application/json"}
        if since:
            from email.utils import formatdate
            h["If-Modified-Since"] = formatdate(since, usegmt=True)
        return h

    async def fetch(self, kind: str, since: float | None, cursor: str | None, client: Any) -> Page:
        page = int(cursor or 1)
        if kind == "products":
            res = await _http("GET", f"{self.API}/Items", headers=self._headers(since), client=client)
            items = (res.body or {}).get("Items") if isinstance(res.body, dict) else None
            recs, wm = [], None
            for it in items or []:
                wm = max(filter(None, [wm, _xero_date(it.get("UpdatedDateUTC"))]), default=None)
                recs.append({"code": it.get("Code"), "name": it.get("Name") or it.get("Description"),
                             "price": (it.get("SalesDetails") or {}).get("UnitPrice"),
                             "cost": (it.get("PurchaseDetails") or {}).get("UnitPrice"),
                             **_custom(it, {"Code", "Name", "SalesDetails", "PurchaseDetails", "UpdatedDateUTC"})})
            return Page(recs, None, wm, res.status, res.body, res.headers)
        if kind == "customers":
            res = await _http("GET", f"{self.API}/Contacts", headers=self._headers(since), params={"page": page},
                              client=client)
            rows = (res.body or {}).get("Contacts") if isinstance(res.body, dict) else None
            recs, wm = [], None
            for c in rows or []:
                wm = max(filter(None, [wm, _xero_date(c.get("UpdatedDateUTC"))]), default=None)
                phones = [p.get("PhoneNumber") for p in c.get("Phones") or [] if isinstance(p, dict) and p.get("PhoneNumber")]
                recs.append({"code": c.get("AccountNumber") or c.get("ContactNumber"), "name": c.get("Name"),
                             "email": c.get("EmailAddress"), "phone": phones[0] if phones else "", "tax_id": c.get("TaxNumber"),
                             **_custom(c, {"AccountNumber", "ContactNumber", "Name", "EmailAddress", "Phones", "TaxNumber",
                                           "Addresses", "FirstName", "LastName", "UpdatedDateUTC", "ContactPersons"})})
            return Page(recs, str(page + 1) if len(rows or []) >= self.page_size else None, wm, res.status, res.body,
                        res.headers)
        res = await _http("GET", f"{self.API}/Invoices", headers=self._headers(since),
                          params={"page": page, "where": 'Type=="ACCREC"'}, client=client)
        rows = (res.body or {}).get("Invoices") if isinstance(res.body, dict) else None
        recs, wm = [], None
        for inv in rows or []:
            wm = max(filter(None, [wm, _xero_date(inv.get("UpdatedDateUTC"))]), default=None)
            cust = (inv.get("Contact") or {}).get("Name")
            if kind == "receivables":
                if str(inv.get("Status")) == "AUTHORISED":
                    recs.append({"invoice_no": inv.get("InvoiceNumber"), "customer": cust, "date": inv.get("DateString"),
                                 "due": inv.get("DueDateString"), "amount": inv.get("Total"), "balance": inv.get("AmountDue"),
                                 "currency": inv.get("CurrencyCode")})
                continue
            for li in inv.get("LineItems") or []:
                recs.append({"order_no": inv.get("InvoiceNumber"), "date": inv.get("DateString"), "customer": cust,
                             "product_code": li.get("ItemCode"), "product": li.get("Description"), "qty": li.get("Quantity"),
                             "price": li.get("UnitAmount"), "amount": li.get("LineAmount"), "currency": inv.get("CurrencyCode")})
        return Page(recs, str(page + 1) if len(rows or []) >= self.page_size else None, wm, res.status, res.body, res.headers)


class QboAdapter(Adapter):
    """QuickBooks Online Accounting API（只读）：query 接口 SELECT … STARTPOSITION … MAXRESULTS（每页 1000）·
    增量 = MetaData.LastUpdatedTime > 水位线·minorversion=75（官方 2025-08 起更低的版本退役·待核实最新要求）。"""
    key = "qbo"
    page_size = 1000
    ENTITY = {"customers": "Customer", "products": "Item", "sales": "Invoice", "receivables": "Invoice"}

    async def fetch(self, kind: str, since: float | None, cursor: str | None, client: Any) -> Page:
        from datetime import UTC, datetime
        start = int(cursor or 1)
        ent = self.ENTITY[kind]
        where = ""
        if since:
            where = f" WHERE MetaData.LastUpdatedTime > '{datetime.fromtimestamp(since, UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}'"
        q = f"SELECT * FROM {ent}{where} ORDERBY MetaData.LastUpdatedTime STARTPOSITION {start} MAXRESULTS {self.page_size}"
        realm = re.sub(r"\D", "", str(self.rec.get("realm_id") or ""))
        res = await _http("GET", f"https://quickbooks.api.intuit.com/v3/company/{realm}/query",
                          headers={"Authorization": f"Bearer {self.sec.get('token', '')}", "Accept": "application/json"},
                          params={"query": q, "minorversion": "75"}, client=client)
        qr = (res.body or {}).get("QueryResponse") if isinstance(res.body, dict) else None
        rows = (qr or {}).get(ent) or []
        recs, wm = [], None
        for x in rows:
            wm = max(filter(None, [wm, _iso((x.get("MetaData") or {}).get("LastUpdatedTime"))]), default=None)
            if kind == "customers":
                recs.append({"code": x.get("Id"), "name": x.get("DisplayName") or x.get("CompanyName"),
                             "email": (x.get("PrimaryEmailAddr") or {}).get("Address"),
                             "phone": (x.get("PrimaryPhone") or {}).get("FreeFormNumber"),
                             **_custom(x, {"Id", "DisplayName", "PrimaryEmailAddr", "PrimaryPhone", "BillAddr", "ShipAddr",
                                           "GivenName", "FamilyName", "MetaData", "Mobile", "Fax"})})
            elif kind == "products":
                recs.append({"code": x.get("Sku") or x.get("Id"), "name": x.get("Name"), "price": x.get("UnitPrice"),
                             "cost": x.get("PurchaseCost"),
                             **_custom(x, {"Sku", "Id", "Name", "UnitPrice", "PurchaseCost", "MetaData"})})
            elif kind == "receivables":
                if float(x.get("Balance") or 0) > 0:
                    recs.append({"invoice_no": x.get("DocNumber"), "customer": (x.get("CustomerRef") or {}).get("name"),
                                 "date": x.get("TxnDate"), "due": x.get("DueDate"), "amount": x.get("TotalAmt"),
                                 "balance": x.get("Balance"), "currency": (x.get("CurrencyRef") or {}).get("value")})
            else:
                for li in x.get("Line") or []:
                    d = li.get("SalesItemLineDetail") if isinstance(li, dict) else None
                    if not isinstance(d, dict):
                        continue
                    recs.append({"order_no": x.get("DocNumber"), "date": x.get("TxnDate"),
                                 "customer": (x.get("CustomerRef") or {}).get("name"),
                                 "product": (d.get("ItemRef") or {}).get("name"), "qty": d.get("Qty"),
                                 "price": d.get("UnitPrice"), "amount": li.get("Amount"),
                                 "currency": (x.get("CurrencyRef") or {}).get("value")})
        nxt = str(start + self.page_size) if len(rows) >= self.page_size else None
        return Page(recs, nxt, wm, res.status, res.body, res.headers)


class NetSuiteAdapter(Adapter):
    """NetSuite REST · SuiteQL（只读查询·POST /services/rest/query/v1/suiteql·Prefer: transient·limit / offset 分页·
    增量 = lastmodifieddate）。表与列名本批没逐个核对（待核实）——陪跑时按客户账户核一遍。"""
    key = "netsuite"
    page_size = 1000
    Q = {"customers": "SELECT id, entityid, companyname, email, phone, lastmodifieddate FROM customer",
         "products": "SELECT id, itemid, displayname, itemtype, lastmodifieddate FROM item",
         "receivables": "SELECT id, tranid, trandate, BUILTIN.DF(entity) AS customer, foreigntotal, foreignamountremaining, "
                        "duedate, lastmodifieddate FROM transaction WHERE type = 'CustInvc'"}

    async def fetch(self, kind: str, since: float | None, cursor: str | None, client: Any) -> Page:
        from datetime import UTC, datetime
        off = int(cursor or 0)
        q = self.Q[kind]
        if since:
            day = datetime.fromtimestamp(since, UTC).strftime("%Y-%m-%d")
            q += (" AND " if " WHERE " in q else " WHERE ") + f"lastmodifieddate >= TO_DATE('{day}', 'YYYY-MM-DD')"
        q += " ORDER BY lastmodifieddate"
        host = str(self.rec.get("account_host") or "")
        res = await _http("POST", f"https://{host}.suitetalk.api.netsuite.com/services/rest/query/v1/suiteql",
                          headers={"Authorization": f"Bearer {self.sec.get('token', '')}", "Prefer": "transient",
                                   "Content-Type": "application/json"},
                          params={"limit": self.page_size, "offset": off}, json_body={"q": q}, client=client)
        body = res.body if isinstance(res.body, dict) else {}
        rows = body.get("items") or []
        recs, wm = [], None
        for x in rows:
            t = _iso(x.get("lastmodifieddate"))
            if since and t is not None and t <= since:
                continue                      # 按天过滤会多拿到当天更早的那些：本机再按水位线精确去掉
            wm = max(filter(None, [wm, t]), default=None)
            if kind == "customers":
                recs.append({"code": x.get("entityid"), "name": x.get("companyname") or x.get("entityid"),
                             "email": x.get("email"), "phone": x.get("phone"), "custom:id": str(x.get("id") or "")})
            elif kind == "products":
                recs.append({"code": x.get("itemid"), "name": x.get("displayname") or x.get("itemid"),
                             "custom:itemtype": str(x.get("itemtype") or ""), "custom:id": str(x.get("id") or "")})
            else:
                recs.append({"invoice_no": x.get("tranid"), "customer": x.get("customer"), "date": x.get("trandate"),
                             "due": x.get("duedate"), "amount": x.get("foreigntotal"),
                             "balance": x.get("foreignamountremaining")})
        nxt = str(off + self.page_size) if body.get("hasMore") else None
        return Page(recs, nxt, wm, res.status, res.body, res.headers)


class KingdeeK3CloudAdapter(Adapter):
    """金蝶云·星空 / K/3 Cloud WebAPI（只读）：先 LoginByAppSecret（第三方系统登录授权的应用 ID / 密钥）再 ExecuteBillQuery
    分页（StartRow / Limit）·增量按 FModifyDate。表单与字段标识本批没逐个核对官方原文（待核实）——ERP_DIRECT_PILOT=1 才会跑。"""
    key = "kingdee_k3cloud"
    page_size = 2000
    LOGIN = "Kingdee.BOS.WebApi.ServicesStub.AuthService.LoginByAppSecret.common.kdsvc"
    QUERY = "Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.ExecuteBillQuery.common.kdsvc"
    FORMS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
        # 种类 → (表单, 字段标识, 对到的统一字段)·最后一个字段固定是修改时间（增量用）
        "products": ("BD_MATERIAL", ("FNumber", "FName", "FSpecification", "FModifyDate"), ("code", "name", "spec")),
        "customers": ("BD_Customer", ("FNumber", "FName", "FModifyDate"), ("code", "name")),
        "sales": ("SAL_SaleOrder", ("FBillNo", "FDate", "FCustId.FName", "FMaterialId.FNumber", "FMaterialId.FName", "FQty",
                                    "FTaxPrice", "FAllAmount", "FModifyDate"),
                  ("order_no", "date", "customer", "product_code", "product", "qty", "price", "amount")),
        "inventory": ("STK_Inventory", ("FMaterialId.FNumber", "FMaterialId.FName", "FStockId.FName", "FBaseQty",
                                        "FUpdateTime"), ("code", "product", "warehouse", "qty")),
        "receivables": ("AR_receivable", ("FBillNo", "FDate", "FCUSTOMERID.FName", "FALLAMOUNTFOR", "FModifyDate"),
                        ("invoice_no", "date", "customer", "amount")),
    }

    async def _login(self, client: Any) -> HttpResult:
        base = check_base_url(str(self.rec.get("base_url") or ""))
        return await _http("POST", base + self.LOGIN, client=client, json_body={
            "acctid": self.rec.get("acct_id"), "username": self.rec.get("username"), "appid": self.rec.get("app_id"),
            "appsecret": self.sec.get("app_secret"), "lcid": int(self.rec.get("lcid") or 2052)})

    async def fetch(self, kind: str, since: float | None, cursor: str | None, client: Any) -> Page:
        from datetime import datetime
        if not getattr(client, "_qk_login", False):
            lg = await self._login(client)
            ok = isinstance(lg.body, dict) and int(lg.body.get("LoginResultType") or 0) == 1
            if not ok:
                return Page([], None, None, 401 if lg.status in (200, 401) else lg.status, lg.body, lg.headers)
            client._qk_login = True
        form, keys, flds = self.FORMS[kind]
        start = int(cursor or 0)
        filt = f"{keys[-1]} > '{datetime.fromtimestamp(since).strftime('%Y-%m-%d %H:%M:%S')}'" if since else ""
        base = check_base_url(str(self.rec.get("base_url") or ""))
        res = await _http("POST", base + self.QUERY, client=client, json_body={"data": {
            "FormId": form, "FieldKeys": ",".join(keys), "FilterString": filt, "OrderString": f"{keys[-1]} ASC",
            "TopRowCount": 0, "StartRow": start, "Limit": self.page_size}})
        rows = res.body if isinstance(res.body, list) else []
        recs, wm = [], None
        for r in rows:
            if not isinstance(r, list):
                continue
            wm = max(filter(None, [wm, _iso(str(r[-1]).replace(" ", "T") if len(r) == len(keys) else "")]), default=None)
            recs.append({f: (r[i] if i < len(r) else "") for i, f in enumerate(flds)})
        nxt = str(start + self.page_size) if len(rows) >= self.page_size else None
        return Page(recs, nxt, wm, res.status, res.body, res.headers)


ADAPTERS: dict[str, type[Adapter]] = {"xero": XeroAdapter, "qbo": QboAdapter, "netsuite": NetSuiteAdapter,
                                      "kingdee_k3cloud": KingdeeK3CloudAdapter}


# ── 中央授权中转（Xero / QuickBooks Online / NetSuite）───────────────────────────────
_CFG: dict[str, Any] = {"at": 0.0, "data": None}


async def broker_available(force: bool = False) -> dict[str, bool] | None:
    """中央说哪几家能连（5 分钟缓存·拿不到 → None = 当作都不能连）。"""
    if not force and _CFG["data"] is not None and time.time() - float(_CFG["at"]) < 300:
        return dict(_CFG["data"])
    from poc_pharma.channels import connect
    if not connect.broker_base():
        return None
    st, d = await connect._broker("GET", "/erp/broker/config", timeout=8.0)
    av = d.get("available") if st == 200 else None
    if not isinstance(av, dict):
        return None
    _CFG.update(at=time.time(), data={k: bool(v) for k, v in av.items()})
    return dict(_CFG["data"])


async def broker_start(eid: int, key: str, who: str, *, lang: str = "zh", account_id: str = "") -> dict[str, Any]:
    from poc_pharma.channels import connect
    if not _encryption_ready():
        raise PermissionError(ENC_MSG)
    body: dict[str, Any] = {"initiator": f"{eid}:{who}", "lang": lang if lang in ("zh", "en", "ms") else "zh"}
    if key == "netsuite":
        body["account_id"] = account_id
    st, d = await connect._broker("POST", f"/erp/{key}/start", body)
    if st == 409:
        raise LookupError("coming_soon")
    if st == 400:
        raise ValueError("bad_account")
    if st != 200 or not str(d.get("launch_url") or "").startswith("https://"):
        raise ConnectionError("broker_down")
    sid = str(d.get("session") or "")
    await (await _redis()).set(f"erpconn:sess:{sid}", json.dumps({"eid": eid, "key": key, "who": who}), ex=900)
    return {"session": sid, "launch_url": d["launch_url"], "expires_in": int(d.get("expires_in") or 900)}


async def broker_progress(eid: int, key: str, sid: str) -> dict[str, Any]:
    """取授权结果：中央交出令牌的同一刻删暂存；本机加密存好、清掉旧的同步断点（换了账户从头拉）。"""
    from poc_pharma.channels import connect
    raw = await (await _redis()).get(f"erpconn:sess:{sid}")
    sess = json.loads(raw) if raw else None
    if not isinstance(sess, dict) or int(sess.get("eid") or -1) != int(eid) or sess.get("key") != key:
        return {"status": "failed", "reason": "expired"}
    st, d = await connect._broker("POST", f"/erp/{key}/pickup", {"session": sid})
    if st == 0 or st >= 500 or d.get("status") == "waiting":
        return {"status": "waiting"}
    if st != 200 or d.get("status") == "failed":
        err = d.get("error") if isinstance(d.get("error"), dict) else {}
        return {"status": "failed", "reason": str(err.get("reason") or "authorize")}
    if d.get("status") == "done":
        return {"status": "done"}
    b = d.get("bundle") if isinstance(d.get("bundle"), dict) else {}
    if not b.get("token") or not b.get("refresh"):
        return {"status": "failed", "reason": "expired"}
    now = int(time.time())
    rec = {"connected_by": sess.get("who"), "connected_at": now, "label": str(b.get("org_name") or "")[:120],
           "tenant_id": str(b.get("tenant_id") or ""), "realm_id": str(b.get("realm_id") or ""),
           "account_host": str(b.get("account_host") or ""), "expires_at": int(b.get("expires_at") or now + 1800),
           "refresh_expires_at": int(b.get("refresh_expires_at") or 0), "status": "ok"}
    await save_conn(eid, key, rec, {"token": b["token"], "refresh": b["refresh"]})
    await (await _redis()).delete(f"erpsync:{int(eid)}:{key}")
    clear_health(eid, key)
    _log("erp_api_connected", eid=eid, key=key)
    return {"status": "done"}


async def _refresh(eid: int, key: str, rec: dict[str, Any], sec: dict[str, Any]) -> bool:
    """经中央无状态代理换新令牌（刷新令牌每次轮换：拿到新的立刻存）。失败 → 标「授权失效」并提醒老板。"""
    from poc_pharma.channels import connect
    st, d = await connect._broker("POST", f"/erp/{key}/refresh", {"refresh_token": sec.get("refresh", ""),
                                                                   "account_host": rec.get("account_host") or ""},
                                  timeout=20.0)
    if st == 200 and d.get("status") == "ok" and d.get("access_token"):
        sec = {"token": d["access_token"], "refresh": d.get("refresh_token") or sec.get("refresh", "")}
        now = int(time.time())
        rec.update(expires_at=now + int(d.get("expires_in") or 1800), status="ok", refreshed_at=now)
        if d.get("refresh_expires_in"):
            rec["refresh_expires_at"] = now + int(d["refresh_expires_in"])
        await save_conn(eid, key, rec, sec)
        return True
    if st in (0, 429) or st >= 500:
        return False                          # 中央暂时不通：不算授权失效，下一轮再试
    if st == 200 and connect.refresh_transient(d):
        _log("erp_refresh_transient", eid=eid, key=key)
        return False                          # F3（Y-4）：中央通、对方令牌接口一时不通（网络错 / 限流 / 5xx）：同样下一轮再试
    await update_rec(eid, key, status="needs_reauth")
    await _flag_api_change(eid, key, "auth")
    return False


# ── 同步引擎 ───────────────────────────────────────────────────────────────
class SyncError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def available_state(key: str, broker: dict[str, bool] | None) -> tuple[bool, str]:
    """这一家现在能不能连 → (能不能, 不能的原因)。"""
    s = SPECS[key]
    if _hosted():
        return False, "托管版暂不支持官方接口对接（只在独立部署的系统里可用）"
    if s.mode == "none":
        return False, s.note
    if s.mode == "direct" and not (s.verified or pilot_on()):
        return False, "即将开放：接口细节待首个客户陪跑核实"
    if s.mode == "broker" and not (broker or {}).get(key):
        from poc_pharma.shared import edition
        return False, edition.own_app_or("即将开放：服务方正在完成这家平台的开发者审核")
    return True, ""


async def sync(eid: int, uid: Any, key: str, kinds: list[str] | None = None, *, client: Any = None) -> dict[str, Any]:
    """同步一次（每个种类：从断点 / 水位线接着增量拉·分页·429 退避）。同一家同一时刻只跑一个（缓存库锁）。"""
    from poc_pharma.shared import erp_batches as eb
    from poc_pharma.shared import erp_import as ei
    spec = SPECS.get(key)
    if spec is None or key not in ADAPTERS:
        raise SyncError("unsupported")
    ok, _why = available_state(key, await broker_available() if spec.mode == "broker" else None)
    if not ok:
        raise SyncError("coming_soon")
    got = await load_conn(eid, key)
    if not got:
        raise SyncError("not_connected")
    rec, sec = got
    if rec.get("status") == "needs_reauth":
        raise SyncError("needs_reauth")
    if not eb.bizview_ready(eid):
        raise SyncError("bizview_off")
    if await ei.restricted_names() is None:
        raise SyncError("names")
    r = await _redis()
    lock = f"erpconn:lock:{int(eid)}:{key}"
    if not await r.set(lock, "1", nx=True, ex=3600):
        raise SyncError("running")
    import httpx
    own = client is None
    cl = client or httpx.AsyncClient(timeout=30.0, follow_redirects=False)
    out: dict[str, Any] = {}
    try:
        if spec.mode == "broker" and int(rec.get("expires_at") or 0) - 120 < time.time():
            if not await _refresh(eid, key, rec, sec):
                raise SyncError("needs_reauth" if (await load_conn(eid, key) or ({}, {}))[0].get("status") == "needs_reauth"
                                else "broker_down")
            rec, sec = (await load_conn(eid, key)) or (rec, sec)
        for kind in [k for k in (kinds or list(spec.kinds)) if k in spec.kinds]:
            out[kind] = await _sync_kind(eid, uid, key, kind, rec, sec, cl)
            if out[kind].get("status") == "needs_reauth":
                break
        if out and all(v.get("status") == "done" for v in out.values()):
            clear_health(eid, key)                 # 这一轮全部顺利：之前记的「改接口 / 授权失效」提示收起
    finally:
        if own:
            await cl.aclose()
        await r.delete(lock)
    return out


async def _sync_kind(eid: int, uid: Any, key: str, kind: str, rec: dict[str, Any], sec: dict[str, Any],
                     client: Any) -> dict[str, Any]:
    from poc_pharma.shared import erp_batches as eb
    from poc_pharma.shared import erp_import as ei
    spec = SPECS[key]
    st = (await sync_state(eid, key)).get(kind, {})
    since = st.get("since")
    cursor = st.get("cursor")
    adapter = ADAPTERS[key](rec, sec)
    names = await ei.restricted_names()
    if names is None:
        return {"status": "failed", "error": "names"}
    # 批次等到真拿到记录才建（原来每小时每个种类无条件建一条，一天 96 条空批次、把人工导入的批次挤出列表）。这一轮一条记录
    # 都没有 = 不建批次；出错没出错都照实记在同步状态里（last_err / last_ok）。
    bid: int | None = None
    c: dict[str, Any] = {k: 0 for k in eb._COUNT_KEYS}
    wm = since
    max_retry = _int_env("ERP_SYNC_MAX_RETRY", 5, 0, 10)
    max_pages = _int_env("ERP_SYNC_MAX_PAGES", 500, 1, 100000)
    status, error = "done", ""
    st.update(last_try=int(time.time()))
    refreshed = False
    for _p in range(max_pages):
        page: Page | None = None
        for attempt in range(max_retry + 1):
            page = await adapter.fetch(kind, since, cursor, client)
            if page.status == 429 and attempt < max_retry:
                await asyncio.sleep(_retry_after(HttpResult(429, None, page.headers), attempt))
                continue
            if page.status == 401 and spec.mode == "broker" and not refreshed:
                refreshed = True
                if await _refresh(eid, key, rec, sec):
                    got = await load_conn(eid, key)
                    if got:
                        rec, sec = got
                        adapter = ADAPTERS[key](rec, sec)
                        continue
            break
        assert page is not None
        why = api_change(page.status, page.raw, page.headers)
        if why:
            await _flag_api_change(eid, key, why)
            status, error = "api_changed", why
            break
        if page.status == 429:
            status, error = "paused", "rate_limited"         # 退避用完：停在这一页，下一轮从这里接着拉
            break
        if page.status == 401:
            status, error = "needs_reauth", "auth"
            await update_rec(eid, key, status="needs_reauth")
            await _flag_api_change(eid, key, "auth")
            break
        if page.status != 200:
            status, error = "failed", f"http_{page.status}"
            break
        recs = page.records
        if recs:
            if bid is None:
                bid = await eb.create_batch(eid, uid, vendor=spec.vendor, edition=key, kind=kind, via="api",
                                            name=f"{spec.name} · {ei.KIND_CN.get(kind, kind)}", sha="", mapping={},
                                            rows_total=0)
                st["batch"] = bid
            got_c = await eb.ingest_chunk(eid, uid, bid, kind=kind, vendor=spec.vendor, edition=key, via="api", records=recs,
                                          restricted=[ei.row_restricted(list(x.values()), names) for x in recs],
                                          first_row=c["rows_done"] + 1, confidence=0.95,
                                          legal_entity=str(rec.get("label") or ""))
            for k in ("assertions", "failed", "masked", "skipped", "tainted"):
                c[k] += got_c[k]
            c["rows_done"] += len(recs)
            await eb._backend.update(eid, bid, rows_total=c["rows_done"], **{k: c[k] for k in eb._COUNT_KEYS})
        if page.watermark:
            wm = max(filter(None, [wm, page.watermark]))
        cursor = page.next
        st["cursor"] = cursor                                   # 每页存断点（进程重启后从这一页接着拉）
        await _put_state(eid, key, kind, st)
        if not cursor:
            break
    if status == "done" and cursor:
        status, error = "paused", "page_budget"            # 这一轮页数用完（ERP_SYNC_MAX_PAGES）：断点留着，下一轮接着拉
    if status == "done" and c["failed"]:
        status = "partial"
    if status == "done":
        st.update(since=wm or st.get("since") or time.time(), cursor=None, full_done=True, last_ok=int(time.time()),
                  last_err="")
    else:
        st.update(last_err=error or status)
    await _put_state(eid, key, kind, st)
    if bid is not None:
        bstatus = await eb.finish_batch(eid, bid, c, kind=kind, vendor=spec.vendor, via="api")
        if status in ("failed", "paused", "api_changed", "needs_reauth") and bstatus == "done":
            await eb._backend.update(eid, bid, status="partial" if c["assertions"] else "failed")
    _log("erp_api_sync", eid=eid, key=key, kind=kind, status=status, rows=c["rows_done"])
    return {"status": status, "error": error, "rows": c["rows_done"], "batch": bid}


# ── 界面视图 ─────────────────────────────────────────────────────────────────
async def status(eid: int) -> list[dict[str, Any]]:
    """每家：能不能连 / 连没连 / 授权状态 / 每个种类「数据截至」与上次结果 / 要填的字段（direct）。不含任何令牌。"""
    broker = await broker_available()
    out: list[dict[str, Any]] = []
    for key, s in SPECS.items():
        ok, why = available_state(key, broker if s.mode == "broker" else None)
        got = await load_conn(eid, key) if (ok and s.mode != "none") else None
        rec = got[0] if got else None
        kinds = []
        if rec:
            ss = await sync_state(eid, key)
            for k in s.kinds:
                x = ss.get(k, {})
                err = str(x.get("last_err") or "")
                kinds.append({"kind": k, "as_of": x.get("last_ok"), "last_try": x.get("last_try"),
                              # 页数用完 / 限流退避用完 = 正常的「分批拉」，下一轮从断点接着来，不算异常
                              "error": "" if err in ("page_budget", "rate_limited") else err,
                              "resumable": bool(x.get("cursor")),
                              "full_done": bool(x.get("full_done"))})
        state = "coming_soon" if not ok else ("not_connected" if not rec else
                                              ("needs_reauth" if rec.get("status") == "needs_reauth" else
                                               ("error" if any(k["error"] for k in kinds) else "connected")))
        out.append({"key": key, "name": s.name, "vendor": s.vendor, "mode": s.mode, "state": state, "reason": why,
                    "note": s.note, "kinds": kinds, "label": (rec or {}).get("label") or "",
                    "connected_at": (rec or {}).get("connected_at"),
                    "refresh_expires_at": (rec or {}).get("refresh_expires_at") or None,
                    "fields": [{"key": f, "name": n, "secret": sec} for f, n, sec in s.fields] if s.mode == "direct" else [],
                    "health": _HEALTH.get((int(eid), key), "")})
    return out


async def save_direct(eid: int, key: str, values: dict[str, Any], who: str) -> dict[str, Any]:
    """填客户自己的接口凭证（只存本机·加密）→ 试登录一次核对（只调登录·不取数）。"""
    s = SPECS.get(key)
    if s is None or s.mode != "direct":
        raise LookupError("unsupported")
    ok, why = available_state(key, None)
    if not ok:
        raise LookupError(why)
    rec: dict[str, Any] = {"connected_by": who, "connected_at": int(time.time()), "status": "ok"}
    sec: dict[str, Any] = {}
    for f, _n, secret in s.fields:
        v = str(values.get(f) or "").strip()[:500]
        if not v and f not in ("lcid",):
            raise ValueError(f"缺少：{_n}")
        (sec if secret else rec)[f] = v
    rec["base_url"] = check_base_url(rec.get("base_url", ""))
    rec["label"] = urlparse(rec["base_url"]).hostname or ""
    ad = ADAPTERS[key](rec, sec)
    import httpx
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as cl:
        lg = await ad._login(cl) if isinstance(ad, KingdeeK3CloudAdapter) else HttpResult(200, {}, {})
    if isinstance(ad, KingdeeK3CloudAdapter) and not (isinstance(lg.body, dict) and int(lg.body.get("LoginResultType") or 0) == 1):
        raise PermissionError("登录没有成功：请核对服务器地址、数据中心 ID、用户名与应用 ID / 密钥")
    await save_conn(eid, key, rec, sec)
    await (await _redis()).delete(f"erpsync:{int(eid)}:{key}")
    clear_health(eid, key)
    _log("erp_api_connected", eid=eid, key=key, mode="direct")
    return {"ok": True}


async def disconnect(eid: int, key: str) -> dict[str, Any]:
    """断开：授权中转的先请中央代理撤销（失败也照样删本机）；本机令牌与断点一并删。已记进业务全景的数据不动（要撤就撤批次）。"""
    got = await load_conn(eid, key)
    revoked = False
    if got and SPECS.get(key) and SPECS[key].mode == "broker":
        from poc_pharma.channels import connect
        st, d = await connect._broker("POST", f"/erp/{key}/revoke", {"refresh_token": got[1].get("refresh", ""),
                                                                      "account_host": got[0].get("account_host") or ""},
                                      timeout=15.0)
        revoked = st == 200 and bool(d.get("revoked"))
    await drop_conn(eid, key)
    clear_health(eid, key)
    _log("erp_api_disconnected", eid=eid, key=key, revoked=revoked)
    return {"ok": True, "revoked": revoked}


# ── 后台：定时增量同步 + 授权到期提醒 ─────────────────────────────────────────────
async def check_expiry(eid: int, now: float | None = None) -> list[str]:
    """授权快过期（刷新令牌 7 天内到期）→ 提醒老板一次（每家每天最多一条）。返回提醒了哪些家。"""
    t = time.time() if now is None else now
    hit: list[str] = []
    for key, s in SPECS.items():
        if s.mode != "broker":
            continue
        got = await load_conn(eid, key)
        if not got:
            continue
        rexp = int(got[0].get("refresh_expires_at") or 0)
        if rexp and rexp - t < 7 * 86400:
            days = max(0, int((rexp - t) // 86400))
            await _notify(eid, key, "expiry", f"{s.name} 的授权约 {days} 天后到期：系统每次同步会自动续上；如果最近同步一直失败，"
                                              "请在「渠道与数据 → 数据导入 → 官方接口」里重新连接。")
            hit.append(key)
    return hit


async def run_round(eid: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ADAPTERS:
        got = await load_conn(eid, key)
        if not got or got[0].get("status") == "needs_reauth":
            continue
        try:
            out[key] = await sync(eid, None, key)
        except SyncError as exc:
            out[key] = {"error": exc.code}
    await check_expiry(eid)
    try:        # F3（Y-5）：以前留下的、没有任何记录的接口批次过期清掉（里面什么都没有，没有可撤销的东西）
        from poc_pharma.shared import erp_batches as eb
        await eb.prune_empty_api(eid)
    except Exception:  # noqa: BLE001
        pass
    return out


async def background_loop() -> None:
    """每 ERP_SYNC_EVERY_MIN 分钟（默认 60·0 = 关）给已连上的每家做一次增量同步 + 查授权到期。没连任何一家时只看一眼本机缓存库。"""
    await asyncio.sleep(90)
    while True:
        every = _int_env("ERP_SYNC_EVERY_MIN", 60, 0, 24 * 60)
        if every and not _hosted():
            from poc_pharma.shared import tenant
            try:
                eid = await tenant.own_eid()
            except Exception:  # noqa: BLE001
                eid = None
            if eid:
                try:
                    await run_round(int(eid))
                except Exception as exc:  # noqa: BLE001
                    print(f"[erp_connect] 定时同步跳过: {type(exc).__name__}")
        await asyncio.sleep(max(300, every * 60) if every else 3600)


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["ADAPTERS", "SPECS", "SyncError", "api_change", "background_loop", "broker_progress", "broker_start",
           "check_base_url", "check_expiry", "disconnect", "health_notes", "save_direct", "status", "sync"]
