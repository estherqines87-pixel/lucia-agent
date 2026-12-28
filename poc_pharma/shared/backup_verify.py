"""Argus · 备份试恢复（J·系统运行·本机级）。

核对关键表，然后只删掉那个临时库——绝不碰在用的数据库与数据卷。结果写进缓存库 `ops:backup:verify`（JSON·60 天过期）。这
里只负责**读出来变成老板看得懂的话**（检查「sys.backup_verify」每小时一次）：
  · 试恢复失败 → high（给人话原因）；磁盘余量不够、这次跳过 → medium（提醒腾空间）；
  · 有备份、但超过 40 天没有一次成功的试恢复 → medium；
  · 下一次成功 → 自动恢复。没装备份（没有备份状态）→ 什么都不提。中央托管模式不跑（中央有自己的恢复演练）。
"""
from __future__ import annotations

import json
from typing import Any

from poc_pharma.shared import argus

KEY = "ops:backup:verify"
TITLE_FAIL = "备份试恢复没通过"
TITLE_STALE = "很久没有确认备份能恢复"
TITLE_ROOM = "备份试恢复因磁盘空间不够跳过了"
STALE_DAYS = 40
# 脚本写的原因码 → 老板看得懂的话
REASONS: dict[str, str] = {
    "no_pass_file": "备份是加密的，但服务器上找不到备份口令文件，恢复不出来。请把备份口令文件放回原处（或联系服务商）。",
    "decrypt_failed": "备份解不开：口令不对，或者备份文件已经损坏。请尽快联系服务商检查备份。",
    "bad_dump": "最近一份备份文件读不出内容，可能已经损坏。请尽快联系服务商检查备份。",
    "tables_missing": "恢复出来的数据里缺了关键内容（有的表不在或是空的），这份备份可能不完整。请联系服务商检查备份。",
    "temp_db_failed": "试恢复用的临时数据库没能启动（服务器资源可能不够），下次会自动再试。",
    "copy_failed": "试恢复时备份文件没能放进临时数据库，下次会自动再试。",
    "tmp_failed": "试恢复时建不出临时文件夹，下次会自动再试。",
    "no_room": "服务器磁盘余量不够，这次没有做试恢复。请清理空间或把备份目录指到外接盘。",
}


def parse(raw: Any) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        d = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (ValueError, TypeError):
        return None
    if not isinstance(d, dict) or "ts" not in d:
        return None
    try:
        return {"ts": int(d.get("ts") or 0), "ok": str(d.get("ok")) in ("1", "True", "true"),
                "skipped": str(d.get("skipped")) in ("1", "True", "true"),
                "reason_code": str(d.get("reason_code") or "")[:32], "tables": str(d.get("tables") or "")[:600],
                "checksum": str(d.get("checksum") or "")[:32], "backup": str(d.get("backup") or "")[:120]}
    except (TypeError, ValueError):
        return None


async def read(r: Any = None) -> dict[str, Any] | None:
    try:
        r = r or await argus.redis()
        return parse(await r.get(KEY))
    except Exception:  # noqa: BLE001
        return None


def _hosted(ctx: argus.Ctx) -> bool:
    return bool(ctx.multi)


@argus.check("sys.backup_verify", category="system", every=3600, scope="instance", label="备份试恢复")
async def check_backup_verify(ctx: argus.Ctx) -> list[argus.Finding] | None:
    if _hosted(ctx):
        return []                              # 中央托管模式不跑（中央有自己的恢复演练）
    st = await read(ctx.r)
    try:
        from poc_pharma.shared import backup_status
        has_backup = await backup_status.read(ctx.r) is not None
    except Exception:  # noqa: BLE001
        has_backup = False
    if st and st["ok"]:
        await ctx.mem_set("bv.last_ok", st["ts"])
    if has_backup and not await ctx.mem_get("bv.first_backup_seen"):
        await ctx.mem_set("bv.first_backup_seen", ctx.now)
    out: list[argus.Finding] = []
    if st and not st["ok"]:
        code = st["reason_code"]
        if st["skipped"] and code == "no_room":
            out.append(argus.Finding(code="sys.backup_verify", key="sys.backup_verify:room", severity="medium",
                                     title=TITLE_ROOM, detail=REASONS["no_room"], params={"reason": code}))
        elif not st["skipped"]:
            out.append(argus.Finding(
                code="sys.backup_verify", key="sys.backup_verify:fail", severity="high", title=TITLE_FAIL,
                detail=REASONS.get(code, "最近一次试恢复没通过，请联系服务商检查备份。"), params={"reason": code}))
    last_ok = float(await ctx.mem_get("bv.last_ok", 0) or 0)
    first_seen = float(await ctx.mem_get("bv.first_backup_seen", 0) or 0)
    since = last_ok or first_seen
    if has_backup and since and ctx.now - since > STALE_DAYS * 86400 and not any(f.severity == "high" for f in out):
        days = int((ctx.now - since) // 86400)
        out.append(argus.Finding(
            code="sys.backup_verify", key="sys.backup_verify:stale", severity="medium", title=TITLE_STALE,
            detail=(f"已经 {days} 天没有确认过备份能恢复（系统每月会在夜里自动试一次）。"
                    "请确认服务器夜里开着机、备份目录空间够用；需要的话可以请服务商陪同做一次恢复演练。"),
            params={"days": days}))
    return out


async def status(eid: Any = None) -> dict[str, Any]:
    """给安全值守页：最近一次试恢复结果（人话·没有文件路径）。"""
    st = await read()
    if not st:
        return {"ran": False}
    return {"ran": True, "ts": st["ts"], "ok": st["ok"], "skipped": st["skipped"],
            "reason": REASONS.get(st["reason_code"], "") if not st["ok"] else "",
            "tables_checked": len([x for x in st["tables"].split(";") if x])}


__all__ = ["REASONS", "check_backup_verify", "parse", "read", "status"]
