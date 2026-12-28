"""统一通道层·公共底座：消息模型 / 去重 / 24 小时窗口 / 分段 / 健康计数 / 模式配置 / 出站 HTTP。

设计约束（全部 fail-open 到「少一条回复」，绝不崩 webhook）：
- Redis 不通 → 去重/窗口/计数退进程内（单进程 main 足够；重启丢失=最坏多答一次）。
- 令牌只从 env 读；**任何日志只打异常类型名**（httpx 异常文本可能带 URL，Telegram 的 URL 里有令牌）。
- 发送方 id 一律不进日志与会话键：会话/记忆键用「通道:sha256 前 16 位」（WhatsApp 的 id 就是手机号）。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

# 名单唯一一份在 shared/im_channels（rbac 陌生人只读 / 对外会话号 / 审批回执等同一份）。OVERSEAS = 原海外四通道（一键授
# 权向导 connect.py 只管这四个）；CHANNELS = 全部（含钉钉 / LINE / Zalo / Slack / Teams·新增的五个走「粘贴凭证」接入
# connect_creds.py）。
from poc_pharma.shared import im_channels as _imc  # noqa: E402

OVERSEAS: tuple[str, ...] = _imc.OVERSEAS
CHANNELS: tuple[str, ...] = _imc.ALL
CHANNEL_NAMES: dict[str, str] = dict(_imc.NAMES)
MODES = ("staff", "public")
# 默认模式：Facebook/Instagram 是品牌主页私信=对外客服；Telegram 默认对内（团队派活）。WhatsApp 默认对外（核对平台条款
# 后定）：Meta《WhatsApp Business 平台条款》AI 提供方条款不允许把通用 AI 助手当号码的主要功能（执行），企业客服类 AI 明
# 确允许——对内派活=员工的通用 AI 助手，正落在灰区，号码被封是客户品牌级损失。要在 WhatsApp 对内用，显式设
# WHATSAPP_MODE=staff（面板会挂提醒）；对内派活首选 Telegram。
# 钉钉（企业内部应用机器人）/ Slack / Teams = 团队工作区 → 对内；LINE / Zalo = 品牌官方号 → 对外客服。
DEFAULT_MODE: dict[str, str] = {"whatsapp": "public", "telegram": "staff",
                                "messenger": "public", "instagram": "public",
                                "dingtalk": "staff", "slack": "staff", "teams": "staff",
                                "line": "public", "zalo": "public"}

WINDOW_SEC = 24 * 3600          # Meta 标准消息窗口 / WhatsApp 客服窗口
HUMAN_AGENT_SEC = 7 * 24 * 3600  # Messenger/Instagram 人工客服标签窗口（只给真人）


@dataclass
class MediaItem:
    """入站媒体（只存引用，真正下载在 router 里限大小/类型/超时后做）。"""
    kind: str                 # image / audio / voice / video / file / location
    ref: str = ""             # WhatsApp media id / Telegram file_id / Meta CDN url
    mime: str = ""
    name: str = ""
    size: int = 0
    caption: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class InboundMessage:
    """统一入站消息（各平台解析后的唯一形态）。"""
    channel: str
    account: str              # 本方账号：WhatsApp phone_number_id / 主页 id / IG 账号 id / bot id
    sender_id: str            # 平台发送方 id（WhatsApp=wa_id 手机号·Messenger=PSID·IG=IGSID·TG=user id）
    conversation_id: str      # 回复目标：私聊=sender；Telegram 群=chat id
    text: str = ""
    media: list[MediaItem] = field(default_factory=list)
    ts: float = 0.0
    msg_id: str = ""          # 平台原始消息 id（去重键）
    is_group: bool = False
    addressed: bool = True    # 群里是否在叫机器人（@ / 回复机器人）；私聊恒 True
    sender_name: str = ""
    reply_to_msg: str = ""    # 回复时引用的平台消息 id（Telegram 群里回原消息）
    group_key: str = ""       # 同一组相册（Telegram media_group_id）——router 合并成一次处理
    system: str = ""          # 平台系统事件（如 WhatsApp 用户换号 number_changed）——不进 AI，只做绑定维护

    def dedup_key(self) -> str:
        return f"{self.channel}:{self.account}:{self.msg_id}"


# ── 授权连接覆盖层（connect.py）：老板用「Facebook 一键授权 / 粘贴 Telegram 令牌」接入后，
# 令牌加密存 Redis（creds.py），解密后只放进本进程内存这张表；适配器照旧按 env 名取值——覆盖层优先于
# 环境变量（同飞书「面板凭证库压过 env」口径：老板后做的授权更新）。表里绝不进日志、绝不进响应。
_OVERLAY: dict[str, str] = {}


def set_overlay(values: dict[str, str]) -> None:
    """整表替换（creds.refresh_overlay 唯一调用方）。"""
    _OVERLAY.clear()
    _OVERLAY.update({k: str(v).strip() for k, v in values.items() if str(v or "").strip()})


def relay_mode(channel: str) -> bool:
    """该通道是否经我方 Meta 应用授权接入（中继模式）：平台回调先到中央、由中央验签后经实例令牌通道转来，
    本机不持有也不需要应用密钥/回调校验串。只认覆盖层（不认 env，防手工误设绕开验签）。"""
    return _OVERLAY.get(f"LUCIA_RELAY_{channel.upper()}") == "1"


def env(name: str, default: str = "") -> str:
    v = _OVERLAY.get(name)
    if v:
        return v
    return (os.getenv(name, default) or "").strip()


def env_int(name: str, default: int) -> int:
    v = env(name)
    return int(v) if v.lstrip("-").isdigit() else default


def env_float(name: str, default: float) -> float:
    try:
        return float(env(name) or default)
    except ValueError:
        return default


def sender_hash(channel: str, sender_id: str) -> str:
    """发送方哈希（不可逆）：会话键/记忆键/限流键都用它，原始 id 不出本层。"""
    return hashlib.sha256(f"{channel}:{sender_id}".encode()).hexdigest()[:16]


def mask_id(sender_id: str) -> str:
    """给老板看的打码身份：只露末 4 位。"""
    s = str(sender_id or "")
    return f"•••{s[-4:]}" if len(s) > 4 else "•••"


def lang_of(text: str) -> str:
    """固定话术选语种：含中文→zh；马来语→ms；其余→en（海外客户面）。规则唯一一份在 shared/reply_lang。"""
    from poc_pharma.shared.reply_lang import lang_of as _lang_of
    return _lang_of(text)


# ── 模式配置（每个通道 / 每个号可配）──

def _parse_map(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (raw or "").split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            if k.strip() and v.strip().lower() in MODES:
                out[k.strip()] = v.strip().lower()
    return out


def mode_for(channel: str, account: str = "") -> str:
    """该通道该号的工作模式：`{CH}_MODE_MAP=号1:public,号2:staff` 优先，其次 `{CH}_MODE`，再次默认。"""
    up = channel.upper()
    m = _parse_map(env(f"{up}_MODE_MAP")).get(str(account or ""))
    if not m:
        m = env(f"{up}_MODE").lower()
    return m if m in MODES else DEFAULT_MODE.get(channel, "public")


def unbound_policy(channel: str = "") -> str:
    """对内模式下没绑账号的人：deny（默认·只回绑定指引）/ readonly（同企业微信·只读默认身份）。

    默认 deny 的 why：企业微信/飞书的未绑用户至少是本企业组织成员；WhatsApp/Telegram 号码对全世界开放，任何陌生人都能
    发消息——只读身份也能查产品/客户档案/知识库（RBAC 关着时甚至全权）。可按通道单独设 `{CH}_STAFF_UNBOUND`（例：钉钉企
    业内部机器人只收本企业成员，老板可单独放成只读）；没设 → 全局。"""
    per = env(f"{channel.upper()}_STAFF_UNBOUND").lower() if channel else ""
    v = per or env("CHANNEL_STAFF_UNBOUND").lower()
    return "readonly" if v == "readonly" else "deny"


# ── 文本处理 ──

def plain_text(text: str, *, whatsapp: bool = False) -> str:
    """把 Agent 回复的轻量 markdown 收成 IM 纯文本（WhatsApp 认 *粗体*，其它平台去掉记号）。"""
    t = (text or "").replace("\r\n", "\n")
    t = re.sub(r"```[a-zA-Z0-9_-]*\n?", "", t)
    t = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", t)
    t = re.sub(r"\*\*(.+?)\*\*", (r"*\1*" if whatsapp else r"\1"), t, flags=re.S)
    t = re.sub(r"__(.+?)__", r"\1", t, flags=re.S)
    return t.strip()


def split_text(text: str, *, max_chars: int = 0, max_bytes: int = 0) -> list[str]:
    """长消息分段：优先在空行/换行/句末断开，实在断不开才硬切；绝不截断字符、绝不静默丢字。"""
    text = (text or "").strip()
    if not text:
        return []

    def fits(s: str) -> bool:
        if max_chars and len(s) > max_chars:
            return False
        return not (max_bytes and len(s.encode("utf-8")) > max_bytes)

    segs: list[str] = []
    rest = text
    while rest:
        if fits(rest):
            segs.append(rest)
            break
        # 二分出「能放下的最长前缀」长度
        lo, hi = 1, len(rest)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fits(rest[:mid]):
                lo = mid
            else:
                hi = mid - 1
        cut = lo
        head = rest[:cut]
        best = -1
        for sep in ("\n\n", "\n", "。", "！", "？", ". ", "! ", "? ", "；", "; ", "，", ", ", " "):
            i = head.rfind(sep)
            if i >= cut // 2:            # 断点别太靠前（否则段太碎）
                best = i + len(sep)
                break
        if best > 0:
            cut = best
        seg = rest[:cut].strip()
        if seg:
            segs.append(seg)
        rest = rest[cut:].lstrip()
    return segs


# ── Redis（去重/窗口/计数共用·fail-open 到进程内）──
_redis_box: dict[str, Any] = {}


async def redis() -> Any:
    if "r" not in _redis_box:
        import redis.asyncio as aioredis
        _redis_box["r"] = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
    return _redis_box["r"]


_MEM_MAX = 5000
_mem_seen: dict[str, float] = {}
_mem_order: deque[str] = deque()
_mem_kv: dict[str, tuple[str, float]] = {}   # key → (value, 过期时刻)


def _mem_mark(key: str) -> bool:
    """进程内去重：见过 → True。"""
    if key in _mem_seen:
        return True
    _mem_seen[key] = time.time()
    _mem_order.append(key)
    if len(_mem_order) > _MEM_MAX:
        _mem_seen.pop(_mem_order.popleft(), None)
    return False


_mem_once: dict[str, float] = {}   # key → 窗口到期时刻


def mem_first(key: str, ttl: int, now: float | None = None) -> bool:
    """进程内「这一窗口第一次吗」（Redis 不通时的兜底·认 TTL）：True=第一次（并记下窗口）；窗口没过 → False。

    原来兜底用 _mem_mark（只记见没见过、不认过期）——Redis 一断，「一小时提醒一次」就变成「进程活着只提醒一次」。与
    external_gate.throttle_once 的进程内兜底同口径。"""
    t = time.time() if now is None else now
    if len(_mem_once) > _MEM_MAX:
        for k in [k for k, exp in _mem_once.items() if exp <= t]:
            _mem_once.pop(k, None)
        if len(_mem_once) > _MEM_MAX:
            _mem_once.clear()
    exp = _mem_once.get(key)
    if exp is not None and exp > t:
        return False
    _mem_once[key] = t + max(1, int(ttl))
    return True


async def seen_before(key: str, ttl: int = 7 * 86400) -> bool:
    """平台会重投（WhatsApp 7 天内反复重试·Messenger 36 小时）→ 同一消息只处理一次。空 key 不去重。"""
    if not key:
        return False
    try:
        r = await redis()
        fresh = await r.set(f"chan:evt:{key}", "1", nx=True, ex=ttl)
        return not bool(fresh)
    except Exception:  # noqa: BLE001 - Redis 不通走进程内兜底
        return _mem_mark(key)


async def kv_set(key: str, value: str, ttl: int) -> None:
    try:
        r = await redis()
        await r.set(key, value, ex=ttl)
    except Exception:  # noqa: BLE001
        _mem_kv[key] = (value, time.time() + ttl)
        if len(_mem_kv) > _MEM_MAX:
            for k in [k for k, (_, exp) in _mem_kv.items() if exp < time.time()]:
                _mem_kv.pop(k, None)


async def kv_get(key: str) -> str | None:
    try:
        r = await redis()
        v = await r.get(key)
        return None if v is None else str(v)
    except Exception:  # noqa: BLE001
        item = _mem_kv.get(key)
        if item and item[1] > time.time():
            return item[0]
        return None


async def kv_pop(key: str) -> str | None:
    try:
        r = await redis()
        v = await r.get(key)
        if v is not None:
            await r.delete(key)
        return None if v is None else str(v)
    except Exception:  # noqa: BLE001
        item = _mem_kv.pop(key, None)
        if item and item[1] > time.time():
            return item[0]
        return None


# ── 24 小时窗口（按「通道 × 本方号 × 发送方」记最后一次入站时间）──

def _win_key(channel: str, account: str, sender_id: str) -> str:
    return f"chan:win:{channel}:{account}:{sender_hash(channel, sender_id)}"


async def touch_inbound(channel: str, account: str, sender_id: str, ts: float | None = None) -> None:
    """用户发来消息 = 窗口重开（取平台时间戳；没有就用现在）。保留 8 天（够判 7 天人工客服标签）。"""
    t = min(ts, time.time()) if ts else time.time()
    prev = await last_inbound(channel, account, sender_id)
    if prev and prev >= t:
        return                  # 平台乱序/补投的旧消息不能把窗口往回拨
    await kv_set(_win_key(channel, account, sender_id), f"{t:.0f}", 8 * 86400)


async def last_inbound(channel: str, account: str, sender_id: str) -> float | None:
    v = await kv_get(_win_key(channel, account, sender_id))
    try:
        return float(v) if v else None
    except ValueError:
        return None


def window_open(last_ts: float | None, now: float | None = None, span: int = WINDOW_SEC) -> bool:
    """纯函数：最后一次入站后 span 秒内=窗口开着。从没收到过入站=关着（不能主动开口）。"""
    if not last_ts:
        return False
    return ((now if now is not None else time.time()) - last_ts) < span


# ── 健康计数（供面板「接入通道」与巡检 Agent 的「接口健康」）──
HEALTH_KINDS = ("verify_fail", "token_fail", "send_fail", "send_ok", "recv", "window_closed", "media_fail",
                "foreign")
# 接巡检 Agent「接口健康」：统一走 shared/im_health.note(通道, 种类)（字段=「通道|种类」·种类固定五个）。
# 合流时修：原来自拼「通道_种类」且用 api_ok，被巡检白名单整串丢弃=海外通道健康对巡检全盲。
_IM_KIND = {"verify_fail": "verify_fail", "token_fail": "token_fail",
            "send_fail": "send_fail", "send_ok": "ok_call", "media_fail": "api_error"}
_local_cnt: dict[str, int] = {}
_local_last: dict[str, tuple[str, float]] = {}   # channel → (最后一次异常种类, 时刻)
_local_ok: dict[str, float] = {}                 # channel → 最后一次成功（收/发）时刻
_PENDING: set[asyncio.Task[Any]] = set()
_ERR_KINDS = ("verify_fail", "token_fail", "send_fail", "media_fail", "foreign")


def _hour(ts: float | None = None) -> str:
    return time.strftime("%Y%m%d%H", time.gmtime(ts if ts is not None else time.time()))


async def _bump_redis(channel: str, kind: str, n: int, now: float) -> None:
    try:
        r = await redis()
        key = f"chan:cnt:{_hour(now)}"
        await r.hincrby(key, f"{channel}:{kind}", n)
        await r.expire(key, 72 * 3600)
        if kind in _ERR_KINDS:
            await r.hset(f"chan:last:{channel}", mapping={"err_kind": kind, "err_at": f"{now:.3f}"})
        elif kind in ("send_ok", "recv"):
            await r.hset(f"chan:last:{channel}", mapping={"ok_at": f"{now:.3f}"})
    except Exception:  # noqa: BLE001
        pass


def bump(channel: str, kind: str, n: int = 1) -> None:
    """只计数、固定种类、不存任何内容；热路径用，绝不抛不阻塞。"""
    if channel not in CHANNELS or kind not in HEALTH_KINDS or n <= 0:
        return
    now = time.time()
    k = f"{channel}:{kind}"
    _local_cnt[k] = _local_cnt.get(k, 0) + n
    if kind in _ERR_KINDS:
        _local_last[channel] = (kind, now)
    elif kind in ("send_ok", "recv"):
        _local_ok[channel] = now
    if kind in _IM_KIND:   # 先报巡检（im_health 自己处理无事件循环的情况），再落本通道 Redis 计数
        try:
            from poc_pharma.shared import im_health
            im_health.note(channel, _IM_KIND[kind], n)
        except Exception:  # noqa: BLE001
            pass
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    try:
        t = loop.create_task(_bump_redis(channel, kind, n, now))
        _PENDING.add(t)
        t.add_done_callback(_PENDING.discard)
    except Exception:  # noqa: BLE001
        pass


def judge_state(configured: bool, counts: dict[str, int], last_err: tuple[str, float] | None,
                last_ok: float | None, now: float | None = None) -> tuple[str, str]:
    """纯判定：(off/ok/error, 人话原因)。

    off=没配齐；error=最近 24h 内最后一件事是「令牌失效/发送失败/读媒体失败」且之后没再成功，
    或近一小时验签失败 ≥5（配置错配或有人伪造回调）；其余=ok。"""
    if not configured:
        return "off", ""
    t = now if now is not None else time.time()
    if int(counts.get("verify_fail_1h", 0)) >= 5:
        return "error", "回调验签连续失败（密钥与平台后台不一致，或有人伪造回调）"
    if last_err and t - last_err[1] < 86400 and (not last_ok or last_ok < last_err[1]):
        why = {"token_fail": "访问令牌失效或权限不足，需要在平台后台重新生成",
               "send_fail": "最近发送失败，请检查号码/主页状态与权限",
               "verify_fail": "回调验签失败（密钥与平台后台不一致，或有人伪造回调）",
               "media_fail": "最近读取客户发来的文件失败",
               "foreign": "收到了发给其它号码/主页的消息，请核对配置里的号码编号或主页编号"
               }.get(last_err[0], "最近有异常")
        return "error", why
    return "ok", ""


async def health_snapshot(channel: str) -> dict[str, Any]:
    """近 24 小时计数 + 最后成功/异常时刻（Redis 优先，退进程内）。"""
    counts: dict[str, int] = {}
    last_err: tuple[str, float] | None = _local_last.get(channel)
    last_ok: float | None = _local_ok.get(channel)
    try:
        r = await redis()
        now = time.time()
        hours = [_hour(now - 3600 * i) for i in range(24)]
        for i, h in enumerate(hours):
            raw = await r.hgetall(f"chan:cnt:{h}") or {}
            for f, v in raw.items():
                ch, _, kind = str(f).partition(":")
                if ch != channel or kind not in HEALTH_KINDS:
                    continue
                counts[kind] = counts.get(kind, 0) + int(v)
                if i == 0 and kind == "verify_fail":
                    counts["verify_fail_1h"] = int(v)
        last = await r.hgetall(f"chan:last:{channel}") or {}
        if last.get("err_at"):
            last_err = (str(last.get("err_kind") or ""), float(last["err_at"]))
        if last.get("ok_at"):
            last_ok = float(last["ok_at"])
    except Exception:  # noqa: BLE001 - Redis 不通：用进程内计数（重启即清零，如实标注）
        for kind in HEALTH_KINDS:
            v = _local_cnt.get(f"{channel}:{kind}", 0)
            if v:
                counts[kind] = v
        counts["verify_fail_1h"] = counts.get("verify_fail", 0)
    return {"counts": counts, "last_err": last_err, "last_ok": last_ok}


# ── 出站 HTTP（测试注入 httpx.MockTransport；生产 None=真网络）──
_TRANSPORT: Any = None


def http_client(timeout: float = 15.0) -> Any:
    import httpx
    return httpx.AsyncClient(timeout=timeout, transport=_TRANSPORT, follow_redirects=False)


# ── 媒体下载护栏（限大小/类型/超时/只认平台域名）──
ALLOWED_MIME_PREFIXES = ("image/", "audio/", "video/", "text/plain", "text/csv", "application/pdf",
                         "application/msword", "application/vnd.openxmlformats-officedocument",
                         "application/vnd.ms-", "application/rtf", "application/octet-stream")


def media_max_bytes() -> int:
    return max(1, env_int("CHANNEL_MEDIA_MAX_MB", 20)) * 1024 * 1024


def mime_allowed(mime: str) -> bool:
    m = (mime or "").split(";", 1)[0].strip().lower()
    if not m:
        return True        # 平台没给类型（少见）→ 交给统一读取层按内容识别
    return m.startswith(ALLOWED_MIME_PREFIXES)


def ext_for(mime: str, kind: str) -> str:
    """mime → 文件扩展名（统一读取层按扩展名分流，平台常不给文件名）。"""
    import mimetypes
    m = (mime or "").split(";", 1)[0].strip().lower()
    special = {"audio/ogg": ".ogg", "image/jpeg": ".jpg", "audio/mpeg": ".mp3", "audio/mp4": ".m4a",
               "audio/aac": ".aac", "audio/amr": ".amr", "video/mp4": ".mp4", "video/3gpp": ".3gp",
               "image/webp": ".webp", "image/png": ".png", "application/pdf": ".pdf"}
    return (special.get(m) or mimetypes.guess_extension(m) or
            {"image": ".jpg", "voice": ".ogg", "audio": ".ogg", "video": ".mp4"}.get(kind, ""))


def host_allowed(url: str, suffixes: tuple[str, ...]) -> bool:
    from urllib.parse import urlsplit
    try:
        p = urlsplit(url)
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    if p.scheme != "https" or not host or p.username or p.password:
        return False
    return any(host == s or host.endswith("." + s) for s in suffixes)


async def download(url: str, *, allowed_hosts: tuple[str, ...], headers: dict[str, str] | None = None,
                   max_bytes: int | None = None, timeout: float = 60.0) -> tuple[bytes, str]:
    """流式下载（超过上限立即断开·只认平台域名·跳转逐跳复核域名·最多 3 跳）。失败 → (b"", "")。"""
    cap = max_bytes or media_max_bytes()
    cur = url
    try:
        async with http_client(timeout=timeout) as c:
            for _hop in range(4):
                if not host_allowed(cur, allowed_hosts):
                    return b"", ""
                async with c.stream("GET", cur, headers=headers or {}) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        nxt = resp.headers.get("location", "")
                        if not nxt:
                            return b"", ""
                        from urllib.parse import urljoin
                        cur = urljoin(cur, nxt)
                        headers = None      # 跳到别的 CDN 节点不带令牌
                        continue
                    if resp.status_code != 200:
                        return b"", ""
                    ctype = resp.headers.get("content-type", "")
                    if not mime_allowed(ctype):
                        return b"", ""
                    clen = resp.headers.get("content-length", "")
                    if clen.isdigit() and int(clen) > cap:
                        return b"", ""
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > cap:
                            return b"", ""
                    return bytes(buf), ctype
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 媒体下载失败(忽略): {type(exc).__name__}")
    return b"", ""


# ── 全局限流（按通道·对外模式兜成本；单 IP/单发送方的刷量由 abuse_guard 负责）──
_global_hits: dict[str, deque[float]] = {}


def global_limited(channel: str, now: float | None = None) -> bool:
    """True=该通道这一分钟已到全局上限（CHANNEL_GLOBAL_MAX_PER_MIN，默认 120）。放行才计数。"""
    t = now if now is not None else time.monotonic()
    q = _global_hits.setdefault(channel, deque())
    while q and t - q[0] > 60:
        q.popleft()
    if len(q) >= max(1, env_int("CHANNEL_GLOBAL_MAX_PER_MIN", 120)):
        return True
    q.append(t)
    return False
