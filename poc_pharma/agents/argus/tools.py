"""Argus 问答的工具（只读 + 唯一一个只出确认卡的动作）。

铁律（测试锁住 test_v1105_argus_core.py / test_agent_tool_whitelist.py）：
  1. 只读：数据都来自巡查引擎的快照与动态流、数据去向现算、个人信息请求列表；不改任何设置、不调 shell、不出公网。
  2. 入参只有数字 / 布尔 / 枚举（踢人时一个「员工名字」短串）；没有能承载命令、网址、代码的字段。
  3. 唯一的动作 `propose_action`：只出确认卡（网页里老板点确认 + 再验身才执行；飞书里发一次性确认），自己从不执行。
  4. 送大模型前去标识：员工姓名 → 「员工#编号」（只在自由文本字段里、完整名字、太短或撞固定用词的跳过），
     电话 / 证件号 / 邮箱 / 飞书身份号 / 令牌 → 占位；工具结果先过注入防护中和。回答出来后本机把「员工#编号」补回名字。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

_CAT_ENUM = ["account", "privacy", "attack", "system", "price", "auth", "settings", "staff"]

ARGUS_TOOLS: list[dict[str, Any]] = [
    {"name": "security_overview",
     "description": "看整体安全状况：八类（账号安全、隐私保护、防攻击、系统运行、价格红线、对外授权、安全设置、员工异常）"
                    "各自是正常、需留意还是需处理，以及现在还没处理的问题。只读。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "recent_findings",
     "description": "查最近几天发现的问题和已恢复的情况（时间、类别、严重程度、标题、说明）。只读。",
     "input_schema": {"type": "object", "properties": {
         "days": {"type": "integer", "minimum": 1, "maximum": 30, "description": "往回看几天，默认 7"},
         "category": {"type": "string", "enum": _CAT_ENUM, "description": "只看某一类（不填=全部）"}}}},
    {"name": "category_detail",
     "description": "看某一类现在还没处理的问题明细。只读。",
     "input_schema": {"type": "object", "properties": {
         "category": {"type": "string", "enum": _CAT_ENUM}}, "required": ["category"]}},
    {"name": "login_activity",
     "description": "查最近的登录情况：新设备、新的国家或地区登录、有没有人反复试密码。只读。",
     "input_schema": {"type": "object", "properties": {
         "days": {"type": "integer", "minimum": 1, "maximum": 30, "description": "往回看几天，默认 7"}}}},
    {"name": "data_egress_summary",
     "description": "查数据去向：过去 7 天或 30 天，公司的数据离开本服务器去了哪里、各多少次、做了什么保护，"
                    "以及哪些数据从未离开。只读。",
     "input_schema": {"type": "object", "properties": {
         "days": {"type": "integer", "enum": [7, 30], "description": "默认 7"}}}},
    {"name": "privacy_status",
     "description": "查个人信息相关：客户提出的查询/更正/删除个人信息请求及期限、到期该清理的个人信息、"
                    "被设成公开分享的文档、用了很久没换的接入凭证、备份试恢复结果。只读。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "propose_action",
     "description": "老板明确要求时才用：紧急锁定全部（lock）、把某位员工踢下线（kick_person，要给员工名字）。"
                    "这个工具**不会执行**，只会发一张确认卡给老板，老板点确认（并再验一次身份）才生效。"
                    "回复里要说清「已发确认卡，请点确认」，绝不说已经办好。解除锁定不能用它——只能在安全值守页上点按钮。",
     "input_schema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["lock", "kick_person"]},
         "employee": {"type": "string", "maxLength": 40, "description": "kick_person 时：员工的名字或账号"}},
         "required": ["action"]}},
]
TOOL_NAMES = frozenset(t["name"] for t in ARGUS_TOOLS)
READ_ONLY_TOOLS = TOOL_NAMES - {"propose_action"}
_MAX_RESULT = 6000

# ── 文本清洗 ──────────────────────────────────────────────────────────────────
_URL = re.compile(r"(?i)\b(?:https?|wss?|ftp)://[A-Za-z0-9._~:/?#\[\]@!$&*+;=%-]+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s-]?)?1[3-9]\d{9}(?!\d)|(?<!\d)(?:\+?60|0)1\d[\s-]?\d{3,4}[\s-]?\d{4}(?!\d)")
_IDNO = re.compile(r"(?<![\dA-Za-z])\d{17}[\dXx](?![\dA-Za-z])|(?<!\d)\d{6}-\d{2}-\d{4}(?!\d)")
_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){15,18}\d(?![\d-])")                    # 银行卡号（16~19 位·可带空格 / 连字符）
_INTL_PHONE = re.compile(r"(?<![\w+])\+\d{1,3}[\s-]?(?:\(?\d{1,4}\)?[\s-]?){1,3}\d{3,8}(?!\d)")   # 中马以外的手机号（带国家码）
_FEISHU_ID = re.compile(r"\b(?:ou|on|oc|om|cli|t|u)_[A-Za-z0-9]{6,}\b")
_SECRETS = [
    re.compile(r"\bqkit_[A-Za-z0-9_-]{6,}"), re.compile(r"\bsk-ant-[A-Za-z0-9_-]{6,}"),
    re.compile(r"\bqkboot_[A-Za-z0-9_-]{6,}"), re.compile(r"(?i)Bearer\s+[A-Za-z0-9._-]{10,}"),
    re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----[\s\S]+?-----END[A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:secret|token|password|passwd|api[_-]?key)\s*[=:：]\s*\S+"),
    re.compile(r"(?:密码|口令|密钥|令牌)\s*[=:：]\s*\S+"),
]
_LONG_TOKEN = re.compile(r"(?<![A-Za-z0-9_/.-])(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}")


def scrub_text(s: str) -> str:
    """抹掉令牌 / 密钥 / 网址 / 电话 / 邮箱 / 证件号 / 飞书身份号（占位），其余原样。"""
    if not s:
        return s
    for p in _SECRETS:
        s = p.sub("[密钥已隐去]", s)
    s = _URL.sub("[网址已隐去]", s)
    s = _EMAIL.sub("[邮箱已隐去]", s)
    s = _IDNO.sub("[证件号已隐去]", s)
    s = _CARD.sub("[卡号已隐去]", s)
    s = _PHONE.sub("[电话已隐去]", s)
    s = _INTL_PHONE.sub(lambda m: "[电话已隐去]" if sum(c.isdigit() for c in m.group(0)) >= 9 else m.group(0), s)   # 「UTC+8 2026」这类不算
    s = _FEISHU_ID.sub("[编号已隐去]", s)
    return _LONG_TOKEN.sub("[长串已隐去]", s)


def neutralize(s: str) -> str:
    try:
        from poc_pharma.shared import injection_guard
        if injection_guard.scan(s, aggressive=True).risk != "none":
            return injection_guard.neutralize(s)
    except Exception:  # noqa: BLE001
        pass
    return s


# 固定用词：员工名字和这些撞车（或是它们的一部分）时不替换——否则「老板」「系统」这些词会被换成编号
_FIXED_WORDS = ("老板", "经理", "员工", "系统", "同事", "账号", "客户", "安全", "登录", "设备", "飞书", "企业微信",
                "积分", "备份", "价格", "红线", "授权", "通道", "Nova", "Aria", "Iris", "Atlas", "Ann", "Esther", "Argus")


def _name_ok(nm: str) -> bool:
    if len(nm) < 2 or len(nm) > 20:
        return False
    return not any(nm in w or w in nm for w in _FIXED_WORDS)


def redact_names(s: str, names: dict[int, str]) -> str:
    """自由文本里出现的员工姓名 → 「员工#编号」（长名先换；英文名按词边界；太短或撞固定用词的跳过）。"""
    if not s or not names:
        return s
    for uid, nm in sorted(names.items(), key=lambda kv: -len(kv[1] or "")):
        nm = (nm or "").strip()
        if not _name_ok(nm) or nm not in s:
            continue
        if re.fullmatch(r"[A-Za-z][A-Za-z .'-]*", nm):
            s = re.sub(rf"(?<![A-Za-z]){re.escape(nm)}(?![A-Za-z])", f"员工#{uid}", s)
        else:
            s = s.replace(nm, f"员工#{uid}")
    return s


_STAFF_REF = re.compile(r"员工\s*[#＃]\s*(\d{1,9})(?!\d)")


def restore_names(s: str, names: dict[int, str]) -> str:
    """回答里的「员工#编号」→ 名字（本机补·名字先清洗：去网址 / 换行 / 尖括号、截 20 字）。"""
    if not s or not names:
        return s

    def _sub(m: re.Match[str]) -> str:
        nm = names.get(int(m.group(1))) or ""
        nm = _URL.sub("", re.sub(r"[\r\n\t<>「」]+", " ", nm)).strip()[:20]
        return nm or "一位员工"
    return _STAFF_REF.sub(_sub, s)


def clean_field(s: Any, names: dict[int, str], cap: int = 400) -> str:
    """一个自由文本字段：截断 → 名字换编号 → 注入中和 → 抹敏感串。"""
    t = str(s or "")[: cap * 2]
    t = redact_names(t, names)
    t = neutralize(t)
    return scrub_text(t)[:cap]


async def staff_names(eid: Any) -> dict[int, str]:
    """本企业员工 uid → 姓名（只在本机用于替换 / 补回·从不进大模型）。读不到 → {}。"""
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant
        q = "SELECT user_id, COALESCE(NULLIF(name,''), account) AS nm FROM app_users WHERE COALESCE(status,'active')<>'x'"
        args: list[Any] = []
        if await tenant.is_multi_tenant():
            if eid is None:
                return {}
            q += " AND enterprise_id=$1"
            args.append(int(eid))
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(q + " LIMIT 2000", *args)
        return {int(r["user_id"]): str(r["nm"] or "").strip() for r in rows if r["user_id"] is not None}
    except Exception:  # noqa: BLE001
        return {}


def _when(ts: Any) -> str:
    try:
        from datetime import datetime

        from poc_pharma.shared import clock
        return datetime.fromtimestamp(float(ts), clock.tz()).strftime("%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return ""


_SEV_CN = {"high": "需处理", "medium": "需留意", "low": "提醒", "info": "记录"}
_TYPE_CN = {"found": "发现", "recovered": "已恢复", "escalated": "升级", "archived": "已归档"}
_STATUS_CN = {"ok": "正常", "warn": "需留意", "bad": "需处理", "off": "未开启"}


def _finding_row(d: dict[str, Any], names: dict[int, str]) -> dict[str, Any]:
    from poc_pharma.shared import argus
    return {"时间": _when(d.get("last") or d.get("ts")), "类别": argus.CATEGORIES.get(str(d.get("category")), ""),
            "程度": _SEV_CN.get(str(d.get("severity")), ""), "标题": clean_field(d.get("title"), names, 80),
            "说明": clean_field(d.get("detail"), names, 300)}


# ── 工具实现 ──────────────────────────────────────────────────────────────────
async def security_overview(eid: Any, names: dict[int, str]) -> dict[str, Any]:
    from poc_pharma.shared import argus
    snap = await argus.snapshot(eid)
    return {"截至": _when(time.time()),
            "各类状况": {c["label"]: _STATUS_CN.get(c["status"], c["status"]) for c in snap["categories"]},
            "还没处理的问题": [_finding_row(o, names) for o in snap["open"]
                         if str(o.get("severity")) != "info"][:15],
            "最近一次巡查": _when(snap.get("last_round")) if snap.get("last_round") else "还没跑过"}


async def recent_findings(eid: Any, names: dict[int, str], days: int = 7, category: str = "") -> dict[str, Any]:
    from poc_pharma.shared import argus
    rows = await argus.feed(eid, limit=200, days=max(1, min(int(days or 7), 30)))
    if category:
        rows = [r for r in rows if r.get("category") == category]
    return {"往回看": f"{days} 天", "共": len(rows),
            "记录": [{**_finding_row(r, names), "情况": _TYPE_CN.get(str(r.get("type")), "")} for r in rows[:40]]}


async def category_detail(eid: Any, names: dict[int, str], category: str = "") -> dict[str, Any]:
    from poc_pharma.shared import argus
    if category not in argus.CATEGORIES:
        return {"错误": "没有这一类"}
    snap = await argus.snapshot(eid)
    rows = [o for o in snap["open"] if o.get("category") == category]
    st: dict[str, Any] = next((c for c in snap["categories"] if c["key"] == category), {})
    return {"类别": argus.CATEGORIES[category], "状况": _STATUS_CN.get(str(st.get("status")), ""),
            "问题": [_finding_row(o, names) for o in rows[:20]]}


async def login_activity(eid: Any, names: dict[int, str], days: int = 7) -> dict[str, Any]:
    from poc_pharma.shared import argus
    rows = [r for r in await argus.feed(eid, limit=300, days=max(1, min(int(days or 7), 30)))
            if str(r.get("code") or "").startswith("acct.")]
    return {"往回看": f"{days} 天", "登录相关": [_finding_row(r, names) for r in rows[:30]]}


async def data_egress_summary(eid: Any, names: dict[int, str], days: int = 7) -> dict[str, Any]:
    try:
        from poc_pharma.shared import argus_egress
        d = await argus_egress.summary(eid, 30 if int(days or 7) >= 30 else 7)
    except Exception:  # noqa: BLE001
        return {"错误": "数据去向暂时查不到"}
    plain: dict[str, Any] = json.loads(json.dumps(d, ensure_ascii=False, default=str))
    return plain


async def privacy_status(eid: Any, names: dict[int, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        from poc_pharma.shared import privacy_requests
        reqs = await privacy_requests.list_requests(eid)
        out["客户的个人信息请求"] = [{"渠道": r.get("channel_label") or r.get("channel"),
                               "类型": r.get("type_label") or r.get("type"), "期限": r.get("due"),
                               "状态": "已处理" if r.get("status") == "done" else "待处理"} for r in reqs[:20]]
    except Exception:  # noqa: BLE001
        out["客户的个人信息请求"] = "暂时查不到"
    try:
        from poc_pharma.shared import argus_retention
        out["到期的个人信息"] = await argus_retention.summary(eid)
    except Exception:  # noqa: BLE001
        out["到期的个人信息"] = "暂时查不到"
    from poc_pharma.shared import argus
    snap = await argus.snapshot(eid)
    out["相关问题"] = [_finding_row(o, names) for o in snap["open"]
                   if str(o.get("code") or "").split(".")[0] in ("share", "keys", "ret", "req", "kb")
                   or str(o.get("code")) == "sys.backup_verify"][:15]
    plain: dict[str, Any] = json.loads(json.dumps(out, ensure_ascii=False, default=str))
    return plain


async def run_tool(name: str, args: dict[str, Any], *, eid: Any, names: dict[int, str]) -> str:
    """跑一个只读工具 → JSON 字符串（已去标识 / 中和 / 抹敏感串·截断）。propose_action 不在这里（agent 单独处理）。"""
    try:
        if name == "security_overview":
            res = await security_overview(eid, names)
        elif name == "recent_findings":
            res = await recent_findings(eid, names, int(args.get("days") or 7), str(args.get("category") or ""))
        elif name == "category_detail":
            res = await category_detail(eid, names, str(args.get("category") or ""))
        elif name == "login_activity":
            res = await login_activity(eid, names, int(args.get("days") or 7))
        elif name == "data_egress_summary":
            res = await data_egress_summary(eid, names, int(args.get("days") or 7))
        elif name == "privacy_status":
            res = await privacy_status(eid, names)
        else:
            res = {"错误": "没有这个工具"}
    except Exception as exc:  # noqa: BLE001
        print(f"[argus] 工具 {name[:40]} 出错: {type(exc).__name__}")   # 异常类名只进日志，不交给模型
        res = {"错误": "这一项暂时查不到"}
    if name in ("data_egress_summary", "privacy_status"):
        res = _clean_tree(res, names)     # 别的模块给的结构：逐个字符串字段清洗（不对整段 JSON 做子串替换）
    return json.dumps(res, ensure_ascii=False, default=str)[:_MAX_RESULT]


def _clean_tree(obj: Any, names: dict[int, str], depth: int = 0) -> Any:
    if depth > 6:
        return None
    if isinstance(obj, str):
        return clean_field(obj, names, 300)
    if isinstance(obj, dict):
        return {str(k)[:40]: _clean_tree(v, names, depth + 1) for k, v in list(obj.items())[:60]}
    if isinstance(obj, (list, tuple)):
        return [_clean_tree(v, names, depth + 1) for v in list(obj)[:60]]
    return obj


__all__ = ["ARGUS_TOOLS", "READ_ONLY_TOOLS", "TOOL_NAMES", "clean_field", "redact_names", "restore_names",
           "run_tool", "scrub_text", "staff_names"]
