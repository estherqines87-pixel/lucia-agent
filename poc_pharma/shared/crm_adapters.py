"""CRM 适配器（C3-1 框架 + C3-2 HubSpot + C3-3 Salesforce + C3-9 Zoho / Pipedrive / Dynamics 365 / 纷享销客 / 销售易）。

每家一个适配器，对上只交统一模型（shared/crm_model）：
  fetch(conn, kind, since, cursor) → (统一记录[], 下一页游标|None)   since=None 全量，否则只取对方系统里 since 之后改过的
  write(conn, action, payload)      → 写进去的那条在对方系统里的编号    action ∈ log_activity / create_task / update_deal
  probe(conn)                       → 令牌还能不能用（最便宜的一次只读调用）
  stages(conn)                      → 商机阶段 编号→名字（HubSpot / Pipedrive 的阶段是编号·其余家阶段就是名字 → {}）
**只走各家官方接口**（文档链接在每个类上方）；绝不做后台模拟点击。网络一律经 channels.base.http_client（测试注入替身·零真网络）。
令牌只放请求头 / 请求体，网址与令牌绝不进日志（只打异常类型名）。

各家能做什么（reads / writes），**没核实过的写接口一律不开**（writes 为空 = 只读）：
  HubSpot / Salesforce / Zoho / Pipedrive：读五类 + 写跟进 / 建任务 / 改商机；
  Dynamics 365：读五类 + 写跟进 / 建任务 / 改商机金额与预计成交日（阶段由业务流程控制·对话里不改阶段）；
  纷享销客 / 销售易：只读客户 / 联系人 / 商机（接口字段待用真账号核实·中央开关打开前一律「即将开放」）。
"""
from __future__ import annotations

import asyncio
import contextvars
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from poc_pharma.shared import crm_model as cm


class CrmError(Exception):
    """对方系统回错。kind：auth（令牌失效·要重新授权）/ rate（被限流·稍后）/ unsupported（这家不支持这个动作）/
    gone（接口已停用 / 版本不支持＝平台改接口了）/ bad（我方请求不对·不重试）/ network / server。"""

    def __init__(self, kind: str, status: int = 0, code: str = "", retry_after: int = 0) -> None:
        super().__init__(kind)
        self.kind, self.status, self.code, self.retry_after = kind, int(status or 0), str(code or "")[:80], retry_after


@dataclass
class Conn:
    provider: str
    token: str
    api_base: str
    extra: dict[str, Any] = field(default_factory=dict)


# 平台改接口的信号（官方弃用提示）：响应头 Deprecation / Sunset（RFC 9745 / RFC 8594）/ Warning 299 / 各家自己的弃用头；
# 410 Gone；错误码里的「版本不支持 / 接口已停用」。同步时收集起来 → 系统页检查项 + 提醒老板（不猜·只认这些明确信号）。
API_NOTICES: contextvars.ContextVar[list[dict[str, str]] | None] = contextvars.ContextVar("crm_api_notices", default=None)
_DEPRECATION_HEADERS = ("deprecation", "sunset", "x-api-deprecated", "x-deprecated", "x-api-warn")
_GONE_CODES = ("UNSUPPORTED_API_VERSION", "API_VERSION_DEPRECATED", "API_NOT_SUPPORTED", "INVALID_URL_PATTERN",
               "API_DISABLED", "DEPRECATED_API", "VERSION_NOT_SUPPORTED")
# 限流余量头（读到就按它放慢·不等被 429）：HubSpot / Pipedrive / Dataverse 的官方头名
_REMAINING_HEADERS = ("x-hubspot-ratelimit-remaining", "x-ratelimit-remaining",
                      "x-ms-ratelimit-burst-remaining-xrm-requests")
RETRY_429 = 2                  # 被 429 时本次请求最多再试几次（等 Retry-After·封顶 30 秒）
RETRY_WAIT_MAX = 30.0


async def _sleep(sec: float) -> None:          # 测试替身改这里（不真等）
    await asyncio.sleep(sec)


def _note(kind: str, detail: str) -> None:
    lst = API_NOTICES.get()
    if lst is not None and len(lst) < 20:
        lst.append({"kind": kind, "detail": detail[:200]})


def _scan_notices(st: int, body: Any, hdrs: dict[str, str], url: str) -> None:
    path = urlsplit(url).path[:120]
    for hname in _DEPRECATION_HEADERS:
        if hdrs.get(hname):
            _note("deprecated", f"{hname}: {hdrs[hname][:80]} ({path})")
            break
    w = hdrs.get("warning", "")
    if w.startswith("299") or "deprecat" in w.lower():
        _note("deprecated", f"warning: {w[:80]} ({path})")
    code = ""
    if isinstance(body, dict):
        code = str(body.get("errorCode") or body.get("code") or body.get("category") or "")
    elif isinstance(body, list) and body and isinstance(body[0], dict):
        code = str(body[0].get("errorCode") or "")
    if st == 410 or code.upper() in _GONE_CODES:
        _note("gone", f"{st} {code} ({path})")


async def _req(method: str, url: str, *, token: str = "", params: dict[str, Any] | None = None,
               json_body: Any = None, form: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
               timeout: float = 20.0, bearer: str = "Bearer") -> tuple[int, Any, dict[str, str]]:
    """一次 HTTP 调用。→ (状态码, 响应体 dict/list/{}, 响应头)。网络异常 → CrmError("network")。
    限流：429 时按 Retry-After 退避重试（最多 RETRY_429 次·每次封顶 30 秒·429 = 对方没处理，重试不会重复写）；
    余量头见底时先停 1 秒再回。顺带收集「平台改接口」的弃用信号（见 API_NOTICES）。"""
    from poc_pharma.channels import base
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"{bearer} {token}"
    for attempt in range(RETRY_429 + 1):
        try:
            async with base.http_client(timeout=timeout) as c:
                r = await c.request(method, url, params=params, json=json_body, data=form, headers=h)
                try:
                    body: Any = r.json() if r.content else {}
                except ValueError:
                    body = {}
                st, hd = r.status_code, {k.lower(): v for k, v in r.headers.items()}
        except Exception as exc:  # noqa: BLE001 - 只打类型名（异常文本可能带含令牌的网址）
            print(f"[crm] 请求失败: {type(exc).__name__}")
            raise CrmError("network") from None
        _scan_notices(st, body, hd, url)
        if st == 429 and attempt < RETRY_429:
            try:
                wait = float(hd.get("retry-after") or 2 ** (attempt + 1))
            except ValueError:
                wait = float(2 ** (attempt + 1))
            await _sleep(max(0.5, min(wait, RETRY_WAIT_MAX)))
            continue
        for rh in _REMAINING_HEADERS:
            v = hd.get(rh, "")
            if v.isdigit() and int(v) <= 3:
                await _sleep(1.0)
                break
        return st, body, hd
    return st, body, hd


def _check(st: int, body: Any, hdrs: dict[str, str] | None = None) -> None:
    if 200 <= st < 300:
        return
    code = ""
    if isinstance(body, dict):
        code = str(body.get("errorCode") or body.get("code") or body.get("category") or body.get("error") or "")
    elif isinstance(body, list) and body and isinstance(body[0], dict):
        code = str(body[0].get("errorCode") or "")
    if st == 401:
        raise CrmError("auth", st, code)
    if st == 429:
        try:
            ra = int((hdrs or {}).get("retry-after") or 60)
        except ValueError:
            ra = 60
        raise CrmError("rate", st, code, retry_after=max(1, min(ra, 3600)))
    if st == 403:
        raise CrmError("auth" if "token" in code.lower() else "bad", st, code)
    if st == 410:
        raise CrmError("gone", st, code)            # 接口已停用：平台改接口了（同步时提醒老板·我方要升级）
    if st in (400, 404, 405, 409, 422):
        raise CrmError("gone" if code.upper() in _GONE_CODES else "bad", st, code)
    raise CrmError("server", st, code)


def _d(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _lookup_id(v: Any) -> str:
    """关联字段既可能是 {"id": …} / {"value": …}，也可能直接是编号。"""
    if isinstance(v, dict):
        return cm.ext_id(v.get("id") if v.get("id") is not None else v.get("value"))
    return cm.ext_id(v)


def _owner_kw(v: Any) -> dict[str, Any]:
    """记录上的负责人（编号对编号）→ crm_model.company / deal 的负责人参数。对方给的是对象 {id / value, name, email}（Zoho 的
    Owner、Pipedrive 的 owner_id / user_id）→ 编号 + 名字 + 邮箱，拿得到几样给几样；只给了一个编号（文字 / 数字）→ 只
    有编号。原来那一栏（owner）各家照旧：有名字填名字、没有填编号。**只读这条记录自己带回来的东西**——不为了补名字 / 邮
    箱另外去问对方的用户接口。"""
    if isinstance(v, dict):
        return {"owner": v.get("name"), "owner_id": cm.crm_user_id(v), "owner_name": v.get("name"),
                "owner_email": v.get("email")}
    return {"owner": v, "owner_id": cm.crm_user_id(v)}


def _same_origin(url: str, base_url: str) -> bool:
    """翻页链接必须还在同一个对方地址上（别把令牌带去别处）。"""
    try:
        a, b = urlsplit(url), urlsplit(base_url)
    except ValueError:
        return False
    return a.scheme == "https" and a.netloc == b.netloc and bool(a.netloc)


class Adapter:
    key = ""
    reads: tuple[str, ...] = cm.KINDS
    writes: frozenset[str] = frozenset()
    deal_stage_writable = True
    max_pages = 10                 # 每轮每类最多翻几页（大 CRM 分几轮补齐·别一次把对方限流额度用光）

    async def fetch(self, c: Conn, kind: str, since: float | None, cursor: str | None
                    ) -> tuple[list[dict[str, Any]], str | None]:
        raise CrmError("unsupported")

    async def write(self, c: Conn, action: str, payload: dict[str, Any]) -> str:
        raise CrmError("unsupported")

    async def probe(self, c: Conn) -> bool:
        raise CrmError("unsupported")

    async def stages(self, c: Conn) -> dict[str, str]:
        return {}

    async def custom_fields(self, c: Conn, kind: str) -> list[str]:
        """客户自己加的字段 API 名（同步每轮每类问一次·放进 c.extra["custom_fields"][kind]）。默认没有。"""
        return []

    @staticmethod
    def _cf(c: Conn, kind: str) -> list[str]:
        return list(_d(c.extra.get("custom_fields")).get(kind) or [])


_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_SAFE_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")


def _keep(recs: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    return [r for r in recs if r]


# ══════════════════════════════════════════════════════════════════════════════
# HubSpot（CRM API v3·OAuth 2.0）
#   对象列表 / 搜索：每个账号每秒 5 次、一次最多 200 条、单次查询最多翻到 10,000 条活动对象 notes / calls / meetings /
#     emails / tasks关联类型编号（HUBSPOT_DEFINED）：GET /crm/v3/pipelines/deals限流（公开应用 OAuth）：每个账号每 10
#     秒 110 次注：HubSpot 2026 起也有按日期分版本的路径（/crm/objects/2026-03/…）；本适配器指定的 v3 写，换路径时只改
#     这里（待核实）。
# ══════════════════════════════════════════════════════════════════════════════
class HubSpot(Adapter):
    key = "hubspot"
    writes = frozenset({"log_activity", "create_task", "update_deal"})
    API = "https://api.hubapi.com"
    OBJ = {"company": "companies", "contact": "contacts", "deal": "deals"}
    PROPS = {
        "companies": "name,domain,industry,city,country,hubspot_owner_id,hs_lastmodifieddate",
        "contacts": "firstname,lastname,email,phone,mobilephone,jobtitle,lastmodifieddate",
        "deals": "dealname,dealstage,amount,closedate,deal_currency_code,hubspot_owner_id,hs_lastmodifieddate",
        "notes": "hs_note_body,hs_timestamp,hs_lastmodifieddate",
        "calls": "hs_call_title,hs_call_body,hs_timestamp,hs_lastmodifieddate",
        "meetings": "hs_meeting_title,hs_meeting_body,hs_meeting_start_time,hs_timestamp,hs_lastmodifieddate",
        "emails": "hs_email_subject,hs_email_text,hs_timestamp,hs_lastmodifieddate",
        "tasks": "hs_task_subject,hs_task_body,hs_task_status,hs_timestamp,hs_lastmodifieddate",
    }
    MOD = {"contacts": "lastmodifieddate"}          # 联系人的修改时间属性名不带 hs_ 前缀（官方）
    ACT_OBJS = ("notes", "calls", "meetings", "emails")
    ASSOC = {"companies": "companies", "contacts": "companies", "deals": "companies,contacts",
             "notes": "companies,contacts,deals", "calls": "companies,contacts,deals",
             "meetings": "companies,contacts,deals", "emails": "companies,contacts,deals",
             "tasks": "companies,contacts,deals"}
    # 关联类型编号：{对象: {关联到: 编号}}（HUBSPOT_DEFINED·官方表）
    ATYPE = {"notes": {"contact": 202, "company": 190, "deal": 214},
             "calls": {"contact": 194, "company": 182, "deal": 206},
             "meetings": {"contact": 200, "company": 188, "deal": 212},
             "tasks": {"contact": 204, "company": 192, "deal": 216}}

    async def _list(self, c: Conn, obj: str, since: float | None, after: str | None, extra_props: list[str] | None = None
                    ) -> tuple[list[dict[str, Any]], str | None]:
        props = ",".join([self.PROPS[obj], *(extra_props or [])])
        if since is None:
            st, b, h = await _req("GET", f"{self.API}/crm/v3/objects/{obj}", token=c.token,
                                  params={"limit": 100, "properties": props, "associations": self.ASSOC[obj],
                                          **({"after": after} if after else {})})
        else:
            mp = self.MOD.get(obj, "hs_lastmodifieddate")
            body: dict[str, Any] = {"filterGroups": [{"filters": [{"propertyName": mp, "operator": "GTE",
                                                                    "value": str(int(since * 1000))}]}],
                                    "sorts": [{"propertyName": mp, "direction": "ASCENDING"}],
                                    "properties": props.split(","), "limit": 100}
            if after:
                body["after"] = after
            st, b, h = await _req("POST", f"{self.API}/crm/v3/objects/{obj}/search", token=c.token, json_body=body)
        _check(st, b, h)
        nxt = str(_d(_d(_d(b).get("paging")).get("next")).get("after") or "") or None
        return [x for x in (_d(b).get("results") or []) if isinstance(x, dict)], nxt

    @staticmethod
    def _assoc(x: dict[str, Any], to: str) -> str:
        res = _d(_d(x.get("associations")).get(to)).get("results") or []
        return cm.ext_id(_d(res[0]).get("id")) if res else ""

    def _norm(self, obj: str, x: dict[str, Any], stage_map: dict[str, str]) -> dict[str, Any] | None:
        p = _d(x.get("properties"))
        xid, upd = x.get("id"), x.get("updatedAt") or p.get(self.MOD.get(obj, "hs_lastmodifieddate"))
        co, ct, dl = self._assoc(x, "companies"), self._assoc(x, "contacts"), self._assoc(x, "deals")
        if obj == "companies":
            return cm.company(xid, p.get("name"), domain=p.get("domain"), industry=p.get("industry"), city=p.get("city"),
                              country=p.get("country"), updated_at=upd, **_owner_kw(p.get("hubspot_owner_id")))
        if obj == "contacts":
            name = " ".join(v for v in (p.get("firstname"), p.get("lastname")) if v)
            return cm.contact(xid, name, title=p.get("jobtitle"), email=p.get("email"),
                              phone=p.get("mobilephone") or p.get("phone"), company_id=co, updated_at=upd)
        if obj == "deals":
            sid = str(p.get("dealstage") or "")
            label = stage_map.get(sid, sid)
            st = "won" if sid == "closedwon" else "lost" if sid == "closedlost" else cm.stage_state(label)
            return cm.deal(xid, p.get("dealname"), stage=label, stage_id=sid, state=st, amount=p.get("amount"),
                           currency=p.get("deal_currency_code"), close_date=p.get("closedate"),
                           company_id=co, contact_id=ct, updated_at=upd, **_owner_kw(p.get("hubspot_owner_id")))
        refs = {"company_id": co, "contact_id": ct, "deal_id": dl}
        if obj == "tasks":
            return cm.task(xid, p.get("hs_task_subject"), body=p.get("hs_task_body"), due=p.get("hs_timestamp"),
                           done=str(p.get("hs_task_status") or "").upper() == "COMPLETED", updated_at=upd, **refs)
        t, subj, body, at = {
            "notes": ("note", "", cm.strip_html(p.get("hs_note_body")), p.get("hs_timestamp")),
            "calls": ("call", p.get("hs_call_title"), cm.strip_html(p.get("hs_call_body")), p.get("hs_timestamp")),
            "meetings": ("meeting", p.get("hs_meeting_title"), cm.strip_html(p.get("hs_meeting_body")),
                         p.get("hs_meeting_start_time") or p.get("hs_timestamp")),
            "emails": ("email", p.get("hs_email_subject"), p.get("hs_email_text"), p.get("hs_timestamp")),
        }[obj]
        return cm.activity(xid, t, subj or cm.clip(body, 60), body=body, at=at, updated_at=upd, **refs)

    async def fetch(self, c: Conn, kind: str, since: float | None, cursor: str | None
                    ) -> tuple[list[dict[str, Any]], str | None]:
        stage_map = dict(c.extra.get("stage_map") or {})
        if kind in self.OBJ:
            cf = self._cf(c, kind)
            rows, nxt = await self._list(c, self.OBJ[kind], since, cursor, cf)
            return _keep([cm.with_custom(self._norm(self.OBJ[kind], x, stage_map), _d(x.get("properties")), cf)
                          for x in rows]), nxt
        if kind == "task":
            rows, nxt = await self._list(c, "tasks", since, cursor)
            return _keep([self._norm("tasks", x, stage_map) for x in rows]), nxt
        # activity：四种活动对象依次翻（游标 = 「第几种:翻页记号」）
        i, _, after = str(cursor or "0:").partition(":")
        idx = int(i) if i.isdigit() and int(i) < len(self.ACT_OBJS) else 0
        obj = self.ACT_OBJS[idx]
        rows, nxt = await self._list(c, obj, since, after or None)
        out = _keep([self._norm(obj, x, stage_map) for x in rows])
        if nxt:
            return out, f"{idx}:{nxt}"
        return out, (f"{idx + 1}:" if idx + 1 < len(self.ACT_OBJS) else None)

    async def custom_fields(self, c: Conn, kind: str) -> list[str]:
        """GET /crm/v3/properties/{对象}：hubspotDefined 不为真 = 客户自己加的属性（官方 Properties API）。"""
        if kind not in self.OBJ:
            return []
        st, b, h = await _req("GET", f"{self.API}/crm/v3/properties/{self.OBJ[kind]}", token=c.token)
        _check(st, b, h)
        out = [str(x.get("name")) for x in _d(b).get("results") or []
               if isinstance(x, dict) and x.get("hubspotDefined") is not True and _SAFE_FIELD.match(str(x.get("name") or ""))]
        return out[:cm.CUSTOM_MAX]

    async def stages(self, c: Conn) -> dict[str, str]:
        st, b, h = await _req("GET", f"{self.API}/crm/v3/pipelines/deals", token=c.token)
        _check(st, b, h)
        out: dict[str, str] = {}
        for pl in _d(b).get("results") or []:
            for s in _d(pl).get("stages") or []:
                if isinstance(s, dict) and s.get("id"):
                    out[str(s["id"])] = cm.clip(s.get("label"), 120)
        return out

    def _assocs(self, obj: str, refs: dict[str, str]) -> list[dict[str, Any]]:
        out = []
        for k in ("contact", "company", "deal"):
            v = cm.ext_id(refs.get(k))
            if v and k in self.ATYPE[obj]:
                out.append({"to": {"id": v}, "types": [{"associationCategory": "HUBSPOT_DEFINED",
                                                        "associationTypeId": self.ATYPE[obj][k]}]})
        return out

    async def write(self, c: Conn, action: str, payload: dict[str, Any]) -> str:
        refs = dict(payload.get("refs") or {})
        if action == "update_deal":
            did = cm.ext_id(payload.get("deal_id"))
            props: dict[str, Any] = {}
            if payload.get("stage_value"):
                props["dealstage"] = str(payload["stage_value"])
            if payload.get("amount") is not None:
                props["amount"] = str(payload["amount"])
            if payload.get("close_date"):
                props["closedate"] = str(payload["close_date"])
            if not did or not props:
                raise CrmError("bad", code="empty")
            st, b, h = await _req("PATCH", f"{self.API}/crm/v3/objects/deals/{did}", token=c.token,
                                  json_body={"properties": props})
            _check(st, b, h)
            return did
        ts = cm.iso_utc(float(payload.get("at") or time.time()))
        if action == "create_task":
            due = payload.get("due") or ""
            props = {"hs_timestamp": f"{due}T09:00:00Z" if due else ts, "hs_task_subject": payload.get("subject", ""),
                     "hs_task_body": payload.get("body", ""), "hs_task_status": "NOT_STARTED"}
            obj = "tasks"
        else:
            t = payload.get("type")
            if t == "call":
                obj, props = "calls", {"hs_timestamp": ts, "hs_call_title": payload.get("subject", ""),
                                       "hs_call_body": payload.get("body", ""), "hs_call_status": "COMPLETED"}
            elif t == "meeting":
                obj, props = "meetings", {"hs_timestamp": ts, "hs_meeting_title": payload.get("subject", ""),
                                          "hs_meeting_body": payload.get("body", ""), "hs_meeting_start_time": ts,
                                          "hs_meeting_end_time": ts, "hs_meeting_outcome": "COMPLETED"}
            else:   # 备注；邮件也记成备注（记一封「已发邮件」要带收发件人等字段·不在对话里编）
                head = "【邮件】" if t == "email" else ""
                body = f"{head}{payload.get('subject', '')}\n{payload.get('body', '')}".strip()
                obj, props = "notes", {"hs_timestamp": ts, "hs_note_body": body}
        st, b, h = await _req("POST", f"{self.API}/crm/v3/objects/{obj}", token=c.token,
                              json_body={"properties": props, "associations": self._assocs(obj, refs)})
        _check(st, b, h)
        return cm.ext_id(_d(b).get("id"))

    async def probe(self, c: Conn) -> bool:
        st, b, h = await _req("GET", f"{self.API}/crm/v3/objects/companies", token=c.token, params={"limit": 1})
        _check(st, b, h)
        return True


# ══════════════════════════════════════════════════════════════════════════════
# Salesforce（REST API·SOQL·OAuth 2.0 Web Server Flow·instance_url 按授权返回）查询 / 翻页：…/dome_sobject_create.htm ·
#   …/dome_update_fields.htm对象字段：Account / Contact / Opportunity / Task / Event限额：每个组织每 24 小时的 API 次数
#   有上限，响应头 Sforce-Limit-Info 回「api-usage=已用/上限」用到九成就停这一轮同步（客户自己的系统也要用这份额度）。
#   API 版本默认 v62.0，可配 SALESFORCE_API_VERSION（待核实最新版）。
# ══════════════════════════════════════════════════════════════════════════════
class Salesforce(Adapter):
    key = "salesforce"
    writes = frozenset({"log_activity", "create_task", "update_deal"})
    SOQL = {
        "company": ("Account", "Id, Name, Website, Industry, BillingCity, BillingCountry, OwnerId, LastModifiedDate", ""),
        "contact": ("Contact", "Id, FirstName, LastName, Email, Phone, MobilePhone, Title, AccountId, LastModifiedDate",
                    ""),
        "deal": ("Opportunity", "Id, Name, StageName, Amount, CloseDate, IsClosed, IsWon, AccountId, OwnerId, "
                 "LastModifiedDate", ""),
        "task": ("Task", "Id, Subject, Description, ActivityDate, IsClosed, WhoId, WhatId, AccountId, LastModifiedDate",
                 "IsClosed = false"),
        "activity_t": ("Task", "Id, Subject, Description, ActivityDate, TaskSubtype, WhoId, WhatId, AccountId, "
                       "LastModifiedDate", "IsClosed = true"),
        "activity_e": ("Event", "Id, Subject, Description, StartDateTime, WhoId, WhatId, AccountId, LastModifiedDate",
                       ""),
    }
    _ID = re.compile(r"^[A-Za-z0-9]{15,18}$")
    USAGE_STOP = 0.9

    @staticmethod
    def version() -> str:
        import os
        v = (os.getenv("SALESFORCE_API_VERSION") or "v62.0").strip()
        return v if re.fullmatch(r"v\d{2,3}\.\d", v) else "v62.0"

    def _base(self, c: Conn) -> str:
        return f"{c.api_base.rstrip('/')}/services/data/{self.version()}"

    def _usage(self, h: dict[str, str]) -> None:
        m = re.search(r"api-usage=(\d+)/(\d+)", h.get("sforce-limit-info", ""))
        if m and int(m.group(2)) > 0 and int(m.group(1)) / int(m.group(2)) >= self.USAGE_STOP:
            raise CrmError("rate", 429, "api_usage_high", retry_after=3600)

    async def _query(self, c: Conn, key: str, since: float | None, cursor: str | None, extra: list[str] | None = None
                     ) -> tuple[list[dict[str, Any]], str | None]:
        if cursor:
            if not cursor.startswith("/services/data/"):
                raise CrmError("bad", code="cursor")
            st, b, h = await _req("GET", f"{c.api_base.rstrip('/')}{cursor}", token=c.token)
        else:
            obj, cols, cond = self.SOQL[key]
            ext = [f for f in (extra or []) if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,80}__c", f)]
            if ext:
                cols = ", ".join([cols, *ext])
            where = [w for w in (cond, f"LastModifiedDate > {cm.iso_utc(since)}" if since else "") if w]
            q = f"SELECT {cols} FROM {obj}" + (f" WHERE {' AND '.join(where)}" if where else "") + \
                " ORDER BY LastModifiedDate ASC LIMIT 2000"
            st, b, h = await _req("GET", f"{self._base(c)}/query", token=c.token, params={"q": q})
        _check(st, b, h)
        self._usage(h)
        nxt = str(_d(b).get("nextRecordsUrl") or "") or None
        return [x for x in (_d(b).get("records") or []) if isinstance(x, dict)], nxt

    def _refs(self, x: dict[str, Any]) -> dict[str, str]:
        what = cm.ext_id(x.get("WhatId"))
        return {"company_id": cm.ext_id(x.get("AccountId")) or (what if what.startswith("001") else ""),
                "contact_id": cm.ext_id(x.get("WhoId")) if str(x.get("WhoId") or "").startswith("003") else "",
                "deal_id": what if what.startswith("006") else ""}

    def _norm(self, key: str, x: dict[str, Any]) -> dict[str, Any] | None:
        upd = x.get("LastModifiedDate")
        if key == "company":
            return cm.company(x.get("Id"), x.get("Name"), domain=x.get("Website"), industry=x.get("Industry"),
                              city=x.get("BillingCity"), country=x.get("BillingCountry"), updated_at=upd,
                              **_owner_kw(x.get("OwnerId")))
        if key == "contact":
            name = " ".join(v for v in (x.get("FirstName"), x.get("LastName")) if v)
            return cm.contact(x.get("Id"), name, title=x.get("Title"), email=x.get("Email"),
                              phone=x.get("MobilePhone") or x.get("Phone"), company_id=x.get("AccountId"),
                              updated_at=upd)
        if key == "deal":
            st = cm.stage_state(x.get("StageName"), won=x.get("IsWon"), closed=x.get("IsClosed"))
            return cm.deal(x.get("Id"), x.get("Name"), stage=x.get("StageName"), state=st, amount=x.get("Amount"),
                           close_date=x.get("CloseDate"), company_id=x.get("AccountId"), updated_at=upd,
                           **_owner_kw(x.get("OwnerId")))
        if key == "task":
            return cm.task(x.get("Id"), x.get("Subject"), body=x.get("Description"), due=x.get("ActivityDate"),
                           done=False, updated_at=upd, **self._refs(x))
        if key == "activity_t":
            sub = str(x.get("TaskSubtype") or "")
            t = "call" if sub == "Call" else "email" if sub in ("Email", "ListEmail") else "note"
            return cm.activity(x.get("Id"), t, x.get("Subject"), body=x.get("Description"),
                               at=x.get("ActivityDate") or upd, updated_at=upd, **self._refs(x))
        return cm.activity(x.get("Id"), "meeting", x.get("Subject"), body=x.get("Description"),
                           at=x.get("StartDateTime"), updated_at=upd, **self._refs(x))

    async def fetch(self, c: Conn, kind: str, since: float | None, cursor: str | None
                    ) -> tuple[list[dict[str, Any]], str | None]:
        if kind != "activity":
            cf = self._cf(c, kind)
            rows, nxt = await self._query(c, kind, since, cursor, cf)
            return _keep([cm.with_custom(self._norm(kind, x), x, cf) for x in rows]), nxt
        phase, _, rest = str(cursor or "T|").partition("|")       # 先翻已完成的 Task（通话 / 邮件 / 备注）再翻 Event（会议）
        key = "activity_e" if phase == "E" else "activity_t"
        rows, nxt = await self._query(c, key, since, rest or None)
        out = _keep([self._norm(key, x) for x in rows])
        if nxt:
            return out, f"{phase}|{nxt}"
        return out, ("E|" if phase != "E" else None)

    async def custom_fields(self, c: Conn, kind: str) -> list[str]:
        """GET /sobjects/{对象}/describe：custom=true 的字段（名字以 __c 结尾·官方）。地址 / 坐标这类复合字段不取。"""
        obj = {"company": "Account", "contact": "Contact", "deal": "Opportunity"}.get(kind)
        if not obj:
            return []
        st, b, h = await _req("GET", f"{self._base(c)}/sobjects/{obj}/describe", token=c.token)
        _check(st, b, h)
        out = [str(f.get("name")) for f in _d(b).get("fields") or []
               if isinstance(f, dict) and f.get("custom") is True and f.get("type") not in ("address", "location")
               and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,80}__c", str(f.get("name") or ""))]
        return out[:cm.CUSTOM_MAX]

    def _who_what(self, refs: dict[str, Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        ct, dl, co = (cm.ext_id(refs.get(k)) for k in ("contact", "deal", "company"))
        if ct and self._ID.match(ct):
            out["WhoId"] = ct
        what = dl or co
        if what and self._ID.match(what):
            out["WhatId"] = what
        return out

    async def write(self, c: Conn, action: str, payload: dict[str, Any]) -> str:
        base = self._base(c)
        refs = dict(payload.get("refs") or {})
        if action == "update_deal":
            did = cm.ext_id(payload.get("deal_id"))
            body: dict[str, Any] = {}
            if payload.get("stage"):
                body["StageName"] = str(payload["stage"])
            if payload.get("amount") is not None:
                body["Amount"] = float(str(payload["amount"]))   # Salesforce 金额字段收数字（Double·官方）
            if payload.get("close_date"):
                body["CloseDate"] = str(payload["close_date"])
            if not did or not self._ID.match(did) or not body:
                raise CrmError("bad", code="empty")
            st, b, h = await _req("PATCH", f"{base}/sobjects/Opportunity/{did}", token=c.token, json_body=body)
            _check(st, b, h)
            return did
        if action == "create_task":
            body = {"Subject": cm.clip(payload.get("subject"), 255), "Description": payload.get("body", ""),
                    "Status": "Not Started", "TaskSubtype": "Task", **self._who_what(refs)}
            if payload.get("due"):
                body["ActivityDate"] = payload["due"]
            obj = "Task"
        elif payload.get("type") == "meeting":
            start = cm.iso_utc(float(payload.get("at") or time.time()))
            body = {"Subject": cm.clip(payload.get("subject"), 255), "Description": payload.get("body", ""),
                    "StartDateTime": start, "DurationInMinutes": 30, **self._who_what(refs)}
            obj = "Event"
        else:
            t = payload.get("type")
            body = {"Subject": cm.clip(payload.get("subject"), 255), "Description": payload.get("body", ""),
                    "Status": "Completed", "TaskSubtype": "Call" if t == "call" else "Email" if t == "email" else "Task",
                    "ActivityDate": cm.date_str(payload.get("at") or time.time()), **self._who_what(refs)}
            obj = "Task"
        st, b, h = await _req("POST", f"{base}/sobjects/{obj}", token=c.token, json_body=body)
        _check(st, b, h)
        return cm.ext_id(_d(b).get("id"))

    async def probe(self, c: Conn) -> bool:
        st, b, h = await _req("GET", f"{self._base(c)}/query", token=c.token, params={"q": "SELECT Id FROM Account LIMIT 1"})
        _check(st, b, h)
        return True


# ══════════════════════════════════════════════════════════════════════════════
# Zoho CRM（REST API v8·OAuth 2.0·多数据中心：授权回调带 location / accounts-server，令牌响应带 api_domain）授权：…
#   /v8/insert-records.html · …/v8/update-records.html；备注：…/v8/create-notes.html（Parent_Id 的写法待核实）限额：按
#   组织版本与授权数每 24 小时有 API 积分上限
# ══════════════════════════════════════════════════════════════════════════════
class Zoho(Adapter):
    key = "zoho"
    writes = frozenset({"log_activity", "create_task", "update_deal"})
    MOD = {"company": ("Accounts", "Account_Name,Website,Industry,Billing_City,Billing_Country,Owner,Modified_Time"),
           "contact": ("Contacts", "First_Name,Last_Name,Email,Phone,Mobile,Title,Account_Name,Modified_Time"),
           "deal": ("Deals", "Deal_Name,Stage,Amount,Closing_Date,Account_Name,Contact_Name,Owner,Currency,Modified_Time"),
           "task": ("Tasks", "Subject,Description,Due_Date,Status,What_Id,Who_Id,Modified_Time")}
    ACT = (("Notes", "Note_Title,Note_Content,Parent_Id,Modified_Time"),
           ("Calls", "Subject,Description,Call_Start_Time,What_Id,Who_Id,Modified_Time"),
           ("Events", "Event_Title,Description,Start_DateTime,What_Id,Who_Id,Modified_Time"))
    _REF = {"Accounts": "company", "Contacts": "contact", "Deals": "deal"}
    _MODOF = {"company": "Accounts", "contact": "Contacts", "deal": "Deals"}

    def _base(self, c: Conn) -> str:
        return f"{c.api_base.rstrip('/')}/crm/v8"

    async def _get(self, c: Conn, module: str, fields_: str, since: float | None, token: str | None
                   ) -> tuple[list[dict[str, Any]], str | None]:
        params: dict[str, Any] = {"fields": fields_, "per_page": 200}
        if token:
            params["page_token"] = token
        hdrs = {"If-Modified-Since": cm.iso_utc(since).replace("Z", "+00:00")} if since else {}
        st, b, h = await _req("GET", f"{self._base(c)}/{module}", token=c.token, params=params, headers=hdrs,
                              bearer="Zoho-oauthtoken")
        if st in (204, 304):
            return [], None
        _check(st, b, h)
        info = _d(_d(b).get("info"))
        nxt = str(info.get("next_page_token") or "") if info.get("more_records") else ""
        return [x for x in (_d(b).get("data") or []) if isinstance(x, dict)], nxt or None

    def _what(self, x: dict[str, Any]) -> dict[str, str]:
        out = {"company_id": "", "contact_id": "", "deal_id": ""}
        what, mod = x.get("What_Id"), str(x.get("$se_module") or "")
        par = _d(x.get("Parent_Id"))
        if par:
            what, mod = par, str(_d(par.get("module")).get("api_name") or mod)
        k = self._REF.get(mod)
        if k:
            out[f"{k}_id"] = _lookup_id(what)
        if x.get("Who_Id") and not out["contact_id"]:
            out["contact_id"] = _lookup_id(x.get("Who_Id"))
        return out

    def _norm(self, module: str, x: dict[str, Any]) -> dict[str, Any] | None:
        upd = x.get("Modified_Time")
        if module == "Accounts":
            return cm.company(x.get("id"), x.get("Account_Name"), domain=x.get("Website"), industry=x.get("Industry"),
                              city=x.get("Billing_City"), country=x.get("Billing_Country"), updated_at=upd,
                              **_owner_kw(_d(x.get("Owner"))))
        if module == "Contacts":
            name = " ".join(v for v in (x.get("First_Name"), x.get("Last_Name")) if v)
            return cm.contact(x.get("id"), name, title=x.get("Title"), email=x.get("Email"),
                              phone=x.get("Mobile") or x.get("Phone"), company_id=_lookup_id(x.get("Account_Name")),
                              updated_at=upd)
        if module == "Deals":
            return cm.deal(x.get("id"), x.get("Deal_Name"), stage=x.get("Stage"), amount=x.get("Amount"),
                           currency=x.get("Currency"), close_date=x.get("Closing_Date"),
                           company_id=_lookup_id(x.get("Account_Name")),
                           contact_id=_lookup_id(x.get("Contact_Name")), updated_at=upd, **_owner_kw(_d(x.get("Owner"))))
        refs = self._what(x)
        if module == "Tasks":
            return cm.task(x.get("id"), x.get("Subject"), body=x.get("Description"), due=x.get("Due_Date"),
                           done=str(x.get("Status") or "").lower() == "completed", updated_at=upd, **refs)
        if module == "Notes":
            return cm.activity(x.get("id"), "note", x.get("Note_Title") or cm.clip(x.get("Note_Content"), 60),
                               body=x.get("Note_Content"), at=upd, updated_at=upd, **refs)
        if module == "Calls":
            return cm.activity(x.get("id"), "call", x.get("Subject"), body=x.get("Description"),
                               at=x.get("Call_Start_Time"), updated_at=upd, **refs)
        return cm.activity(x.get("id"), "meeting", x.get("Event_Title"), body=x.get("Description"),
                           at=x.get("Start_DateTime"), updated_at=upd, **refs)

    async def fetch(self, c: Conn, kind: str, since: float | None, cursor: str | None
                    ) -> tuple[list[dict[str, Any]], str | None]:
        if kind in self.MOD:
            mod, f = self.MOD[kind]
            cf = [n for n in self._cf(c, kind) if _SAFE_FIELD.match(n)]
            rows, nxt = await self._get(c, mod, ",".join([f, *cf]), since, cursor)
            return _keep([cm.with_custom(self._norm(mod, x), x, cf) for x in rows]), nxt
        i, _, tok = str(cursor or "0:").partition(":")
        idx = int(i) if i.isdigit() and int(i) < len(self.ACT) else 0
        mod, f = self.ACT[idx]
        rows, nxt = await self._get(c, mod, f, since, tok or None)
        out = _keep([self._norm(mod, x) for x in rows])
        if nxt:
            return out, f"{idx}:{nxt}"
        return out, (f"{idx + 1}:" if idx + 1 < len(self.ACT) else None)

    async def custom_fields(self, c: Conn, kind: str) -> list[str]:
        """GET /crm/v8/settings/fields?module=…：custom_field=true 的字段 api_name（官方 Fields Metadata API）。"""
        if kind not in ("company", "contact", "deal"):
            return []
        st, b, h = await _req("GET", f"{self._base(c)}/settings/fields", token=c.token, params={"module": self.MOD[kind][0]},
                              bearer="Zoho-oauthtoken")
        _check(st, b, h)
        out = [str(f.get("api_name")) for f in _d(b).get("fields") or []
               if isinstance(f, dict) and f.get("custom_field") is True and _SAFE_FIELD.match(str(f.get("api_name") or ""))]
        return out[:cm.CUSTOM_MAX]

    def _parent(self, refs: dict[str, Any]) -> tuple[str, str]:
        for k in ("deal", "contact", "company"):
            v = cm.ext_id(refs.get(k))
            if v:
                return self._MODOF[k], v
        return "", ""

    async def _post(self, c: Conn, method: str, path: str, rec: dict[str, Any]) -> str:
        st, b, h = await _req(method, f"{self._base(c)}/{path}", token=c.token, json_body={"data": [rec]},
                              bearer="Zoho-oauthtoken")
        _check(st, b, h)
        row = _d((_d(b).get("data") or [{}])[0])
        if str(row.get("code") or "").upper() != "SUCCESS":
            raise CrmError("bad", st, str(row.get("code") or "not_success"))
        return cm.ext_id(_d(row.get("details")).get("id"))

    async def write(self, c: Conn, action: str, payload: dict[str, Any]) -> str:
        refs = dict(payload.get("refs") or {})
        if action == "update_deal":
            did = cm.ext_id(payload.get("deal_id"))
            rec: dict[str, Any] = {}
            if payload.get("stage"):
                rec["Stage"] = str(payload["stage"])
            if payload.get("amount") is not None:
                rec["Amount"] = float(str(payload["amount"]))
            if payload.get("close_date"):
                rec["Closing_Date"] = str(payload["close_date"])
            if not did or not rec:
                raise CrmError("bad", code="empty")
            return await self._post(c, "PUT", f"Deals/{did}", rec) or did
        mod, pid = self._parent(refs)
        if action == "create_task":
            rec = {"Subject": payload.get("subject", ""), "Description": payload.get("body", ""), "Status": "Not Started"}
            if payload.get("due"):
                rec["Due_Date"] = payload["due"]
            if pid:
                rec.update({"What_Id": {"id": pid}, "$se_module": mod})
            return await self._post(c, "POST", "Tasks", rec)
        t = payload.get("type")
        at = cm.iso_utc(float(payload.get("at") or time.time())).replace("Z", "+00:00")
        if t == "call":
            rec = {"Subject": payload.get("subject", ""), "Description": payload.get("body", ""), "Call_Type": "Outbound",
                   "Call_Start_Time": at, "Call_Duration": "00:00"}
            if pid:
                rec.update({"What_Id": {"id": pid}, "$se_module": mod})
            return await self._post(c, "POST", "Calls", rec)
        if t == "meeting":
            rec = {"Event_Title": payload.get("subject", ""), "Description": payload.get("body", ""),
                   "Start_DateTime": at, "End_DateTime": at}
            if pid:
                rec.update({"What_Id": {"id": pid}, "$se_module": mod})
            return await self._post(c, "POST", "Events", rec)
        if not pid:
            raise CrmError("bad", code="note_needs_parent")      # Zoho 的备注必须挂在某条记录上（官方）
        head = "【邮件】" if t == "email" else ""
        rec = {"Note_Title": f"{head}{payload.get('subject', '')}"[:120], "Note_Content": payload.get("body", ""),
               "Parent_Id": {"module": {"api_name": mod}, "id": pid}}
        return await self._post(c, "POST", "Notes", rec)

    async def probe(self, c: Conn) -> bool:
        st, b, h = await _req("GET", f"{self._base(c)}/org", token=c.token, bearer="Zoho-oauthtoken")
        _check(st, b, h)
        return True


# ══════════════════════════════════════════════════════════════════════════════
# Pipedrive（REST API v1·OAuth 2.0·令牌响应带 api_domain = 公司自己的域名）授权：GET /v1/recents?
#   since_timestamp=YYYY-MM-DD HH:MM:SS&items=…限流：按公司套餐的每日令牌额度 + 2 秒窗口突发上限，超了回 429注：
#   Pipedrive 在推 v2 接口，v1 部分端点的停用时间表待核实。
# ══════════════════════════════════════════════════════════════════════════════
class Pipedrive(Adapter):
    key = "pipedrive"
    writes = frozenset({"log_activity", "create_task", "update_deal"})
    EP = {"company": "organizations", "contact": "persons", "deal": "deals"}
    ITEM = {"company": "organization", "contact": "person", "deal": "deal"}

    def _base(self, c: Conn) -> str:
        return f"{c.api_base.rstrip('/')}/api/v1"

    async def _page(self, c: Conn, path: str, params: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
        st, b, h = await _req("GET", f"{self._base(c)}/{path}", token=c.token, params={"limit": 100, **params})
        _check(st, b, h)
        if _d(b).get("success") is False:
            raise CrmError("bad", st, str(_d(b).get("error") or ""))
        pg = _d(_d(_d(b).get("additional_data")).get("pagination"))
        nxt = str(pg.get("next_start")) if pg.get("more_items_in_collection") and pg.get("next_start") is not None \
            else None
        return [x for x in (_d(b).get("data") or []) if isinstance(x, dict)], nxt

    @staticmethod
    def _hex_keys(x: dict[str, Any]) -> list[str]:
        """Pipedrive 的自定义字段在返回里是 40 位十六进制的字段键（官方「custom fields」说明）。"""
        return [k for k in x if _HEX40.match(str(k))]

    @staticmethod
    def _since(since: float) -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(since))

    def _norm(self, item: str, x: dict[str, Any], stage_map: dict[str, str]) -> dict[str, Any] | None:
        upd = x.get("update_time")
        upd = f"{upd}Z".replace(" ", "T") if isinstance(upd, str) and " " in upd else upd   # 官方：UTC「YYYY-MM-DD HH:MM:SS」
        if item == "organization":
            return cm.company(x.get("id"), x.get("name"), city=x.get("address_locality"),
                              country=x.get("address_country"), updated_at=upd, **_owner_kw(x.get("owner_id")))
        if item == "person":
            def first(v: Any) -> str:
                lst = v if isinstance(v, list) else []
                pri = [i for i in lst if isinstance(i, dict) and i.get("primary")] or lst
                return str(_d(pri[0]).get("value") or "") if pri else ""
            return cm.contact(x.get("id"), x.get("name"), title=x.get("job_title"), email=first(x.get("email")),
                              phone=first(x.get("phone")), company_id=_lookup_id(x.get("org_id")), updated_at=upd)
        if item == "deal":
            sid = str(x.get("stage_id") or "")
            st = {"won": "won", "lost": "lost"}.get(str(x.get("status") or ""), "open")
            return cm.deal(x.get("id"), x.get("title"), stage=stage_map.get(sid, sid), stage_id=sid, state=st,
                           amount=x.get("value"), currency=x.get("currency"), close_date=x.get("expected_close_date"),
                           company_id=_lookup_id(x.get("org_id")),
                           contact_id=_lookup_id(x.get("person_id")), updated_at=upd, **_owner_kw(x.get("user_id")))
        refs = {"company_id": _lookup_id(x.get("org_id")), "contact_id": _lookup_id(x.get("person_id")),
                "deal_id": _lookup_id(x.get("deal_id"))}
        if item == "note":
            body = cm.strip_html(x.get("content"))
            return cm.activity(f"note-{x.get('id')}", "note", cm.clip(body, 60), body=body, at=x.get("add_time"),
                               updated_at=upd, **refs)
        t = str(x.get("type") or "")
        if not x.get("done"):
            return cm.task(x.get("id"), x.get("subject"), body=cm.strip_html(x.get("note")), due=x.get("due_date"),
                           updated_at=upd, company_id=refs["company_id"], contact_id=refs["contact_id"],
                           deal_id=refs["deal_id"])
        at = f"{x.get('due_date')}T{x.get('due_time') or '00:00'}:00Z" if x.get("due_date") else x.get("marked_as_done_time")
        return cm.activity(x.get("id"), t if t in ("call", "meeting", "email") else "note", x.get("subject"),
                           body=cm.strip_html(x.get("note")), at=at, updated_at=upd, **refs)

    async def fetch(self, c: Conn, kind: str, since: float | None, cursor: str | None
                    ) -> tuple[list[dict[str, Any]], str | None]:
        stage_map = dict(c.extra.get("stage_map") or {})
        if since is not None:     # 增量：一次 recents 拿某类改过的
            phase, _, start = str(cursor or "").partition(":")
            items = {"company": ["organization"], "contact": ["person"], "deal": ["deal"],
                     "activity": ["activity", "note"], "task": ["activity"]}[kind]
            idx = int(phase) if phase.isdigit() and int(phase) < len(items) else 0
            rows, nxt = await self._page(c, "recents", {"since_timestamp": self._since(since), "items": items[idx],
                                                         **({"start": start} if start else {})})
            out: list[dict[str, Any] | None] = []
            for r in rows:
                data = _d(r.get("data"))
                if not data:
                    continue
                it = str(r.get("item") or items[idx])
                if it == "activity" and (kind == "task") != (not data.get("done")):
                    continue
                rec = self._norm(it, data, stage_map)
                out.append(cm.with_custom(rec, data, self._hex_keys(data)) if it in self.ITEM.values() else rec)
            if nxt:
                return _keep(out), f"{idx}:{nxt}"
            return _keep(out), (f"{idx + 1}:" if idx + 1 < len(items) else None)
        if kind in self.EP:
            rows, nxt = await self._page(c, self.EP[kind], {"start": cursor or 0})
            return _keep([cm.with_custom(self._norm(self.ITEM[kind], x, stage_map), x, self._hex_keys(x))
                          for x in rows]), nxt
        if kind == "task":
            rows, nxt = await self._page(c, "activities", {"start": cursor or 0, "done": 0, "user_id": 0})
            return _keep([self._norm("activity", x, stage_map) for x in rows]), nxt
        phase, _, start = str(cursor or "A:").partition(":")
        if phase == "N":
            rows, nxt = await self._page(c, "notes", {"start": start or 0})
            out2 = _keep([self._norm("note", x, stage_map) for x in rows])
            return out2, (f"N:{nxt}" if nxt else None)
        rows, nxt = await self._page(c, "activities", {"start": start or 0, "done": 1, "user_id": 0})
        out3 = _keep([self._norm("activity", x, stage_map) for x in rows])
        return out3, (f"A:{nxt}" if nxt else "N:")

    async def stages(self, c: Conn) -> dict[str, str]:
        rows, _ = await self._page(c, "stages", {})
        return {str(x["id"]): cm.clip(x.get("name"), 120) for x in rows if x.get("id") is not None}

    @staticmethod
    def _ids(refs: dict[str, Any]) -> dict[str, int]:
        out: dict[str, int] = {}
        for k, f in (("deal", "deal_id"), ("contact", "person_id"), ("company", "org_id")):
            v = cm.ext_id(refs.get(k))
            if v.isdigit():
                out[f] = int(v)
        return out

    async def _send(self, c: Conn, method: str, path: str, body: dict[str, Any]) -> str:
        st, b, h = await _req(method, f"{self._base(c)}/{path}", token=c.token, json_body=body)
        _check(st, b, h)
        if _d(b).get("success") is False:
            raise CrmError("bad", st, str(_d(b).get("error") or ""))
        return cm.ext_id(_d(_d(b).get("data")).get("id"))

    async def write(self, c: Conn, action: str, payload: dict[str, Any]) -> str:
        refs = self._ids(dict(payload.get("refs") or {}))
        if action == "update_deal":
            did = cm.ext_id(payload.get("deal_id"))
            body: dict[str, Any] = {}
            if str(payload.get("stage_value") or "").isdigit():
                body["stage_id"] = int(payload["stage_value"])
            if payload.get("amount") is not None:
                body["value"] = float(str(payload["amount"]))
            if payload.get("close_date"):
                body["expected_close_date"] = str(payload["close_date"])
            if not did.isdigit() or not body:
                raise CrmError("bad", code="empty")
            return await self._send(c, "PUT", f"deals/{did}", body) or did
        if action == "create_task":
            body = {"subject": payload.get("subject", ""), "type": "task", "done": 0, "note": payload.get("body", ""),
                    **refs}
            if payload.get("due"):
                body["due_date"] = payload["due"]
            return await self._send(c, "POST", "activities", body)
        t = payload.get("type")
        if t in ("call", "meeting", "email"):
            body = {"subject": payload.get("subject", ""), "type": t, "done": 1, "note": payload.get("body", ""),
                    "due_date": cm.date_str(payload.get("at") or time.time()), **refs}
            return await self._send(c, "POST", "activities", body)
        if not refs:
            raise CrmError("bad", code="note_needs_parent")      # Pipedrive 的备注必须挂在商机 / 人员 / 组织上（官方）
        content = f"{payload.get('subject', '')}\n{payload.get('body', '')}".strip()
        return await self._send(c, "POST", "notes", {"content": content, **refs})

    async def probe(self, c: Conn) -> bool:
        st, b, h = await _req("GET", f"{self._base(c)}/users/me", token=c.token)
        _check(st, b, h)
        return True


# ══════════════════════════════════════════════════════════════════════════════
# Microsoft Dynamics 365 Sales（Dataverse Web API v9.2·Microsoft 身份平台 OAuth 2.0·环境地址由老板连接时填）
#   查询：https://learn.microsoft.com/power-apps/developer/data-platform/webapi/query-data-web-api
#     （$select / $filter=modifiedon gt … / Prefer: odata.maxpagesize / @odata.nextLink 翻页·查关联类型要
#      Prefer: odata.include-annotations="Microsoft.Dynamics.CRM.lookuplogicalname"）
#   建 / 改：…/webapi/create-entity-web-api · …/webapi/update-delete-entities-using-web-api
#     （建成功回 204 + OData-EntityId 头；关联用「导航属性@odata.bind」·regardingobjectid_*_{活动} 的名字待核实）
#   实体：account / contact / opportunity / phonecall / appointment / annotation（备注）/ task
#   限流：服务保护限制（每用户 5 分钟窗口的请求数 / 执行时间 / 并发），超了回 429 + Retry-After
#     （https://learn.microsoft.com/power-apps/developer/data-platform/api-limits）
#   阶段：商机阶段由业务流程（BPF）控制，直接改 stepname 不会推进流程 → 对话里不改阶段（只改金额 / 预计成交日）。
# ══════════════════════════════════════════════════════════════════════════════
class Dynamics(Adapter):
    key = "dynamics"
    writes = frozenset({"log_activity", "create_task", "update_deal"})
    deal_stage_writable = False
    SET = {"company": ("accounts", "accountid,name,websiteurl,address1_city,address1_country,modifiedon"),
           "contact": ("contacts", "contactid,fullname,emailaddress1,telephone1,mobilephone,jobtitle,"
                       "_parentcustomerid_value,modifiedon"),
           "deal": ("opportunities", "opportunityid,name,estimatedvalue,estimatedclosedate,stepname,statecode,"
                    "_parentaccountid_value,_parentcontactid_value,modifiedon"),
           "task": ("tasks", "activityid,subject,description,scheduledend,statecode,_regardingobjectid_value,modifiedon")}
    ACT = (("phonecalls", "activityid,subject,description,actualend,scheduledend,_regardingobjectid_value,modifiedon"),
           ("appointments", "activityid,subject,description,scheduledstart,_regardingobjectid_value,modifiedon"),
           ("annotations", "annotationid,subject,notetext,_objectid_value,modifiedon"))
    _GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
    _ANN = "@Microsoft.Dynamics.CRM.lookuplogicalname"
    _LOGICAL = {"account": "company", "contact": "contact", "opportunity": "deal"}
    _SETOF = {"company": "accounts", "contact": "contacts", "deal": "opportunities"}
    _ENT = {"company": "account", "contact": "contact", "deal": "opportunity"}

    def _base(self, c: Conn) -> str:
        return f"{c.api_base.rstrip('/')}/api/data/v9.2"

    async def _get(self, c: Conn, es: str, sel: str, since: float | None, cursor: str | None
                   ) -> tuple[list[dict[str, Any]], str | None]:
        hdrs = {"Prefer": 'odata.maxpagesize=100,odata.include-annotations="Microsoft.Dynamics.CRM.lookuplogicalname"',
                "Accept": "application/json", "OData-MaxVersion": "4.0", "OData-Version": "4.0"}
        if cursor:
            if not _same_origin(cursor, c.api_base):
                raise CrmError("bad", code="cursor")
            st, b, h = await _req("GET", cursor, token=c.token, headers=hdrs)
        else:
            params: dict[str, Any] = {"$select": sel, "$orderby": "modifiedon asc"}
            if since:
                params["$filter"] = f"modifiedon gt {cm.iso_utc(since)}"
            st, b, h = await _req("GET", f"{self._base(c)}/{es}", token=c.token, params=params, headers=hdrs)
        _check(st, b, h)
        return [x for x in (_d(b).get("value") or []) if isinstance(x, dict)], \
            (str(_d(b).get("@odata.nextLink") or "") or None)

    def _regard(self, x: dict[str, Any], field_: str) -> dict[str, str]:
        out = {"company_id": "", "contact_id": "", "deal_id": ""}
        k = self._LOGICAL.get(str(x.get(f"{field_}{self._ANN}") or ""))
        if k:
            out[f"{k}_id"] = cm.ext_id(x.get(field_))
        return out

    def _norm(self, es: str, x: dict[str, Any]) -> dict[str, Any] | None:
        upd = x.get("modifiedon")
        if es == "accounts":
            return cm.company(x.get("accountid"), x.get("name"), domain=x.get("websiteurl"),
                              city=x.get("address1_city"), country=x.get("address1_country"), updated_at=upd)
        if es == "contacts":
            pc = x.get("_parentcustomerid_value")
            co = pc if str(x.get(f"_parentcustomerid_value{self._ANN}") or "account") == "account" else ""
            return cm.contact(x.get("contactid"), x.get("fullname"), title=x.get("jobtitle"),
                              email=x.get("emailaddress1"), phone=x.get("mobilephone") or x.get("telephone1"),
                              company_id=co, updated_at=upd)
        if es == "opportunities":
            sc = x.get("statecode")
            st = {0: "open", 1: "won", 2: "lost"}.get(sc if isinstance(sc, int) else -1, "unknown")
            return cm.deal(x.get("opportunityid"), x.get("name"), stage=x.get("stepname"), state=st,
                           amount=x.get("estimatedvalue"), close_date=x.get("estimatedclosedate"),
                           company_id=x.get("_parentaccountid_value"), contact_id=x.get("_parentcontactid_value"),
                           updated_at=upd)
        if es == "tasks":
            return cm.task(x.get("activityid"), x.get("subject"), body=x.get("description"), due=x.get("scheduledend"),
                           done=x.get("statecode") == 1, updated_at=upd, **self._regard(x, "_regardingobjectid_value"))
        if es == "annotations":
            return cm.activity(x.get("annotationid"), "note", x.get("subject") or cm.clip(x.get("notetext"), 60),
                               body=x.get("notetext"), at=upd, updated_at=upd, **self._regard(x, "_objectid_value"))
        if es == "phonecalls":
            return cm.activity(x.get("activityid"), "call", x.get("subject"), body=x.get("description"),
                               at=x.get("actualend") or x.get("scheduledend"), updated_at=upd,
                               **self._regard(x, "_regardingobjectid_value"))
        return cm.activity(x.get("activityid"), "meeting", x.get("subject"), body=x.get("description"),
                           at=x.get("scheduledstart"), updated_at=upd, **self._regard(x, "_regardingobjectid_value"))

    async def fetch(self, c: Conn, kind: str, since: float | None, cursor: str | None
                    ) -> tuple[list[dict[str, Any]], str | None]:
        if kind in self.SET:
            es, sel = self.SET[kind]
            cf = [n for n in self._cf(c, kind) if re.fullmatch(r"[a-z][a-z0-9]{0,15}_[a-z0-9_]{1,80}", n)]
            rows, nxt = await self._get(c, es, ",".join([sel, *cf]), since, cursor)
            return _keep([cm.with_custom(self._norm(es, x), x, cf) for x in rows]), nxt
        i, _, rest = str(cursor or "0|").partition("|")
        idx = int(i) if i.isdigit() and int(i) < len(self.ACT) else 0
        es, sel = self.ACT[idx]
        rows, nxt = await self._get(c, es, sel, since, rest or None)
        out = _keep([self._norm(es, x) for x in rows])
        if nxt:
            return out, f"{idx}|{nxt}"
        return out, (f"{idx + 1}|" if idx + 1 < len(self.ACT) else None)

    _SIMPLE = frozenset({"String", "Memo", "Integer", "BigInt", "Decimal", "Double", "Money", "DateTime", "Boolean",
                         "Picklist"})

    async def custom_fields(self, c: Conn, kind: str) -> list[str]:
        """元数据：EntityDefinitions(LogicalName='…')/Attributes?$filter=IsCustomAttribute eq true（官方 Web API 元数据查询）。
        只取简单类型（文字 / 数字 / 金额 / 日期 / 是否 / 选项）；查找类与派生列不取（$select 写法不同·待核实）。"""
        ent = self._ENT.get(kind)
        if not ent:
            return []
        st, b, h = await _req("GET", f"{self._base(c)}/EntityDefinitions(LogicalName='{ent}')/Attributes", token=c.token,
                              params={"$select": "LogicalName,AttributeType,AttributeOf",
                                      "$filter": "IsCustomAttribute eq true"})
        _check(st, b, h)
        out = [str(a.get("LogicalName")) for a in _d(b).get("value") or []
               if isinstance(a, dict) and a.get("AttributeType") in self._SIMPLE and not a.get("AttributeOf")
               and re.fullmatch(r"[a-z][a-z0-9]{0,15}_[a-z0-9_]{1,80}", str(a.get("LogicalName") or ""))]
        return out[:cm.CUSTOM_MAX]

    def _bind(self, refs: dict[str, Any], prop: str) -> dict[str, str]:
        for k in ("deal", "contact", "company"):
            v = cm.ext_id(refs.get(k))
            if v and self._GUID.match(v):
                return {prop.format(ent=self._ENT[k]) + "@odata.bind": f"/{self._SETOF[k]}({v})"}
        return {}

    async def _create(self, c: Conn, es: str, body: dict[str, Any]) -> str:
        st, b, h = await _req("POST", f"{self._base(c)}/{es}", token=c.token, json_body=body,
                              headers={"OData-MaxVersion": "4.0", "OData-Version": "4.0"})
        _check(st, b, h)
        m = re.search(r"\(([0-9a-fA-F-]{36})\)\s*$", h.get("odata-entityid", ""))
        return m.group(1) if m else cm.ext_id(_d(b).get("activityid") or _d(b).get("annotationid"))

    async def write(self, c: Conn, action: str, payload: dict[str, Any]) -> str:
        refs = dict(payload.get("refs") or {})
        if action == "update_deal":
            if payload.get("stage"):
                raise CrmError("unsupported", code="stage_by_bpf")
            did = cm.ext_id(payload.get("deal_id"))
            body: dict[str, Any] = {}
            if payload.get("amount") is not None:
                body["estimatedvalue"] = float(str(payload["amount"]))
            if payload.get("close_date"):
                body["estimatedclosedate"] = str(payload["close_date"])
            if not self._GUID.match(did) or not body:
                raise CrmError("bad", code="empty")
            st, b, h = await _req("PATCH", f"{self._base(c)}/opportunities({did})", token=c.token, json_body=body,
                                  headers={"If-Match": "*"})
            _check(st, b, h)
            return did
        if action == "create_task":
            body = {"subject": payload.get("subject", ""), "description": payload.get("body", ""),
                    **self._bind(refs, "regardingobjectid_{ent}_task")}
            if payload.get("due"):
                body["scheduledend"] = f"{payload['due']}T09:00:00Z"
            return await self._create(c, "tasks", body)
        t = payload.get("type")
        at = cm.iso_utc(float(payload.get("at") or time.time()))
        if t == "call":
            return await self._create(c, "phonecalls", {"subject": payload.get("subject", ""),
                                                        "description": payload.get("body", ""), "actualend": at,
                                                        **self._bind(refs, "regardingobjectid_{ent}_phonecall")})
        if t == "meeting":
            return await self._create(c, "appointments", {"subject": payload.get("subject", ""),
                                                          "description": payload.get("body", ""),
                                                          "scheduledstart": at, "scheduledend": at,
                                                          **self._bind(refs, "regardingobjectid_{ent}_appointment")})
        head = "【邮件】" if t == "email" else ""
        return await self._create(c, "annotations", {"subject": f"{head}{payload.get('subject', '')}"[:500],
                                                     "notetext": payload.get("body", ""),
                                                     **self._bind(refs, "objectid_{ent}")})

    async def probe(self, c: Conn) -> bool:
        st, b, h = await _req("GET", f"{self._base(c)}/WhoAmI", token=c.token)
        _check(st, b, h)
        return True


# ══════════════════════════════════════════════════════════════════════════════
# 纷享销客（开放平台 OpenAPI·客户自建应用：appId / appSecret / permanentCode → corpAccessToken）
#   获取企业访问凭证：POST https://{云域名}/cgi/corpAccessToken/get/V2（appId·appSecret·permanentCode 三项必填·
#     回 corpAccessToken / corpId / expiresIn≤7200 秒）https://developer.fxiaoke.com/openapi_v2/start/example/old.html
#   业务接口公共参数写在请求体：corpAccessToken / corpId / currentOpenUserId（这个应用用来调接口的那个纷享账号）+ data
#   查询自定义 / 预置对象：POST /cgi/crm/v2/data/query（dataObjectApiName = AccountObj / ContactObj / NewOpportunityObj·
#     search_query_info 的过滤与排序写法、各对象字段名 **待用真账号核实**）
#   **只读**：写跟进记录的对象（ActiveRecordObj？）与必填字段待核实 → 不开回写。中央 CRM_ENABLE_FXIAOKE=1 之前一律「即将开放」。
# ══════════════════════════════════════════════════════════════════════════════
class Fxiaoke(Adapter):
    key = "fxiaoke"
    reads = ("company", "contact", "deal")
    OBJ = {"company": "AccountObj", "contact": "ContactObj", "deal": "NewOpportunityObj"}
    DEFAULT_BASE = "https://open.fxiaoke.com"

    async def token(self, sec: dict[str, str], api_base: str) -> tuple[str, str, int]:
        """→ (corpAccessToken, corpId, 有效秒数)。客户自己的应用密钥·直连纷享（不经中央）。"""
        st, b, h = await _req("POST", f"{api_base.rstrip('/')}/cgi/corpAccessToken/get/V2",
                              params={"thirdTraceId": f"lucia{int(time.time() * 1000)}"},
                              json_body={"appId": sec.get("app_id", ""), "appSecret": sec.get("app_secret", ""),
                                         "permanentCode": sec.get("permanent_code", "")})
        _check(st, b, h)
        d = _d(b)
        if int(d.get("errorCode") or 0) != 0 or not d.get("corpAccessToken"):
            raise CrmError("auth", st, str(d.get("errorCode") or "no_token"))
        try:
            exp = max(60, min(int(d.get("expiresIn") or 7200), 7200))
        except (TypeError, ValueError):
            exp = 7200
        return str(d["corpAccessToken"]), str(d.get("corpId") or ""), exp

    async def fetch(self, c: Conn, kind: str, since: float | None, cursor: str | None
                    ) -> tuple[list[dict[str, Any]], str | None]:
        if kind not in self.OBJ:
            return [], None
        off = int(str(cursor)) if str(cursor or "").isdigit() else 0
        q: dict[str, Any] = {"limit": 100, "offset": off, "orders": [{"fieldName": "last_modified_time", "isAsc": True}]}
        if since:
            q["filters"] = [{"field_name": "last_modified_time", "field_values": [int(since * 1000)], "operator": "GT"}]
        st, b, h = await _req("POST", f"{c.api_base.rstrip('/')}/cgi/crm/v2/data/query",
                              json_body={"corpAccessToken": c.token, "corpId": c.extra.get("corp_id", ""),
                                         "currentOpenUserId": c.extra.get("open_user_id", ""),
                                         "data": {"dataObjectApiName": self.OBJ[kind], "search_query_info": q}})
        _check(st, b, h)
        d = _d(b)
        if int(d.get("errorCode") or 0) != 0:
            code = int(d.get("errorCode") or 0)
            raise CrmError("auth" if code in (20016, 20005) else "bad", st, str(code))   # 凭证失效类码值待核实
        rows = [x for x in (_d(d.get("data")).get("dataList") or []) if isinstance(x, dict)]
        out: list[dict[str, Any] | None] = []
        for x in rows:
            upd = x.get("last_modified_time")
            cf = [k for k in x if str(k).endswith("__c")]      # 纷享自定义字段 API 名以 __c 结尾（待核实）
            if kind == "company":
                out.append(cm.with_custom(cm.company(x.get("_id"), x.get("name"), city=x.get("city"),
                                                     owner=x.get("owner"), owner_id=cm.crm_user_id(x.get("owner")),
                                                     updated_at=upd), x, cf))
            elif kind == "contact":
                out.append(cm.with_custom(cm.contact(x.get("_id"), x.get("name"), title=x.get("job_title"),
                                                     email=x.get("email"), phone=x.get("mobile1") or x.get("tel1"),
                                                     company_id=x.get("account_id"), updated_at=upd), x, cf))
            else:
                out.append(cm.with_custom(cm.deal(x.get("_id"), x.get("name"), stage=x.get("sales_stage"),
                                                  amount=x.get("amount"), close_date=x.get("close_date"),
                                                  company_id=x.get("account_id"), updated_at=upd), x, cf))
        nxt = str(off + len(rows)) if len(rows) >= 100 else None
        return _keep(out), nxt

    async def probe(self, c: Conn) -> bool:
        await self.fetch(c, "company", time.time(), None)
        return True


# ══════════════════════════════════════════════════════════════════════════════
# 销售易（OpenAPI·客户自建连接器应用：client_id / client_secret + 集成账号 → access_token）
#   换令牌：POST https://login.xiaoshouyi.com/auc/oauth2/token（grant_type=password·client_id·client_secret·redirect_uri·
#     username·password〔密码 + 安全令牌〕）——**以上全部待用真账号核实**（公开检索查不到官方文档原文）
#   查询：POST https://api.xiaoshouyi.com/rest/data/v2.0/query/xoql（xoql 查询语句·对象 account / contact / opportunity·
#     字段名 accountName / contactName / opportunityName / money / closeDate / accountId / updatedAt **待核实**）
#   **只读**；中央 CRM_ENABLE_XIAOSHOUYI=1 之前一律「即将开放」。
# ══════════════════════════════════════════════════════════════════════════════
class Xiaoshouyi(Adapter):
    key = "xiaoshouyi"
    reads = ("company", "contact", "deal")
    DEFAULT_BASE = "https://api.xiaoshouyi.com"
    LOGIN = "https://login.xiaoshouyi.com/auc/oauth2/token"
    XOQL = {"company": ("account", "id, accountName, updatedAt"),
            "contact": ("contact", "id, contactName, mobile, email, post, accountId, updatedAt"),
            "deal": ("opportunity", "id, opportunityName, money, closeDate, saleStageId, accountId, updatedAt")}

    async def token(self, sec: dict[str, str]) -> tuple[str, int]:
        st, b, h = await _req("POST", self.LOGIN, form={
            "grant_type": "password", "client_id": sec.get("client_id", ""), "client_secret": sec.get("client_secret", ""),
            "redirect_uri": sec.get("redirect_uri", "") or "https://localhost/", "username": sec.get("username", ""),
            "password": sec.get("password", "")})
        _check(st, b, h)
        tok = str(_d(b).get("access_token") or "")
        if not tok:
            raise CrmError("auth", st, str(_d(b).get("error") or "no_token"))
        return tok, 3600            # 有效期官方值待核实：按 1 小时保守处理

    async def fetch(self, c: Conn, kind: str, since: float | None, cursor: str | None
                    ) -> tuple[list[dict[str, Any]], str | None]:
        if kind not in self.XOQL:
            return [], None
        obj, cols = self.XOQL[kind]
        off = int(str(cursor)) if str(cursor or "").isdigit() else 0
        where = f" where updatedAt > {int(since * 1000)}" if since else ""
        q = f"select {cols} from {obj}{where} order by updatedAt limit {off},100"
        st, b, h = await _req("POST", f"{c.api_base.rstrip('/')}/rest/data/v2.0/query/xoql", token=c.token,
                              form={"xoql": q})
        _check(st, b, h)
        d = _d(b)
        if str(d.get("code") or "200") not in ("200", "0"):
            raise CrmError("bad", st, str(d.get("code")))
        rows = [x for x in (_d(d.get("data")).get("records") or []) if isinstance(x, dict)]
        out: list[dict[str, Any] | None] = []
        for x in rows:
            upd = x.get("updatedAt")
            cf = [k for k in x if str(k).endswith("__c")]      # 销售易自定义字段（customItemN__c·待核实）
            if kind == "company":
                rec = cm.company(x.get("id"), x.get("accountName"), updated_at=upd)
            elif kind == "contact":
                rec = cm.contact(x.get("id"), x.get("contactName"), title=x.get("post"), email=x.get("email"),
                                 phone=x.get("mobile"), company_id=x.get("accountId"), updated_at=upd)
            else:
                rec = cm.deal(x.get("id"), x.get("opportunityName"), stage=x.get("saleStageId"), amount=x.get("money"),
                              close_date=x.get("closeDate"), company_id=x.get("accountId"), updated_at=upd)
            out.append(cm.with_custom(rec, x, cf))
        return _keep(out), (str(off + len(rows)) if len(rows) >= 100 else None)

    async def probe(self, c: Conn) -> bool:
        await self.fetch(c, "company", time.time(), None)
        return True


ADAPTERS: dict[str, Adapter] = {a.key: a for a in (HubSpot(), Salesforce(), Zoho(), Pipedrive(), Dynamics(), Fxiaoke(),
                                                   Xiaoshouyi())}   # 与 crm_model.PROVIDERS 一一对应（测试锁）


def get(provider: str) -> Adapter:
    a = ADAPTERS.get(provider)
    if a is None:
        raise CrmError("unsupported", code="provider")
    return a


__all__ = ["ADAPTERS", "Adapter", "Conn", "CrmError", "Dynamics", "Fxiaoke", "HubSpot", "Pipedrive", "Salesforce",
           "Xiaoshouyi", "Zoho", "get"]
