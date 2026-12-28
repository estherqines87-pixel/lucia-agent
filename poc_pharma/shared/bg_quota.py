"""后台任务给前台让配额（借鉴：记忆管线跑前查配额，低了就不抢）。

企业积分跌破低水位时，晨会/巡检/脉动/动态措辞等**后台自我表现类任务**自动让路——老板剩下的每一分积分都该花在真业务上，
不该被 AI 同事的「氛围感」烧掉。那是老板手动关，这是系统自动让。

边界（非承重·锦上添花）：
- 只在客户实例生效（SOUL_REMOTE_URL 存在＝有真积分压力）；中央/开发机恒放行。
- fail-open：余额查不到/中央连不上/任何异常 → 放行（绝不因让路逻辑反噬后台任务）。
- 只影响后台任务；用户主动发起的对话/工具永不经过本闸（那边由 402 权威管）。
- 阈值 env `BG_YIELD_MIN_POINTS`（默认 500）；总闸 `FF_BG_YIELD`（默认开）。
"""
from __future__ import annotations

import os
import time
from typing import Any

# ts 初值必须 -inf（CI）：monotonic() 在刚开机的机器上≈几十秒，用 0.0 当「从未取过」哨兵会被误判为「缓存新鲜」→ 开机后
# 头 10 分钟余额永不获取。
_CACHE: dict[str, Any] = {"ts": float("-inf"), "bal": None}


def _ttl() -> float:
    """余额缓存秒数（每次读 env·写错不再 import 时炸）。"""
    try:
        return float(os.getenv("BG_YIELD_CACHE_S", "600"))
    except ValueError:
        return 600.0


def _threshold() -> int:
    try:
        return int(os.getenv("BG_YIELD_MIN_POINTS", "500"))
    except ValueError:
        return 500


async def _notify_yield_once(bal: int) -> None:
    """d：让路绝不静默——否则老板看面板「晨会已开启」任务却消失=UI 撒谎。每天最多提醒一次（Redis 锁·拿不到锁不发）。"""
    try:
        from poc_pharma.shared import tenant
        from poc_pharma.shared.secretary_outbox import notify_secretary
        from poc_pharma.shared.team_feed import _get_redis
        r = await _get_redis()
        import datetime as _d
        if not await r.set(f"bg_yield:notice:{_d.date.today().isoformat()}", "1",
                           nx=True, ex=90000):
            return
        # 让路的是本机自家的后台任务、看的是本机余额 → 多租户带自家企业号（原来不带=整条丢掉）
        await notify_secretary(
            f"积分余额剩 {bal:,}，晨会/巡检等后台任务已自动让路（把积分留给正事）。"
            "充值后会自动恢复，无需任何操作。", from_agent="secretary", **tenant.home_eid_kw())
    except Exception:  # noqa: BLE001
        pass


async def background_allowed(task: str = "") -> bool:
    """后台任务开跑前问一句：现在够宽裕吗？True=跑，False=这轮让路。"""
    from poc_pharma.shared import runtime_flags
    if not runtime_flags.is_on("FF_BG_YIELD", default=True):   # d：老板可在面板自助关
        return True
    try:
        from poc_pharma.shared import points_reminder

        if not points_reminder._is_instance():
            return True   # 中央/开发机没有客户积分压力
        now = time.monotonic()
        if now - float(_CACHE["ts"]) > _ttl():
            d = await points_reminder.fetch_balance()
            # 失败也要写缓存（负缓存）——否则中央不可达期间每次调用都干等 8s 超时
            _CACHE.update(ts=now, bal=(int(d.get("balance") or 0) if d is not None else None))
        bal = _CACHE["bal"]
        if bal is None or int(bal) > _threshold():
            return True   # 查不到＝不拦（fail-open）
        print(f"[后台让配额] 积分余额 {bal} ≤ 低水位 {_threshold()}，后台任务让路: {task or '?'}")
        await _notify_yield_once(int(bal))
        return False
    except Exception:  # noqa: BLE001 - 让路逻辑绝不成为新故障点
        return True
