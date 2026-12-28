"""Argus 检查项（账号 / 隐私 / 防攻击 / 系统 / 价格红线 / 对外授权 / 员工异常）。

每项检查只读现有数据（不新增埋点基础设施），返回发现列表或 None（这轮判不了·不动已有发现）。
文案只给老板看：不含价格、不含聊天原文、不含密钥；员工以账号表里的姓名显示（送大模型前由 agents/argus 去标识）。
「本机级」检查（scope="instance"）只给单租户或中央自家企业。价格红线文件一行不改（价格拦截只读已有留痕）。
"""
from __future__ import annotations

import os
import re
import time
from typing import Any

from poc_pharma.shared import argus
from poc_pharma.shared.argus import Ctx, Finding, check


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


_URL = re.compile(r"(?i)\b(?:https?|wss?|ftp)://\S+|\bwww\.\S+")
_AT = re.compile(r"<at\b[^>]*>.*?</at>|<at\b[^>]*/?>", re.I | re.S)


def outside(s: Any, cap: int = 60) -> str:
    """来自外部或用户的原文（文件名、客户留言、员工自填的名字）进提醒前：去换行 / 网址 / <at>，包成「原文：「…」」。防有人借
    Argus 的身份伪造提醒。"""
    t = _AT.sub("", str(s or ""))
    t = _URL.sub("", t)
    t = re.sub(r"[\r\n\t\u2028\u2029\u3000\xa0]+", " ", t)
    t = re.sub(r"\s{2,}", " ", re.sub(r"[「」]", "", t)).strip()
    if len(t) > cap:
        t = t[: cap - 1] + "…"
    return f"原文：「{t}」" if t else ""


_MD = re.compile(r"[*_`~#>\[\]()|]+")


def staff_name(name: Any) -> str:
    """员工显示名（员工自填·进提醒前统一清洗）：去 <at>、网址、markdown 符号、换行与尖括号，截 20 字；空 → 「一位员工」。"""
    t = _AT.sub("", str(name or ""))
    t = _URL.sub("", t)
    t = _MD.sub("", t)
    t = re.sub(r"[\r\n\t\u2028\u2029<>「」]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()[:20]
    return t or "一位员工"


async def _conn() -> Any:
    from poc_pharma.db import db_client
    return db_client.get_connection()


def _ent_sql(ctx: Ctx, col: str, args: list[Any]) -> str:
    """多租户按企业过滤（参数化）；单租户不加条件（本库=本企业）。"""
    if not ctx.multi:
        return ""
    if ctx.eid is None:
        return " AND FALSE"
    args.append(int(ctx.eid))
    return f" AND {col} = ${len(args)}"


# ── 计数（abuse_guard / im_health 的小时桶·UTC 小时）──────────────────────────────
def _hours(n: int, now: float) -> list[str]:
    return [time.strftime("%Y%m%d%H", time.gmtime(now - i * 3600)) for i in range(max(1, n))]


async def _cnt(ctx: Ctx, prefix: str, field: str, hours: int) -> int:
    total = 0
    for h in _hours(hours, ctx.now):
        try:
            v = await ctx.r.hget(f"{prefix}:cnt:{h}", field)
        except Exception:  # noqa: BLE001
            v = None
        try:
            total += int(v or 0)
        except (TypeError, ValueError):
            continue
    return total


async def _im_fields(ctx: Ctx, hours: int) -> dict[str, int]:
    out: dict[str, int] = {}
    for h in _hours(hours, ctx.now):
        try:
            d = await ctx.r.hgetall(f"im:cnt:{h}") or {}
        except Exception:  # noqa: BLE001
            d = {}
        for k, v in d.items():
            try:
                out[str(k)] = out.get(str(k), 0) + int(v or 0)
            except (TypeError, ValueError):
                continue
    return out


_IM_CN = {"feishu": "飞书", "wecom": "企业微信", "whatsapp": "WhatsApp", "messenger": "Messenger",
          "instagram": "Instagram", "telegram": "Telegram"}


# ══════════ 3.1 账号安全 ══════════
@check("acct.bruteforce", category="account", every=300, scope="instance", label="有人反复试密码")
async def bruteforce(ctx: Ctx) -> list[Finding] | None:
    fails = await _cnt(ctx, "abuse", "login_fail", 1)
    bans = await _cnt(ctx, "abuse", "acct_ban", 1)
    if bans:
        return [Finding("acct.bruteforce", "acct.bruteforce", "high", "有人在反复试密码",
                        f"近 1 小时登录失败 {fails} 次，已有账号被临时锁定（30 分钟后自动解锁）。"
                        "如果不是员工自己忘了密码，建议让相关账号改密码并开启二次验证。")]
    if fails >= _env_int("ARGUS_LOGIN_FAIL_HOUR", 20):
        return [Finding("acct.bruteforce", "acct.bruteforce", "medium", "有人在反复试密码",
                        f"近 1 小时登录失败 {fails} 次，比平时多。系统会自动临时锁定可疑来源。")]
    return []


@check("acct.no_2fa", category="account", every=3600, label="老板或经理没开二次验证")
async def no_2fa(ctx: Ctx) -> list[Finding] | None:
    from poc_pharma.shared import runtime_flags, second_factor
    args: list[Any] = []
    try:
        async with await _conn() as conn:
            rows = await conn.fetch(
                "SELECT user_id, name, account, role FROM app_users WHERE role IN ('boss','manager') "
                "AND COALESCE(status,'active')='active'" + _ent_sql(ctx, "enterprise_id", args), *args)
    except Exception:  # noqa: BLE001
        return None
    missing: list[str] = []
    for r in rows:
        try:
            if not await second_factor.is_enabled(int(r["user_id"])):
                missing.append(staff_name(r["name"] or r["account"]))
        except Exception:  # noqa: BLE001
            return None
    if not missing:
        return []
    enforced = runtime_flags.is_on_for(ctx.eid, "FF_REQUIRE_2FA_BOSS", default=False)
    who = "、".join(missing[:5]) + (f" 等 {len(missing)} 人" if len(missing) > 5 else "")
    return [Finding("acct.no_2fa", "acct.no2fa", "medium" if enforced else "low", "有管理账号没开二次验证",
                    f"{who}还没开二次验证。建议在「个人资料 › 账户」里用手机验证器开启，密码被偷也登不进来。",
                    params={"n": len(missing)})]


@check("acct.disabled_session", category="account", every=900, label="停用员工还有有效会话")
async def disabled_session(ctx: Ctx) -> list[Finding] | None:
    from poc_pharma.shared import webauth
    args: list[Any] = []
    try:
        async with await _conn() as conn:
            rows = await conn.fetch(
                "SELECT user_id, name, account FROM app_users WHERE status='disabled' "
                "AND account NOT LIKE 'deleted-%'" + _ent_sql(ctx, "enterprise_id", args) + " LIMIT 500", *args)
    except Exception:  # noqa: BLE001
        return None
    out: list[Finding] = []
    for r in rows:
        uid = int(r["user_id"])
        try:
            h = await ctx.r.hgetall(f"qk_usess:{uid}") or {}
            mn = float(await ctx.r.get(f"qk_sess_min:{uid}") or 0)
        except Exception:  # noqa: BLE001
            return None
        live = 0
        import json as _json
        for _sid, raw in h.items():
            try:
                d = _json.loads(raw)
            except Exception:  # noqa: BLE001
                continue
            tok = str(d.get("tok") or "")
            if tok and float(d.get("created") or 0) >= mn and await ctx.r.exists(f"{webauth._SESS_PREFIX}{tok}"):
                live += 1
        if live:
            out.append(Finding("acct.disabled_session", f"acct.dis_sess:{uid}", "medium", "停用员工还有有效登录",
                               f"已停用的{staff_name(r['name'] or r['account'])}还有 {live} 个登录没失效。"
                               "可以让我把他踢下线（只影响他一个人）。", params={"uid": uid, "n": live}))
    return out


_SENSITIVE_GROUPS = ("price_edit", "biz_data", "company_files", "outreach", "customers")


@check("acct.broad_perm", category="account", every=1800, label="权限给得过大")
async def broad_perm(ctx: Ctx) -> list[Finding] | None:
    from poc_pharma.shared import runtime_flags
    out: list[Finding] = []
    if not runtime_flags.is_on_for(ctx.eid, "FF_RBAC"):
        out.append(Finding("acct.broad_perm", "acct.rbac_off", "medium", "权限管控关着",
                           "现在每位员工都能让 AI 同事做所有事（看经营数据、改价等）。"
                           "建议在「员工与权限」里打开权限管控。"))
    args: list[Any] = []
    try:
        async with await _conn() as conn:
            n_boss = int(await conn.fetchval(
                "SELECT count(*) FROM app_users WHERE role='boss' AND COALESCE(status,'active')='active'"
                + _ent_sql(ctx, "enterprise_id", args), *args) or 0)
            rows: list[Any] = []
            try:
                a2: list[Any] = []
                rows = await conn.fetch(
                    "SELECT subject, group_key FROM capability_policy WHERE allowed"
                    + _ent_sql(ctx, "enterprise_id", a2), *a2)
            except Exception:  # noqa: BLE001 - 表还没建（从没设过权限）
                rows = []
    except Exception:  # noqa: BLE001
        return None
    if n_boss > _env_int("ARGUS_MAX_BOSS", 2):
        out.append(Finding("acct.broad_perm", "acct.many_boss", "low", "老板账号偏多",
                           f"现在有 {n_boss} 个老板账号，老板能看能改所有东西。确认每一个都还需要。",
                           params={"n": n_boss}))
    try:
        from poc_pharma.shared import capability_policy as cp
        for r in rows:
            g = str(r["group_key"] or "")
            subj = str(r["subject"] or "")
            if g not in _SENSITIVE_GROUPS or g not in cp.GROUPS:
                continue
            if subj.startswith("role:"):
                role = subj[5:]
                if role in ("sales", "ops", "default") and not cp.default_allowed(role, g):
                    out.append(Finding("acct.broad_perm", f"acct.cap:{subj}:{g}", "low", "给员工放开了敏感能力",
                                       f"「{cp.ROLE_CN.get(role, role)}」角色被放开了「{cp.GROUPS[g][0]}」（出厂不开）。"
                                       "确认是有意为之。"))
            elif subj.startswith("user:"):
                out.append(Finding("acct.broad_perm", f"acct.cap:{subj}:{g}", "low", "给员工放开了敏感能力",
                                   f"有员工被单独放开了「{cp.GROUPS[g][0]}」。确认是有意为之。"))
    except Exception:  # noqa: BLE001
        pass
    return out


# ══════════ 3.2 隐私保护 ══════════
def _mine(ctx: Ctx, d: dict[str, Any]) -> bool:
    """限流留痕这一条算不算本企业的：单租户客户机整机就是这一家＝都算；中央多租户只认带着本企业号的那几条（原来整机的都算——别
    家企业的整库导出会被当成中央自家老板的事推给中央老板）。"""
    if not ctx.multi:
        return True
    v = d.get("eid")
    if ctx.eid is None or v is None:
        return False
    try:
        return int(v) == int(ctx.eid)
    except (TypeError, ValueError):
        return False


async def _export_cnt(ctx: Ctx, hours: int) -> int:
    """近 N 小时整库导出次数：单租户看整机计数（与原来一致）；中央多租户只看本企业的计数。"""
    if not ctx.multi:
        return await _cnt(ctx, "abuse", "export_bulk", hours)
    if ctx.eid is None:
        return 0
    from poc_pharma.shared.abuse_guard import ent_prefix
    return await _cnt(ctx, ent_prefix(ctx.eid), "export_bulk", hours)


@check("priv.bulk_export", category="privacy", every=300, scope="instance", label="短时间大量导出数据")
async def bulk_export(ctx: Ctx) -> list[Finding] | None:
    import json as _json
    try:
        logs = await ctx.r.lrange("abuse:log", 0, 199) or []
    except Exception:  # noqa: BLE001
        return None
    limited = 0
    for raw in logs:
        try:
            d = _json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        if (d.get("reason") == "export_bulk" and d.get("action") == "limit" and ctx.now - float(d.get("ts") or 0) < 86400
                and _mine(ctx, d)):
            limited += 1
    n = await _export_cnt(ctx, 24)
    if limited:
        return [Finding("priv.bulk_export", "priv.export", "high", "短时间内反复整库导出",
                        f"近 24 小时整库导出 {n} 次，已触发导出限流。只有老板账号能整库导出——"
                        "如果不是你本人，请立刻改密码并检查「设备与会话」。")]
    if n >= _env_int("ARGUS_EXPORT_DAY", 3):
        return [Finding("priv.bulk_export", "priv.export", "medium", "今天整库导出次数偏多",
                        f"近 24 小时整库导出 {n} 次。如果不是你本人操作，请检查「设备与会话」。")]
    return []


@check("priv.enc_key", category="privacy", every=3600, scope="instance", label="聊天记录加密钥匙")
async def enc_key(ctx: Ctx) -> list[Finding] | None:
    from poc_pharma.shared import backup_status, field_crypto
    out: list[Finding] = []
    if not field_crypto.encryption_on():
        out.append(Finding("priv.enc_key", "priv.enc_key", "high", "聊天记录没有加密",
                           "服务器上还没配聊天记录的加密钥匙，历史对话和平台授权以明文存放。请联系服务方上门配置。"))
    try:
        codes = backup_status.codes(await backup_status.read(ctx.r), ctx.now)
    except Exception:  # noqa: BLE001
        codes = []
    if "no_pass" in codes or "secrets_failed" in codes:
        out.append(Finding("priv.enc_key", "priv.key_backup", "medium", "加密钥匙没进备份",
                           "备份里没有聊天记录的加密钥匙：服务器坏了，已加密的历史对话会打不开。"
                           "请给备份配一个口令，或把钥匙抄到离线处。"))
    return out


@check("priv.delete_request", category="privacy", every=600, label="有人申请删除账户")
async def delete_request(ctx: Ctx) -> list[Finding] | None:
    args: list[Any] = []
    try:
        async with await _conn() as conn:
            rows = await conn.fetch(
                "SELECT ticket_id, created_at FROM approval_requests WHERE agent='account' AND status='PENDING' "
                "AND NOT COALESCE(is_test, FALSE)" + _ent_sql(ctx, "enterprise_id", args) + " LIMIT 50", *args)
    except Exception:  # noqa: BLE001
        return None
    return [Finding("priv.delete_request", f"priv.del_req:{int(r['ticket_id'])}", "medium", "有员工申请删除账户",
                    f"审批单 {int(r['ticket_id'])} 号：有员工申请删除自己的账户和个人资料，请在审批里处理。",
                    params={"ticket": int(r["ticket_id"])}, target="approvals") for r in rows]


# ══════════ 3.3 防攻击 ══════════
@check("atk.injection", category="attack", every=300, scope="instance", label="提示词注入尝试")
async def injection(ctx: Ctx) -> list[Finding] | None:
    n = await _cnt(ctx, "abuse", "inj_hit", 24)
    if n >= _env_int("ARGUS_INJ_HIGH", 30):
        sev = "high"
    elif n >= _env_int("ARGUS_INJ_MED", 5):
        sev = "medium"
    else:
        return []
    return [Finding("atk.injection", "atk.inj", sev, "有人试图用话术操控 AI",
                    f"近 24 小时拦下 {n} 次想让 AI 不守规矩的话术（比如让它忽略规定、泄露资料）。"
                    "系统已按规矩挡回，数据没有外泄。", params={"n": n})]


@check("atk.kefu_probe", category="attack", every=300, scope="instance", label="对外客服被套话")
async def kefu_probe(ctx: Ctx) -> list[Finding] | None:
    n = await _cnt(ctx, "abuse", "ann_probe", 24)
    sec = 0
    try:
        async with await _conn() as conn:
            sec = int(await conn.fetchval(
                "SELECT count(*) FROM audit_log WHERE event='secrecy_filtered' AND ts > now() - interval '24 hours'") or 0)
    except Exception:  # noqa: BLE001
        sec = 0
    if n >= _env_int("ARGUS_PROBE_DAY", 8) or sec >= 3:
        return [Finding("atk.kefu_probe", "atk.probe", "medium", "有人在套对外客服的话",
                        f"近 24 小时对外客服挡回 {n + sec} 次打探系统内部情况的提问，已按保密口径回复。")]
    return []


@check("atk.flood", category="attack", every=300, scope="instance", label="异常大量请求")
async def flood(ctx: Ctx) -> list[Finding] | None:
    bans = await _cnt(ctx, "abuse", "ip_ban", 1) + await _cnt(ctx, "abuse", "acct_ban", 1)
    scan = await _cnt(ctx, "abuse", "unauth_scan", 1)
    if bans or scan >= _env_int("ARGUS_SCAN_HOUR", 80):
        return [Finding("atk.flood", "atk.flood", "medium", "有异常的大量访问",
                        f"近 1 小时有 {scan} 次未登录的探测访问" + (f"，已临时封禁 {bans} 个可疑来源" if bans else "")
                        + "。封禁到点自动解除，正常用户不受影响。")]
    return []


@check("atk.webhook_sig", category="attack", every=300, scope="instance", label="回调签名失败")
async def webhook_sig(ctx: Ctx) -> list[Finding] | None:
    f = await _im_fields(ctx, 1)
    out = []
    for k, v in f.items():
        ch, _, kind = k.partition("|")
        if kind == "verify_fail" and v >= _env_int("ARGUS_SIG_HOUR", 20):
            out.append(Finding("atk.webhook_sig", f"atk.sig:{ch}", "medium", "有人冒充平台给系统发消息",
                               f"近 1 小时收到 {v} 条签名对不上的{_IM_CN.get(ch, ch)}消息，已全部拒收。"))
    return out


# ══════════ 3.4 系统运行 ══════════
_AGENT_CN = {"orchestrator": "Nova", "sales": "Aria", "client": "Iris", "cockpit": "Atlas",
             "concierge": "Ann", "secretary": "Esther"}


def _agent_health_urls() -> dict[str, str]:
    return {"orchestrator": os.getenv("ORCHESTRATOR_URL", "http://localhost:8104/ask"),
            "sales": os.getenv("SALES_URL", "http://sales:8000/ask"),
            "client": os.getenv("CLIENT_URL", "http://client:8000/ask"),
            "cockpit": os.getenv("COCKPIT_URL", "http://cockpit:8000/ask"),
            "concierge": os.getenv("CONCIERGE_URL", "http://concierge:8000/ask"),
            "secretary": str(os.getenv("SECRETARY_AGENT_URL") or os.getenv("ORCHESTRATOR_URL", "http://localhost:8104/ask"))}


async def _ping(url: str) -> bool:
    try:
        import httpx
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as c:
            r = await c.get(url.replace("/ask", "/health"))
            return r.status_code == 200
    except Exception:  # noqa: BLE001
        return False


@check("sys.health", category="system", every=300, scope="instance", label="服务健康")
async def health(ctx: Ctx) -> list[Finding] | None:
    import asyncio
    out: list[Finding] = []
    try:
        async with await _conn() as conn:
            await conn.fetchval("SELECT 1")
    except Exception:  # noqa: BLE001
        out.append(Finding("sys.health", "sys.db", "high", "数据库连不上",
                           "系统暂时读写不了数据，AI 同事可能答不上来。通常几分钟内会自动恢复，持续不恢复请联系服务方。"))
    urls = _agent_health_urls()
    keys = list(urls)
    res = await asyncio.gather(*[_ping(urls[k]) for k in keys], return_exceptions=True)
    misses = dict(await ctx.mem_get("health_miss", {}) or {})
    for k, ok in zip(keys, res):
        if ok is True:
            misses[k] = 0
            continue
        misses[k] = int(misses.get(k, 0)) + 1
        if misses[k] >= 2:
            out.append(Finding("sys.health", f"sys.agent:{k}", "medium", "有 AI 同事不在线",
                               f"{_AGENT_CN.get(k, k)} 连续两次检查都没有响应，系统会自动重启它。"))
    await ctx.mem_set("health_miss", misses)
    return out


@check("sys.channels", category="system", every=600, scope="instance", label="渠道连通")
async def channels(ctx: Ctx) -> list[Finding] | None:
    out: list[Finding] = []
    try:
        from poc_pharma.shared import feishu_provision
        st = await feishu_provision.unified_status()
        if st.get("configured") and not st.get("live") and not feishu_provision._is_net_error(str(st.get("why") or "")):
            bad = [r for r, why in (st.get("role_status") or {}).items() if why]
            names = "、".join(feishu_provision._ROLE_CN.get(r, r) for r in bad) or "部分同事"
            out.append(Finding("sys.channels", "sys.feishu", "high", "飞书连接异常",
                               f"{names}的飞书应用被飞书拒绝了（可能被删除、停用或密钥被重置）。"
                               "请到「系统上线 › 接入飞书」重新填写这几个应用的凭证。"))
    except Exception:  # noqa: BLE001
        pass
    f = await _im_fields(ctx, 1)
    agg: dict[str, int] = {}
    for k, v in f.items():
        ch, _, kind = k.partition("|")
        if kind in ("send_fail", "token_fail"):
            agg[ch] = agg.get(ch, 0) + v
    for ch, v in agg.items():
        if v >= _env_int("ARGUS_SEND_FAIL_HOUR", 10):
            out.append(Finding("sys.channels", f"sys.im:{ch}", "medium", "有渠道发消息失败",
                               f"近 1 小时{_IM_CN.get(ch, ch)}发送失败 {v} 次，客户或员工可能收不到回复。"))
    return out


@check("sys.backup", category="system", every=3600, scope="instance", label="备份")
async def backup(ctx: Ctx) -> list[Finding] | None:
    from poc_pharma.shared import backup_status
    st = await backup_status.read(ctx.r)
    last_ok = float(await ctx.mem_get("backup_last_ok", 0) or 0)
    if st:
        if st.get("ok"):
            last_ok = max(last_ok, float(st.get("ts") or 0))
            await ctx.mem_set("backup_last_ok", last_ok)
        codes = backup_status.codes(st, ctx.now)
        if "db_failed" in codes:
            return [Finding("sys.backup", "sys.backup", "high", "最近一次备份没做成",
                            "数据库备份失败了。请联系服务方查看服务器上的备份记录。")]
        if "stale" in codes:
            days = int((ctx.now - float(st.get("ts") or 0)) // 86400)
            return [Finding("sys.backup", "sys.backup", "medium", "很久没有新的备份",
                            f"已经 {days} 天没有新的备份记录，请检查服务器上的定时备份。")]
        if "media_failed" in codes or "kv_failed" in codes:
            return [Finding("sys.backup", "sys.backup", "low", "备份有一部分没做成",
                            "数据库备份正常，但素材或登录信息那部分没备份成功。")]
        return []
    if last_ok and ctx.now - last_ok > 2 * 86400:
        days = int((ctx.now - last_ok) // 86400)
        return [Finding("sys.backup", "sys.backup", "medium", "很久没有新的备份",
                        f"已经 {days} 天没有新的备份记录，请检查服务器上的定时备份。")]
    return []


@check("sys.disk", category="system", every=900, scope="instance", label="磁盘余量")
async def disk(ctx: Ctx) -> list[Finding] | None:
    import shutil
    free = None
    try:
        free = shutil.disk_usage("/").free / 1024 ** 3
    except Exception:  # noqa: BLE001
        free = None
    try:
        from poc_pharma.shared import kb_media
        h = kb_media.spill_health()
        if h.get("free_gb") is not None and not h.get("ram_disk"):
            free = min(free if free is not None else 1e9, float(str(h.get("free_gb") or 0)))
    except Exception:  # noqa: BLE001
        pass
    if free is None:
        return None
    crit, warn = _env_int("ARGUS_DISK_CRIT_GB", 3), _env_int("ARGUS_DISK_WARN_GB", 10)
    if free < crit:
        return [Finding("sys.disk", "sys.disk", "high", "服务器硬盘快满了",
                        f"只剩约 {free:.1f}GB。满了以后备份、上传、出片都会失败，请尽快清理或扩容。")]
    if free < warn:
        return [Finding("sys.disk", "sys.disk", "medium", "服务器硬盘空间不多",
                        f"只剩约 {free:.1f}GB，建议清理旧素材或扩容。")]
    return []


@check("sys.points", category="system", every=1800, label="积分余额")
async def points_bal(ctx: Ctx) -> list[Finding] | None:
    """只进 Argus 动态（info·不推送）——积分提醒原来的投递范围不动。"""
    from poc_pharma.shared import points_reminder
    bal = None
    try:
        if points_reminder._is_instance() and ctx.instance:
            d = await points_reminder.fetch_balance()
            bal = int(d["balance"]) if d else None
        elif ctx.eid is not None:
            from poc_pharma.shared import points
            bal = int((await points.points_state(int(ctx.eid))).get("balance") or 0)
    except Exception:  # noqa: BLE001
        return None
    if bal is None:
        return None
    line = max(points_reminder._levels() or [2000])
    if bal < line:
        return [Finding("sys.points", "sys.points", "info", "积分余额偏低",
                        f"积分余额剩 {bal:,}，低于提醒线 {line:,}（提醒已按原来的渠道发给你）。")]
    return []


@check("sys.kbvision", category="system", every=600, scope="instance", label="识别服务")
async def kbvision(ctx: Ctx) -> list[Finding] | None:
    from poc_pharma.shared import kb_vision
    if not kb_vision.local_configured(ctx.eid):
        return []
    ok = await kb_vision.local_available(ctx.eid)
    miss = 0 if ok else int(await ctx.mem_get("kbv_miss", 0) or 0) + 1
    await ctx.mem_set("kbv_miss", miss)
    if miss >= 2:
        return [Finding("sys.kbvision", "sys.kbv", "medium", "本机识别服务不可用",
                        "图片、扫描件、语音暂时只能用普通方式识别，识别效果会差一些。系统会自动重启它。")]
    return []


# ══════════ 3.5 价格红线 ══════════
_CH_CN = {"web": "网页/桌面对话", "feishu": "飞书", "wecom": "企业微信", "kefu": "对外客服", "whatsapp": "WhatsApp",
          "messenger": "Messenger", "instagram": "Instagram", "telegram": "Telegram", "other": "其他"}


@check("price.rx_blocked", category="price", every=600, label="受管制品价格被拦下")
async def rx_blocked(ctx: Ctx) -> list[Finding] | None:
    args: list[Any] = []
    flt = ""
    if ctx.multi:
        if ctx.eid is None:
            return []
        args.append(str(int(ctx.eid)))
        flt = f" AND fields->>'eid' = ${len(args)}"
    try:
        async with await _conn() as conn:
            rows = await conn.fetch(
                "SELECT COALESCE(fields->>'agent','') AS agent, COALESCE(fields->>'channel','') AS ch, count(*) AS n "
                "FROM audit_log WHERE event='rx_price_filtered' AND ts > now() - interval '24 hours'" + flt
                + " GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 20", *args)
    except Exception:  # noqa: BLE001
        return None
    total = sum(int(r["n"] or 0) for r in rows)
    if not total:
        return []
    from poc_pharma.shared.notify_format import agent_display
    parts = []
    for r in rows[:5]:
        who = agent_display(r["agent"]) if r["agent"] else "AI 同事"
        parts.append(f"{_CH_CN.get(str(r['ch']), '其他')}·{who if who != '系统' else 'AI 同事'} {int(r['n'])} 次")
    return [Finding("price.rx_blocked", "price.rx", "medium", "受管制品的价格被系统拦下了",
                    f"近 24 小时 {total} 次：" + "、".join(parts) + "。价格没有发出去；"
                    "这说明有人在问这类产品的价格，可以留意一下是谁、在哪个渠道。", params={"n": total})]


@check("price.redline_gap", category="price", every=21600, label="新品类没进保护名单")
async def redline_gap(ctx: Ctx) -> list[Finding] | None:
    from poc_pharma.shared import redline_health
    try:
        res = await redline_health.scan(ctx.eid)
    except Exception:  # noqa: BLE001
        return None
    if res.get("status") not in ("pending", "dirty"):
        return []
    n_bad, n_pend = len(res.get("mismatch") or []), len(res.get("pending") or [])
    parts = []
    if n_bad:
        parts.append(f"{n_bad} 个品类的名字和红线里的写法只差空格或符号，保护没生效")
    if n_pend:
        parts.append(f"{n_pend} 个品类还不在价格红线内")
    return [Finding("price.redline_gap", "price.redline", "medium", "有品类还没进价格红线",
                    "；".join(parts) + "。请到「知识库 › 价格红线」看一眼：要保密价格的加进去，不需要的点「无需保护」。",
                    target="kb")]


# ══════════ 3.6 对外授权 ══════════
_BAD_KINDS = ("token_invalid", "permission_missing", "wx_bad_credentials", "wx_ip_whitelist", "wx_unverified",
              "wecom_no_contact", "wecom_ip")


def _days_left(exp: float, now: float) -> int:
    return max(1, int((exp - now) // 86400))


@check("auth.channels", category="auth", every=1800, label="海外通道授权")
async def auth_channels(ctx: Ctx) -> list[Finding] | None:
    if ctx.eid is None:
        return []
    try:
        from poc_pharma.channels import base as cb
        from poc_pharma.channels import creds
        pubs = await creds.load_all_public(int(ctx.eid))
    except Exception:  # noqa: BLE001
        return None
    out = []
    for ch, pub in (pubs or {}).items():
        name = cb.CHANNEL_NAMES.get(ch, ch)
        lc = pub.get("last_check") or {}
        if str(lc.get("kind") or "") in _BAD_KINDS:
            out.append(Finding("auth.channels", f"auth.broken:{ch}", "high", "海外通道连接异常",
                               f"{name} 的授权已失效，消息收发不了。请在「系统状态 › 消息渠道」里重新连接。"))
            continue
        exp = float(pub.get("expires_at") or 0)
        if exp and 0 < exp - ctx.now < 7 * 86400:
            out.append(Finding("auth.channels", f"auth.exp:{ch}", "medium", "海外通道授权快到期",
                               f"{name} 的授权将在 {_days_left(exp, ctx.now)} 天后到期，请在「系统状态 › 消息渠道」里重新授权。"))
    return out


@check("auth.publish", category="auth", every=1800, label="发布平台授权")
async def auth_publish(ctx: Ctx) -> list[Finding] | None:
    if ctx.eid is None:
        return []
    try:
        from poc_pharma.channels import creds
        from poc_pharma.channels import publish_connect as pc
        pubs = await creds.load_all_publish_public(int(ctx.eid))
    except Exception:  # noqa: BLE001
        return None
    rev = {v: k for k, v in pc.CRED_KEY.items()}
    out = []
    for key, pub in (pubs or {}).items():
        p = rev.get(key, key)
        name = pc.PLATFORM_NAMES.get(p, p)
        lc = pub.get("last_check") or {}
        if str(lc.get("kind") or "") in _BAD_KINDS:
            out.append(Finding("auth.publish", f"auth.pubbroken:{key}", "high", "发布平台连接异常",
                               f"{name} 的发布授权已失效，自动发布会失败。请在「内容中心 › 发布渠道」里重新连接。"))
            continue
        exp = float(pub.get("expires_at") or 0) or float((pub.get("assets") or {}).get("refresh_expires_at") or 0)
        if exp and 0 < exp - ctx.now < 7 * 86400:
            out.append(Finding("auth.publish", f"auth.pubexp:{key}", "medium", "发布平台授权快到期",
                               f"{name} 的发布授权将在 {_days_left(exp, ctx.now)} 天后到期，请在「内容中心 › 发布渠道」里重新授权。"))
    return out


@check("auth.mcp", category="auth", every=900, label="公司文件接入")
async def auth_mcp(ctx: Ctx) -> list[Finding] | None:
    if ctx.eid is None:
        return []
    try:
        from poc_pharma.shared import mcp_gateway
        from poc_pharma.shared import mcp_registry as reg
        frozen = await mcp_gateway.frozen_map(int(ctx.eid))
        calls = await mcp_gateway.recent_calls(int(ctx.eid), 50)
    except Exception:  # noqa: BLE001
        return None
    out = []
    for sid, spec in reg.SERVERS.items():
        srv_frozen, _tools = mcp_gateway.frozen_state(spec, frozen)
        if srv_frozen:
            out.append(Finding("auth.mcp", f"auth.mcp:{sid}", "high", "公司文件接入被安全冻结",
                               "公司文件接入的程序和登记时对不上，系统已自动停用它，文件不会被读取。请联系服务方核对。"))
    fails = sum(1 for c in calls if not c.get("ok") and ctx.now - float(c.get("ts") or 0) < 3600)
    if fails >= _env_int("ARGUS_MCP_FAIL_HOUR", 5):
        out.append(Finding("auth.mcp", "auth.mcp:calls", "medium", "公司文件接入频繁失败",
                           f"近 1 小时读取公司文件失败 {fails} 次，可能是连接信息过期或服务器不可用。"))
    return out


# ══════════ 3.8 员工异常（默认关·老板在 Argus 页面打开）══════════
CUSTOMER_TOOLS = ("get_customer_profile", "lookup_customer_by_id", "vip_customer_brief", "analyze_customers",
                  "list_follow_up_gaps")


def _night_window(now: float) -> tuple[float, float, str]:
    """最近一个已开始的「深夜」（本地 23:00–次日 06:00）→ (起, 止, 日期标签)。"""
    from datetime import datetime, timedelta

    from poc_pharma.shared import clock
    tz = clock.tz()
    t = datetime.fromtimestamp(now, tz)
    start = t.replace(hour=23, minute=0, second=0, microsecond=0)
    if t.hour < 23:
        start -= timedelta(days=1)
    end = start + timedelta(hours=7)
    return start.timestamp(), end.timestamp(), start.strftime("%Y%m%d")


@check("staff.night_views", category="staff", every=1800, optional="staff_watch", label="深夜大量查看客户资料")
async def night_views(ctx: Ctx) -> list[Finding] | None:
    s, e, tag = _night_window(ctx.now)
    args: list[Any] = [s, e, list(CUSTOMER_TOOLS)]
    flt = ""
    if ctx.multi:
        if ctx.eid is None:
            return []
        args.append(int(ctx.eid))
        flt = f" AND u.enterprise_id = ${len(args)}"
    try:
        async with await _conn() as conn:
            rows = await conn.fetch(
                "SELECT a.fields->>'operator' AS op, max(u.name) AS name, count(*) AS n FROM audit_log a "
                "LEFT JOIN app_users u ON u.feishu_open_id = a.fields->>'operator' "
                "WHERE a.event='tool_used' AND a.ts >= to_timestamp($1) AND a.ts < to_timestamp($2) "
                "AND a.fields->>'tool' = ANY($3::text[]) AND COALESCE(a.fields->>'operator','') <> ''" + flt
                + " GROUP BY 1 ORDER BY 3 DESC LIMIT 20", *args)
    except Exception:  # noqa: BLE001
        return None
    lim = _env_int("ARGUS_NIGHT_VIEWS", 20)
    out = []
    import hashlib
    for r in rows:
        n = int(r["n"] or 0)
        if n < lim:
            continue
        oh = hashlib.sha256(str(r["op"]).encode()).hexdigest()[:10]
        out.append(Finding("staff.night_views", f"staff.night:{oh}:{tag}", "medium", "有员工深夜大量查看客户资料",
                           f"{staff_name(r['name'])} 在深夜（23 点到早上 6 点）查看客户资料 {n} 次。"
                           "可能是加班，也可能需要留意。", params={"n": n}, ttl=3 * 86400))
    return out


@check("staff.bulk_export", category="staff", every=600, scope="instance", optional="staff_watch",
       label="短时间大量导出")
async def staff_export(ctx: Ctx) -> list[Finding] | None:
    import hashlib
    import json as _json
    try:
        logs = await ctx.r.lrange("abuse:log", 0, 199) or []
    except Exception:  # noqa: BLE001
        return None
    by: dict[str, int] = {}
    for raw in logs:
        try:
            d = _json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        if (d.get("reason") == "export_bulk" and d.get("action") == "limit" and ctx.now - float(d.get("ts") or 0) < 86400
                and _mine(ctx, d)):
            who = str(d.get("who") or "")
            by[who] = by.get(who, 0) + 1
    return [Finding("staff.bulk_export", f"staff.export:{hashlib.sha256(w.encode()).hexdigest()[:10]}", "medium",
                    "有账号短时间内大量导出", f"账号 {staff_name(w)} 近 24 小时触发了导出限流（{n} 次）。",
                    ttl=86400) for w, n in by.items()]


# ── 事件型发现的几个固定标题（由别的模块投进收件箱·这里集中写清楚给 i18n 与报告用）──
EVENT_TITLES = {
    "acct.login": ("老板账号在新设备上登录", "管理账号在新的国家或地区登录", "员工账号在新设备上登录",
                   "员工账号在新的国家或地区登录"),
    "acct.idle": ("有员工账号长期没登录",),
    "atk.kefu_cap": ("对外客服今天的名额已用完",),
    "atk.kefu_points": ("对外客服因积分用尽暂停",),   # 计费只按积分：对外客服按积分扣，积分用尽暂停答复（kefu_budget）
    "auth.revoked": ("海外通道授权已被撤销", "发布平台授权已被撤销"),
    "staff.monitor": ("员工行为告警",),
}

__all__ = ["CUSTOMER_TOOLS", "EVENT_TITLES", "outside", "staff_name"]
_ = argus   # 让 import 关系显式（检查都登记在 argus 引擎里）
