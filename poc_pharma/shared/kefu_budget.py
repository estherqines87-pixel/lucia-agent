"""对外客服公网预算：`/chat` 原来只有分钟级滑窗（每 IP 20/分·全局 120/分），没有按天的上限——脚本按 120/分发「正常产品问句」
= 7,200 次/小时真调大模型，一晚把客户预付积分烧光（含透支）。

三道闸，全部在判断引擎 / 大模型之前判，超了回固定话术不进大模型：
1. 每企业每日积分预算 `KEFU_DAILY_POINTS_CAP`（默认 20000 分=¥200/天·0=不限）：按对外面每次大模型回包的
   真实用量折成积分累计（与积分明细同一把尺子 `points.points_for_usage`），每次调用至少记 `KEFU_POINTS_MIN_PER_CALL`；
2. 每企业每日次数上限 `KEFU_DAILY_CALLS_CAP`（默认 2000 次·0=不限）——私有化实例积分口径对不上时的兜底；
3. 每会话每小时上限 `KEFU_SESSION_HOURLY_MAX`（默认 60 次·0=不限）。老板可在面板改每企业的 1/2（Redis hash
`kefu:budget:{eid}`·`kefu_budget_api`）；到顶当天通知老板一次。另：计费只按积分——对外客服不再单独收费（原「付费开通」
与月度许可门已取消），用了按积分扣；`points_ok()` 是对外面的积分闸（积分用尽且缓冲已过 / 欠过透支上限 → 不进大模型），
网页 /chat、海外公开通道两边同用。计数在 Redis（跨进程/重启不丢·键带 TTL）；Redis 不可用时退到进程内计数——预算闸绝不
fail-open 成「无上限」。私有化与托管同样生效；客户可见面只有「名额」口径，不出现积分数字以外的任何技术数字。私有化客户
机本地没有计费真值（锚点 / 倍率只在中央），自己折算的积分少算 10~20 倍——改按中央网关回包里的扣分回执（usage.qk_points）
记账；拿不到回执（中央还没升级 / 流式）时积分不记、只靠次数上限，`usage()` 的积分数报 None（不报一个不准的数）。托管 /
自托管照旧本地折算（本地就是计费权威）。
"""
from __future__ import annotations

import math
import os
import time
from typing import Any

BUDGET_KEY = "kefu:budget:{eid}"            # hash：points_cap / calls_cap（老板覆盖）
_DAY_KEY = "kefu:day:{eid}:{day}"            # hash：calls / points
_SESS_KEY = "kefu:sess:{sid}:{hour}"         # 计数
_NOTIFIED_KEY = "kefu:day:{eid}:{day}:notified"
_POINTS_NOTIFIED_KEY = "kefu:points:{eid}:{day}:notified"

REPLY_DAY = ("今天的咨询名额已用完，请留言或联系人工，我们会尽快回复您。 / "
             "Today's consultation quota is used up — please leave a message or contact our staff. / "
             "Kuota perundingan hari ini telah habis — sila tinggalkan pesanan atau hubungi kakitangan kami.")
REPLY_SESSION = ("这一小时的咨询次数已达上限，请稍后再试或联系人工。 / "
                 "This session has reached its hourly limit — please try again later or contact our staff. / "
                 "Sesi ini telah mencapai had sejam — sila cuba sebentar lagi atau hubungi kakitangan kami.")
# 积分用尽 / 透支封顶：对访客不说「积分」「欠费」这类店家内部状态，只说暂时答不了 + 留言找人工（固定话术·不进大模型）
REPLY_POINTS = ("AI 客服暂时无法答复，请留言或联系人工，我们会尽快回复您。 / "
                "Our AI assistant can't reply right now — please leave a message or contact our staff. / "
                "Pembantu AI kami tidak dapat membalas buat masa ini — sila tinggalkan pesanan atau hubungi kakitangan kami.")

_redis_cli: Any = None
_mem: dict[str, int] = {}          # Redis 不可用时的进程内计数（键名与 Redis 同）
_MEM_CAP = 50_000


def _env_int(name: str, default: int) -> int:
    try:
        v = int((os.getenv(name) or "").strip() or default)
    except ValueError:
        v = default
    return max(0, v)


def default_caps() -> dict[str, int]:
    return {"points_cap": _env_int("KEFU_DAILY_POINTS_CAP", 20000),
            "calls_cap": _env_int("KEFU_DAILY_CALLS_CAP", 2000),
            "session_hourly_max": _env_int("KEFU_SESSION_HOURLY_MAX", 60)}


def _min_points_per_call() -> int:
    return _env_int("KEFU_POINTS_MIN_PER_CALL", 1)


def _day() -> str:
    return time.strftime("%Y%m%d", time.localtime())


def _hour() -> str:
    return time.strftime("%Y%m%d%H", time.localtime())


async def _get_redis() -> Any:
    global _redis_cli
    if _redis_cli is None:
        import redis.asyncio as aioredis
        _redis_cli = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    return _redis_cli


async def enterprise_key() -> str:
    """本实例企业号；多租户中央栈派生不出 → "0"（共用一桶·中央只有演示客服）。"""
    try:
        from poc_pharma.shared import tenant
        eid = await tenant.own_eid()
        return str(int(eid)) if eid is not None else "0"
    except Exception:  # noqa: BLE001
        return "0"


def _mem_incr(key: str, n: int, ttl: int) -> int:   # noqa: ARG001 - 进程内计数不做过期，靠按日/按时键名自然翻篇
    if len(_mem) > _MEM_CAP:
        _mem.clear()
    _mem[key] = int(_mem.get(key, 0)) + int(n)
    return _mem[key]


async def _hincr(key: str, field: str, n: int, ttl: int) -> int:
    try:
        r = await _get_redis()
        v = int(await r.hincrby(key, field, int(n)))
        await r.expire(key, ttl)
        return v
    except Exception:  # noqa: BLE001 - 退到进程内
        return _mem_incr(f"{key}:{field}", n, ttl)


async def _hget(key: str, field: str) -> int:
    try:
        r = await _get_redis()
        v = await r.hget(key, field)
        return int(v or 0)
    except Exception:  # noqa: BLE001
        return int(_mem.get(f"{key}:{field}", 0))


async def _incr(key: str, n: int, ttl: int) -> int:
    try:
        r = await _get_redis()
        v = int(await r.incrby(key, int(n)))
        if v == n:
            await r.expire(key, ttl)
        return v
    except Exception:  # noqa: BLE001
        return _mem_incr(key, n, ttl)


async def _get(key: str) -> int:
    try:
        r = await _get_redis()
        return int(await r.get(key) or 0)
    except Exception:  # noqa: BLE001
        return int(_mem.get(key, 0))


async def caps(eid: str | None = None) -> dict[str, int]:
    """生效上限：老板覆盖（Redis hash）> env 默认。"""
    out = default_caps()
    eid = eid or await enterprise_key()
    try:
        r = await _get_redis()
        raw = await r.hgetall(BUDGET_KEY.format(eid=eid)) or {}
        for k in ("points_cap", "calls_cap"):
            if k in raw and str(raw[k]).strip().isdigit():
                out[k] = int(raw[k])
    except Exception:  # noqa: BLE001 - 读不到覆盖 → 按默认
        pass
    return out


async def set_caps(eid: str, *, points_cap: int | None = None, calls_cap: int | None = None) -> dict[str, int]:
    """老板改本企业上限（None=不动·0=不限）。先校验范围（ValueError），写不进 Redis 直接抛给端点回 503。"""
    for name, v in (("points_cap", points_cap), ("calls_cap", calls_cap)):
        if v is not None and (v < 0 or v > 100_000_000):
            raise ValueError(f"{name} 超出范围")
    r = await _get_redis()
    key = BUDGET_KEY.format(eid=eid)
    for name, v in (("points_cap", points_cap), ("calls_cap", calls_cap)):
        if v is not None:
            await r.hset(key, name, str(int(v)))
    return await caps(eid)


def _projected() -> bool:
    try:
        from poc_pharma.shared import points
        return points.is_projection_client()
    except Exception:  # noqa: BLE001
        return False


async def usage(eid: str | None = None) -> dict[str, Any]:
    """今日用量。私有化客户机今天一张扣分回执都没收到 → points=None（只有次数可信·不报不准的积分数）。"""
    eid = eid or await enterprise_key()
    key = _DAY_KEY.format(eid=eid, day=_day())
    pts: int | None = await _hget(key, "points")
    if _projected() and not await _hget(key, "rcpt"):
        pts = None
    return {"day": _day(), "calls": await _hget(key, "calls"), "points": pts}


async def points_ok() -> bool:
    """对外面积分闸：本企业积分还能不能用。判定唯一在 points.points_state（与 /ask 的 _blocked_by_points、dashboard 的
    _points_gate 同一口径·透支封顶也在里面）。

    投射客户机 → True（中央网关是唯一计费权威·余额不足时中央 402；本地库是幽灵钱包不拿来拦人）；
    多租户中央栈 / 查不到本企业 → True（中央那个公网客服是中央自家的演示客服·不错扣别家）；任何异常 → True（fail-open·
    与其它积分闸同口径——拦人的承重在中央网关与 points_state，这里坏了不能把客服打哑）。"""
    try:
        from poc_pharma.shared import points, tenant
        if points.is_projection_client():
            return True
        eid = await tenant.own_eid()
        if not eid:
            return True
        return bool((await points.points_state(int(eid))).get("ok", True))
    except Exception:  # noqa: BLE001
        return True


async def notify_points_paused() -> None:
    """对外客服因积分用尽暂停答复：当天只告诉老板一次（Argus 署名·写不进收件箱走秘书原路）。绝不抛。"""
    try:
        eid = await enterprise_key()
        first = True
        k = _POINTS_NOTIFIED_KEY.format(eid=eid, day=_day())
        try:
            r = await _get_redis()
            first = bool(await r.set(k, "1", nx=True, ex=2 * 86400))
        except Exception:  # noqa: BLE001
            first = k not in _mem
            _mem[k] = 1
        if not first:
            return
        from poc_pharma.shared import argus, secretary_outbox, tenant
        text = "网页客服有客户在咨询，但本企业 AI 额度（积分）已用尽，AI 客服暂停答复，请尽快充值。"
        target = int(eid) if eid.isdigit() and eid != "0" else None
        if target is None and await tenant.is_multi_tenant():
            target = tenant.home_eid_sync()   # 与名额到顶同口径：中央的公网客服是中央自家的 → 只告诉中央自家老板
        if not await argus.signal(target, argus.Finding("atk.kefu_points", f"atk.kefu_points:{_day()}", "medium",
                                                          "对外客服因积分用尽暂停", text, ttl=86400)):
            await secretary_outbox.notify_secretary(text, from_agent="concierge", eid=target)
    except Exception:  # noqa: BLE001
        pass


async def check(sid: str | None) -> str:
    """判断引擎/大模型之前调：返回 "" = 放行；"day" = 今日名额用完；"session" = 本会话这小时超限。"""
    eid = await enterprise_key()
    c = await caps(eid)
    u = await usage(eid)
    hit = ""
    if c["calls_cap"] and u["calls"] >= c["calls_cap"]:
        hit = "day"
    elif c["points_cap"] and u["points"] is not None and u["points"] >= c["points_cap"]:
        hit = "day"
    elif sid and c["session_hourly_max"]:
        n = await _get(_SESS_KEY.format(sid=sid, hour=_hour()))
        if n >= c["session_hourly_max"]:
            hit = "session"
    if hit == "day":
        await _notify_once(eid, c, u)
    return hit


async def charge_call(sid: str | None) -> None:
    """放行进大模型之前先记一次（失败/被 Jev 拦也算·宁可多算）。"""
    eid = await enterprise_key()
    key = _DAY_KEY.format(eid=eid, day=_day())
    await _hincr(key, "calls", 1, 2 * 86400)
    mn = _min_points_per_call()
    if mn:
        await _hincr(key, "points", mn, 2 * 86400)
    if sid:
        await _incr(_SESS_KEY.format(sid=sid, hour=_hour()), 1, 2 * 3600)


def _receipt(usage_obj: Any) -> float | None:
    """中央网关回包里的本次扣分回执（usage.qk_points·积分口径）；没有 / 不是数 → None。"""
    v = getattr(usage_obj, "qk_points", None)
    if v is None:
        extra = getattr(usage_obj, "model_extra", None)
        if isinstance(extra, dict):
            v = extra.get("qk_points")
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f >= 0 and math.isfinite(f) else None


async def charge_response(response: Any) -> int:
    """对外面每次大模型回包按真实用量折积分累计（与积分明细同一把尺子）。返回记入的分数；绝不抛。
    私有化客户机：按中央扣分回执记（不足 1 分的回执向上取整成 1 分·宁可多算）；没有回执 → 不记积分（只靠次数上限）。"""
    try:
        usage_obj = getattr(response, "usage", None)
        if usage_obj is None:
            return 0
        if _projected():
            rc = _receipt(usage_obj)
            if rc is None:
                return 0
            eid = await enterprise_key()
            key = _DAY_KEY.format(eid=eid, day=_day())
            await _hincr(key, "rcpt", 1, 2 * 86400)
            pts_rc = int(math.ceil(rc)) if rc > 0 else 0
            if pts_rc > 0:
                await _hincr(key, "points", pts_rc, 2 * 86400)
            return pts_rc
        in_t = int(getattr(usage_obj, "input_tokens", 0) or 0)
        out_t = int(getattr(usage_obj, "output_tokens", 0) or 0)
        cache_r = int(getattr(usage_obj, "cache_read_input_tokens", 0) or 0)
        cache_w = int(getattr(usage_obj, "cache_creation_input_tokens", 0) or 0)
        if not (in_t or out_t or cache_r or cache_w):
            return 0
        from poc_pharma.shared import points
        cache_w = points.billable_cache_write(usage_obj)   # 一小时缓存按 TTL 折算
        pts = int(points.points_for_usage(str(getattr(response, "model", "") or ""), in_t, out_t, cache_r, cache_w))
        if pts <= 0:
            return 0
        eid = await enterprise_key()
        await _hincr(_DAY_KEY.format(eid=eid, day=_day()), "points", pts, 2 * 86400)
        return pts
    except Exception:  # noqa: BLE001
        return 0


async def _notify_once(eid: str, c: dict[str, int], u: dict[str, Any]) -> None:
    """到顶当天只通知老板一次（通知中心）。绝不抛。"""
    try:
        first = True
        try:
            r = await _get_redis()
            first = bool(await r.set(_NOTIFIED_KEY.format(eid=eid, day=_day()), "1", nx=True, ex=2 * 86400))
        except Exception:  # noqa: BLE001
            k = _NOTIFIED_KEY.format(eid=eid, day=_day())
            first = k not in _mem
            _mem[k] = 1
        if not first:
            return
        from poc_pharma.shared import secretary_outbox, tenant
        _pt = f"·约 {int(u['points'])} 积分" if u.get("points") is not None else ""
        text = (f"对外客服今天的咨询名额已用完（今日 {int(u['calls'])} 次{_pt}），"
                "新来的客户只会收到「请留言或联系人工」。如需放宽，请到设置里调整对外客服每日预算。")
        target = int(eid) if eid.isdigit() and eid != "0" else None
        if target is None and await tenant.is_multi_tenant():
            target = tenant.home_eid_sync()   # 中央的公网客服是中央自家的 → 只告诉中央自家老板
        # 改由 Argus（安全值守）告诉老板——它在 main 里收件、去重、只推老板（这里在对外客服容器里只投一条）
        from poc_pharma.shared import argus
        from poc_pharma.shared.clock import now_local
        _n = now_local()
        _left = int(86400 - (_n.hour * 3600 + _n.minute * 60 + _n.second)) + 60
        if not await argus.signal(target, argus.Finding("atk.kefu_cap", f"atk.kefu_cap:{_day()}", "medium",
                                                          "对外客服今天的名额已用完", text, ttl=_left)):
            await secretary_outbox.notify_secretary(text, from_agent="concierge", eid=target)   # 收件箱写不进 → 原路
    except Exception:  # noqa: BLE001
        pass


def reset_memory() -> None:
    """单测用。"""
    _mem.clear()
