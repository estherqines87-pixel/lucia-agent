"""客户健康度·客户机上报（客户侧那一半）：每天一次把「用得怎么样、上线卡在哪一步」的**计数**报给服务方。

为什么：服务方要知道哪家客户快流失、卡在上线哪一步（服务方后台「客户健康度」），私有化客户机的数据不在中央，只能客户机
自己报。**只报**（上报体白名单 `WIRE_FIELDS`·测试锁住）：软件版本号；上线检查各项过没过（固定的几个检查名 → 是 / 否）
与是否已对客上线；活跃账号数、资料片数、近 7 天 AI 处理次数——**一律按档位**（「6-10」这种区间，不报精确数）；接了哪些
渠道（固定名单里的名字）；上报时间。起还报**各功能近 30 天用了多少次**（`features`·功能名单写死在
`shared/feature_usage`·同样按档位·只有功能代号与档位）。**不报**：任何姓名、账号、手机号、聊天、客户、产品、价格、资料
内容。企业由中央按实例令牌认出来。开关：企业级 `FF_HEALTH_BEACON`（出厂开·老板在「员工与权限 → 权限开关」可关；关了就
不报）。只在私有化客户机上跑（托管企业的数据本来就在中央，中央直接算）。Argus「数据去向」里照实写了这一项。绝不抛。
"""
from __future__ import annotations

import os
import time
from typing import Any

FLAG = "FF_HEALTH_BEACON"
WIRE_FIELDS = ("version", "golive", "online", "users_active_7d", "users_total", "kb_chunks", "turns_7d", "channels", "ts",
               "features")
GOLIVE_KEYS = ("kb", "product", "staff", "jinnang", "redline", "files", "selftest")
CHANNEL_KEYS = ("feishu", "wecom", "whatsapp", "messenger", "instagram", "telegram")
BUCKETS = ("0", "1-2", "3-5", "6-10", "11-20", "21-50", "51-200", "201-1000", "1000+")
INTERVAL_SEC = 24 * 3600


def bucket(n: Any) -> str:
    try:
        v = int(n)
    except (TypeError, ValueError):
        return "0"
    for hi, lab in ((0, "0"), (2, "1-2"), (5, "3-5"), (10, "6-10"), (20, "11-20"), (50, "21-50"), (200, "51-200"),
                    (1000, "201-1000")):
        if v <= hi:
            return lab
    return "1000+"


def wire(raw: dict[str, Any]) -> dict[str, Any]:
    """上报体：只有白名单字段、只有固定取值（档位 / 布尔 / 固定名单），别的一律丢。中央收到时再过一遍同一个函数。"""
    from poc_pharma.shared import feature_usage
    from poc_pharma.shared.feedback_relay import clean_version
    gl = raw.get("golive") if isinstance(raw.get("golive"), dict) else {}
    ch = raw.get("channels") if isinstance(raw.get("channels"), list) else []
    try:
        ts = int(raw.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0
    return {"version": clean_version(raw.get("version")),
            "golive": {k: bool(gl.get(k)) for k in GOLIVE_KEYS if k in gl},
            "online": bool(raw.get("online")),
            "users_active_7d": raw.get("users_active_7d") if raw.get("users_active_7d") in BUCKETS else "0",
            "users_total": raw.get("users_total") if raw.get("users_total") in BUCKETS else "0",
            "kb_chunks": raw.get("kb_chunks") if raw.get("kb_chunks") in BUCKETS else "0",
            "turns_7d": raw.get("turns_7d") if raw.get("turns_7d") in BUCKETS else "0",
            "channels": sorted({c for c in ch if c in CHANNEL_KEYS}),
            "ts": ts,
            "features": feature_usage.clean(raw.get("features"))}


def _channels() -> list[str]:
    out = []
    if any(os.getenv(k, "").strip() for k in os.environ if k.startswith("FEISHU_") and k.endswith("APP_ID")):
        out.append("feishu")
    if os.getenv("WECOM_CORP_ID", "").strip() and os.getenv("WECOM_APP_SECRET", "").strip():
        out.append("wecom")
    try:   # 海外四通道：与「多 IM 接入」同一个判定（各适配器 configured()·只看配没配齐，不读任何令牌内容）
        from poc_pharma.channels import router as _ch
        for k in ("whatsapp", "messenger", "instagram", "telegram"):
            a = _ch.ADAPTERS.get(k)
            if a is not None and a.configured():
                out.append(k)
    except Exception:  # noqa: BLE001
        pass
    return out


async def _count(sql: str) -> int:
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            return int(await conn.fetchval(sql) or 0)
    except Exception:  # noqa: BLE001
        return 0


async def collect(eid: int | None) -> dict[str, Any]:
    from poc_pharma.shared import feature_usage, feedback_relay
    gl: dict[str, bool] = {}
    online = False
    try:
        from poc_pharma.shared import go_live
        rd = await go_live.readiness(eid)
        gl = {str(c.get("key")): bool(c.get("ok")) for c in rd.get("checks") or [] if c.get("key") in GOLIVE_KEYS}
        online = bool(rd.get("online"))
    except Exception:  # noqa: BLE001
        pass
    active = await _count("SELECT COUNT(*) FROM app_users WHERE status='active' AND last_login_at >= NOW() - INTERVAL '7 days'")
    total = await _count("SELECT COUNT(*) FROM app_users WHERE status='active'")
    kb = await _count("SELECT COUNT(*) FROM kb_chunks WHERE NOT superseded")
    turns = await _count("SELECT COALESCE(SUM(calls),0) FROM vendor_usage WHERE day >= CURRENT_DATE - 6")
    return wire({"version": feedback_relay.local_version(), "golive": gl, "online": online,
                 "users_active_7d": bucket(active), "users_total": bucket(total), "kb_chunks": bucket(kb),
                 "turns_7d": bucket(turns), "channels": _channels(), "ts": int(time.time()),
                 "features": await feature_usage.collect()})


def enabled_for(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return os.getenv(FLAG, "1") != "0"


async def preview(eid: int | None) -> dict[str, Any]:
    """C10-5：给老板看「每天报给服务方的就是这些」——与 send_once 发出去的同一份（同一个 collect + 白名单），外加中文名对照。只读。"""
    from poc_pharma.shared import commerce_client as cc
    from poc_pharma.shared import feature_usage, tenant
    names = {"features": dict(feature_usage.NAMES), "golive": dict(GOLIVE_NAMES), "channels": dict(CHANNEL_NAMES)}
    if tenant.is_multi_tenant_sync():
        # 我方托管的多企业环境不上报（数据本来就在服务方这里），而 collect 的计数都是**整库**的（账号数 / 资料片数 / 用量 / 各
        # 功能次数都不带企业条件；功能次数的来源表是去标识统计、压根没有企业列，按企业也算不出来）——原来任何一家托管企业的老板
        # 点「看看报了什么」，拿到的是所有企业加起来的档位数。这里一个数都不算、不回。
        return {"enabled": False, "private": False, "hosted": True, "payload": None, "names": names,
                "window_days": feature_usage.WINDOW_DAYS}
    body = await collect(eid)
    payload: dict[str, Any] = dict.fromkeys(WIRE_FIELDS)
    payload.update({k: v for k, v in body.items() if k in WIRE_FIELDS})
    return {"enabled": enabled_for(eid), "private": bool(cc.relays()), "hosted": False, "payload": payload,
            "names": names, "window_days": feature_usage.WINDOW_DAYS}


GOLIVE_NAMES = {"kb": "知识库", "product": "产品", "staff": "员工", "jinnang": "公司口径", "redline": "价格红线",
                "files": "资料处理", "selftest": "知识库自测"}
CHANNEL_NAMES = {"feishu": "飞书", "wecom": "企业微信", "whatsapp": "WhatsApp", "messenger": "Messenger",
                 "instagram": "Instagram", "telegram": "Telegram"}


async def send_once() -> int:
    """收集一次并发给中央 /client/health：返回 HTTP 状态（0＝没发 / 连不上）。"""
    from poc_pharma.shared import commerce_client as cc
    from poc_pharma.shared import tenant
    if not cc.relays():
        return 0
    eid = await tenant.own_eid()
    if not enabled_for(eid):
        return 0
    body = await collect(eid)
    payload: dict[str, Any] = dict.fromkeys(WIRE_FIELDS)          # 只发白名单字段（缺的为 None·与原写法同）
    payload.update({k: v for k, v in body.items() if k in WIRE_FIELDS})

    # commerce_client.call 内部用 central_headers.instance_headers()（统一出口）
    code, _ = await cc.call("POST", "/client/health", json=payload, timeout=10)
    return code


async def loop() -> None:
    import asyncio

    from poc_pharma.shared import commerce_client as cc
    if not cc.relays():
        return
    await asyncio.sleep(float(os.getenv("HEALTH_BEACON_START_DELAY", "300")))
    while True:
        try:
            await send_once()
        except Exception as exc:  # noqa: BLE001
            print(f"[health_beacon] 上报失败(明天再报): {type(exc).__name__}")
        await asyncio.sleep(INTERVAL_SEC)
