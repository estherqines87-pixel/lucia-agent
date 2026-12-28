"""Argus · 安全与隐私值守——巡查引擎（客户版第 7 位 AI 同事）。

只做确定性的规则巡查（不用大模型、不扣积分）：
  · 周期检查：各检查项登记在 `@check(...)`（argus_checks 等模块），每轮按各自最短间隔跑，返回「发现」列表或 None（判不了）；
  · 外部事件：任何容器 `await signal(eid, Finding(...))` 往收件箱投一条小 JSON（只是 LPUSH），main 里的循环每 20 秒收一次；
  · 去重 / 恢复：同一去重键在恢复前只推一次；升级（medium→high）再推一次；周期检查不再返回某键 = 恢复，
    当初推送过的说一句「已恢复」；事件型发现到期自动归档（不推「已恢复」）；
  · 推送：high / medium 立即推（argus_notify·只给老板）；low 只进动态与体检报告；info 只记动态。

存储（缓存库·按企业分键·单租户后缀为空）：
  argus{sfx}:open   hash 去重键 → 当前未恢复的发现
  argus{sfx}:feed   list 动态流（发现 / 已恢复）最多 1000 条，读时只取近 35 天
  argus{sfx}:last   hash 检查代号 → 上次跑的时间
  argus{sfx}:mem    hash 检查自己的记忆（如最后一次备份成功的时间）
  argus{sfx}:settings hash 老板在 Argus 页面上的设置（员工异常默认关）
  argus:inbox       list 外部事件收件箱（全实例共用·每条带企业号）
只存元数据和人话：不存聊天原文、不存价格。

多租户中央：按企业跑；「本机级」检查（攻击计数、回调验签、服务健康、磁盘、备份、识别容器、加密钥匙）只给中央自家企业。
全部 fail-soft：任何一项检查出错 → 当它「判不了」（不动它已有的发现）；引擎本身出错绝不影响 main。
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import os
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

AGENT = "argus"
NAME = "Argus"
TITLE = "安全值守"

CATEGORIES: dict[str, str] = {
    "account": "账号安全", "privacy": "隐私保护", "attack": "防攻击", "system": "系统运行",
    "price": "价格红线", "auth": "对外授权", "settings": "安全设置", "staff": "员工异常",
}
SEV_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3}
PUSH_MIN = 2                       # medium 及以上推送
FEED_MAX = 1000
FEED_DAYS = 35
INBOX_KEY = "argus:inbox"            # 高优先：high / medium 与「标恢复」（真告警不能被挤掉）
INBOX_MAX = 2000
INBOX_LOW_KEY = "argus:inbox:low"    # 低优先：low / info（满了先丢这边最旧的）
INBOX_LOW_MAX = 500
_DEFAULT_INTERVAL = 300

# 检查模块（逐个导入·导不到的跳过——某个模块坏了不拖垮整个引擎）
CHECK_MODULES: tuple[str, ...] = (
    "poc_pharma.shared.argus_checks",      # 账号 / 隐私 / 防攻击 / 系统 / 价格红线 / 对外授权 / 员工异常
    "poc_pharma.shared.argus_changes",     # A 安全开关与权限变更 + C 审计链自检
    "poc_pharma.shared.argus_kbscan",      # E 敏感文件没标密级
    "poc_pharma.shared.argus_retention",   # D 个人信息到期
    "poc_pharma.shared.privacy_requests",  # K 客户的个人信息请求
    "poc_pharma.shared.share_audit",       # G 公开分享链接
    "poc_pharma.shared.argus_keys",        # H 钥匙用太久
    "poc_pharma.shared.backup_verify",     # J 备份试恢复（读宿主脚本写的结果）
    "poc_pharma.shared.argus_outbound",    # 对外回复里出现个人信息（Ann 对外面出口只计数）
    "poc_pharma.shared.lockdown",          # 紧急锁定记录对账（缓存库被删 → 自动重新锁上 + 高危告警）
    "poc_pharma.shared.attack_drill",      # 常设攻防演练（每 7 天·企业开关 FF_ATTACK_DRILL 出厂关）
)


@dataclass
class Finding:
    """一条发现。title=固定中文标题（界面三语词典里有译文）；detail=给老板看的人话（不含价格/原文/密钥）。"""
    code: str
    key: str
    severity: str
    title: str
    detail: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    ttl: int = 0                     # >0 = 事件型：这么多秒后自动归档（不推「已恢复」）
    target: str = ""                 # 点了去哪页（空=安全值守页）

    def __post_init__(self) -> None:
        if self.severity not in SEV_RANK:
            self.severity = "low"
        self.key = str(self.key or self.code)[:160]
        self.title = str(self.title or "")[:80]
        self.detail = str(self.detail or "")[:600]


@dataclass
class CheckSpec:
    code: str
    category: str
    every: int
    scope: str                       # enterprise / instance（本机级）
    fn: Callable[[Ctx], Awaitable[list[Finding] | None]]
    label: str = ""
    optional: str = ""               # 需要老板打开的设置名（如 staff_watch）；空=常开


_REGISTRY: dict[str, CheckSpec] = {}


def check(code: str, *, category: str, every: int = _DEFAULT_INTERVAL, scope: str = "enterprise",
          label: str = "", optional: str = "") -> Callable[[Any], Any]:
    """登记一项周期检查。fn(ctx) → 发现列表（可空=一切正常）或 None（这轮判不了·不动已有发现）。"""
    if category not in CATEGORIES:
        raise ValueError(f"unknown category {category}")

    def deco(fn: Any) -> Any:
        _REGISTRY[code] = CheckSpec(code=code, category=category, every=max(30, int(every)),
                                    scope=scope, fn=fn, label=label, optional=optional)
        return fn
    return deco


_LOADED = {"done": False}


def load_checks() -> dict[str, CheckSpec]:
    if not _LOADED["done"]:
        _LOADED["done"] = True
        for m in CHECK_MODULES:
            try:
                importlib.import_module(m)
            except Exception as exc:  # noqa: BLE001 - 单个模块坏了/还没有 → 跳过
                print(f"[argus] 检查模块跳过 {m.rsplit('.', 1)[-1]}: {type(exc).__name__}")
    return dict(_REGISTRY)


def category_of(code: str) -> str:
    spec = _REGISTRY.get(code)
    if spec is not None:
        return spec.category
    head = str(code or "").split(".", 1)[0]
    return {"acct": "account", "priv": "privacy", "atk": "attack", "sys": "system", "price": "price",
            "auth": "auth", "chg": "settings", "chk": "settings", "staff": "staff", "kb": "privacy",
            "ret": "privacy", "req": "privacy", "share": "privacy", "keys": "auth", "lock": "settings",
            "kick": "account"}.get(head, "system")


def enabled() -> bool:
    return (os.getenv("ARGUS_ENABLED", "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def interval() -> int:
    try:
        return max(60, int(os.getenv("ARGUS_INTERVAL_SEC", str(_DEFAULT_INTERVAL))))
    except ValueError:
        return _DEFAULT_INTERVAL


# ── 缓存库 ────────────────────────────────────────────────────────────────────
_redis_cli: Any = None


async def redis() -> Any:
    global _redis_cli
    if _redis_cli is None:
        import redis.asyncio as aioredis
        _redis_cli = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                                       decode_responses=True, socket_connect_timeout=2, socket_timeout=3)
    return _redis_cli


async def sfx_for(eid: Any) -> str | None:
    """企业键后缀：单租户 ""（本机那一家）；多租户 ":{eid}"；多租户没企业号 → None（不读不写）。"""
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        return ""
    try:
        return f":{int(eid)}" if eid is not None and int(eid) > 0 else None
    except (TypeError, ValueError):
        return None


def _k(name: str, sfx: str) -> str:
    return f"argus{sfx}:{name}"


@dataclass
class Ctx:
    eid: int | None
    sfx: str
    multi: bool
    instance: bool                   # 本机级数据可用（单租户 / 中央自家企业）
    now: float
    r: Any
    settings: dict[str, str] = field(default_factory=dict)
    lock: tuple[str, str] | None = None   # 本轮持有的轮次锁（键, 令牌）——跑检查前续期用

    async def mem_get(self, name: str, default: Any = None) -> Any:
        try:
            raw = await self.r.hget(_k("mem", self.sfx), name)
            return json.loads(raw) if raw else default
        except Exception:  # noqa: BLE001
            return default

    async def mem_set(self, name: str, value: Any) -> None:
        try:
            await self.r.hset(_k("mem", self.sfx), name, json.dumps(value, ensure_ascii=False, default=str))
        except Exception:  # noqa: BLE001
            pass


async def make_ctx(eid: Any, r: Any = None, now: float | None = None) -> Ctx | None:
    from poc_pharma.shared import tenant
    sfx = await sfx_for(eid)
    if sfx is None:
        return None
    multi = await tenant.is_multi_tenant()
    r = r or await redis()
    e = None
    try:
        e = int(eid) if eid is not None else None
    except (TypeError, ValueError):
        e = None
    if e is None and not multi:
        e = await tenant.own_eid()
    ctx = Ctx(eid=e, sfx=sfx, multi=multi, instance=(not multi) or tenant.is_home(e),
              now=now if now is not None else time.time(), r=r)
    ctx.settings = await get_settings(ctx)
    return ctx


# ── 设置（老板在页面上改）──────────────────────────────────────────────────────
SETTINGS_DEFAULTS = {"staff_watch": "0", "activity_by_argus": "0"}   # activity_by_argus=活跃度记录是 Argus 打开的


async def get_settings(ctx_or_eid: Any) -> dict[str, str]:
    sfx: str
    if isinstance(ctx_or_eid, Ctx):
        r, sfx = ctx_or_eid.r, ctx_or_eid.sfx
    else:
        s0 = await sfx_for(ctx_or_eid)
        if s0 is None:
            return dict(SETTINGS_DEFAULTS)
        sfx, r = s0, await redis()
    try:
        raw = await r.hgetall(_k("settings", sfx)) or {}
    except Exception:  # noqa: BLE001
        raw = {}
    out = dict(SETTINGS_DEFAULTS)
    out.update({str(k): str(v) for k, v in raw.items() if k in SETTINGS_DEFAULTS})
    if "staff_watch" not in raw:
        # 合并复核：升级前已打开员工行为告警（FF_MONITOR_ALERTS）的老客户，老板还没在安全值守页表过态→ 沿用原来的选择，告警照常
        # 到老板（原来这里一律当关，升级后告警静默消失）。员工知情义务在原开关打开时已告知。
        try:
            from poc_pharma.shared import runtime_flags
            if runtime_flags.is_on("FF_MONITOR_ALERTS"):
                out["staff_watch"] = "1"
        except Exception:  # noqa: BLE001
            pass
    return out


async def set_setting(eid: Any, name: str, value: bool, *, by: str = "") -> dict[str, str]:
    if name not in SETTINGS_DEFAULTS:
        raise ValueError("unknown setting")
    sfx = await sfx_for(eid)
    if sfx is None:
        raise ValueError("no enterprise")
    r = await redis()
    await r.hset(_k("settings", sfx), name, "1" if value else "0")
    _audit("argus_setting", setting=name, on=bool(value), by=str(by)[:40])
    return await get_settings(eid)


def setting_on(ctx: Ctx, name: str) -> bool:
    return str(ctx.settings.get(name, SETTINGS_DEFAULTS.get(name, "0"))) == "1"


# ── 发现的存取 ────────────────────────────────────────────────────────────────
def _rec(f: Finding, now: float, *, first: float | None = None, pushed: bool = False,
         count: int = 1) -> dict[str, Any]:
    d = asdict(f)
    d.update(category=category_of(f.code), first=first if first is not None else now, last=now,
             pushed=bool(pushed), count=int(count))
    if f.ttl:
        d["expires"] = (first if first is not None else now) + int(f.ttl)
    return d


async def open_findings(eid: Any, r: Any = None) -> list[dict[str, Any]]:
    sfx = await sfx_for(eid)
    if sfx is None:
        return []
    r = r or await redis()
    try:
        raw = await r.hgetall(_k("open", sfx)) or {}
    except Exception:  # noqa: BLE001
        return []
    out = []
    for _k2, v in raw.items():
        try:
            out.append(json.loads(v))
        except Exception:  # noqa: BLE001
            continue
    out.sort(key=lambda d: (-SEV_RANK.get(str(d.get("severity")), 0), -float(d.get("last") or 0)))
    return out


async def _feed_add(ctx: Ctx, kind: str, rec: dict[str, Any]) -> None:
    try:
        item = {"ts": round(ctx.now, 3), "type": kind, "code": rec.get("code"), "key": rec.get("key"),
                "severity": rec.get("severity"), "title": rec.get("title"), "detail": rec.get("detail"),
                "category": rec.get("category") or category_of(str(rec.get("code") or "")),
                "params": rec.get("params") or {}, "pushed": bool(rec.get("pushed"))}
        await ctx.r.lpush(_k("feed", ctx.sfx), json.dumps(item, ensure_ascii=False, default=str))
        await ctx.r.ltrim(_k("feed", ctx.sfx), 0, FEED_MAX - 1)
    except Exception:  # noqa: BLE001
        pass


async def feed(eid: Any, *, limit: int = 100, days: int = FEED_DAYS, r: Any = None) -> list[dict[str, Any]]:
    sfx = await sfx_for(eid)
    if sfx is None:
        return []
    r = r or await redis()
    try:
        rows = await r.lrange(_k("feed", sfx), 0, FEED_MAX - 1) or []
    except Exception:  # noqa: BLE001
        return []
    cut = time.time() - max(1, int(days)) * 86400
    out = []
    for raw in rows:
        try:
            d = json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        if float(d.get("ts") or 0) >= cut:
            out.append(d)
        if len(out) >= max(1, int(limit)):
            break
    return out


def push_text(rec: dict[str, Any], *, recovered: bool = False) -> str:
    """推送正文（中文·署名由 argus_notify 加）。「标题：详情」——通知中心按冒号切成标题与摘要。"""
    title = str(rec.get("title") or "")
    if recovered:
        return f"已恢复：{title}"
    det = str(rec.get("detail") or "").strip()
    return f"{title}：{det}" if det else title


async def _push(ctx: Ctx, rec: dict[str, Any], *, recovered: bool = False) -> bool:
    try:
        from poc_pharma.shared import argus_notify
        return bool(await argus_notify.deliver(ctx.eid, push_text(rec, recovered=recovered),
                                               severity=str(rec.get("severity") or "")))
    except Exception as exc:  # noqa: BLE001
        print(f"[argus] 推送失败(忽略): {type(exc).__name__}")
        return False


async def raise_finding(ctx: Ctx, f: Finding) -> dict[str, Any]:
    """新发现 / 已在的发现刷新。返回存下的记录。
    员工异常类（category=staff）受老板的「员工异常」开关管：关着 → 不记不推（快照计数与页面开关一致）。
    新发现用 HSETNX 原子占位——多个进程 / 「立即巡查」与定时轮同时命中同一条时只有一个会推送。"""
    key = _k("open", ctx.sfx)
    if category_of(f.code) == "staff" and not setting_on(ctx, "staff_watch"):
        return _rec(f, ctx.now)
    try:
        raw = await ctx.r.hget(key, f.key)
    except Exception:  # noqa: BLE001
        raw = None
    old = None
    if raw:
        try:
            old = json.loads(raw)
        except Exception:  # noqa: BLE001
            old = None
    if old is None:
        rec = _rec(f, ctx.now)
        blob = json.dumps(rec, ensure_ascii=False, default=str)
        try:
            created = bool(await ctx.r.hsetnx(key, f.key, blob))
        except Exception:  # noqa: BLE001 - 缓存库不支持 / 抖动：退回普通写（宁可偶尔多推一次，不吞新发现）
            created = True
            await ctx.r.hset(key, f.key, blob)
        if not created:                       # 别的进程刚抢先记下这一条 → 按「已在」处理（不重复推）
            raw2 = await ctx.r.hget(key, f.key)
            try:
                old = json.loads(raw2) if raw2 else {}
            except Exception:  # noqa: BLE001
                old = {}
        else:
            if SEV_RANK[f.severity] >= PUSH_MIN:
                rec["pushed"] = await _push(ctx, rec)
                if rec["pushed"]:
                    await ctx.r.hset(key, f.key, json.dumps(rec, ensure_ascii=False, default=str))
            await _feed_add(ctx, "found", rec)
            await _vendor(ctx, rec, raised=True)
            return rec
    old = old or {}
    escalated = SEV_RANK[f.severity] > SEV_RANK.get(str(old.get("severity")), 0)
    rec = _rec(f, ctx.now, first=float(old.get("first") or ctx.now), pushed=bool(old.get("pushed")),
               count=int(old.get("count") or 1) + 1)
    if escalated and SEV_RANK[f.severity] >= PUSH_MIN:
        rec["pushed"] = await _push(ctx, rec) or rec["pushed"]
        await _feed_add(ctx, "escalated", rec)
        await _vendor(ctx, rec, raised=True)
    await ctx.r.hset(key, f.key, json.dumps(rec, ensure_ascii=False, default=str))
    return rec


async def resolve(ctx: Ctx, key: str, *, silent: bool = False) -> bool:
    try:
        raw = await ctx.r.hget(_k("open", ctx.sfx), key)
    except Exception:  # noqa: BLE001
        return False
    if not raw:
        return False
    try:
        rec = json.loads(raw)
    except Exception:  # noqa: BLE001
        rec = {"key": key, "code": "", "title": ""}
    # 只有真把这一条从「未处理」里摘掉的那一次才往下走（HDEL 原子·返回删掉几个）——定时轮与收件箱「标恢复」同时 resolve 同一
    # 条时，原来两边都会记一条「已恢复」、给老板推两遍。
    try:
        removed = int(await ctx.r.hdel(_k("open", ctx.sfx), key) or 0)
    except Exception:  # noqa: BLE001
        return False
    if removed <= 0:
        return False
    await _feed_add(ctx, "archived" if silent else "recovered", rec)
    await _vendor(ctx, rec, raised=False)
    if rec.get("pushed") and not silent:
        await _push(ctx, rec, recovered=True)
    return True


async def _vendor(ctx: Ctx, rec: dict[str, Any], *, raised: bool) -> None:
    """第 L 项：会影响服务的运维问题同步给服务方（只带类型与时间·安全隐私细节不同步·见 argus_vendor）。绝不抛。"""
    try:
        from poc_pharma.shared import argus_vendor
        if raised:
            await argus_vendor.on_raise(ctx.eid, rec)
        else:
            await argus_vendor.on_resolve(ctx.eid, rec)
    except Exception:  # noqa: BLE001
        pass


# ── 外部事件收件箱 ─────────────────────────────────────────────────────────────
async def signal(eid: Any, f: Finding | None = None, *, resolve_key: str = "", r: Any = None) -> bool:
    """任何容器都可调：往收件箱投一条（main 每 20 秒处理）。resolve_key 给了 = 把那个发现标恢复。绝不抛。
    Argus 关着（ARGUS_ENABLED=0）→ 返回 False：调用方据此走原来的提醒路（改道过来的老提醒不会丢）。
    high / medium 与「标恢复」进高优先队列；low / info 进低优先队列（满了先丢它，真告警不被挤掉）。"""
    if not enabled():
        return False
    try:
        item: dict[str, Any] = {"eid": int(eid) if eid is not None else None, "ts": time.time()}
        if f is not None:
            item["f"] = asdict(f)
        if resolve_key:
            item["resolve"] = str(resolve_key)[:160]
        if "f" not in item and "resolve" not in item:
            return False
        r = r or await redis()
        low = f is not None and SEV_RANK.get(f.severity, 1) < PUSH_MIN and not resolve_key
        qkey, qmax = (INBOX_LOW_KEY, INBOX_LOW_MAX) if low else (INBOX_KEY, INBOX_MAX)
        await r.lpush(qkey, json.dumps(item, ensure_ascii=False, default=str))
        await r.ltrim(qkey, 0, qmax - 1)
        return True
    except Exception:  # noqa: BLE001
        return False


def signal_nowait(eid: Any, f: Finding | None = None, *, resolve_key: str = "") -> None:
    try:
        loop = asyncio.get_running_loop()
        t = loop.create_task(signal(eid, f, resolve_key=resolve_key))
        _BG.add(t)
        t.add_done_callback(_BG.discard)
    except Exception:  # noqa: BLE001
        pass


_BG: set[Any] = set()


async def process_inbox(r: Any = None, limit: int = 200) -> int:
    """先收高优先队列、再收低优先队列。"""
    r = r or await redis()
    n = 0
    queues = [INBOX_KEY, INBOX_LOW_KEY]
    for _ in range(max(1, int(limit))):
        raw = None
        while queues and not raw:
            try:
                raw = await r.rpop(queues[0])
            except Exception:  # noqa: BLE001
                raw = None
            if not raw:
                queues.pop(0)
        if not raw:
            break
        try:
            item = json.loads(raw)
            ctx = await make_ctx(item.get("eid"), r=r)
            if ctx is None:
                continue
            if item.get("f"):
                fd: dict[str, Any] = dict(item["f"])
                f = Finding(code=str(fd.get("code") or ""), key=str(fd.get("key") or ""),
                            severity=str(fd.get("severity") or "low"), title=str(fd.get("title") or ""),
                            detail=str(fd.get("detail") or ""), params=dict(fd.get("params") or {}),
                            ttl=int(fd.get("ttl") or 0), target=str(fd.get("target") or ""))
                await raise_finding(ctx, f)
            if item.get("resolve"):
                await resolve(ctx, str(item["resolve"]))
            n += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[argus] 收件箱一条处理失败(丢弃): {type(exc).__name__}")
    return n


# ── 一轮巡查 ──────────────────────────────────────────────────────────────────
async def _archive_expired(ctx: Ctx, opened: list[dict[str, Any]]) -> None:
    for rec in opened:
        exp = float(rec.get("expires") or 0)
        if exp and exp <= ctx.now:
            await resolve(ctx, str(rec.get("key")), silent=True)


def _txt(v: Any) -> str:
    return v.decode("utf-8", "ignore") if isinstance(v, (bytes, bytearray)) else str(v or "")


CHECK_TIMEOUT = 60      # 单项检查最长秒数
ROUND_LOCK_SEC = 3 * CHECK_TIMEOUT   # 轮次锁时长：每跑一项检查前续到这么长（够一项检查 + 处理发现）


async def run_round(eid: Any, *, force: bool = False, only: tuple[str, ...] = (), r: Any = None,
                    now: float | None = None) -> dict[str, Any]:
    """跑一轮（只跑到点的检查·force=全部）。返回 {ran, found, resolved, unknown, busy}。绝不抛。
    同一企业同一时刻只跑一轮（按企业的轮次锁·跨进程）：定时轮与「立即巡查」撞上时后来的那个直接返回 busy。"""
    out: dict[str, Any] = {"ran": [], "found": 0, "resolved": 0, "unknown": [], "busy": False}
    ctx = await make_ctx(eid, r=r, now=now)
    if ctx is None:
        return out
    lock_key = _k("round", ctx.sfx)
    token = secrets.token_hex(8)
    try:
        got = await ctx.r.set(lock_key, token, nx=True, ex=ROUND_LOCK_SEC)
    except Exception:  # noqa: BLE001 - 缓存库抖动：照跑（新发现另有 HSETNX 原子占位兜底）
        got = True
    if not got:
        out["busy"] = True
        return out
    ctx.lock = (lock_key, token)
    try:
        return await _run_round_locked(ctx, out, force=force, only=only)
    finally:
        ctx.lock = None
        try:   # 只删自己那把（锁过期后别人拿到的新锁不能被这里删掉）
            if _txt(await ctx.r.get(lock_key)) == token:
                await ctx.r.delete(lock_key)
        except Exception:  # noqa: BLE001
            pass


async def _renew_lock(ctx: Ctx) -> None:
    """每跑一项检查前续一下轮次锁（原来锁 180 秒，而一轮十几项检查每项最长 60 秒——跑到一半锁就过期，「立即巡查」能再起一轮并
    发跑）。只续自己那把。绝不抛。"""
    lk = getattr(ctx, "lock", None)
    if not lk:
        return
    try:
        if _txt(await ctx.r.get(lk[0])) == lk[1]:
            await ctx.r.expire(lk[0], ROUND_LOCK_SEC)
    except Exception:  # noqa: BLE001
        pass


async def _run_round_locked(ctx: Ctx, out: dict[str, Any], *, force: bool, only: tuple[str, ...]) -> dict[str, Any]:
    specs = load_checks()
    try:
        last = await ctx.r.hgetall(_k("last", ctx.sfx)) or {}
    except Exception:  # noqa: BLE001
        last = {}
    opened = await open_findings(ctx.eid, r=ctx.r)
    await _archive_expired(ctx, opened)
    opened = [o for o in opened if not (float(o.get("expires") or 0) and float(o["expires"]) <= ctx.now)]
    for code, spec in specs.items():
        if only and code not in only:
            continue
        if spec.scope == "instance" and not ctx.instance:
            continue
        if spec.optional and not setting_on(ctx, spec.optional):
            # 开关关着：它留下的发现静默归档（老板关了就不再显示）
            for o in opened:
                if o.get("code") == code:
                    await resolve(ctx, str(o.get("key")), silent=True)
            continue
        if not force and ctx.now - float(last.get(code) or 0) < spec.every:
            continue
        await _renew_lock(ctx)
        try:
            res = await asyncio.wait_for(spec.fn(ctx), timeout=CHECK_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            print(f"[argus] 检查 {code} 判不了: {type(exc).__name__}")
            res = None
        try:
            await ctx.r.hset(_k("last", ctx.sfx), code, str(ctx.now))
        except Exception:  # noqa: BLE001
            pass
        if res is None:
            out["unknown"].append(code)
            await _mark_unknown(ctx, code, True)
            continue
        await _mark_unknown(ctx, code, False)
        out["ran"].append(code)
        keys_now: set[str] = set()
        for f in res:
            if not isinstance(f, Finding) or f.code != code:
                continue
            keys_now.add(f.key)
            await raise_finding(ctx, f)
            out["found"] += 1
        for o in opened:
            if o.get("code") == code and str(o.get("key")) not in keys_now and not o.get("ttl"):
                if await resolve(ctx, str(o.get("key"))):
                    out["resolved"] += 1
    try:
        await ctx.r.hset(_k("mem", ctx.sfx), "_last_round", json.dumps(ctx.now))
    except Exception:  # noqa: BLE001
        pass
    return out


async def _mark_unknown(ctx: Ctx, code: str, unknown: bool) -> None:
    try:
        if unknown:
            await ctx.r.sadd(_k("unknown", ctx.sfx), code)
        else:
            await ctx.r.srem(_k("unknown", ctx.sfx), code)
    except Exception:  # noqa: BLE001
        pass


async def target_eids() -> list[int | None]:
    """这台机器上要巡查的企业：单租户 → [本机那家]；多租户 → 在用的企业（巡检测试企业除外）。"""
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        return [await tenant.own_eid()]
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT enterprise_id FROM enterprises WHERE COALESCE(status,'active')='active' ORDER BY enterprise_id")
        ids = [int(r["enterprise_id"]) for r in rows]
    except Exception:  # noqa: BLE001
        return []
    try:
        from poc_pharma.shared import synthetic
        syn = await synthetic.eids()
        ids = [i for i in ids if i not in syn]
    except Exception:  # noqa: BLE001
        pass
    return list(ids)


async def _round_lock(r: Any, ttl: int) -> bool:
    try:
        return bool(await r.set("argus:round:lock", hashlib.sha256(str(os.getpid()).encode()).hexdigest()[:8],
                                nx=True, ex=max(30, ttl)))
    except Exception:  # noqa: BLE001
        return True


async def loop() -> None:
    """main 生命周期常驻：每 20 秒收件箱；每 interval 秒一轮周期检查（多进程同一时刻只跑一份）。"""
    if not enabled():
        return
    await asyncio.sleep(15)
    try:   # 问答提示词预热（客户机经投射拉进内存·之后的问答不必再等网络）
        from poc_pharma.agents.argus import agent as _qa
        await _qa.warm_prompt()
    except Exception:  # noqa: BLE001
        pass
    last_round = 0.0
    while True:
        try:
            r = await redis()
            await process_inbox(r)
            if time.time() - last_round >= interval():
                last_round = time.time()
                if await _round_lock(r, interval() - 5):
                    for eid in await target_eids():
                        await run_round(eid, r=r)
                        await process_inbox(r)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台循环绝不退出
            print(f"[argus] 巡查循环异常(继续): {type(exc).__name__}")
        await asyncio.sleep(20)


# ── 给页面 / 报告 / 问答的快照 ────────────────────────────────────────────────────
async def snapshot(eid: Any, r: Any = None) -> dict[str, Any]:
    """{categories:[{key,label,status,open}], open:[...], last_round, settings, unknown:[...]}。status: ok/warn/bad。"""
    ctx = await make_ctx(eid, r=r)
    if ctx is None:
        return {"categories": [], "open": [], "last_round": None, "settings": dict(SETTINGS_DEFAULTS), "unknown": []}
    load_checks()
    opened = [o for o in await open_findings(ctx.eid, r=ctx.r)
              if not (float(o.get("expires") or 0) and float(o["expires"]) <= ctx.now)]
    try:
        unknown = sorted(await ctx.r.smembers(_k("unknown", ctx.sfx)) or [])
    except Exception:  # noqa: BLE001
        unknown = []
    cats = []
    for ck, label in CATEGORIES.items():
        if ck == "staff" and not setting_on(ctx, "staff_watch"):
            cats.append({"key": ck, "label": label, "status": "off", "open": 0})
            continue
        mine = [o for o in opened if o.get("category") == ck and str(o.get("severity")) != "info"]
        worst = max((SEV_RANK.get(str(o.get("severity")), 0) for o in mine), default=0)
        cats.append({"key": ck, "label": label, "open": len(mine),
                     "status": "bad" if worst >= 3 else "warn" if worst >= 1 else "ok"})
    return {"categories": cats, "open": opened, "last_round": await ctx.mem_get("_last_round"),
            "settings": ctx.settings, "unknown": unknown, "instance": ctx.instance}


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["AGENT", "CATEGORIES", "CheckSpec", "Ctx", "Finding", "check", "feed", "get_settings", "load_checks",
           "loop", "make_ctx", "open_findings", "process_inbox", "raise_finding", "resolve", "run_round",
           "set_setting", "signal", "signal_nowait", "snapshot"]
