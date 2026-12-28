"""错误签名（巡检修复 Agent 第 2 层）。

把异常归一成**签名**：异常类型 + 仓库内调用栈帧（相对路径:函数名:行号）+ 版本号 + 发生位置 + 外部依赖分类。
**绝不包含**异常消息原文 / 参数 / 用户文本 / 价格 / 个人信息——签名里的每个字段都过白名单正则，
不合规的字段直接丢弃或替换成「?」，结构上就装不下任意文本（既防泄密，也防签名被拿来做提示词注入：
中央的 AI 诊断读到的只可能是类名、文件路径、函数名、行号）。

用途：
- 各容器在兜底点（告警、全局中间件、重试最终失败、定时任务失败）调 `record()`，按「签名×小时」计数进 Redis；
- 客户实例的 main 每 10 分钟把增量经 `/client/errors` 报给中央（`report_loop`）；中央自己的直接被巡检器读取；
- 同一条上报里顺带两类**纯计数**：安全事件（`abuse:cnt:*`）与运维自愈动作（`selfheal:cnt:*`），种类是固定枚举。

绝不反噬业务：所有入口 fail-silent。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import time
import traceback
from typing import Any

# ── 字段白名单（中央网关用同一套校验收报告·改这里两边一起生效）──
SIG_ID_RE = re.compile(r"^[0-9a-f]{16}$")
EXC_TYPE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,79}$")
FRAME_RE = re.compile(r"^(poc_pharma|scripts)/[A-Za-z0-9_/.-]{1,150}\.py:[A-Za-z_<>][A-Za-z0-9_<>.]{0,79}:\d{1,6}$")
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,31}$")
WHERE_KINDS = ("alert", "http", "llm_retry", "sched", "task", "other", "fe", "desktop")
# 前端/桌面崩溃签名的帧：资源文件名(去查询串)·函数名·行号——同样装不下任意文本
FE_FRAME_RE = re.compile(r"^(fe|desktop)/[A-Za-z0-9_.-]{1,80}\.(js|cjs|mjs):[A-Za-z_$<>][\w$<>.]{0,79}:\d{1,7}$")
CLASS_KINDS = ("", "billing", "auth", "network", "timeout", "ratelimit", "disk", "points")
# 安全事件计数种类（abuse_guard 写 `abuse:cnt:{小时}`）与运维自愈动作种类（selfheal 写 `selfheal:cnt:{小时}`）
SEC_KINDS = ("login_fail", "inj_hit", "ssrf_block", "tenant_deny", "rbac_deny", "unauth_scan",
             "export_bulk", "ann_probe", "ip_ban", "acct_ban")
# IM 通道接口健康计数（通道无关）：`im:cnt:{小时}` 的 field = "{通道}|{种类}"。种类固定枚举；通道名只认小写标识（
# feishu/wecom/whatsapp/messenger/instagram/telegram…以后新增的自动纳入，不写死名单）。只计数，不存任何原文。
IM_KINDS = ("token_fail", "verify_fail", "send_fail", "api_error", "ok_call")
IM_CHANNEL_RE = re.compile(r"^[a-z][a-z0-9_]{1,23}$")
IM_MAX_FIELDS = 64


def im_field(channel: str, kind: str) -> str | None:
    """通道+种类 → 计数 field；任一不合规 → None（不计）。"""
    ch = str(channel or "")
    return f"{ch}|{kind}" if IM_CHANNEL_RE.fullmatch(ch) and kind in IM_KINDS else None


def valid_im_field(field: str) -> bool:
    ch, sep, kind = str(field or "").partition("|")
    return bool(sep) and im_field(ch, kind) == field


def sanitize_im_counts(raw: Any) -> dict[str, int]:
    """上报里的 im 计数：只认合规 field、计数在合理范围、最多 IM_MAX_FIELDS 个。"""
    out: dict[str, int] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if len(out) >= IM_MAX_FIELDS:
            break
        if isinstance(k, str) and valid_im_field(k):
            try:
                n = int(v)
            except (TypeError, ValueError):
                continue
            if 0 < n <= 1_000_000:
                out[k] = n
    return out
HEAL_KINDS = ("kb_media_requeue", "kb_vision_requeue", "kb_stuck_closed", "resume_rescore",
              "lock_fix", "sched_retry", "model_fetch_kick")

MAX_FRAMES = 8              # 只留最内层 8 个仓库帧（够定位·不够拼出业务流程）
MAX_SIGS_PER_REPORT = 100
MAX_REPORT_BYTES = 64 * 1024
_META_CAP = 3000            # 本机签名元数据上限（防异常风暴把 Redis 撑爆）
_CNT_TTL = 72 * 3600
_REPO_ROOT_MARKERS = ("/poc_pharma/", "/scripts/")


def _version() -> str:
    v = (os.getenv("CLIENT_VERSION") or os.getenv("APP_VERSION") or "dev").strip()
    return v if VERSION_RE.fullmatch(v) else "dev"


def _rel_path(path: str) -> str | None:
    """绝对路径 → 仓库相对路径（只认 poc_pharma/ 与 scripts/ 下的 .py）；第三方库/标准库 → None。"""
    p = (path or "").replace("\\", "/")
    if "/site-packages/" in p or "/dist-packages/" in p:
        return None
    for marker in _REPO_ROOT_MARKERS:
        i = p.rfind(marker)
        if i >= 0:
            rel = p[i + 1:]
            if rel.endswith(".py") or rel.endswith(".so"):
                return rel if rel.endswith(".py") else rel.rsplit(".", 1)[0] + ".py"
    return None


def classify_exc(exc: BaseException) -> str:
    """外部依赖分类（固定枚举·只看类型与状态码，**不读消息原文进签名**；
    余额不足需要看一眼消息里的固定特征词，读完只留下枚举值）。"""
    try:
        name = type(exc).__name__
        status = getattr(exc, "status_code", None)
        low = str(exc).lower()[:400]
        if "credit balance" in low or "purchase credits" in low:
            return "billing"
        if status == 402 or "积分" in low:
            return "points"
        if status == 401 or "authentication_error" in low:
            return "auth"
        if status == 429 or "RateLimit" in name:
            return "ratelimit"
        if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
            return "disk"
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or "Timeout" in name:
            return "timeout"
        if isinstance(exc, ConnectionError) or "Connect" in name or name == "gaierror":
            return "network"
    except Exception:  # noqa: BLE001
        pass
    return ""


class ExpectedFallbackError(RuntimeError):
    """已知、已兜底的控制流异常（例：同事的流式接口暂时不可用 → 改走非流式，回复不丢）。照常抛、照常走告警，但**不记成代码
    Bug 签名**——否则发版重启窗口里的正常回退会被巡检当 Bug 排队修（晚实例）。真正的根因（对方 5xx 等）会在出错的那个进
    程里按它自己的异常记。"""


def signature_of(exc: BaseException, where: str = "other") -> dict[str, Any] | None:
    """异常 → 签名 dict；没有任何仓库内帧也照样出签名（帧列表为空）。绝不抛。

    签名 id = sha256(类型 + 帧链去掉行号)[:16]——**跨版本稳定**（行号变了还是同一个问题），
    行号与版本作为属性保留，便于定位与判「修了又回来」。"""
    try:
        t = type(exc)
        mod = getattr(t, "__module__", "") or ""
        # 口径=「顶层包名.类名」（redis.ConnectionError / httpx.ConnectError），内置异常无前缀
        tname = t.__qualname__ if mod in ("builtins", "") else f"{mod.split('.', 1)[0]}.{t.__qualname__}"
        if not EXC_TYPE_RE.fullmatch(tname):
            tname = "UnknownError"
        frames: list[str] = []
        for fs in traceback.extract_tb(exc.__traceback__):
            rel = _rel_path(fs.filename)
            if not rel:
                continue
            fr = f"{rel}:{fs.name}:{int(fs.lineno or 0)}"
            if FRAME_RE.fullmatch(fr):
                frames.append(fr)
        frames = frames[-MAX_FRAMES:]
        w = where if where in WHERE_KINDS else "other"
        c = classify_exc(exc)
        chain = "|".join(f.rsplit(":", 1)[0] for f in frames)
        sid = hashlib.sha256(f"{tname}|{chain}".encode()).hexdigest()[:16]
        return {"id": sid, "t": tname, "f": frames, "v": _version(), "w": w, "c": c}
    except Exception:  # noqa: BLE001
        return None


def sanitize_sig(raw: Any) -> dict[str, Any] | None:
    """校验一条（来自客户机的）签名：任何字段不合白名单 → 丢弃该字段/整条。中央入库前必过。"""
    if not isinstance(raw, dict):
        return None
    sid = str(raw.get("id") or "")
    t = str(raw.get("t") or "")
    if not SIG_ID_RE.fullmatch(sid) or not EXC_TYPE_RE.fullmatch(t):
        return None
    frames = [str(f) for f in (raw.get("f") or [])[:MAX_FRAMES]
              if isinstance(f, str) and (FRAME_RE.fullmatch(f) or FE_FRAME_RE.fullmatch(f))]
    v = str(raw.get("v") or "")
    w = str(raw.get("w") or "other")
    c = str(raw.get("c") or "")
    try:
        n = max(0, min(int(raw.get("n") or 1), 5_000))   # 单条计数封顶（原 1e6=一条上报就能把任意帧推成 bug）
    except (TypeError, ValueError):
        return None
    out: dict[str, Any] = {"id": sid, "t": t, "f": frames,
                           "v": v if VERSION_RE.fullmatch(v) else "dev",
                           "w": w if w in WHERE_KINDS else "other",
                           "c": c if c in CLASS_KINDS else "", "n": n}
    return out


def sanitize_counts(raw: Any, allowed: tuple[str, ...]) -> dict[str, int]:
    out: dict[str, int] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if k in allowed:
            try:
                n = int(v)
            except (TypeError, ValueError):
                continue
            if 0 < n <= 1_000_000:
                out[str(k)] = n
    return out


def _hour(ts: float | None = None) -> str:
    return time.strftime("%Y%m%d%H", time.gmtime(ts if ts is not None else time.time()))


_redis_cli: Any = None


async def _get_redis() -> Any:
    global _redis_cli
    if _redis_cli is None:
        import redis.asyncio as aioredis
        _redis_cli = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    return _redis_cli


async def record(exc: BaseException | None, where: str = "other", *, r: Any = None) -> str | None:
    """记一次异常（签名×小时计数）。同一个异常对象只记一次（多个兜底点叠加不重复计）。返回签名 id。"""
    if exc is None or isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit, ExpectedFallbackError)):
        return None
    try:
        if getattr(exc, "__qk_sig__", None):
            return str(exc.__qk_sig__)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    sig = signature_of(exc, where)
    if not sig:
        return None
    try:
        exc.__qk_sig__ = sig["id"]  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    try:
        r = r or await _get_redis()
        key = f"errsig:cnt:{_hour()}"
        await r.hincrby(key, sig["id"], 1)
        await r.expire(key, _CNT_TTL)
        now = int(time.time())
        cur = await r.hget("errsig:meta", sig["id"])
        if cur:
            meta = json.loads(cur)
            meta.update(f=sig["f"], v=sig["v"], last=now)
        else:
            if int(await r.hlen("errsig:meta") or 0) >= _META_CAP:
                return sig["id"]
            meta = {**sig, "first": now, "last": now}
        await r.hset("errsig:meta", sig["id"], json.dumps(meta, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        pass
    return sig["id"]


_PENDING: set[asyncio.Task[Any]] = set()


def record_nowait(exc: BaseException | None, where: str = "other") -> None:
    """同步上下文用：有事件循环就丢后台记；没有就算了。绝不抛。"""
    if exc is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    try:
        t = loop.create_task(record(exc, where))
        _PENDING.add(t)
        t.add_done_callback(_PENDING.discard)
    except Exception:  # noqa: BLE001
        pass


async def record_current(where: str = "other") -> str | None:
    """在 except 块里（含被 except 块 await 的协程里）调：取当前正在处理的异常记下。"""
    exc = sys.exc_info()[1]
    if exc is None:
        return None
    return await record(exc, where)


async def bump(prefix: str, kind: str, n: int = 1, *, r: Any = None) -> None:
    """纯计数（安全事件 `abuse` / 自愈动作 `selfheal`）：`{prefix}:cnt:{小时}` HINCRBY。绝不抛。"""
    allowed = SEC_KINDS if prefix == "abuse" else HEAL_KINDS if prefix == "selfheal" else ()
    ok = valid_im_field(kind) if prefix == "im" else kind in allowed
    if not ok or n <= 0:
        return
    try:
        r = r or await _get_redis()
        key = f"{prefix}:cnt:{_hour()}"
        await r.hincrby(key, kind, int(n))
        await r.expire(key, _CNT_TTL)
    except Exception:  # noqa: BLE001
        pass


def bump_nowait(prefix: str, kind: str, n: int = 1) -> None:
    """同步/热路径用（飞书/企业微信每次接口调用都计数）：丢后台计，不等 Redis。绝不抛。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    try:
        t = loop.create_task(bump(prefix, kind, n))
        _PENDING.add(t)
        t.add_done_callback(_PENDING.discard)
    except Exception:  # noqa: BLE001
        pass


async def record_sig(sig: dict[str, Any], *, r: Any = None) -> str | None:
    """记一条**外来**签名（前端/桌面崩溃上报）：先过 sanitize_sig 白名单，再按签名×小时计数。id 由服务端按「类型+帧链去行号」
    重算——不信客户端给的 id。"""
    try:
        t = str(sig.get("t") or "")
        frames = [str(f) for f in (sig.get("f") or [])[:MAX_FRAMES] if isinstance(f, str)]
        chain = "|".join(f.rsplit(":", 1)[0] for f in frames)
        sid = hashlib.sha256(f"{t}|{chain}".encode()).hexdigest()[:16]
        clean = sanitize_sig({**sig, "id": sid, "n": 1})
    except Exception:  # noqa: BLE001
        return None
    if not clean:
        return None
    try:
        r = r or await _get_redis()
        key = f"errsig:cnt:{_hour()}"
        await r.hincrby(key, clean["id"], 1)
        await r.expire(key, _CNT_TTL)
        now = int(time.time())
        cur = await r.hget("errsig:meta", clean["id"])
        if cur:
            meta = json.loads(cur)
            meta.update(f=clean["f"], v=clean["v"], last=now)
        else:
            if int(await r.hlen("errsig:meta") or 0) >= _META_CAP:
                return clean["id"]
            meta = {k: clean[k] for k in ("id", "t", "f", "v", "w", "c")}
            meta.update(first=now, last=now)
        await r.hset("errsig:meta", clean["id"], json.dumps(meta, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        pass
    return clean["id"]


# ── 上报（客户实例 → 中央）：按小时桶算「上次报过之后的增量」──
async def _delta(r: Any, prefix: str, hours: list[str], done: str = "rep") -> dict[str, int]:
    """`{prefix}:cnt:{小时}` 减去已消费记账 `{prefix}:{done}:{小时}` 的增量。done 区分消费者
    （客户实例上报用 rep；中央巡检器读本机用 patrol）。"""
    out: dict[str, int] = {}
    for h in hours:
        cur = await r.hgetall(f"{prefix}:cnt:{h}") or {}
        done_map = await r.hgetall(f"{prefix}:{done}:{h}") or {}
        for k, v in cur.items():
            d = int(v) - int(done_map.get(k) or 0)
            if d > 0:
                out[k] = out.get(k, 0) + d
    return out


async def _mark_reported(r: Any, prefix: str, hours: list[str], done: str = "rep",
                         snapshot: dict[str, dict[str, str]] | None = None) -> None:
    """把「已消费」推进到组报告那一刻的快照（快照之后新增的计数下一轮再报，不丢）。"""
    for h in hours:
        cur = (snapshot or {}).get(h) if snapshot is not None else await r.hgetall(f"{prefix}:cnt:{h}")
        if cur:
            await r.hset(f"{prefix}:{done}:{h}", mapping=cur)
            await r.expire(f"{prefix}:{done}:{h}", _CNT_TTL)


async def snapshot_counts(r: Any, prefix: str, hours: list[str]) -> dict[str, dict[str, str]]:
    return {h: dict(await r.hgetall(f"{prefix}:cnt:{h}") or {}) for h in hours}


async def local_delta_sigs(r: Any, done: str = "patrol",
                           now: float | None = None) -> tuple[list[dict[str, Any]], dict[str, int], Any]:
    """中央巡检器读**本机**签名与自愈计数的增量（不经网络）。返回 (签名列表, 自愈计数, 提交函数)。"""
    hours = _recent_hours(3, now)
    snap_sig = await snapshot_counts(r, "errsig", hours)
    snap_heal = await snapshot_counts(r, "selfheal", hours)
    counts: dict[str, int] = {}
    for h in hours:
        done_map = await r.hgetall(f"errsig:{done}:{h}") or {}
        for k, v in snap_sig[h].items():
            d = int(v) - int(done_map.get(k) or 0)
            if d > 0:
                counts[k] = counts.get(k, 0) + d
    heal: dict[str, int] = {}
    for h in hours:
        done_map = await r.hgetall(f"selfheal:{done}:{h}") or {}
        for k, v in snap_heal[h].items():
            d = int(v) - int(done_map.get(k) or 0)
            if d > 0 and k in HEAL_KINDS:
                heal[k] = heal.get(k, 0) + d
    sigs: list[dict[str, Any]] = []
    for sid, n in counts.items():
        raw = await r.hget("errsig:meta", sid)
        if not raw:
            continue
        try:
            s = sanitize_sig({**json.loads(raw), "n": n})
        except Exception:  # noqa: BLE001
            s = None
        if s:
            sigs.append(s)

    async def _commit() -> None:
        await _mark_reported(r, "errsig", hours, done, snap_sig)
        await _mark_reported(r, "selfheal", hours, done, snap_heal)
    return sigs, heal, _commit


def _recent_hours(n: int = 3, now: float | None = None) -> list[str]:
    t = now if now is not None else time.time()
    return sorted({_hour(t - 3600 * i) for i in range(n)})


async def build_report(r: Any, now: float | None = None) -> dict[str, Any]:
    """组一份增量上报（不改状态；成功送达后再 `commit_report`）。"""
    hours = _recent_hours(3, now)
    snaps = {p: await snapshot_counts(r, p, hours) for p in ("errsig", "abuse", "selfheal", "im")}
    sig_counts = await _delta(r, "errsig", hours)
    sigs: list[dict[str, Any]] = []
    for sid, n in sorted(sig_counts.items(), key=lambda kv: -kv[1])[:MAX_SIGS_PER_REPORT]:
        raw = await r.hget("errsig:meta", sid)
        if not raw:
            continue
        try:
            meta = json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        s = sanitize_sig({**meta, "n": n})
        if s:
            sigs.append(s)
    rep = {"v": _version(), "sigs": sigs,
           "sec": sanitize_counts(await _delta(r, "abuse", hours), SEC_KINDS),
           "heal": sanitize_counts(await _delta(r, "selfheal", hours), HEAL_KINDS),
           "im": sanitize_im_counts(await _delta(r, "im", hours)),
           "hours": hours, "_snap": snaps}
    # 体积硬上限：超了就砍签名条数（宁少报不超限被拒）
    def _size() -> int:
        return len(json.dumps({k: rep[k] for k in ("v", "sigs", "sec", "heal", "im")}, ensure_ascii=False).encode())
    while sigs and _size() > MAX_REPORT_BYTES:
        sigs.pop()
    return rep


async def commit_report(r: Any, hours: list[str], snaps: dict[str, Any] | None = None) -> None:
    for p in ("errsig", "abuse", "selfheal", "im"):
        await _mark_reported(r, p, hours, "rep", (snaps or {}).get(p) if snaps else None)


def _is_instance() -> bool:
    from poc_pharma.shared import edition
    if edition.is_community():
        return False
    return bool((os.getenv("SOUL_REMOTE_URL") or "").strip())


async def report_once(*, transport: Any = None) -> dict[str, Any]:
    """报一次；没东西就不发。返回 {sent, sigs, sec, heal}。"""
    r = await _get_redis()
    rep = await build_report(r)
    # 没东西也至少每 6 小时报一次空报告＝心跳（中央据此知道这台在线、跑的是哪个版本）
    try:
        last = float(await r.get("errsig:last_sent") or 0)
    except Exception:  # noqa: BLE001
        last = 0.0
    beat = time.time() - last >= float(os.getenv("ERRSIG_HEARTBEAT_SEC", str(6 * 3600)))
    if not (rep["sigs"] or rep["sec"] or rep["heal"] or rep.get("im") or beat):
        return {"sent": False, "sigs": 0}
    base = (os.getenv("SOUL_REMOTE_URL") or "").rstrip("/") if _is_instance() else ""
    if not base:
        return {"sent": False, "sigs": len(rep["sigs"])}
    import httpx

    from poc_pharma.shared.central_headers import instance_headers
    body = {k: rep[k] for k in ("v", "sigs", "sec", "heal", "im")}
    async with httpx.AsyncClient(timeout=10, transport=transport) as c:
        resp = await c.post(f"{base}/client/errors", json=body, headers=instance_headers())
    if resp.status_code == 200:
        await commit_report(r, rep["hours"], rep.get("_snap"))
        await r.set("errsig:last_sent", str(int(time.time())), ex=30 * 86400)
        return {"sent": True, "sigs": len(rep["sigs"]), "sec": rep["sec"], "heal": rep["heal"]}
    return {"sent": False, "status": resp.status_code, "sigs": len(rep["sigs"])}


async def report_loop() -> None:
    """main 后台（只在客户实例跑）：每 10 分钟报一次增量。失败下轮再报（增量不丢）。"""
    if not _is_instance():
        return
    await asyncio.sleep(float(os.getenv("ERRSIG_REPORT_START_DELAY", "90")))
    while True:
        try:
            await report_once()
        except Exception as exc:  # noqa: BLE001 上报绝不拖垮 main
            print(f"[errsig] 上报失败(下轮再试): {type(exc).__name__}")
        await asyncio.sleep(float(os.getenv("ERRSIG_REPORT_INTERVAL", "600")))
