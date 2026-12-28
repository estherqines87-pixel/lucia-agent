"""客户侧积分充值提醒（余额哨兵的客户半场）。

厂商侧哨兵（points._low_points_watch → 厂商渠道催费）早有；本模块补**客户自己**的那半：
实例定期问中央要自己的积分余额（新端点 `/client/points`·实例令牌鉴权），跌破阈值 →
用企业自己的渠道（on-call 群/老板秘书）提醒老板充值。

文案铁律：客户/企业可见面**只许积分口径**——绝不出现tokens/模型名/输入输出/上游平台等任何技术字眼。

防刷屏：每档阈值每天最多提醒一次（本地 Redis 锁·连不上锁 = 不发,宁漏勿刷）。渠道：所有已接入的渠道都发——群（飞书值班群
/企业微信群机器人/老板放行的 Telegram 群）+ 私聊老板（飞书/企业微信/WhatsApp/Telegram/Messenger/Instagram）+ Dashboard
通知中心；什么都没接只有 Dashboard（`ops_notify.notify_boss_everywhere`）。中央托管企业不跑本模块（没有远程中央地址）—
—由中央扣分处 `points._low_points_watch` 按同一条话术进它自己的 Dashboard。fail-open：中央连不上/查询失败 → 静默跳过（
提醒是锦上添花,绝不反噬业务）。正交价格红线/计费：只读余额、只发人话提醒；扣费权威仍在中央网关。
"""
from __future__ import annotations

import os
from typing import Any


def _levels() -> list[int]:
    """提醒阈值（积分）。env `POINTS_REMIND_LEVELS` 可配,默认 2000（低于 2000 就提醒）。"""
    raw = os.getenv("POINTS_REMIND_LEVELS", "2000")
    out: list[int] = []
    for p in raw.split(","):
        try:
            out.append(int(p.strip()))
        except ValueError:
            continue
    return sorted(set(out), reverse=True)


def _is_instance() -> bool:
    """只在客户实例跑（有远程中央地址）；中央/开发机静默不动。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        return False
    return bool((os.getenv("SOUL_REMOTE_URL") or "").strip())


async def fetch_balance() -> dict[str, Any] | None:
    """问中央要本企业余额：GET /client/points。失败 → None（静默）。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        return None
    base = (os.getenv("SOUL_REMOTE_URL") or os.getenv("ANTHROPIC_BASE_URL") or "").rstrip("/")
    if not base:
        return None
    try:
        import httpx

        from poc_pharma.shared.central_headers import instance_headers
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(f"{base}/client/points", headers=instance_headers())
            if r.status_code != 200:
                return None
            d = r.json()
            return d if isinstance(d, dict) and "balance" in d else None
    except Exception:  # noqa: BLE001 - 网络问题静默（下轮再试）
        return None


def _message(bal: int, exhausted: bool, stopped: bool = False) -> str:
    """老板看的提醒话术——只积分口径（无 tokens/模型/输入输出/技术词）。

    stopped=中央判定已硬停（缓冲到点或欠满上限·两道上限先到先停）。原「数小时后暂停」在欠满上限时不成立，故已停说已停、
    未停只说即将，不承诺时长；上限本身不对客户提。"""
    if stopped:
        return ("🪫 积分已用完，AI 同事们已暂停服务。"
                "请到后台「我的积分」充值或使用激活码,充上即恢复。")
    if exhausted:
        return ("🪫 积分已用完：AI 同事们即将暂停服务。"
                "请尽快到后台「我的积分」充值或使用激活码,充上即恢复。")
    return (f"🪫 积分余额不足：当前剩余 {bal:,} 积分。"
            "请及时到后台「我的积分」充值或使用激活码,以免 AI 服务中断。")


async def check_and_remind() -> bool:
    """查余额 → 跌破阈值 → 提醒老板（每档每天一次）。返回是否发了提醒。"""
    if not _is_instance():
        return False
    d = await fetch_balance()
    if not d:
        return False
    bal = int(d.get("balance") or 0)
    exhausted = bal <= 0
    stopped = exhausted and d.get("ok") is False   # 旧中央不回 ok → None → 按「即将」说
    crossed = [lv for lv in _levels() if bal <= lv]
    if not exhausted and not crossed:
        return False
    tag = "stop" if stopped else "0" if exhausted else str(min(crossed))
    try:  # 每档每天一锁——锁拿不到/Redis 不可达 → 不发（宁漏勿刷屏,明天还有机会）
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        if not await r.set(f"points:remind:{tag}", "1", nx=True, ex=86400):
            return False
    except Exception:  # noqa: BLE001
        return False
    from poc_pharma.shared import ops_notify
    # 发到所有已接入的渠道（飞书/企业微信/海外通道的群与私聊）+ Dashboard；什么都没接只有 Dashboard
    sent = await ops_notify.notify_boss_everywhere(_message(bal, exhausted, stopped))
    if not sent:
        # 发送失败(webhook 未配/瞬时不通)→退还当日锁,下一轮(6h)还能再试——低余额提醒是催费命脉,不能因一次瞬时失败静默哑 24h(正向
        # 审计 )。
        try:
            await r.delete(f"points:remind:{tag}")
        except Exception:  # noqa: BLE001
            pass
    return sent
