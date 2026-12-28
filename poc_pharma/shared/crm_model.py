"""统一 CRM 模型。

为什么要一套统一模型：上层（同事工具 / 业务全景 / 回写确认卡 / 价格红线）只认这一套字段，不管数据来自哪家 CRM；
新接一家只写一个适配器（shared/crm_adapters），上层一行不改。

五类记录（kind）：
  company  客户（公司）：名称 / 网站域名 / 行业 / 城市 / 国家 / 负责人
  contact  联系人：姓名 / 职位 / 所属公司；**手机号与邮箱是个人信息**——只在 pii 里带原值给存储层，
           存储层加密存 + 算指纹 + 打码显示（不明文落库·不进业务全景）
  deal     商机：名称 / 阶段（原样标签 + 归一 open/won/lost）/ 金额（Decimal 字符串）/ 币种 / 预计成交日
  activity 跟进活动：类型（通话 call / 邮件 email / 会议 meeting / 备注 note）/ 主题 / 内容 / 时间
  task     任务：主题 / 内容 / 截止日 / 状态（open/done）
每条记录还带 refs（关联：所属公司 / 联系人 / 商机的外部编号）与 updated_at（对方系统里的最后修改时间）。

本模块是纯函数（不碰网络 / 库 / 缓存），供适配器与测试共用。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

KINDS: tuple[str, ...] = ("company", "contact", "deal", "activity", "task")
ACTIVITY_TYPES: tuple[str, ...] = ("call", "email", "meeting", "note")
STAGE_STATES: tuple[str, ...] = ("open", "won", "lost", "unknown")
WRITE_ACTIONS: tuple[str, ...] = ("log_activity", "create_task", "update_deal")
KIND_CN = {"company": "客户", "contact": "联系人", "deal": "商机", "activity": "跟进记录", "task": "任务"}
ACTIVITY_CN = {"call": "通话", "email": "邮件", "meeting": "会议", "note": "备注"}
ACTION_CN = {"log_activity": "写跟进记录", "create_task": "建下一步任务", "update_deal": "改商机"}

# 各家 CRM（界面名 / 授权方式）。授权方式：oauth = 我方在中央的应用 + 客户在官方页面授权（密钥只在中央）；
# creds = 客户在自己的 CRM 里建「自建应用」后把凭证粘贴进来（只加密存本机·不经中央）。
# 顺序 = 系统页 CRM 一组的显示顺序（海外常用在前、国内两家在后）。
PROVIDERS: dict[str, dict[str, str]] = {
    "hubspot": {"name": "HubSpot", "auth": "oauth"},
    "salesforce": {"name": "Salesforce", "auth": "oauth"},
    "zoho": {"name": "Zoho CRM", "auth": "oauth"},
    "pipedrive": {"name": "Pipedrive", "auth": "oauth"},
    "dynamics": {"name": "Microsoft Dynamics 365 Sales", "auth": "oauth"},
    "fxiaoke": {"name": "纷享销客", "auth": "creds"},
    "xiaoshouyi": {"name": "销售易", "auth": "creds"},
}
PROVIDER_KEYS: tuple[str, ...] = tuple(PROVIDERS)
OAUTH_PROVIDERS: tuple[str, ...] = tuple(k for k, v in PROVIDERS.items() if v["auth"] == "oauth")
CREDS_PROVIDERS: tuple[str, ...] = tuple(k for k, v in PROVIDERS.items() if v["auth"] == "creds")

TEXT_MAX = 2000          # 活动 / 任务内容最多留多少字（本机存 + 给同事看）
NAME_MAX = 200
_WON = ("closedwon", "closed won", "won", "赢单", "成交", "已成交", "签约成功")
_LOST = ("closedlost", "closed lost", "lost", "输单", "丢单", "失败", "已流失")
_EXT_ID = re.compile(r"^[A-Za-z0-9_.:@{}-]{1,128}$")
_DIGITS = re.compile(r"\D+")


def clip(v: Any, n: int = NAME_MAX) -> str:
    s = "" if v is None else str(v)
    s = s.replace("\x00", "").strip()
    return s[:n]


def ext_id(v: Any) -> str:
    """外部编号：只认安全字符（拼进网址 / SOQL 前必须过这一道）；不合规 → 空串。"""
    s = clip(v, 128)
    return s if _EXT_ID.match(s) else ""


# ── 业务全景里的字段名（商机挂在所属客户上：deal:<商机那一段>:<字段>）────────────────────────────────────────
# 业务全景不单独认「商机」这一类，商机的字段挂在所属客户上，字段名是 `deal:<编号>:<字段>`。业务全景的字段名只许小写字母数字下划线
# 冒号、最长 48 位（bizview._FIELD_RE）；读出口「同一个商机的字段一起判」认的编号那一段是 `[a-z0-9_]{1,24}`（bizview._SUB_FIELD）。
# 原来把 CRM 的商机编号原样拼进去——Salesforce 的 18 位大小写混合编号、Dynamics 的 GUID（带横杠·36 位）、纷享销客的长串
# 都不合规：整条断言被业务全景拒收（商机根本没进去），而且是静默的。现在同步与回写都经 deal_field() 取字段名：
#   · 编号本身就是 `[a-z0-9_]{1,24}`（HubSpot / Zoho / Pipedrive / 销售易的数字编号…）→ 原样用（已有数据的字段名不变）；
#   · 否则 → 固定前缀 `h_` + 编号摘要的前 22 位十六进制（全小写·共 24 位·同一个编号永远得到同一段·只差大小写的两个编号也不同）；
#   · 原样形态的编号如果恰好长得像这种记号（`h_` + 22 位十六进制）也走摘要——两种形态不会撞。
# **字段名里的这一段不是 CRM 的真实编号**，不要从字段名倒推编号：真实编号在断言的出处（`<厂商>:deal:<编号>`）与凭证的 `id` 里。
DEAL_SEG_MAX = 24
_DEAL_SEG_PLAIN = re.compile(r"^[a-z0-9_]{1,24}$")
_DEAL_SEG_TOKEN = re.compile(r"^h_[0-9a-f]{22}$")
CUSTOM_NAME_MAX = 72                 # bizview._CUSTOM_RE：`custom:` 后面最多 72 个字符、不许控制字符
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def deal_seg(external_id: Any) -> str:
    """CRM 的商机编号 → 字段名里能用的那一段（见上）。空编号 → 空串（调用方别记）。纯函数·确定性。"""
    s = "" if external_id is None else str(external_id)
    if not s:
        return ""
    if _DEAL_SEG_PLAIN.match(s) and not _DEAL_SEG_TOKEN.match(s):
        return s
    return "h_" + hashlib.sha256(s.encode("utf-8")).hexdigest()[:22]


def deal_field(external_id: Any, fld: str) -> str:
    """商机的一个标准字段在业务全景里的字段名：`deal:<那一段>:<字段>`。空编号 → 空串。同步（crm_sync）与回写（crm_writeback）共用——
    两边必须是同一个字段名，回写留的那一笔才和同步来的落在同一条上。"""
    seg = deal_seg(external_id)
    return f"deal:{seg}:{fld}" if seg else ""


def custom_field(name: Any, *, deal: Any = None) -> str:
    """客户自己加的字段在业务全景里的字段名：`custom:<原字段名>`；商机上的 → `custom:deal:<那一段>:<原字段名>`
    （原来拼成 `deal:<编号>:custom:<原字段名>`：字段名里一有大写字母 / 中文就被业务全景拒收，没被拒收的也不按自定义字段的口径判是不是钱）。
    去掉控制字符；超长（`custom:` 后面超过 72 个字符）→ 截短 + 摘要尾巴（不同的长名字不撞）。名字为空 → 空串。"""
    raw = _CTRL.sub("", "" if name is None else str(name)).strip()
    if not raw:
        return ""
    seg = deal_seg(deal) if deal is not None else ""
    if deal is not None and not seg:
        return ""
    head = f"deal:{seg}:" if seg else ""
    room = CUSTOM_NAME_MAX - len(head)
    if len(raw) > room:
        raw = raw[: room - 9] + "~" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"custom:{head}{raw}"


def amount_str(v: Any) -> str | None:
    """金额 → 两位小数字符串；认不出 / 空 → None。绝不用 float 算钱。"""
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite():
        return None
    return f"{d.quantize(Decimal('0.01'))}"


def to_ts(v: Any) -> float | None:
    """ISO 时间 / 毫秒数 / 秒数 → epoch 秒；认不出 → None。"""
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        x = float(v)
        return x / 1000.0 if x > 1e11 else x
    s = str(v).strip()
    if re.fullmatch(r"\d{10,13}", s):
        x = float(s)
        return x / 1000.0 if x > 1e11 else x
    s = s.replace("Z", "+00:00")
    if re.fullmatch(r".*[+-]\d{4}$", s) and not re.fullmatch(r".*[+-]\d{2}:\d{2}$", s):
        s = s[:-2] + ":" + s[-2:]            # Salesforce「2026-11-16T08:00:00.000+0000」
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.combine(date.fromisoformat(s[:10]), datetime.min.time())
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def date_str(v: Any) -> str:
    """日期 → YYYY-MM-DD；认不出 → 空串。"""
    if v is None or v == "":
        return ""
    s = str(v).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s[:10]):
        try:
            return date.fromisoformat(s[:10]).isoformat()
        except ValueError:
            return ""
    ts = to_ts(v)
    return datetime.fromtimestamp(ts, UTC).date().isoformat() if ts is not None else ""


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def stage_state(label: Any, *, won: Any = None, closed: Any = None) -> str:
    """商机阶段归一：显式的「赢 / 关」标志优先，其次看阶段名里的固定词；都没有 → open（认不出空名 → unknown）。"""
    if won is True:
        return "won"
    if closed is True and won is False:
        return "lost"
    s = clip(label, 120).lower()
    if not s:
        return "unknown"
    if any(w in s for w in _LOST):
        return "lost"
    if any(w in s for w in _WON):
        return "won"
    return "open"


def canon_phone(v: Any) -> str:
    """手机号规范化（算指纹前）：只留数字；00 开头去掉；中国大陆 11 位 1 开头补 86。"""
    d = _DIGITS.sub("", str(v or ""))
    if d.startswith("00"):
        d = d[2:]
    if len(d) == 11 and d.startswith("1"):
        d = "86" + d
    return d if len(d) >= 6 else ""


def canon_email(v: Any) -> str:
    s = str(v or "").strip().lower()
    return s if re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,190}\.[a-z0-9-]{2,24}", s) else ""


def mask_phone(v: Any) -> str:
    d = _DIGITS.sub("", str(v or ""))
    return (d[:3] + "****" + d[-4:]) if len(d) >= 8 else ("****" if d else "")


def mask_email(v: Any) -> str:
    e = canon_email(v)
    if not e:
        return ""
    local, _, dom = e.partition("@")
    return (local[:1] or "*") + "***@" + dom


CUSTOM_MAX = 50                # 每条最多留几个自定义字段
CUSTOM_VALUE_MAX = 500
_CUSTOM_KEY = re.compile(r"^[A-Za-z0-9_.$-]{1,100}$")


def custom_of(raw: Any, names: Any) -> dict[str, str]:
    """客户在 CRM 里自己加的字段（自定义字段原样保留·再做映射界面）：names = 要留的字段 API 名（各适配器按对方的元数据接口或
    命名规律认）；值一律转成字符串（列表 / 对象转 JSON）、截长。个人信息与价格红线不在这里处理——存储层算指纹打码、同步
    层过注入防护与价格红线。"""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k in names or ():
        k = str(k)
        if len(out) >= CUSTOM_MAX or not _CUSTOM_KEY.match(k) or k not in raw:
            continue
        v = raw.get(k)
        if v is None or v == "" or v == [] or v == {}:
            continue
        if isinstance(v, (dict, list)):
            sv = json.dumps(v, ensure_ascii=False, separators=(",", ":"), default=str)
        else:
            sv = str(v)
        out[k] = clip(sv, CUSTOM_VALUE_MAX)
    return out


def record(kind: str, external_id: Any, name: Any, *, updated_at: Any = None, fields: dict[str, Any] | None = None,
           pii: dict[str, Any] | None = None, refs: dict[str, Any] | None = None,
           custom: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """拼一条统一记录；编号不合规 / 种类不认识 → None（调用方跳过这一条）。"""
    eid = ext_id(external_id)
    if kind not in KINDS or not eid:
        return None
    out_refs = {k: ext_id(v) for k, v in (refs or {}).items() if k in ("company", "contact", "deal") and ext_id(v)}
    out_pii = {k: clip(v, 200) for k, v in (pii or {}).items() if k in ("email", "phone") and clip(v, 200)}
    out_custom = {str(k): clip(v, CUSTOM_VALUE_MAX) for k, v in (custom or {}).items()
                  if _CUSTOM_KEY.match(str(k)) and v not in (None, "")}
    return {"kind": kind, "external_id": eid, "name": clip(name, NAME_MAX), "updated_at": to_ts(updated_at),
            "fields": {k: v for k, v in (fields or {}).items() if v not in (None, "")}, "pii": out_pii,
            "refs": out_refs, "custom": dict(list(out_custom.items())[:CUSTOM_MAX])}


def with_custom(rec: dict[str, Any] | None, raw: Any, names: Any) -> dict[str, Any] | None:
    """给已拼好的统一记录挂上自定义字段（适配器在 fetch 里统一调）。"""
    if rec is None:
        return None
    got = custom_of(raw, names)
    if got:
        rec = {**rec, "custom": {**(rec.get("custom") or {}), **got}}
    return rec


# ── 负责人（编号对编号）───────────────────────────────────────────────────────────────────
# 「CRM 里的这位用户是 Lucia 的谁」只认两边各自生成、员工改不了、不重复的编号：CRM 的用户编号 ↔ Lucia 的账号编号。
# 所以各适配器把记录上的负责人整理成同一个形状，放进记录的 fields：
#   owner        原来就有的那一栏（显示用·各家照旧：给名字的填名字、只给编号的填编号）——老数据 / 老读法不受影响；
#   owner_id     这位负责人在这家 CRM 里的用户编号（过 crm_user_id()·拿不到就没有这一栏）；
#   owner_name   显示用的名字（拿得到才有）；
#   owner_email  这位用户在 CRM 里的邮箱（拿得到才有·只用于「第一次按登录邮箱自动对上」与给老板 / 经理看·落本机 CRM 记录时只留打码值）；
#   owner_dept   这位用户在 CRM 里的部门 / 团队（拿得到才有·只用于重名时按组织架构的部门分开）——**目前七家的记录上都不带这一样**，
#                形状先留着：哪家以后在记录上带了，适配器填上就生效，不为它另外去问对方的用户接口。
#   owner_emp    这位用户在 CRM 里登记的工号 / 员工编号（拿得到才有·只用于「工号一致」第一次对上）——**目前七家的记录上也都不带**；
#                原文不落库：记进业务全景时换成与组织架构导入同一种算法的指纹（crm_sync），本机 CRM 记录里不留。
# 名字、邮箱、部门、工号只用于**第一次对上**；对上之后只认编号（shared/bizview_owners）。
OWNER_ID_MAX = 64
OWNER_FIELDS: tuple[str, ...] = ("owner_id", "owner_name", "owner_email", "owner_dept", "owner_emp")


def crm_user_id(v: Any) -> str:
    """负责人的 CRM 用户编号：只认安全字符、最长 64 位；{"id": …} / {"value": …} / [编号] 这几种包法取里面那个。
    布尔值、空值、不合规、一条记录写了不止一位 → 空串（= 这条记录拿不到负责人编号）。"""
    if isinstance(v, dict):
        v = v.get("id") if v.get("id") is not None else v.get("value")
    if isinstance(v, (list, tuple)):
        v = v[0] if len(v) == 1 else None          # 多个负责人（或空）：说不清是哪一位 → 不认
    if v is None or isinstance(v, (bool, dict, list, tuple)):
        return ""
    if isinstance(v, float):
        if not v.is_integer():
            return ""
        v = int(v)
    s = ext_id(v)
    return s if len(s) <= OWNER_ID_MAX else ""


def owner_fields(owner: Any = "", *, oid: Any = None, name: Any = "", email: Any = "", dept: Any = "",
                 emp: Any = "") -> dict[str, str]:
    """负责人的统一形状（见上）。owner = 原来那一栏的写法（不给就用名字、再不然用编号）。空的栏不出现在记录里（record() 会丢掉空值）。"""
    i, n = crm_user_id(oid), clip(name, 80)
    return {"owner": clip(owner, 80) or n or i, "owner_id": i, "owner_name": n, "owner_email": canon_email(email),
            "owner_dept": clip(dept, 80), "owner_emp": clip(emp, 64)}


def owner_claim(fields: Any) -> Any:
    """记录的 fields / data → 记进业务全景的「负责人」说法：有编号 → {"id": 编号, "name": 名字, "email": 邮箱, "dept": 部门}（空的不带）；
    没有编号（这条记录只拿到名字 / 老数据）→ 原来那一栏的文字；什么都没有 → None。"""
    f = fields if isinstance(fields, dict) else {}
    i = crm_user_id(f.get("owner_id"))
    if not i:
        return clip(f.get("owner"), 80) or None
    out = {"id": i, "name": clip(f.get("owner_name"), 80), "email": canon_email(f.get("owner_email")),
           "dept": clip(f.get("owner_dept"), 80)}
    return {k: v for k, v in out.items() if v}


def company(external_id: Any, name: Any, *, domain: Any = "", industry: Any = "", city: Any = "", country: Any = "",
            owner: Any = "", owner_id: Any = None, owner_name: Any = "", owner_email: Any = "", owner_dept: Any = "",
            owner_emp: Any = "", updated_at: Any = None) -> dict[str, Any] | None:
    dom = clip(domain, 120).lower()
    dom = re.sub(r"^https?://", "", dom).split("/")[0]
    return record("company", external_id, name, updated_at=updated_at,
                  fields={"domain": dom, "industry": clip(industry, 80), "city": clip(city, 80),
                          "country": clip(country, 80),
                          **owner_fields(owner, oid=owner_id, name=owner_name, email=owner_email, dept=owner_dept,
                                         emp=owner_emp)})


def contact(external_id: Any, name: Any, *, title: Any = "", email: Any = "", phone: Any = "", company_id: Any = "",
            updated_at: Any = None) -> dict[str, Any] | None:
    return record("contact", external_id, name, updated_at=updated_at, fields={"title": clip(title, 80)},
                  pii={"email": email, "phone": phone}, refs={"company": company_id})


def deal(external_id: Any, name: Any, *, stage: Any = "", stage_id: Any = "", state: str | None = None,
         amount: Any = None, currency: Any = "", close_date: Any = "", owner: Any = "", company_id: Any = "",
         contact_id: Any = "", owner_id: Any = None, owner_name: Any = "", owner_email: Any = "", owner_dept: Any = "",
         owner_emp: Any = "", updated_at: Any = None) -> dict[str, Any] | None:
    st = state if state in STAGE_STATES else stage_state(stage)
    return record("deal", external_id, name, updated_at=updated_at,
                  fields={"stage": clip(stage, 120), "stage_id": clip(stage_id, 120), "stage_state": st,
                          "amount": amount_str(amount), "currency": clip(currency, 8).upper(),
                          "close_date": date_str(close_date),
                          **owner_fields(owner, oid=owner_id, name=owner_name, email=owner_email, dept=owner_dept,
                                         emp=owner_emp)},
                  refs={"company": company_id, "contact": contact_id})


def activity(external_id: Any, atype: str, subject: Any, *, body: Any = "", at: Any = None, company_id: Any = "",
             contact_id: Any = "", deal_id: Any = "", updated_at: Any = None) -> dict[str, Any] | None:
    t = atype if atype in ACTIVITY_TYPES else "note"
    when = to_ts(at)
    return record("activity", external_id, clip(subject, NAME_MAX) or ACTIVITY_CN[t],
                  updated_at=updated_at if updated_at is not None else when,
                  fields={"type": t, "body": clip(body, TEXT_MAX), "at": when},
                  refs={"company": company_id, "contact": contact_id, "deal": deal_id})


def task(external_id: Any, subject: Any, *, body: Any = "", due: Any = "", done: bool = False, company_id: Any = "",
         contact_id: Any = "", deal_id: Any = "", updated_at: Any = None) -> dict[str, Any] | None:
    return record("task", external_id, subject, updated_at=updated_at,
                  fields={"body": clip(body, TEXT_MAX), "due": date_str(due), "status": "done" if done else "open"},
                  refs={"company": company_id, "contact": contact_id, "deal": deal_id})


def strip_html(s: Any) -> str:
    """HubSpot 备注正文是 HTML：去标签、还原常见实体（只为看，不为渲染）。"""
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", str(s or ""))
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    for a, b in (("&nbsp;", " "), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&#39;", "'"), ("&amp;", "&")):
        t = t.replace(a, b)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


__all__ = ["ACTION_CN", "ACTIVITY_CN", "ACTIVITY_TYPES", "CREDS_PROVIDERS", "KINDS", "KIND_CN", "OAUTH_PROVIDERS",
           "PROVIDERS", "PROVIDER_KEYS", "STAGE_STATES", "WRITE_ACTIONS", "activity", "amount_str", "canon_email",
           "canon_phone", "clip", "company", "contact", "custom_of", "with_custom", "date_str", "deal", "ext_id", "iso_utc", "mask_email",
           "mask_phone", "crm_user_id", "owner_claim", "owner_fields", "record", "stage_state", "strip_html", "task", "to_ts"]
