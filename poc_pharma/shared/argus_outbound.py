"""Argus · 对外发出的内容里有没有个人信息（priv.pii_outbound·设计 §3.2）。

Ann 对外面（网页客服 + WhatsApp 等海外公开通道都经它）每发出一条回复，就用 `pii_scan.scan_text_ext` 数一下
回复里的身份证号 / 银行卡号 / 手机号（含马来西亚身份证与手机号）——**只数次数**：
  · 访客自己这句话里报的号码不算（对方说「请打 138…」，回复里复述给他本人不算外泄）；对外公布的人工联系方式
    （CHANNEL_HUMAN_CONTACT）也不算；
  · 计数写缓存库 `argus{sfx}:pii_out:{YYYYMMDDHH}`（按小时的 hash·字段 = 类型·3 天过期），**绝不存回复原文、绝不改回复**。
检查每 5 分钟：近 24 小时身份证 / 银行卡 / 马来西亚身份证 ≥1 → high；手机号 ≥3 → medium；安静满 24 小时自动恢复。
"""
from __future__ import annotations

import os
import time
from typing import Any

from poc_pharma.shared import argus

TITLE_HIGH = "对外回复里出现了身份证或银行卡号"
TITLE_PHONE = "对外回复里多次出现手机号"
_TTL = 3 * 86400
_HIGH_TYPES = ("id_card", "bank_card", "my_ic")
_PHONE_TYPES = ("phone", "my_phone")


def _hour(ts: float) -> str:
    return time.strftime("%Y%m%d%H", time.localtime(ts))


def _key(sfx: str, hour: str) -> str:
    return f"argus{sfx}:pii_out:{hour}"


async def count_outbound(reply: str, visitor_text: str = "", *, session_id: str | None = None,
                         eid: Any = None, now: float | None = None) -> dict[str, int]:
    """数一条对外回复里的个人信息（只加计数·返回这条的计数）。绝不抛、绝不改回复。"""
    try:
        if not reply:
            return {}
        from poc_pharma.shared import pii_scan
        excl = pii_scan.numbers_in(visitor_text or "") + pii_scan.numbers_in(os.getenv("CHANNEL_HUMAN_CONTACT", ""))
        counts = pii_scan.scan_text_ext(reply, exclude=excl)
        counts = {k: v for k, v in counts.items() if k in _HIGH_TYPES + _PHONE_TYPES}
        if not counts:
            return {}
        if eid is None:
            from poc_pharma.shared import privacy_requests
            eid = await privacy_requests.eid_for_session(session_id)
        sfx = await argus.sfx_for(eid)
        if sfx is None:
            return counts
        r = await argus.redis()
        k = _key(sfx, _hour(now if now is not None else time.time()))
        for t, n in counts.items():
            await r.hincrby(k, t, int(n))
        await r.expire(k, _TTL)
        return counts
    except Exception:  # noqa: BLE001
        return {}


async def last_24h(ctx: argus.Ctx) -> dict[str, int] | None:
    """近 24 小时（24 个小时桶）的计数。缓存库读不到 → None。"""
    out: dict[str, int] = {}
    try:
        for h in {_hour(ctx.now - i * 3600) for i in range(24)}:
            raw = await ctx.r.hgetall(_key(ctx.sfx, h)) or {}
            for t, n in raw.items():
                out[str(t)] = out.get(str(t), 0) + int(n or 0)
    except Exception:  # noqa: BLE001
        return None
    return out


@argus.check("priv.pii_outbound", category="privacy", every=300, label="对外内容里的个人信息")
async def check_pii_outbound(ctx: argus.Ctx) -> list[argus.Finding] | None:
    c = await last_24h(ctx)
    if c is None:
        return None
    hi = sum(c.get(t, 0) for t in _HIGH_TYPES)
    ph = sum(c.get(t, 0) for t in _PHONE_TYPES)
    out: list[argus.Finding] = []
    if hi >= 1:
        out.append(argus.Finding(
            code="priv.pii_outbound", key="priv.pii_out:id", severity="high", title=TITLE_HIGH,
            detail=f"近 24 小时对外客服的回复里出现了 {hi} 次身份证号或银行卡号（不含客户自己报的号码）。"
                   "请检查知识库里是不是放了含个人信息的资料，必要时把那份资料设为「机密」或删掉。",
            params={"count": hi}))
    if ph >= 3:
        out.append(argus.Finding(
            code="priv.pii_outbound", key="priv.pii_out:phone", severity="medium", title=TITLE_PHONE,
            detail=f"近 24 小时对外客服的回复里出现了 {ph} 次手机号（不含客户自己报的号码和公司公布的联系方式）。"
                   "请检查知识库里是不是有员工或客户的手机号。",
            params={"count": ph}))
    return out


__all__ = ["check_pii_outbound", "count_outbound", "last_24h"]
