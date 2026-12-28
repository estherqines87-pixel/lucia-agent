"""Argus · 钥匙用太久提醒（H·对外授权）。

复用 时间戳批的密钥年龄提醒（`shared/secret_age`：多少天算该换 `_rotate_days()`·默认 365 天 SECRET_ROTATE_DAYS、天数怎
么算 `_age_days()`、几个月怎么说 `_months_cn()`）——这里只是把它用到**客户自己的**接入凭证上，不另写一套年龄逻辑：
  · 海外通道（WhatsApp / Messenger / Instagram / Telegram）、内容平台（发布连接）：凭证仓里的 `refreshed_at`（自动续过就从续的那天算）
    或 `connected_at`；带固定到期日的授权（expires_at）由「对外授权」检查管到期，这里不重复；
  · 飞书各应用（配置助手存的 / .env 里的）、企业微信应用：凭证里没有日期 → 记下「第一次见到这把钥匙」的日子和它的指纹
    （只存一段哈希·绝不存钥匙本身），钥匙一换指纹就变、重新起算——所以这一类说的是「至少已用」。
检查「keys.age」每天一次：超期 → 每把钥匙一条（第一次 medium 推送一次，之后 low 只在页面显示）；换了钥匙就恢复。
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime
from typing import Any

from poc_pharma.shared import argus

TITLE = "有接入凭证用了很久没换"


def _iso_day(ts: float) -> str:
    from poc_pharma.shared import clock
    return datetime.fromtimestamp(float(ts), clock.tz()).date().isoformat()


def _fp(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


async def _platform_creds(eid: int | None) -> list[dict[str, Any]]:
    """海外通道 + 内容平台：[{id, label, since(ts), exact}]。"""
    if eid is None:
        return []
    out: list[dict[str, Any]] = []
    try:
        from poc_pharma.channels import base, creds
        for ch, rec in (await creds.load_all_public(int(eid))).items():
            if int(rec.get("expires_at") or 0):
                continue
            since = int(rec.get("refreshed_at") or rec.get("connected_at") or 0)
            if since:
                out.append({"id": f"chan:{ch}", "label": base.CHANNEL_NAMES.get(ch, ch), "since": since, "exact": True})
        names: dict[str, str] = {}
        try:
            from poc_pharma.channels import publish_connect as pc
            names = {k: pc.PLATFORM_NAMES.get(p, p) for p, k in pc.CRED_KEY.items()}
        except Exception:  # noqa: BLE001
            names = {}
        for key, rec in (await creds.load_all_publish_public(int(eid))).items():
            if int(rec.get("expires_at") or 0):
                continue
            since = int(rec.get("refreshed_at") or rec.get("connected_at") or 0)
            if since:
                out.append({"id": f"pub:{key}", "label": names.get(key, key), "since": since, "exact": True})
    except Exception:  # noqa: BLE001
        return out
    return out


async def _seen_creds(ctx: argus.Ctx) -> list[dict[str, Any]]:
    """飞书各应用 + 企业微信：凭证里没有日期 → 第一次见到的日子（钥匙一换指纹就变、重新起算）。"""
    cur: dict[str, tuple[str, str]] = {}
    try:
        from poc_pharma.shared import feishu_provision
        roles = await feishu_provision.all_configured()
        cn = getattr(feishu_provision, "_ROLE_CN", {})
        for role, c in roles.items():
            cur[f"feishu:{role}"] = (f"飞书应用「{cn.get(role, role)}」",
                                     _fp(str(c.get("app_id") or ""), str(c.get("app_secret") or "")))
    except Exception:  # noqa: BLE001
        pass
    sec = (os.getenv("WECOM_APP_SECRET") or "").strip()
    if sec:
        cur["wecom:app"] = ("企业微信应用", _fp(os.getenv("WECOM_CORP_ID", "").strip(), sec))
    seen = dict(await ctx.mem_get("keys.seen", {}) or {})
    out: list[dict[str, Any]] = []
    changed = False
    for cid, (label, fp) in cur.items():
        rec = seen.get(cid) or {}
        if rec.get("fp") != fp:
            rec = {"fp": fp, "since": ctx.now}
            seen[cid] = rec
            changed = True
        out.append({"id": cid, "label": label, "since": float(rec.get("since") or ctx.now), "exact": False})
    for cid in [c for c in seen if c not in cur]:      # 已经删掉的应用不再记
        seen.pop(cid, None)
        changed = True
    if changed:
        await ctx.mem_set("keys.seen", seen)
    return out


async def ages(ctx: argus.Ctx) -> list[dict[str, Any]]:
    """每把钥匙：{id, label, since(日期), age_days, overdue, exact, rotate_after_days}（只有日期与天数·没有钥匙）。"""
    from poc_pharma.shared import secret_age
    limit = secret_age._rotate_days()
    out: list[dict[str, Any]] = []
    shared_ok = (not ctx.multi) or _is_home(ctx.eid)
    items = await _platform_creds(ctx.eid) if shared_ok else []
    if shared_ok:
        items += await _seen_creds(ctx)
    for it in items:
        day = _iso_day(it["since"])
        d = secret_age._age_days(day)
        out.append({"id": it["id"], "label": it["label"], "since": day, "age_days": d, "exact": bool(it["exact"]),
                    "overdue": bool(d is not None and d > limit), "rotate_after_days": limit})
    return out


def _is_home(eid: Any) -> bool:
    from poc_pharma.shared import tenant
    return tenant.is_home(eid)


@argus.check("keys.age", category="auth", every=86400, label="接入凭证年龄")
async def check_key_age(ctx: argus.Ctx) -> list[argus.Finding] | None:
    from poc_pharma.shared import secret_age
    try:
        rows = await ages(ctx)
    except Exception:  # noqa: BLE001
        return None
    await ctx.mem_set("keys.last", [{k: r[k] for k in ("id", "label", "since", "age_days", "overdue", "exact")}
                                    for r in rows])
    found: list[argus.Finding] = []
    for r in rows:
        if not r["overdue"]:
            continue
        flag = f"keys.pushed:{r['id']}:{r['since']}"
        first = not await ctx.mem_get(flag)
        if first:
            await ctx.mem_set(flag, ctx.now)
        months = secret_age._months_cn(int(r["age_days"] or 0))
        used = f"已经用了 {months}" if r["exact"] else f"至少已用 {months}（系统从 {r['since']} 起开始记录）"
        found.append(argus.Finding(
            code="keys.age", key=f"keys.age:{r['id']}", severity="medium" if first else "low", title=TITLE,
            detail=f"{r['label']}的接入凭证{used}，建议到对应平台重新生成一把，再到系统里更新（换了以后这条提醒会自动消失）。",
            params={"id": r["id"], "age_days": r["age_days"], "since": r["since"]}))
    return found


async def status(eid: Any) -> list[dict[str, Any]]:
    """给安全值守页：最近一次检查记下的每把钥匙的年龄（没有钥匙值）。"""
    ctx = await argus.make_ctx(eid)
    if ctx is None:
        return []
    return list(await ctx.mem_get("keys.last", []) or [])


__all__ = ["ages", "check_key_age", "status"]
