"""攻击与滥用检测（安全巡检 S3·随客户镜像·实时·确定性）。

各安全拦截点调 `note(kind, ip=, account=)` 计数：按 5 分钟窗口累计到 Redis，同一来源超过阈值 →
**临时**封禁 IP / 账号（Redis 键自带 TTL=到点自动解封）、留痕 `abuse:log`、厂商暗线即时告警。
自动处置只做这一件确定、可逆、有时限的事；其余只计数（经 error_signatures 的小时计数随错误签名
一起报给中央）。

白名单永不封：回环、私网（容器之间的内部调用）、env `ABUSE_WHITELIST_IPS`（已知运维 IP）。
没有可信的真实来源 IP（空串）也一律不封 IP——经隧道来的请求真实 IP 在 cf-connecting-ip，
直连时才用 socket 对端；绝不把隧道/代理的常量地址当成某个人封掉（否则一人触发、全公司被封）。

账号只存哈希，告警与留痕里的 IP/账号一律打码。全部 fail-open：Redis 不通 → 不计数、不封、放行。

认法=**请求自带的标记**，绝不看内容：请求头 `X-QK-Selftest` 等于本机 Redis 里 S6 写下的随机令牌，**且**没有任何转发头
（经隧道/代理来的一律不认）、**且**对端是回环/私网。公网来的真攻击带不上这三条，照样计数、照样封。
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import ipaddress
import json
import os
import re
import time
from typing import Any

SELFTEST_HEADER = "x-qk-selftest"
SELFTEST_KEY = "abuse:selftest:token"      # S6（宿主机 security_patrol）首次运行时 SET NX 生成
_FWD_HEADERS = ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "x-real-ip", "forwarded", "true-client-ip")
_SELFTEST: contextvars.ContextVar[bool] = contextvars.ContextVar("abuse_selftest", default=False)

WINDOW = 300                      # 5 分钟一个计数窗口
_LOG_KEY = "abuse:log"
_LOG_KEEP = 500
_CACHE_SEC = 5.0

# 每种事件的阈值（窗口内次数）：ip=同一来源 IP 达到即封 IP；acct=同一账号达到即封账号；
# limit=同一账号达到即对该动作限流（不封账号·用于导出这类合法但不该刷的动作）。ttl=封禁秒数。
_DEFAULT_RULES: dict[str, dict[str, int]] = {
    "login_fail": {"ip": 30, "acct": 20, "ttl": 1800},
    "unauth_scan": {"ip": 80, "ttl": 1800},
    "ann_probe": {"ip": 8, "acct": 8, "ttl": 3600},     # acct=对外通道发信人（哈希）
    "inj_hit": {"ip": 10, "ttl": 1800},
    "ssrf_block": {"ip": 10, "ttl": 1800},
    "tenant_deny": {"ip": 15, "ttl": 1800},
    "rbac_deny": {},
    "export_bulk": {"limit": 5},
}

_KIND_CN = {
    "login_fail": "登录失败过多", "unauth_scan": "未授权扫描", "ann_probe": "对外客服套话",
    "inj_hit": "注入攻击", "ssrf_block": "内网地址探测", "tenant_deny": "越权访问别家数据",
    "rbac_deny": "越权使用功能", "export_bulk": "批量导出过频", "channel_flood": "对外通道刷量",
}

_cache: dict[str, tuple[float, bool]] = {}


def _rule(kind: str) -> dict[str, int]:
    base = dict(_DEFAULT_RULES.get(kind, {}))
    for k in ("ip", "acct", "limit", "ttl"):
        v = os.getenv(f"ABUSE_{kind.upper()}_{k.upper()}", "").strip()
        if v.isdigit():
            base[k] = int(v)
    base.setdefault("ttl", int(os.getenv("ABUSE_BAN_TTL", "1800")))
    return base


def _enabled() -> bool:
    return (os.getenv("FF_ABUSE_GUARD", "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def client_ip(request: Any) -> str:
    """真实来源 IP：经隧道来的取 cf-connecting-ip；否则取 socket 对端（容器内部调用=私网=白名单）。"""
    try:
        h = (request.headers.get("cf-connecting-ip") or "").strip()
        if h:
            return h[:64]
        return str(request.client.host)[:64] if request.client else ""
    except Exception:  # noqa: BLE001
        return ""


_ROUTE_FILE = "/proc/net/route"
_nets_cache: tuple[float, list[Any] | None] = (0.0, None)


def _connected_nets() -> list[Any] | None:
    """本机（容器）直接连着的网段——路由表里「没有下一跳」的那几行（容器网络自己的网段）。读不到 / 一行都没有 → None。
    只用来判断「连接对端是不是同一台机器上的转发」：同机隧道 / 同机反向代理经 Docker 进来时对端是容器网络的网关，
    同一内部网络的容器对端在同一网段；而企业内网里别的机器直接连进来时，对端是它自己的内网地址，不在这些网段里。"""
    global _nets_cache
    now = time.monotonic()
    if _nets_cache[0] and now - _nets_cache[0] < 60:
        return _nets_cache[1]
    nets: list[Any] = []
    try:
        with open(_ROUTE_FILE, encoding="ascii", errors="replace") as f:
            for line in f.read().splitlines()[1:]:
                c = line.split()
                if len(c) < 8 or c[2] != "00000000" or c[7] == "00000000":
                    continue                               # 有下一跳的（默认路由等）不算；掩码全 0 的不算
                dst = ipaddress.IPv4Address(int.from_bytes(bytes.fromhex(c[1]), "little"))
                mask = ipaddress.IPv4Address(int.from_bytes(bytes.fromhex(c[7]), "little"))
                nets.append(ipaddress.ip_network(f"{dst}/{mask}", strict=False))
    except (OSError, ValueError):
        nets = []
    _nets_cache = (now, nets or None)
    return _nets_cache[1]


def trusted_proxy(request: Any) -> bool:
    """连接对端是不是可信的本机转发（隧道 / 同机反向代理 / 同一内部网络里的容器）。
    `TRUSTED_PROXY_CIDRS` 写了就只认它（逗号分隔的网段·写 none = 一概不认）；没写 = 回环，或本机直接连着的网段里的私网地址
    （网段表读不到时退回「回环 / 私网」这条老判断）。对端认不出（不是 IP）一律不算。"""
    try:
        host = str(request.client.host) if request.client else ""
        a = ipaddress.ip_address(host.split("%")[0])
    except (ValueError, AttributeError):
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    raw = os.getenv("TRUSTED_PROXY_CIDRS", "").strip()
    if raw:
        for part in raw.split(","):
            try:
                if a in ipaddress.ip_network(part.strip(), strict=False):
                    return True
            except (ValueError, TypeError):
                continue                                   # none / 写错的一段 = 不认
        return False
    if a.is_loopback:
        return True
    if not a.is_private:
        return False
    nets = _connected_nets()
    if nets is None:
        return True
    return any(a.version == n.version and a in n for n in nets)


def edge_client_ip(request: Any) -> str:
    """拿来做「放不放行」判断的来源地址（接口钥匙的 IP 白名单）——审计 attack 。`cf-connecting-ip` 是普通请求头，不经
    Cloudflare 直接连进来的人可以自己填。所以只有请求确实经过可信边缘时才认它：连接对端是可信的本机转发（见
    trusted_proxy）**且**带着边缘才会加的 cf-ray；否则一律用连接对端地址。（client_ip 用在「封不封」上，认错了只会少封；
    这里用在「放不放」上，认错了就是绕过，所以单独一个函数、从严。）"""
    try:
        peer = str(request.client.host)[:64] if request.client else ""
        h = (request.headers.get("cf-connecting-ip") or "").strip()
        if h and (request.headers.get("cf-ray") or "").strip() and trusted_proxy(request):
            return h[:64]
        return peer
    except Exception:  # noqa: BLE001
        return ""


def is_whitelisted(ip: str) -> bool:
    ip = (ip or "").strip()
    if not ip:
        return True
    extra = {x.strip() for x in os.getenv("ABUSE_WHITELIST_IPS", "").split(",") if x.strip()}
    if ip in extra:
        return True
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return True                     # 不是合法 IP（如 "unknown"）→ 不封，宁放过不误封
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return bool(a.is_loopback or a.is_private or a.is_link_local or a.is_unspecified)


def _acct_key(account: str) -> str:
    return hashlib.sha256(account.strip().lower().encode()).hexdigest()[:24]


def mask_ip(ip: str) -> str:
    if ":" in ip:
        return ip.split(":")[0] + ":…"
    parts = ip.split(".")
    return ".".join(parts[:2] + ["x", "x"]) if len(parts) == 4 else "…"


def mask_account(account: str) -> str:
    a = account.strip()
    if len(a) <= 3:
        return "*" * len(a)
    return a[:2] + "*" * min(6, len(a) - 3) + a[-1:]


_redis_cli: Any = None


async def _get_redis() -> Any:
    global _redis_cli
    if _redis_cli is None:
        import redis.asyncio as aioredis
        _redis_cli = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    return _redis_cli


async def _incr(r: Any, key: str) -> int:
    n = int(await r.incr(key))
    if n == 1:
        await r.expire(key, WINDOW * 2)
    return n


def _private_peer(request: Any) -> bool:
    try:
        host = str(request.client.host) if request.client else ""
        a = ipaddress.ip_address(host.split("%")[0])
    except (ValueError, AttributeError):
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return bool(a.is_loopback or a.is_private)


async def selftest_request(request: Any, *, r: Any = None) -> bool:
    """自带标记头 = Redis 令牌（常数时间比对）+ 无转发头 + 对端回环/私网。没带标记头 → 直接 False（不碰 Redis·正常流量零开销）。
    任何异常 → False（照常计数）。"""
    try:
        got = (request.headers.get(SELFTEST_HEADER) or "").strip()
        if not got or len(got) > 128:
            return False
        if any(request.headers.get(h) for h in _FWD_HEADERS):
            return False
        if not _private_peer(request):
            return False
        r = r or await _get_redis()
        want = str(await r.get(SELFTEST_KEY) or "")
        return len(want) >= 32 and hmac.compare_digest(got.encode(), want.encode())
    except Exception:  # noqa: BLE001
        return False


def mark_selftest(on: bool) -> None:
    """note() 见标记即不计数。每个请求都显式设一次（不继承上一个）。"""
    _SELFTEST.set(bool(on))


def is_selftest() -> bool:
    """说明见下方代码。"""
    return _SELFTEST.get()


def selftest_active() -> bool:
    return _SELFTEST.get()


def ent_prefix(eid: Any) -> str:
    """按企业的小时计数前缀（`{前缀}:cnt:{小时}`·与 error_signatures.bump 同一形状）。"""
    return f"abuse:ent:{int(eid)}"


async def note(kind: str, *, ip: str = "", account: str = "", source: str = "",
               r: Any = None, now: float | None = None, eid: Any = None) -> dict[str, Any]:
    """记一次安全事件；超阈值自动临时封禁。返回 {ip_n, acct_n, banned_ip, banned_acct}。绝不抛。eid：知道是哪家企业的就再记一
    份按企业的小时计数，限流留痕里也带上企业号——中央多租户上 Argus 的「短时间大量导出」原来读的是整机计数，会把别家的
    整库导出算到中央自家头上。"""
    out: dict[str, Any] = {"ip_n": 0, "acct_n": 0, "banned_ip": False, "banned_acct": False}
    try:
        from poc_pharma.shared import error_signatures
        if kind not in error_signatures.SEC_KINDS or not _enabled():
            return out
        if _SELFTEST.get():          # 不计数、不封（见文件头）
            out["selftest"] = True
            return out
        r = r or await _get_redis()
        await error_signatures.bump("abuse", kind, r=r)
        e = _eid_int(eid)
        if e is not None:
            await _bump_ent(r, e, kind)
        bucket = int((now if now is not None else time.time()) // WINDOW)
        await _incr(r, f"abuse:w:{kind}:all:{bucket}")
        rule = _rule(kind)
        if ip:
            out["ip_n"] = await _incr(r, f"abuse:w:{kind}:ip:{ip[:64]}:{bucket}")
            if rule.get("ip") and out["ip_n"] >= rule["ip"]:
                out["banned_ip"] = await ban_ip(ip, rule["ttl"], kind, r=r)
        if account:
            out["acct_n"] = await _incr(r, f"abuse:w:{kind}:acct:{_acct_key(account)}:{bucket}")
            if rule.get("acct") and out["acct_n"] >= rule["acct"]:
                out["banned_acct"] = await ban_account(account, rule["ttl"], kind, r=r)
            if rule.get("limit") and out["acct_n"] == rule["limit"]:   # 到限流线那一下告警一次（只告警不封）
                await _log(r, {"action": "limit", "who": mask_account(account), "reason": kind,
                               **({"eid": e} if e is not None else {})})
                await _alert(f"🔴 安全｜{_KIND_CN.get(kind, kind)}，已对该账号临时限流",
                             f"账号 {mask_account(account)}·5 分钟内达到 {rule['limit']} 次",
                             key=f"abuse:limit:{kind}")
    except Exception:  # noqa: BLE001 安全计数绝不反噬业务
        pass
    return out


def _eid_int(eid: Any) -> int | None:
    try:
        return int(eid) if eid is not None and str(eid).strip() != "" else None
    except (TypeError, ValueError):
        return None


async def _bump_ent(r: Any, eid: int, kind: str) -> None:
    """按企业的小时计数（Argus 本机级检查在多租户下只看本企业的）。绝不抛。"""
    try:
        from poc_pharma.shared import error_signatures
        key = f"{ent_prefix(eid)}:cnt:{error_signatures._hour()}"
        await r.hincrby(key, kind, 1)
        await r.expire(key, error_signatures._CNT_TTL)
    except Exception:  # noqa: BLE001
        pass


_TASKS: set[Any] = set()


def note_nowait(kind: str, *, ip: str = "", account: str = "", source: str = "") -> None:
    """同步上下文用：有事件循环就丢后台记。绝不抛。"""
    try:
        import asyncio
        loop = asyncio.get_running_loop()
        t = loop.create_task(note(kind, ip=ip, account=account, source=source))
        _TASKS.add(t)
        t.add_done_callback(_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


async def _log(r: Any, rec: dict[str, Any]) -> None:
    try:
        await r.lpush(_LOG_KEY, json.dumps({"ts": int(time.time()), **rec}, ensure_ascii=False))
        await r.ltrim(_LOG_KEY, 0, _LOG_KEEP - 1)
    except Exception:  # noqa: BLE001
        pass


async def _alert(title: str, detail: str, key: str) -> None:
    try:
        from poc_pharma.shared import alert_notify
        await alert_notify.alert(title, detail, key=key, throttle_sec=600, severity="urgent")
    except Exception:  # noqa: BLE001
        pass


async def ban_ip(ip: str, ttl: int, reason: str, *, r: Any = None) -> bool:
    """临时封禁来源 IP（白名单/空 IP 永不封）。已在封禁中 → 不重复告警。返回本次是否新封。"""
    if is_whitelisted(ip):
        return False
    try:
        r = r or await _get_redis()
        rec = {"reason": reason, "ts": int(time.time()), "until": int(time.time()) + int(ttl)}
        if not await r.set(f"abuse:ban:ip:{ip[:64]}", json.dumps(rec), nx=True, ex=int(ttl)):
            return False
        _cache.pop(f"ip:{ip}", None)
        from poc_pharma.shared import error_signatures
        await error_signatures.bump("abuse", "ip_ban", r=r)
        await _log(r, {"action": "ban_ip", "who": mask_ip(ip), "reason": reason, "ttl": int(ttl)})
        await _alert(f"🔴 安全｜已临时封禁可疑来源（{_KIND_CN.get(reason, reason)}）",
                     f"来源 {mask_ip(ip)}·{int(ttl) // 60} 分钟后自动解封", key=f"abuse:ipban:{reason}")
        return True
    except Exception:  # noqa: BLE001
        return False


async def ban_account(account: str, ttl: int, reason: str, *, r: Any = None) -> bool:
    """临时封禁账号（只拦登录·到点自动解封）。返回本次是否新封。"""
    if not account.strip():
        return False
    try:
        r = r or await _get_redis()
        rec = {"reason": reason, "ts": int(time.time()), "until": int(time.time()) + int(ttl)}
        if not await r.set(f"abuse:ban:acct:{_acct_key(account)}", json.dumps(rec), nx=True, ex=int(ttl)):
            return False
        _cache.pop(f"acct:{_acct_key(account)}", None)
        from poc_pharma.shared import error_signatures
        await error_signatures.bump("abuse", "acct_ban", r=r)
        await _log(r, {"action": "ban_acct", "who": mask_account(account), "reason": reason, "ttl": int(ttl)})
        if account.startswith("chs:"):     # 对外通道发信人（只存哈希）：屏蔽的是这个发信人，不是员工账号
            await _alert(f"🔴 安全｜已临时屏蔽对外通道里的可疑发信人（{_KIND_CN.get(reason, reason)}）",
                         f"通道 {account.split(':')[1]}·{int(ttl) // 60} 分钟后自动解除", key=f"abuse:chban:{reason}")
        else:
            await _alert(f"🔴 安全｜已临时锁定被攻击的账号（{_KIND_CN.get(reason, reason)}）",
                         f"账号 {mask_account(account)}·{int(ttl) // 60} 分钟后自动解锁", key=f"abuse:acctban:{reason}")
        return True
    except Exception:  # noqa: BLE001
        return False


async def unban(*, ip: str = "", account: str = "", r: Any = None) -> int:
    try:
        r = r or await _get_redis()
        n = 0
        if ip:
            n += int(await r.delete(f"abuse:ban:ip:{ip[:64]}") or 0)
            _cache.pop(f"ip:{ip}", None)
        if account:
            n += int(await r.delete(f"abuse:ban:acct:{_acct_key(account)}") or 0)
            _cache.pop(f"acct:{_acct_key(account)}", None)
        if n:
            await _log(r, {"action": "unban", "who": mask_ip(ip) if ip else mask_account(account)})
        return n
    except Exception:  # noqa: BLE001
        return 0


async def is_banned(*, ip: str = "", account: str = "", r: Any = None) -> bool:
    """被封了吗（进程内 5 秒缓存）。白名单 IP 恒 False。Redis 不通 → False（放行）。"""
    if not _enabled():
        return False
    keys: list[tuple[str, str]] = []
    if ip and not is_whitelisted(ip):
        keys.append((f"ip:{ip}", f"abuse:ban:ip:{ip[:64]}"))
    if account and account.strip():
        ak = _acct_key(account)
        keys.append((f"acct:{ak}", f"abuse:ban:acct:{ak}"))
    now = time.monotonic()
    for ck, rk in keys:
        hit = _cache.get(ck)
        if hit and hit[0] > now:
            if hit[1]:
                return True
            continue
        try:
            r = r or await _get_redis()
            v = bool(await r.exists(rk))
        except Exception:  # noqa: BLE001
            v = False
        if len(_cache) > 10_000:   # 海量不同 IP 扫描时只写不删
            _cache.clear()
        _cache[ck] = (now + _CACHE_SEC, v)
        if v:
            return True
    return False


async def over_limit(kind: str, *, account: str = "", r: Any = None, now: float | None = None) -> bool:
    """该账号本窗口内这类动作是否已达限流线（只看不计数·调用方在动作前判）。"""
    lim = _rule(kind).get("limit")
    if not lim or not account.strip() or not _enabled():
        return False
    try:
        r = r or await _get_redis()
        bucket = int((now if now is not None else time.time()) // WINDOW)
        v = await r.get(f"abuse:w:{kind}:acct:{_acct_key(account)}:{bucket}")
        return int(v or 0) >= int(lim)
    except Exception:  # noqa: BLE001
        return False


async def window_counts(*, r: Any = None, now: float | None = None) -> dict[str, int]:
    """本窗口 + 上一窗口各类事件的总数（巡检汇总用）。"""
    out: dict[str, int] = {}
    try:
        from poc_pharma.shared import error_signatures
        r = r or await _get_redis()
        bucket = int((now if now is not None else time.time()) // WINDOW)
        for kind in error_signatures.SEC_KINDS:
            n = 0
            for b in (bucket - 1, bucket):
                n += int(await r.get(f"abuse:w:{kind}:all:{b}") or 0)
            if n:
                out[kind] = n
    except Exception:  # noqa: BLE001
        pass
    return out


async def recent_log(limit: int = 50, *, r: Any = None) -> list[dict[str, Any]]:
    try:
        r = r or await _get_redis()
        rows = await r.lrange(_LOG_KEY, 0, max(1, min(limit, _LOG_KEEP)) - 1) or []
        return [json.loads(x) for x in rows]
    except Exception:  # noqa: BLE001
        return []


# ── 对外通道（WhatsApp/Messenger/Instagram/Telegram 公共模式·channels 包调用）──
# 发信人只按「通道名 + 外部发信人 ID 的 sha256 前 16 位」计数，绝不存原始手机号/用户名。
_CHANNEL_RE = re.compile(r"^[a-z0-9_]{1,24}$")


def sender_key(channel: str, sender_id: str) -> str:
    """对外通道发信人的计数键（哈希·不可逆）。通道名不合规 → 空串（调用方等同不计）。"""
    if not _CHANNEL_RE.fullmatch(channel or "") or not str(sender_id or "").strip():
        return ""
    return f"chs:{channel}:{hashlib.sha256(str(sender_id).strip().encode()).hexdigest()[:16]}"


async def channel_inbound(channel: str, sender_id: str, *, r: Any = None, now: float | None = None,
                          staff: bool = False) -> bool:
    """对外通道每条入站消息**进 AI 之前**调一次：True=该拦（该发信人已被临时屏蔽或刷量超阈值）。

    调用方拦下时回一句固定礼貌话术，不进大模型。绝不抛；Redis 不通 → False（放行）。

    staff=True（已绑定、在职的员工在海外通道上派活）：员工一口气发几十条是正常干活，原来 5 分钟30 条就被当刷量封 1 小
    时、之后静默不回。现在员工不吃陌生人的屏蔽名单，按放宽的线（默认 5 分钟 120 条）只在这一窗口里限流、**不封**；到线
    那一下告警一次（调用方给员工回一句提示）。"""
    key = sender_key(channel, sender_id)
    if not key or not _enabled():
        return False
    if staff:
        try:
            r = r or await _get_redis()
            bucket = int((now if now is not None else time.time()) // WINDOW)
            n = await _incr(r, f"abuse:w:chstaff:{key}:{bucket}")
            lim = max(1, int(os.getenv("ABUSE_CHANNEL_FLOOD_STAFF", "120")))
            if n == lim + 1:
                await _log(r, {"action": "limit", "who": key.rsplit(":", 1)[0] + ":…", "reason": "channel_flood"})
                await _alert("🔴 安全｜对内通道里有员工 5 分钟内发消息过多，已暂时限流（未封禁）",
                             f"通道 {channel}·5 分钟内超过 {lim} 条·窗口过了自动恢复",
                             key=f"abuse:chstaff:{channel}")
            return n > lim
        except Exception:  # noqa: BLE001
            return False
    try:
        if await is_banned(account=key, r=r):
            return True
        r = r or await _get_redis()
        bucket = int((now if now is not None else time.time()) // WINDOW)
        n = await _incr(r, f"abuse:w:chflood:{key}:{bucket}")
        lim = int(os.getenv("ABUSE_CHANNEL_FLOOD", "30"))
        if n >= lim:
            await ban_account(key, int(os.getenv("ABUSE_CHANNEL_BAN_TTL", "3600")), "channel_flood", r=r)
            return True
    except Exception:  # noqa: BLE001
        return False
    return False


async def note_channel(channel: str, kind: str, sender_id: str = "", *, r: Any = None) -> dict[str, Any]:
    """对外通道被套话/注入：kind 只认 ann_probe / inj_hit（与网页客服同口径），按发信人哈希计数、超阈值屏蔽。"""
    if kind not in ("ann_probe", "inj_hit") or not _CHANNEL_RE.fullmatch(channel or ""):
        return {"ip_n": 0, "acct_n": 0, "banned_ip": False, "banned_acct": False}
    return await note(kind, account=sender_key(channel, sender_id), source=f"channel:{channel}", r=r)
