"""Argus 发现的「会影响服务的运维问题」同步给服务方（第 L 项）。

只同步这几类（只带：企业、问题类型、发生时间、严重程度——**绝不带任何内容**）：
  备份试恢复失败 / 备份连续失败或太久没备份 / 服务挂了且没能自愈 / 触发了紧急锁定或解锁（只说「已锁定」「已解锁」）。
升级失败、磁盘快满：客户机更新器（auto_update.sh）与磁盘守护（disk_guard_customer.sh）本来就各自上报
（rollback / update_fail / disk_critical / disk_warn），这里不重复报。
**不同步**：账号异常、登录、导出、员工行为、个人信息请求、注入尝试、公开分享、数据去向……安全与隐私细节一律只给客户老板看。

通道：客户机 → 中央现有的 `/client/event`（实例令牌·同一组边缘通行证头）；中央托管企业 → 直接走同一出口
（`alert_notify.alert`·会由中央的运维值守发给服务方）。上报体只有白名单字段 {kind, ts}（测试锁住）；
中央对这几种 kind 一律不采用客户机给的任何文字。各事件按「企业 × 类型」节流（6 小时一次），恢复时报一次「已恢复」。
连不上中央 → 静默（不影响 Argus 本身）。
"""
from __future__ import annotations

import os
import time
from typing import Any

# 引擎里的发现（检查代号 + 去重键前缀）→ 上报类型（问题 / 恢复）。只有这几类会出客户机。
_FAIL = {
    "backup_verify": "argus_backup_verify_fail",
    "backup": "argus_backup_fail",
    "service": "argus_service_down",
}
_OK = {
    "backup_verify": "argus_backup_verify_ok",
    "backup": "argus_backup_ok",
    "service": "argus_service_ok",
}
KINDS = frozenset({*_FAIL.values(), *_OK.values(), "argus_locked", "argus_unlocked"})
# 中央厂商告警的标题与定级（中央 gateway/service.py 的 CLIENT_EVENT_TITLES 并入这张表·定级只看类型）
TITLES: dict[str, str] = {
    "argus_backup_verify_fail": "🔴 客户机备份试恢复失败(请排查)",
    "argus_backup_verify_ok": "✅ 客户机备份试恢复已恢复正常",
    "argus_backup_fail": "🔴 客户机备份连续失败或太久没备份(请排查)",
    "argus_backup_ok": "✅ 客户机备份已恢复正常",
    "argus_service_down": "🚨 客户机服务挂了且没能自愈(立即介入)",
    "argus_service_ok": "✅ 客户机服务已恢复",
    "argus_locked": "🔒 客户机已紧急锁定",
    "argus_unlocked": "🔓 客户机已解除紧急锁定",
}
URGENT = frozenset({"argus_service_down"})
INFO = frozenset({"argus_backup_verify_ok", "argus_backup_ok", "argus_service_ok", "argus_unlocked"})


def event_detail(payload: Any) -> str:
    """中央收到这几种事件时显示的一行字：只用上报体里的整数时间，**不采用客户机给的任何文字**。"""
    try:
        ts = int((payload or {}).get("ts") or 0)
    except (TypeError, ValueError, AttributeError):
        ts = 0
    if ts <= 0:
        return "（没带发生时间）"
    return "发生于 " + time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
THROTTLE_S = 6 * 3600
BODY_FIELDS = ("kind", "ts")       # 上报体只许这两个字段


def topic_of(code: str, key: str, severity: str) -> str | None:
    """一条发现属于哪类可同步的运维问题；不属于 → None（安全与隐私细节一律 None）。"""
    c, k = str(code or ""), str(key or "")
    if c == "sys.backup_verify" and severity == "high":
        return "backup_verify"
    if c == "sys.backup" and severity in ("high", "medium"):
        return "backup"
    if c == "sys.health" and k == "sys.db":
        return "service:db"         # 话题按服务分：数据库 / 每位同事各一个（一个恢复不代表全好）
    if c == "sys.health" and k.startswith("sys.agent:"):
        return "service:" + k.split(":", 1)[1][:24]   # 连续两次检查都不在 = 自动重启也没救回来
    return None


def _base(topic: str) -> str:
    return topic.split(":", 1)[0]


def body(kind: str, ts: float | None = None) -> dict[str, Any]:
    """上报体（白名单字段）。kind 不在名单 → ValueError。"""
    if kind not in KINDS:
        raise ValueError("kind not allowed")
    return {"kind": kind, "ts": int(ts if ts is not None else time.time())}


async def _redis() -> Any:
    from poc_pharma.shared import argus
    return await argus.redis()


async def _send(eid: Any, kind: str) -> bool:
    """真发出去：托管（中央多租户）→ 中央同一出口；客户机 → /client/event。绝不抛。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        return False
    try:
        from poc_pharma.shared import tenant
        if await tenant.is_multi_tenant() and tenant.is_home(eid):
            return False   # 中央自家企业：中央有自己的巡检与运维值守，不再经这里报「客户机服务挂了」
        if await tenant.is_multi_tenant():   # 中央托管企业：直接走同一出口（不经网络）
            from poc_pharma.shared import alert_notify
            sev = "urgent" if kind in URGENT else ("info" if kind in INFO else "attention")
            await alert_notify.alert(TITLES[kind], f"企业#{int(eid)}：{event_detail(body(kind))}",
                                     key=f"clientevent:{kind}:{int(eid)}", throttle_sec=600,
                                     enterprise_id=int(eid), severity=sev)
            return True
        base = (os.getenv("SOUL_REMOTE_URL") or os.getenv("ANTHROPIC_BASE_URL") or "").strip().rstrip("/")
        if not base.startswith("http"):
            return False
        import httpx

        from poc_pharma.shared.central_headers import instance_headers
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.post(f"{base}/client/event", json=body(kind), headers=instance_headers())
            return r.status_code == 200
    except Exception:  # noqa: BLE001 - 连不上中央 → 静默
        return False


async def report(eid: Any, kind: str, *, topic: str = "") -> bool:
    """报一条（节流·恢复只在报过问题之后报一次）。返回是否真发出。绝不抛。"""
    if kind not in KINDS:
        return False
    from poc_pharma.shared import edition
    if edition.is_community():   # 没有服务方可报（老板照旧从 Argus 收到提醒）
        return False
    try:
        r = await _redis()
        e = int(eid) if eid is not None else 0
        if kind in _FAIL.values():
            if not await r.set(f"argus:vendor:{e}:{kind}:{topic}", "1", nx=True, ex=THROTTLE_S):
                return False
            await r.set(f"argus:vendor:open:{e}:{topic}", "1", ex=30 * 86400)
        elif kind in _OK.values():
            if not await r.delete(f"argus:vendor:open:{e}:{topic}"):
                return False                     # 这个话题没报过问题 → 恢复也不报
            await r.delete(f"argus:vendor:{e}:{_FAIL[_base(topic)]}:{topic}")
        elif not await r.set(f"argus:vendor:{e}:{kind}", "1", nx=True, ex=60):
            return False                         # 锁定 / 解锁：只防一分钟内重复
    except Exception:  # noqa: BLE001 - 缓存库挂了：不报（宁可少报，不刷屏）
        return False
    return await _send(eid, kind)


async def on_raise(eid: Any, rec: dict[str, Any]) -> None:
    """引擎记下一条新发现 / 升级时调。"""
    if rec.get("code") == "lock.state":
        await report(eid, "argus_locked")
        return
    t = topic_of(str(rec.get("code")), str(rec.get("key")), str(rec.get("severity")))
    if t:
        await report(eid, _FAIL[_base(t)], topic=t)


async def on_resolve(eid: Any, rec: dict[str, Any]) -> None:
    """引擎把一条发现标恢复时调（含静默归档：紧急锁定解除是静默的，也要报「已解锁」）。"""
    if rec.get("code") == "lock.state":
        await report(eid, "argus_unlocked")
        return
    t = topic_of(str(rec.get("code")), str(rec.get("key")), str(rec.get("severity")))
    if t:
        await report(eid, _OK[_base(t)], topic=t)


__all__ = ["BODY_FIELDS", "INFO", "KINDS", "TITLES", "URGENT", "body", "event_detail", "on_raise", "on_resolve",
           "report", "topic_of"]
