"""客户机备份状态（发版前复核 B-1）。

就把结果写进缓存库 `ops:backup:status`（JSON·3 天过期——备份停跑了状态自然消失，这里再按时间判「两天没新备份」）。这里
只负责**读出来变成老板看得懂的话**：系统页「系统提示」（go_live.readiness 的 notes）与个人资料「账户」分区（
profile_api.me_security 的 backup 字段·只给老板）。最要紧的一句：没配备份口令时 .env 里的 CONVO_ENC_KEY 没进备份——这把
钥匙丢了，已加密的历史会话与各平台授权永远解不开。纯读取、读不到 / 格式不对一律当「没有记录」，绝不反噬任何页面。中央
开发栈没有这个脚本 → 键不存在 → 什么都不显示。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

KEY = "ops:backup:status"
STALE_S = 48 * 3600          # 超过两天没有新记录 → 提醒
# 脚本写的提示码 → 老板看得懂的话（系统页用中文原句；个人资料页按码自己查词典，三语）
HINTS: dict[str, str] = {
    "no_pass": "备份没有加密口令，服务器 .env 里的 CONVO_ENC_KEY（会话与平台授权的加密钥匙）没进备份：请在服务器上配一个备份口令，或把这把钥匙抄到离线处",
    "no_offsite": "备份只留在这台服务器上，机器坏了备份一起丢：建议配云端离机",
    "kv_failed": "缓存库快照没做成（登录会话、功能开关、平台授权在里面），请查服务器上的 backup.log",
    "media_no_room": "素材备份因磁盘余量不够被跳过：请把备份目录指到外接盘或清理空间",
    "media_failed": "素材备份没做成，请查服务器上的 backup.log",
    "secrets_failed": "配置与密钥没打包进备份，请把 CONVO_ENC_KEY 抄到离线处",
    "db_failed": "数据库备份没做成，请查服务器上的 backup.log",
    "stale": "超过两天没有新的备份记录，请检查服务器上的定时任务",
}
_ORDER = ("db_failed", "secrets_failed", "no_pass", "kv_failed", "media_no_room", "media_failed", "no_offsite", "stale")


async def _redis() -> Any:
    import redis.asyncio as aioredis
    return aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)


def parse(raw: Any) -> dict[str, Any] | None:
    """脚本写的 JSON → 规整字典；不是我们写的形状就当没有。"""
    if not raw:
        return None
    try:
        d = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (ValueError, TypeError):
        return None
    if not isinstance(d, dict) or "ts" not in d:
        return None
    try:
        ts = int(d.get("ts") or 0)
    except (TypeError, ValueError):
        return None
    hints_raw = d.get("hints") or ""
    hints = [h for h in str(hints_raw).split(",") if h in HINTS] if isinstance(hints_raw, str) else []
    return {
        "ts": ts,
        "ok": bool(int(d.get("ok") or 0)) if str(d.get("ok", "0")).isdigit() else bool(d.get("ok")),
        "db": bool(d.get("db")),
        "kv": bool(d.get("kv")),
        "secrets": bool(int(d.get("secrets") or 0)) if str(d.get("secrets", "0")).isdigit() else False,
        "encrypted": bool(int(d.get("encrypted") or 0)) if str(d.get("encrypted", "0")).isdigit() else False,
        "media": str(d.get("media") or "")[:16],
        "hints": hints,
    }


def codes(st: dict[str, Any] | None, now: float | None = None) -> list[str]:
    """该提醒哪些事（按要紧程度排序·去重）。没有记录 → 什么都不提（没装备份脚本的栈不该被吓）。"""
    if not st:
        return []
    out = list(st.get("hints") or [])
    if not st.get("ok") and "db_failed" not in out:
        out.append("db_failed")
    if (now if now is not None else time.time()) - float(st.get("ts") or 0) > STALE_S:
        out.append("stale")
    wanted = set(out)
    return [c for c in _ORDER if c in wanted]


def notes(st: dict[str, Any] | None, now: float | None = None) -> list[str]:
    return [HINTS[c] for c in codes(st, now)]


async def read(r: Any = None) -> dict[str, Any] | None:
    try:
        r = r or await _redis()
        return parse(await r.get(KEY))
    except Exception:  # noqa: BLE001 读不到就当没有
        return None


async def for_panel(role: str | None, r: Any = None) -> dict[str, Any] | None:
    """个人资料「账户」分区（只给老板）：字段 + 提示码，文案由界面按码查三语词典。"""
    if role != "boss":
        return None
    st = await read(r)
    if not st:
        return None
    return {**st, "codes": codes(st)}
