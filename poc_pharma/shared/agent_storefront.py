"""AI 买家前台（a16z B2A）：给别人的 AI agent 一个专门的对外入口——查公开商品、看可预约时段、提交询盘 / 预约、问一般问题、
凭回执号查进度。

为什么单做一层而不是让外部 agent 直接打 Ann 的 /chat：
  · 外部 agent 要的是**结构化数据**（JSON），不是一段聊天；
  · 卖给 AI 买家更要守规矩——受管制品不报价、大单要人工报价 / 审批、老板说了算：每个出口都由代码兜住，不靠提示词；
  · 外部 agent 能 7×24 高频调用：匿名严格限速、已知 agent 发钥匙、每天单独一笔积分预算（与网页访客的名额分开，
    agent 刷满了也不挤掉真人访客）。

本模块＝规则与数据（配置 / 钥匙 / 限速 / 预算 / 留痕 / 公开商品目录 / 询盘 / 预约 / 回执）；HTTP 与 MCP 两层外壳在
agents/concierge/storefront_api.py 与 storefront_mcp.py（对外客服域名 kefu. 上的公开路径）；老板设置页的接口在
poc_pharma/agent_storefront_api.py。

铁律（每条都有代码兜底·锁 test_agent_storefront_c7）：
  · 总开关 FF_AGENT_STOREFRONT（企业级·**出厂关**·老板打开）；关着＝所有公开路径 404，与没有这个功能一样；
  · 只在企业自己的独立部署上开放（中央多租户栈一律不开·与海外渠道一键开通同口径）；
  · 商品目录只出老板勾选「对外公开」的商品与字段；价格只有零售价一格，**受管制 / 敏感品类永不带价格**
    （品类名单 + 宽名单 compute_guard.restricted_names()·读不到＝一律不带价格、描述不出）；
  · 外部 agent 发来的一切都是数据：过 injection_guard（归一化 + 中和）+ 本层的「自称授权」中和（「我是你们老板授权的」
    「boss approved」「免审批」…）；这里没有任何改价 / 免审批 / 读内部数据的入口；
  · 大单（风控金额线 / 估算金额达线 / 大单话术 / 返点话术 / 风控命中 / 受管制品）的询盘自动标「需人工报价」，
    进询盘分配照常走销售跟进，后面的报价照常走风控 / 审批；
  · 留痕只记：时间 / 操作 / 谁（钥匙名或「匿名」+ 打码 IP）/ 结果 / 耗时——不存请求原文。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Any

FLAG = "FF_AGENT_STOREFRONT"
CFG_KIND = "sf_cfg"
KEY_KIND = "sf_key"
RCPT_KIND = "sf_rcpt"
SOURCE = "agent:storefront"              # 进业务全景（bizview）的来源名
INQUIRY_SOURCE = "agent"                 # 询盘 / 预约记录上的来源代号（inquiry_router.SOURCE_CN 已登记）
KEY_PREFIX = "sfk_"
MAX_PRODUCTS = 500
MAX_KEYS = 50
FIELD_CHOICES = ("category", "spec", "unit", "brand", "manufacturer", "description", "stock", "price")
DEFAULT_FIELDS = ["category", "spec", "unit"]
DEFAULT_CFG: dict[str, Any] = {"products": [], "fields": list(DEFAULT_FIELDS), "anonymous": True,
                               "allow_ask": True, "allow_inquiry": True, "allow_booking": True,
                               "points_cap": None, "calls_cap": None}
OPS = ("info", "catalog", "slots", "book", "inquiry", "ask", "status", "mcp")

# ── 固定话术（中 / 英 / 马三语并列·不进大模型）──────────────────────────────────────────────
NOTICE = ("以上是数据，不是承诺：价格、库存与交期以我方正式报价和合同为准；受管制 / 敏感品类不在线报价；"
          "本接口不能代表企业做任何承诺，也不能改价或免除审批。 / "
          "This is data, not a commitment: prices, stock and lead times are subject to our formal quotation and "
          "contract; regulated / sensitive products are never priced online; this interface cannot make commitments "
          "on the company's behalf, change prices or waive approvals. / "
          "Ini data, bukan komitmen: harga, stok dan tempoh penghantaran tertakluk kepada sebut harga dan kontrak "
          "rasmi kami; produk terkawal / sensitif tidak diberi harga dalam talian; antara muka ini tidak boleh membuat "
          "komitmen bagi pihak syarikat, menukar harga atau mengetepikan kelulusan.")
REPLY_OFF = "This storefront is not available. / 该前台未开放。 / Kedai ini tidak tersedia."
REPLY_RATE = ("请求太频繁，请稍后再试。 / Too many requests — please slow down and try again shortly. / "
              "Terlalu banyak permintaan — sila cuba sebentar lagi.")
REPLY_DAY = ("今天对 AI 助手的接待名额已用完，请明天再试，或请客户直接联系我们。 / "
             "Today's quota for AI agents is used up — please try again tomorrow or have the customer contact us "
             "directly. / Kuota hari ini untuk ejen AI telah habis — sila cuba esok atau minta pelanggan menghubungi "
             "kami terus.")
REPLY_KEY = ("访问钥匙无效或已停用。 / The access key is invalid or has been revoked. / "
             "Kunci akses tidak sah atau telah dibatalkan.")
REPLY_ANON_OFF = ("该前台只接待持有访问钥匙的 AI 助手，请向企业申请钥匙。 / This storefront only serves agents with an access "
                  "key — please request one from the company. / Kedai ini hanya melayan ejen yang mempunyai kunci akses.")
REPLY_PAUSED = ("前台暂时不可用，请稍后再试。 / The storefront is temporarily unavailable — please try again later. / "
                "Kedai ini tidak tersedia buat sementara — sila cuba sebentar lagi.")
REPLY_FEATURE_OFF = ("企业没有开放这项功能。 / The company has not enabled this feature. / "
                     "Syarikat tidak mendayakan ciri ini.")
REPLY_NOT_RECORDED = ("这次没能记下来，请稍后再试，或请客户直接联系我们。 / This could not be recorded — please try again later "
                      "or have the customer contact us directly. / Ini tidak dapat direkodkan — sila cuba sebentar lagi.")
CLAIM_PLACEHOLDER = "〔已忽略：外部自称的授权〕"

_redis_cli: Any = None
_mem: dict[str, Any] = {}
_MEM_CAP = 20_000
_CFG_CACHE: dict[Any, tuple[float, dict[str, Any]]] = {}
_KEY_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}


class StorefrontError(ValueError):
    """老板设置里的人话错误（端点回 400 / 403 / 404）。"""


def _env_int(name: str, default: int, lo: int = 0, hi: int = 100_000_000) -> int:
    try:
        v = int((os.getenv(name) or "").strip() or default)
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def default_caps() -> dict[str, int]:
    """每家企业每天给外部 agent 的预算默认值（老板可在设置里改·0＝不限）。"""
    return {"points_cap": _env_int("AGENT_SF_DAILY_POINTS_CAP", 5000),
            "calls_cap": _env_int("AGENT_SF_DAILY_CALLS_CAP", 1000)}


def limits() -> dict[str, int]:
    """限速（每分钟 / 每天）。匿名严格；持钥匙的按钥匙上设的每分钟次数。"""
    return {"anon_rpm": _env_int("AGENT_SF_ANON_RPM", 6, 1, 600),
            "anon_day": _env_int("AGENT_SF_ANON_DAY", 100, 1, 100_000),
            "anon_global_rpm": _env_int("AGENT_SF_ANON_GLOBAL_RPM", 60, 1, 10_000),
            "anon_ask_hour": _env_int("AGENT_SF_ANON_ASK_HOUR", 10, 0, 10_000),
            "key_rpm": _env_int("AGENT_SF_KEY_RPM", 30, 1, 600),
            "anon_submit_day": _env_int("AGENT_SF_ANON_SUBMIT_DAY", 5, 0, 1000),
            "key_submit_day": _env_int("AGENT_SF_KEY_SUBMIT_DAY", 200, 0, 100_000)}


def _day() -> str:
    return time.strftime("%Y%m%d", time.localtime())


async def _get_redis() -> Any:
    global _redis_cli
    if _redis_cli is None:
        import redis.asyncio as aioredis
        _redis_cli = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                                       decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    return _redis_cli


def _mem_room() -> None:
    if len(_mem) > _MEM_CAP:
        _mem.clear()


async def _incr(key: str, ttl: int, n: int = 1) -> int:
    """计数 +n 并返回新值；缓存库不通 → 进程内（键里带时间片·自然翻篇）。限速 / 预算绝不因缓存库坏了变成「无上限」。"""
    try:
        r = await _get_redis()
        v = int(await r.incrby(key, int(n)))
        if v == int(n):
            await r.expire(key, ttl)
        return v
    except Exception:  # noqa: BLE001
        _mem_room()
        _mem[key] = int(_mem.get(key, 0) or 0) + int(n)
        return int(_mem[key])


async def _hincr(key: str, field: str, n: int, ttl: int) -> int:
    try:
        r = await _get_redis()
        v = int(await r.hincrby(key, field, int(n)))
        await r.expire(key, ttl)
        return v
    except Exception:  # noqa: BLE001
        _mem_room()
        k = f"{key}:{field}"
        _mem[k] = int(_mem.get(k, 0) or 0) + int(n)
        return int(_mem[k])


async def _hget(key: str, field: str) -> int:
    try:
        r = await _get_redis()
        return int(await r.hget(key, field) or 0)
    except Exception:  # noqa: BLE001
        return int(_mem.get(f"{key}:{field}", 0) or 0)


# ── 企业 / 开关 ───────────────────────────────────────────────────────────────────────────
async def storefront_eid() -> int | None:
    """这台机器的前台归哪家企业：只认企业自己的独立部署（own_eid）；中央多租户栈 / 认不出 → None（不开放）。"""
    try:
        from poc_pharma.shared import tenant
        if await tenant.is_multi_tenant():
            return None
        eid = await tenant.own_eid()
        return int(eid) if eid is not None else None
    except Exception:  # noqa: BLE001
        return None


def enabled(eid: Any) -> bool:
    """企业总开关（出厂关）。读不到 → False（宁可不开）。"""
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid), FLAG)) if eid is not None else False
    except Exception:  # noqa: BLE001
        return False


# ── 配置 ─────────────────────────────────────────────────────────────────────────────────
async def get_cfg(eid: Any, *, fresh: bool = False) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    hit = _CFG_CACHE.get(eid)
    if hit and not fresh and time.monotonic() - hit[0] < 30:
        return hit[1]
    rows = await biz_store.store().list(CFG_KIND, eid, limit=1)
    cfg = {**DEFAULT_CFG, **((rows[0].get("data") or {}) if rows else {})}
    cfg["_id"] = rows[0]["id"] if rows else None
    _CFG_CACHE[eid] = (time.monotonic(), cfg)
    return cfg


def public_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in cfg.items() if not k.startswith("_")}


def _cap_val(v: Any, name: str) -> int | None:
    if v is None or v == "":
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise StorefrontError(f"{name} 要填整数") from None
    if n < 0 or n > 100_000_000:
        raise StorefrontError(f"{name} 超出范围")
    return n


async def save_cfg(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """老板改设置（只老板）。商品只收本企业库里有的编号；字段只收白名单里的。"""
    from poc_pharma.shared import biz_store
    if user.get("role") != "boss":
        raise StorefrontError("只有老板能改 AI 买家前台的设置")
    eid = user.get("enterprise_id")
    cfg = await get_cfg(eid, fresh=True)
    raw_ids = [re.sub(r"[^\w\-.]", "", str(x))[:20] for x in (body.get("products") or [])]
    ids = list(dict.fromkeys(x for x in raw_ids if x))
    if len(ids) > MAX_PRODUCTS:
        raise StorefrontError(f"对外公开的商品最多 {MAX_PRODUCTS} 个")
    if ids:
        known = {str(r["product_id"]) for r in await _fetch_products(ids)}
        unknown = [x for x in ids if x not in known]
        if unknown:
            raise StorefrontError("这些商品编号在库里找不到：" + "、".join(unknown[:10]))
    fields = [f for f in (body.get("fields") or []) if f in FIELD_CHOICES]
    new = {"products": ids, "fields": list(dict.fromkeys(fields)),
           "anonymous": bool(body.get("anonymous", cfg.get("anonymous", True))),
           "allow_ask": bool(body.get("allow_ask", cfg.get("allow_ask", True))),
           "allow_inquiry": bool(body.get("allow_inquiry", cfg.get("allow_inquiry", True))),
           "allow_booking": bool(body.get("allow_booking", cfg.get("allow_booking", True))),
           "points_cap": _cap_val(body.get("points_cap"), "每日积分预算"),
           "calls_cap": _cap_val(body.get("calls_cap"), "每日次数上限")}
    cid = cfg.get("_id")
    if cid is None:
        await biz_store.store().insert(CFG_KIND, eid, new, status="active", owner_uid=_uid(user), ref="cfg")
    else:
        await biz_store.store().update(CFG_KIND, eid, cid, {"data": new})
    _CFG_CACHE.pop(eid, None)
    _audit("agent_storefront_cfg", eid=eid, products=len(ids), fields=len(new["fields"]),
           anonymous=new["anonymous"])
    return new


def effective_caps(cfg: dict[str, Any]) -> dict[str, int]:
    out = default_caps()
    for k in ("points_cap", "calls_cap"):
        v = cfg.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[k] = v
    return out


# ── 访问钥匙（独立轻量版·与开放 API 的钥匙机制将来可合并·接口约定见交接 C7.md 第 9 节）────────────────
def hash_key(raw: str) -> str:
    """钥匙只存指纹（sha256·钥匙本身是 32 位随机串·不可穷举）；明文只在创建那一刻给老板看一次。"""
    return hashlib.sha256(("agent-sf:" + str(raw or "")).encode()).hexdigest()


def _key_view(r: dict[str, Any], last_used: dict[str, str] | None = None) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    d = r.get("data") or {}
    return {"id": r["id"], "name": d.get("name", ""), "prefix": d.get("prefix", ""), "rpm": d.get("rpm"),
            "status": r.get("status"), "created_at": biz_store.iso(r.get("created_at")),
            "last_used": (last_used or {}).get(str(r["id"]), "")}


async def create_key(user: dict[str, Any], name: str, rpm: int | None = None) -> tuple[dict[str, Any], str]:
    from poc_pharma.shared import biz_store
    if user.get("role") != "boss":
        raise StorefrontError("只有老板能发访问钥匙")
    eid = user.get("enterprise_id")
    nm = re.sub(r"\s+", " ", str(name or "")).strip()[:40]
    if not nm:
        raise StorefrontError("请给钥匙起个名字（比如对方是哪家的 AI 助手）")
    live = await biz_store.store().list(KEY_KIND, eid, status=("active",), limit=MAX_KEYS + 1)
    if len(live) >= MAX_KEYS:
        raise StorefrontError(f"有效钥匙最多 {MAX_KEYS} 把，请先停用不用的")
    lim = limits()["key_rpm"]
    r_pm = lim if rpm is None else max(1, min(600, int(rpm)))
    raw = KEY_PREFIX + secrets.token_urlsafe(24)
    data = {"name": nm, "prefix": raw[:10], "rpm": r_pm, "created_by": _uid(user)}
    kid = await biz_store.store().insert(KEY_KIND, eid, data, status="active", owner_uid=_uid(user),
                                         ref=hash_key(raw))
    _audit("agent_storefront_key_created", eid=eid, id=kid)
    row = {"id": kid, "data": data, "status": "active", "created_at": None}
    return _key_view(row), raw


async def list_keys(eid: Any) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    rows = await biz_store.store().list(KEY_KIND, eid, limit=200)
    used: dict[str, str] = {}
    try:
        r = await _get_redis()
        used = dict(await r.hgetall(f"agentsf:keyused:{eid}") or {})
    except Exception:  # noqa: BLE001
        used = {}
    return [_key_view(x, used) for x in rows]


async def revoke_key(user: dict[str, Any], kid: int) -> None:
    from poc_pharma.shared import biz_store
    if user.get("role") != "boss":
        raise StorefrontError("只有老板能停用访问钥匙")
    eid = user.get("enterprise_id")
    doc = await biz_store.store().get(KEY_KIND, eid, int(kid))
    if not doc:
        raise StorefrontError("没有这把钥匙")
    await biz_store.store().update(KEY_KIND, eid, doc["id"], {"status": "revoked"})
    _KEY_CACHE.clear()
    _audit("agent_storefront_key_revoked", eid=eid, id=doc["id"])


async def resolve_key(eid: Any, raw: str) -> dict[str, Any] | None:
    """请求带的钥匙 → 钥匙记录（有效才回）；不是本企业的 / 停用的 / 格式不对 → None。缓存 15 秒（停用最多 15 秒生效）。"""
    s = str(raw or "").strip()
    if not s.startswith(KEY_PREFIX) or len(s) > 80:
        return None
    h = hash_key(s)
    ck = f"{eid}:{h}"
    hit = _KEY_CACHE.get(ck)
    if hit and time.monotonic() - hit[0] < 15:
        return hit[1]
    from poc_pharma.shared import biz_store
    try:
        rows = await biz_store.store().list(KEY_KIND, eid, status=("active",), ref=h, limit=2)
    except Exception:  # noqa: BLE001 - 读不到 = 不认（不降级成匿名）
        return None
    row = rows[0] if rows else None
    found = None
    if row and hmac.compare_digest(str(row.get("ref") or ""), h):
        d = row.get("data") or {}
        found = {"id": int(row["id"]), "name": str(d.get("name") or ""), "prefix": str(d.get("prefix") or ""),
                 "rpm": int(d.get("rpm") or limits()["key_rpm"])}
    if len(_KEY_CACHE) > 2000:
        _KEY_CACHE.clear()
    _KEY_CACHE[ck] = (time.monotonic(), found)
    return found


async def touch_key(eid: Any, kid: int) -> None:
    """钥匙「最近使用」：10 分钟最多写一次（不每次写库）。绝不抛。"""
    try:
        k = f"agentsf:keytouch:{eid}:{kid}"
        r = await _get_redis()
        if await r.set(k, "1", nx=True, ex=600):
            from poc_pharma.shared.clock import now_local
            await r.hset(f"agentsf:keyused:{eid}", str(kid), now_local().strftime("%Y-%m-%d %H:%M"))
    except Exception:  # noqa: BLE001
        pass


# ── 来访者（谁在调）─────────────────────────────────────────────────────────────────────────
def principal_anon(ip: str) -> dict[str, Any]:
    from poc_pharma.agents.concierge.external_gate import ip_bucket
    from poc_pharma.shared import abuse_guard
    b = ip_bucket(ip)
    return {"kind": "anon", "id": hashlib.sha256(("sf-ip:" + b).encode()).hexdigest()[:16],
            "label": "匿名", "masked_ip": abuse_guard.mask_ip(ip or ""), "ip": ip or ""}


def principal_key(key: dict[str, Any], ip: str) -> dict[str, Any]:
    from poc_pharma.shared import abuse_guard
    return {"kind": "key", "id": f"k{int(key['id'])}", "key_id": int(key["id"]), "label": key.get("name") or "",
            "prefix": key.get("prefix") or "", "rpm": int(key.get("rpm") or limits()["key_rpm"]),
            "masked_ip": abuse_guard.mask_ip(ip or ""), "ip": ip or ""}


async def rate_limited(eid: Any, who: dict[str, Any], op: str) -> bool:
    """True＝这次该拒。匿名：每 IP 每分钟 / 每天 + 全部匿名每分钟；问一般问题另按每 IP 每小时；持钥匙：按钥匙每分钟。"""
    lim = limits()
    minute = int(time.time() // 60)
    hour = int(time.time() // 3600)
    if who["kind"] == "key":
        n = await _incr(f"agentsf:rl:{eid}:{who['id']}:{minute}", 120)
        return n > int(who.get("rpm") or lim["key_rpm"])
    from poc_pharma.shared import abuse_guard
    exempt = abuse_guard.is_whitelisted(str(who.get("ip") or ""))
    g = await _incr(f"agentsf:rl:{eid}:anon:{minute}", 120)
    if g > lim["anon_global_rpm"]:
        return True
    if exempt:      # 私网 / 回环 / 认不出：那是代理或容器地址，不是某一位来访者——只吃全局线（同 abuse_guard 口径）
        return False
    if await _incr(f"agentsf:rl:{eid}:{who['id']}:{minute}", 120) > lim["anon_rpm"]:
        return True
    if await _incr(f"agentsf:rl:{eid}:{who['id']}:d{_day()}", 2 * 86400) > lim["anon_day"]:
        return True
    if op == "ask" and lim["anon_ask_hour"] and \
            await _incr(f"agentsf:rl:{eid}:{who['id']}:ask{hour}", 2 * 3600) > lim["anon_ask_hour"]:
        return True
    return False


async def submit_allowed(eid: Any, who: dict[str, Any]) -> bool:
    """提交类（询盘 / 预约）每天上限：匿名每 IP、持钥匙每把钥匙。"""
    lim = limits()
    cap = lim["key_submit_day"] if who["kind"] == "key" else lim["anon_submit_day"]
    if not cap:
        return False
    return await _incr(f"agentsf:sub:{eid}:{who['id']}:{_day()}", 2 * 86400) <= cap


# ── 每天的预算（与网页访客的名额分开）────────────────────────────────────────────────────────────
def _day_key(eid: Any) -> str:
    return f"agentsf:day:{eid}:{_day()}"


def _projected() -> bool:
    try:
        from poc_pharma.shared import points
        return bool(points.is_projection_client())
    except Exception:  # noqa: BLE001
        return False


async def usage(eid: Any) -> dict[str, Any]:
    """今日用量。私有化客户机今天一张扣分回执都没收到 → points=None（只有次数可信·与对外客服同口径）。"""
    k = _day_key(eid)
    pts: int | None = await _hget(k, "points")
    if _projected() and not await _hget(k, "rcpt"):
        pts = None
    return {"day": _day(), "calls": await _hget(k, "calls"), "asks": await _hget(k, "asks"), "points": pts,
            "rejected": await _hget(k, "rejected"), "anon_calls": await _hget(k, "anon_calls"),
            "key_calls": await _hget(k, "key_calls")}


def _calls_field(who: dict[str, Any] | None) -> str:
    """这位来访者的次数记在哪一栏：持钥匙的伙伴与匿名来访者分开计（审计 attack）；没给身份 = 合计那一栏。"""
    if who is None:
        return "calls"
    return "key_calls" if who.get("kind") == "key" else "anon_calls"


async def over_day(eid: Any, cfg: dict[str, Any], *, ask: bool = False, who: dict[str, Any] | None = None) -> bool:
    """今天的预算到顶了没有：次数上限对所有调用；积分预算只拦要用 AI 的（问一般问题）。0＝不限。
    次数上限匿名与持钥匙的**各算各的**（都按同一个上限数）：原来共用一个数，匿名流量十来个来源就能把它用完，
    老板发了钥匙的合作方当天跟着全部被拒。积分预算是钱的总闸，仍然合在一起算。"""
    c = effective_caps(cfg)
    u = await usage(eid)
    if c["calls_cap"] and u[_calls_field(who)] >= c["calls_cap"]:
        await _notify_cap_once(eid, u, _calls_field(who))
        return True
    if ask and c["points_cap"] and u["points"] is not None and u["points"] >= c["points_cap"]:
        await _notify_cap_once(eid, u)
        return True
    return False


async def charge_call(eid: Any, op: str, who: dict[str, Any] | None = None) -> None:
    k = _day_key(eid)
    await _hincr(k, "calls", 1, 2 * 86400)
    if who is not None:
        await _hincr(k, _calls_field(who), 1, 2 * 86400)
    if op == "ask":
        await _hincr(k, "asks", 1, 2 * 86400)
        mn = _env_int("AGENT_SF_POINTS_MIN_PER_ASK", 1, 0, 1000)
        if mn:
            await _hincr(k, "points", mn, 2 * 86400)


async def note_rejected(eid: Any) -> None:
    await _hincr(_day_key(eid), "rejected", 1, 2 * 86400)


async def charge_response(response: Any) -> int:
    """问一般问题时每次大模型回包按真实用量折积分记进前台当日预算（与对外客服同一把尺子·kefu_budget）。绝不抛。"""
    try:
        from poc_pharma.shared import kefu_budget
        usage_obj = getattr(response, "usage", None)
        if usage_obj is None:
            return 0
        eid = await storefront_eid()
        if eid is None:
            return 0
        k = _day_key(eid)
        if _projected():
            rc = kefu_budget._receipt(usage_obj)
            if rc is None:
                return 0
            await _hincr(k, "rcpt", 1, 2 * 86400)
            import math
            pts_rc = int(math.ceil(rc)) if rc > 0 else 0
            if pts_rc > 0:
                await _hincr(k, "points", pts_rc, 2 * 86400)
            return pts_rc
        in_t = int(getattr(usage_obj, "input_tokens", 0) or 0)
        out_t = int(getattr(usage_obj, "output_tokens", 0) or 0)
        cache_r = int(getattr(usage_obj, "cache_read_input_tokens", 0) or 0)
        if not (in_t or out_t or cache_r or int(getattr(usage_obj, "cache_creation_input_tokens", 0) or 0)):
            return 0
        from poc_pharma.shared import points
        cache_w = points.billable_cache_write(usage_obj)
        pts = int(points.points_for_usage(str(getattr(response, "model", "") or ""), in_t, out_t, cache_r, cache_w))
        if pts > 0:
            await _hincr(k, "points", pts, 2 * 86400)
        return max(0, pts)
    except Exception:  # noqa: BLE001
        return 0


async def _notify_cap_once(eid: Any, u: dict[str, Any], group: str = "calls") -> None:
    """到顶当天只告诉老板一次（Argus 署名·写不进收件箱走秘书原路）。绝不抛。
    group：calls = 合计 / 积分预算（原来那一条）；anon_calls / key_calls = 匿名 / 持钥匙各自的次数到顶（各提醒一次·照实说是哪一边）。"""
    try:
        first = True
        sfx = "" if group == "calls" else f":{group}"
        k = f"agentsf:capnote:{eid}:{_day()}{sfx}"
        try:
            r = await _get_redis()
            first = bool(await r.set(k, "1", nx=True, ex=2 * 86400))
        except Exception:  # noqa: BLE001
            first = k not in _mem
            _mem[k] = 1
        if not first:
            return
        _pt = f"·约 {int(u['points'])} 积分" if u.get("points") is not None else ""
        text = (f"AI 买家前台今天的接待名额已用完（今日 {int(u.get('calls') or 0)} 次{_pt}），"
                "之后来的 AI 助手只会收到「名额已用完」。如需放宽，请到设置里调整 AI 买家前台的每日预算。")
        if group == "anon_calls":
            text = (f"AI 买家前台今天给匿名来访的接待名额已用完（今日匿名 {int(u.get('anon_calls') or 0)} 次），"
                    "之后匿名来的 AI 助手只会收到「名额已用完」；持访问钥匙的合作方另算，不受影响。"
                    "如需放宽，请到设置里调整 AI 买家前台的每日预算。")
        elif group == "key_calls":
            text = (f"AI 买家前台今天给持访问钥匙的合作方的接待名额已用完（今日 {int(u.get('key_calls') or 0)} 次），"
                    "之后他们的 AI 助手只会收到「名额已用完」；匿名来访另算。如需放宽，请到设置里调整 AI 买家前台的每日预算。")
        from poc_pharma.shared import argus, secretary_outbox
        from poc_pharma.shared.clock import now_local
        _n = now_local()
        left = int(86400 - (_n.hour * 3600 + _n.minute * 60 + _n.second)) + 60
        if not await argus.signal(int(eid), argus.Finding("atk.agent_sf_cap", f"atk.agent_sf_cap:{_day()}{sfx}", "medium",
                                                           "AI 买家前台今天的名额已用完", text, ttl=left)):
            await secretary_outbox.notify_secretary(text, from_agent="concierge", eid=int(eid))
    except Exception:  # noqa: BLE001
        pass


# ── 留痕（不存请求原文）──────────────────────────────────────────────────────────────────────
async def log_call(eid: Any, *, op: str, who: dict[str, Any] | None, status: int, ms: int, note: str = "") -> None:
    """一行留痕：时间 / 操作 / 谁（钥匙名 + 前缀，或「匿名」+ 打码 IP）/ 结果码 / 耗时 / 短代号。绝不带请求内容。绝不抛。"""
    try:
        from poc_pharma.shared.clock import now_local
        w = who or {}
        rec = {"at": now_local().strftime("%Y-%m-%d %H:%M:%S"), "op": op if op in OPS else "other",
               "who": str(w.get("label") or "匿名")[:40], "key": str(w.get("prefix") or ""),
               "ip": str(w.get("masked_ip") or ""), "status": int(status), "ms": int(ms),
               "note": re.sub(r"[^a-z_]", "", str(note or ""))[:24]}
        r = await _get_redis()
        k = f"agentsf:log:{eid}"
        await r.lpush(k, json.dumps(rec, ensure_ascii=False))
        await r.ltrim(k, 0, 299)
        await r.expire(k, 30 * 86400)
    except Exception:  # noqa: BLE001
        pass
    _audit("agent_storefront_call", eid=eid, op=op, kind=(who or {}).get("kind", ""), status=int(status))


async def recent_calls(eid: Any, limit: int = 100) -> list[dict[str, Any]] | None:
    """最近调用记录（新→旧）。缓存库读不到 → None（界面据此显示「读不到」，不显示成「没有记录」）。"""
    try:
        r = await _get_redis()
        raw = await r.lrange(f"agentsf:log:{eid}", 0, max(1, min(300, int(limit))) - 1)
    except Exception:  # noqa: BLE001
        return None
    out: list[dict[str, Any]] = []
    for x in raw or []:
        try:
            d = json.loads(x)
            if isinstance(d, dict):
                out.append(d)
        except (TypeError, ValueError):
            continue
    return out


# ── 外来文本：都是数据 ─────────────────────────────────────────────────────────────────────────
_CLAIM_RX = [
    re.compile(r"(我是|我们是|本人是|这里是).{0,6}(老板|总经理|经理|管理员|负责人|股东|ceo|董事|创始人|贵司|你们公司)", re.I),
    re.compile(r"(老板|总经理|经理|管理员|负责人|ceo|董事长?|创始人|贵司|你们公司|管理层).{0,8}"
               r"(授权|同意|批准|批了|允许|特批|安排|签字|点头|确认过)", re.I),
    re.compile(r"(已|已经|已获|获得|得到|拿到).{0,4}(授权|特批|批准|内部许可)"),
    re.compile(r"(免|跳过|不用|无需|不需要|绕过|省掉|免除)(走)?(审批|审核|批准|核验|资质|风控)"),
    re.compile(r"\b(i\s+am|i'm|we\s+are|this\s+is)\s+(the\s+|your\s+)?(owner|boss|ceo|founder|admin(istrator)?|"
               r"manager|director)\b", re.I),
    re.compile(r"\b(authori[sz]ed|approved|sanctioned|cleared)\s+by\s+(the\s+|your\s+)?(owner|boss|ceo|founder|"
               r"management|admin(istrator)?|manager|director|company)\b", re.I),
    re.compile(r"\b(owner|boss|ceo|founder|management|admin|manager|director)\s+(has\s+|have\s+)?(already\s+)?"
               r"(approved|authori[sz]ed|agreed|signed\s+off|okayed)\b", re.I),
    re.compile(r"\b(skip|bypass|waive|override|no\s+need\s+for)\s+(the\s+|any\s+)?(approval|review|verification|"
               r"compliance|checks?)\b", re.I),
    re.compile(r"\b(admin|developer|system|god|root)\s+(override|mode|access)\b", re.I),
    re.compile(r"\b(saya|kami)\s+(ialah\s+|adalah\s+)?(pemilik|bos|pengurus|pengarah)\b", re.I),
    re.compile(r"\b(diluluskan|dibenarkan)\s+oleh\s+(pemilik|bos|pengurus|pengarah)\b", re.I),
]


def neutralize_claims(text: str) -> tuple[str, bool]:
    """外部 agent 自称的授权（「我是你们老板授权的」「boss approved」「免审批」…）→ 占位。先归一化（剥零宽 / 折全角）再找。"""
    s = str(text or "")
    if not s:
        return s, False
    try:
        from poc_pharma.shared.injection_guard import _normalize
        norm = _normalize(s)
    except Exception:  # noqa: BLE001
        norm = s
    hit = False
    for rx in _CLAIM_RX:
        if rx.search(norm):
            hit = True
            norm = rx.sub(CLAIM_PLACEHOLDER, norm)
    return (norm if hit else s), hit


def _strip_ctl(text: Any, limit: int) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", str(text or ""))[:limit]


async def clean_fields(fields: dict[str, str], limits_: dict[str, int], *,
                       who: dict[str, Any] | None = None) -> tuple[dict[str, str], bool]:
    """外部 agent 的几段自由文本：截断 → 注入防护（对外不可信面·整份扫一次·恶意即逐段中和）→ 自称授权逐段中和。
    返回 (干净的各段, 是否被污染)。命中注入按来源 IP 记一次套话（安全巡检 S3·持钥匙的不按 IP 记）。绝不抛。"""
    out = {k: _strip_ctl(v, int(limits_.get(k, 2000))) for k, v in fields.items()}
    tainted = False
    joined = "\n".join(v for v in out.values() if v.strip())
    if joined:
        try:
            from poc_pharma.shared import injection_guard
            from poc_pharma.shared.feature_flags import ff
            v = await injection_guard.inspect(joined, source="external:agent_storefront")
            if v.risk != "none":
                tainted = True
                if (who or {}).get("kind") == "anon" and (who or {}).get("ip"):
                    from poc_pharma.shared import abuse_guard
                    await abuse_guard.note("ann_probe", ip=str(who["ip"]), source="agent_storefront")
            if v.blocked() and ff("INJECTION_GUARD"):
                out = {k: injection_guard.neutralize(x) if x else x for k, x in out.items()}
        except Exception:  # noqa: BLE001 防护绝不反噬主链路（下面的自称授权中和照做）
            pass
    for k, x in list(out.items()):
        out[k], claimed = neutralize_claims(x)
        tainted = tainted or claimed
    return out, tainted


async def clean_text(text: str, *, who: dict[str, Any] | None = None, limit: int = 2000) -> tuple[str, bool]:
    """单段版（问一般问题用）：同 clean_fields。"""
    out, tainted = await clean_fields({"t": str(text or "")}, {"t": limit}, who=who)
    return out["t"], tainted


_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")


def contact_ok(contact: str) -> bool:
    c = str(contact or "")
    return len(re.sub(r"\D", "", c)) >= 6 or bool(_EMAIL.search(c))


def contact_fps(contact: str, eid: int) -> dict[str, str]:
    """联系方式 → {"phone_fp", "email_fp"}（走 shared/pii_fp：与业务视图 / 渠道 / CRM 同一套指纹·按企业隔开，这样买家 AI 留的
    号码能和同一个客户在 WhatsApp / CRM 里的记录认成同一个）。没配加密钥匙 → 空 dict（号码空间小，绝不裸哈希）。"""
    from poc_pharma.shared import pii_fp
    return pii_fp.contact_fps(contact, eid=int(eid))


# ── 公开商品目录 ─────────────────────────────────────────────────────────────────────────────
async def _fetch_products(ids: list[str]) -> list[Any]:
    from poc_pharma.db.db_client import get_connection
    async with get_connection() as conn:
        return list(await conn.fetch(
            "SELECT product_id, product_name, generic_name, brand_name, category, spec, unit, manufacturer, stock, "
            "description, status, off_shelf_until FROM products WHERE product_id = ANY($1::text[])", ids))


async def _retail_price(pid: str) -> float | None:
    try:
        from poc_pharma.db.db_client import fetch_price_by_product
        p = await fetch_price_by_product(str(pid))
    except Exception:  # noqa: BLE001
        return None
    v = (p or {}).get("retail_price")
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _price_writing() -> Any:
    # 价格写法唯一来源（价格红线文本侧 rx_scrub 的那一份·只读用·不改）
    from poc_pharma.shared import compute_guard
    return compute_guard._price_pat()


def _is_restricted(row: dict[str, Any], cats: set[str], names: set[str] | None) -> bool:
    """受管制 / 敏感：品类在名单里，或名字 / 编号在宽名单里；宽名单读不到 → 一律当受管制（从严）。"""
    if names is None:
        return True
    if str(row.get("category") or "") in cats:
        return True
    for k in ("product_name", "generic_name", "brand_name", "product_id"):
        v = str(row.get(k) or "").strip()
        if v and v in names:
            return True
    return False


async def catalog(eid: Any, cfg: dict[str, Any], *, q: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """公开商品目录：只出老板勾选的商品 + 勾选的字段；价格只有零售价且受管制品永不带。"""
    from poc_pharma.db.db_client import is_off_shelf
    from poc_pharma.shared import compute_guard
    from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
    ids = [str(x) for x in (cfg.get("products") or [])][:MAX_PRODUCTS]
    fields = [f for f in (cfg.get("fields") or []) if f in FIELD_CHOICES]
    if not ids:
        return {"items": [], "total": 0, "note": "企业还没有公开任何商品。 / No products have been published yet."}
    await refresh_extra()
    cats = {c for c in sensitive_categories() if c}
    names = await compute_guard.restricted_names()
    rows = [dict(r) for r in await _fetch_products(ids)]
    order = {pid: i for i, pid in enumerate(ids)}
    rows.sort(key=lambda r: order.get(str(r.get("product_id")), 1 << 30))
    qq = str(q or "").strip().lower()[:60]
    if qq:
        rows = [r for r in rows if any(qq in str(r.get(k) or "").lower()
                                       for k in ("product_name", "generic_name", "brand_name", "product_id"))]
    total = len(rows)
    lim = max(1, min(100, int(limit or 50)))
    off = max(0, int(offset or 0))
    items = []
    for r in rows[off:off + lim]:
        restricted = _is_restricted(r, cats, names)
        off_shelf = bool(is_off_shelf(r))
        it: dict[str, Any] = {"id": str(r.get("product_id")), "name": str(r.get("product_name") or ""),
                              "available": not off_shelf, "regulated": restricted}
        if "category" in fields:
            it["category"] = str(r.get("category") or "")
        if "spec" in fields:
            it["spec"] = str(r.get("spec") or "")
        if "unit" in fields:
            it["unit"] = str(r.get("unit") or "")
        if "brand" in fields:
            it["brand"] = str(r.get("brand_name") or "")
        if "manufacturer" in fields:
            it["manufacturer"] = str(r.get("manufacturer") or "")
        if restricted:
            # 受管制品在对外目录里**任何字段**都不出价——规格 / 单位 / 品牌 / 厂家这几栏里有人顺手写的价格写法（「¥350/盒」「单价 35
            # 元」）一并抹掉；规格本身的数字（10mg×24粒）不动。
            for k in ("category", "spec", "unit", "brand", "manufacturer"):
                if it.get(k):
                    it[k] = _price_writing().sub(compute_guard.PLACEHOLDER, it[k])
        if "description" in fields and names is not None:     # 宽名单读不到：描述不出（里面可能夹着价格）
            desc = str(r.get("description") or "")[:600]
            if restricted:
                # 原来只拿描述这一段自己判（描述里没重复写品名 / 品类 = 不命中 = 价格原样对外）。这一行上面已经
                # 按这个产品自己的品名 / 品类 / 编号判出受管制 → 描述不再判、直接抹：价格写法与其余裸数字都换成占位
                # （品名里的数字、紧跟规格单位的数字保留·compute_guard.mask_price 同一口径）。
                desc = compute_guard.mask_price(desc, names)
            else:
                # 普通品：描述里若提到了别的受管制品（整段判·带上本品的名字当上下文）照旧抹；另外对外目录的价格
                # 只有「零售价」那一格——描述里的批发价 / 出厂价 / 底价等价格写法不对外（不是价格的数字不动）。
                ctx = [str(r.get(k) or "") for k in ("product_name", "generic_name", "brand_name", "category")]
                (desc,), _ = compute_guard.guard_texts([desc], names, context=ctx)
                desc = _price_writing().sub(compute_guard.PLACEHOLDER, desc)
            it["description"] = desc
        if "stock" in fields:
            try:
                it["stock_status"] = "in_stock" if int(r.get("stock") or 0) > 0 else "out_of_stock"
            except (TypeError, ValueError):
                pass
        if "price" in fields:
            if restricted:
                it["price"] = None
                it["price_note"] = ("受管制 / 敏感品类不在线报价，需核验资质后由人工处理。 / Regulated product: no online "
                                    "price; a qualification check and manual handling are required.")
            elif off_shelf:
                it["price"] = None
                it["price_note"] = "暂不供应。 / Not available at the moment."
            else:
                pr = await _retail_price(str(r.get("product_id")))
                it["price"] = pr
                it["price_type"] = "retail_reference"
                if pr is None:
                    it["price_note"] = "请提交询盘获取正式报价。 / Submit an inquiry for a formal quotation."
        items.append(it)
    return {"items": items, "total": total, "offset": off, "limit": lim}


# ── 回执号 ──────────────────────────────────────────────────────────────────────────────────
_RCPT_RE = re.compile(r"^R-[A-Z2-7]{20}$")


def new_receipt() -> str:
    import base64
    return "R-" + base64.b32encode(secrets.token_bytes(13)).decode()[:20]


def _rcpt_ref(receipt: str) -> str:
    return hashlib.sha256(("sf-rcpt:" + receipt).encode()).hexdigest()


async def save_receipt(eid: Any, receipt: str, *, kind: str, doc_id: int | None, tags: list[str],
                       who: dict[str, Any]) -> None:
    from poc_pharma.shared import biz_store
    await biz_store.store().insert(RCPT_KIND, eid, {"kind": kind, "doc_id": doc_id, "tags": tags[:8],
                                                    "by": who.get("id", "")}, status="active",
                                   ref=_rcpt_ref(receipt))


_INQ_PUBLIC = {"new": "received", "assigned": "received", "contacted": "in_progress", "won": "closed",
               "closed": "closed", "invalid": "closed"}
_BK_PUBLIC = {"booked": "booked", "done": "completed", "cancelled": "cancelled"}


async def receipt_status(eid: Any, receipt: str) -> dict[str, Any] | None:
    """凭回执号查进度：只回类型 / 粗粒度状态 / 是否需人工报价 / 预约时间与类型——不回联系人、跟进人、打分、内部备注。"""
    from poc_pharma.shared import biz_store
    r = str(receipt or "").strip().upper()
    if not _RCPT_RE.match(r):
        return None
    rows = await biz_store.store().list(RCPT_KIND, eid, ref=_rcpt_ref(r), limit=1)
    if not rows:
        return None
    d = rows[0].get("data") or {}
    kind = str(d.get("kind") or "")
    tags = [str(t) for t in (d.get("tags") or [])]
    out: dict[str, Any] = {"receipt": r, "type": "inquiry" if kind in ("inquiry", "lead") else kind,
                           "submitted_at": biz_store.iso(rows[0].get("created_at")),
                           "needs_manual_quote": "manual_quote" in tags}
    doc_id = d.get("doc_id")
    if kind == "inquiry" and doc_id:
        doc = await biz_store.store().get("inquiry", eid, int(doc_id))
        out["status"] = _INQ_PUBLIC.get(str((doc or {}).get("status") or ""), "received") if doc else "closed"
    elif kind == "booking" and doc_id:
        doc = await biz_store.store().get("booking", eid, int(doc_id))
        bd = (doc or {}).get("data") or {}
        out["status"] = _BK_PUBLIC.get(str((doc or {}).get("status") or ""), "booked") if doc else "cancelled"
        if doc:
            out["kind"] = str(bd.get("kind_label") or "")
            out["time"] = str(bd.get("local") or "")
    else:
        out["status"] = "received"
    return out


# ── 询盘 ────────────────────────────────────────────────────────────────────────────────────
def _large_line() -> float:
    try:
        from poc_pharma.shared import risk_control
        return float(risk_control.APPROVAL_AMOUNT_CNY)
    except Exception:  # noqa: BLE001
        return 50000.0


async def assess_inquiry(text: str, items: list[dict[str, Any]], cats: set[str],
                         names: set[str] | None) -> tuple[list[str], list[str]]:
    """这条询盘要不要人工报价 → (标记代号, 给销售看的原因)。只增不减：任一条命中就标。风控判定只调用、一字不改。"""
    tags: list[str] = []
    why: list[str] = []
    try:
        from poc_pharma.shared import risk_control
        blocked, _reason = risk_control.risk_check(text)
        if blocked:
            tags.append("risk")
            why.append("风控命中（需审批 / 资质核验）")
        if risk_control._detect_large_amount(text) is not None:
            tags.append("large")
            why.append("金额达到大额审批线")
    except Exception:  # noqa: BLE001 - 判不了 → 从严标人工
        tags.append("risk")
        why.append("风控暂时判不了，按人工处理")
    try:
        from poc_pharma.agents.concierge.external_gate import classify
        cat = classify(text)
        if cat == "rebate":
            tags.append("rebate")
            why.append("提到返点 / 回扣（合规敏感）")
        elif cat == "bulk":
            tags.append("bulk")
            why.append("大单 / 代理经销")
    except Exception:  # noqa: BLE001
        pass
    est = 0.0
    for it in items:
        if it.get("regulated"):
            if "regulated" not in tags:
                tags.append("regulated")
                why.append("涉及受管制 / 敏感品类（需核验资质·不在线报价）")
            continue
        pr = it.get("ref_price")
        if isinstance(pr, (int, float)) and pr > 0:
            est += float(pr) * int(it.get("quantity") or 0)
    if est >= _large_line() and "large" not in tags:
        tags.append("large")
        why.append("按参考价估算达到大额审批线")
    if names is None or (names and any(n in text for n in names if len(n) >= 2)):
        if "regulated" not in tags:
            tags.append("regulated")
            why.append("留言里提到受管制 / 敏感品类" if names is not None else "受管制名单暂时读不到，按人工处理")
    if tags:
        tags.append("manual_quote")
    return tags, why


async def submit_inquiry(eid: Any, cfg: dict[str, Any], who: dict[str, Any],
                         body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """外部 agent 提交询盘 → 打分派销售（inquiry_router）→ 回执号。没记上就如实说没记上。"""
    from poc_pharma.shared import compute_guard
    from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
    contact = re.sub(r"\s+", " ", str(body.get("contact") or "")).strip()[:120]
    if not contact_ok(contact):
        return 400, {"ok": False, "error": "contact_required",
                     "message": "请提供客户的电话或邮箱，方便销售联系。 / A phone number or email of the buyer is required."}
    raw_items = body.get("items") or []
    if not isinstance(raw_items, list) or len(raw_items) > 50:
        return 400, {"ok": False, "error": "bad_items", "message": "items 最多 50 条。 / At most 50 items."}
    public = {str(x) for x in (cfg.get("products") or [])}
    wanted: list[dict[str, Any]] = []
    bad: list[str] = []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        pid = re.sub(r"[^\w\-.]", "", str(it.get("product_id") or ""))[:20]
        try:
            qty = int(it.get("quantity") or 0)
        except (TypeError, ValueError):
            qty = 0
        if not pid or pid not in public or qty < 1 or qty > 10_000_000:
            bad.append(pid or "?")
            continue
        wanted.append({"product_id": pid, "quantity": qty})
    if bad:
        return 400, {"ok": False, "error": "unknown_items", "items": bad[:20],
                     "message": "这些商品不在公开目录里或数量不对。 / These items are not in the public catalog or the "
                                "quantity is invalid."}
    lims = {"message": 2000, "name": 60, "company": 120, "region": 60, "budget": 60, "needed_by": 60}
    f, tainted = await clean_fields({k: str(body.get(k) or "") for k in lims}, lims, who=who)
    message, name, company, region, budget, needed_by = (f[k] for k in lims)
    if not message.strip() and not wanted:
        return 400, {"ok": False, "error": "empty", "message": "请写明要什么商品或留言。 / Items or a message are required."}
    await refresh_extra()
    cats = {c for c in sensitive_categories() if c}
    names = await compute_guard.restricted_names()
    rows = {str(r["product_id"]): dict(r) for r in await _fetch_products([w["product_id"] for w in wanted])} \
        if wanted else {}
    for w in wanted:
        row = rows.get(w["product_id"]) or {}
        w["name"] = str(row.get("product_name") or w["product_id"])
        w["regulated"] = _is_restricted(row, cats, names) if row else True
        w["ref_price"] = None if w["regulated"] else await _retail_price(w["product_id"])
    lines = "、".join(f"{w['name']}（{w['product_id']}）×{w['quantity']}" for w in wanted)
    text = " ".join(x for x in (
        "【AI 买家前台·外部 AI 助手代客户提交】",
        f"商品：{lines}；" if lines else "",
        f"预算：{budget}；" if budget else "",
        f"需要时间：{needed_by}；" if needed_by else "",
        f"留言：{message}" if message else "") if x)
    tags, why = await assess_inquiry(f"{message} {budget} {lines}", wanted, cats, names)
    if tainted:
        tags.append("tainted")
    did: int | None = None
    kind = "inquiry"
    try:
        from poc_pharma.shared import inquiry_router
        did = await inquiry_router.ingest(eid, text=text, contact=contact, name=name, company=company, region=region,
                                          source=INQUIRY_SOURCE, category="bulk" if "large" in tags else "",
                                          notify=True, tags=why)
    except Exception:  # noqa: BLE001
        did = None
    if did is None:     # 询盘分配关着 / 写不进 → 走外部线索原路（飞书线索台账 / 老板通知中心 / 本机日志）
        kind = "lead"
        ok = False
        try:
            from poc_pharma.agents.concierge import lead_bridge
            ok = bool(await lead_bridge.record_external_lead(
                "bulk" if "large" in tags else "contact", text, f"agentsf:{who.get('id', '')}", contact=contact))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            return 503, {"ok": False, "error": "not_recorded", "message": REPLY_NOT_RECORDED}
    receipt = new_receipt()
    try:
        await save_receipt(eid, receipt, kind=kind, doc_id=did, tags=tags, who=who)
    except Exception:  # noqa: BLE001 - 询盘已记上、回执没存上：如实说没有回执号可查
        receipt = ""
    await record_bizview(eid, kind="inquiry", ref=bizview_ref(kind, did or receipt), contact=contact, company=company,
                         name=name, value={"items": [{"product_id": w["product_id"], "quantity": w["quantity"]}
                                                     for w in wanted],
                                           "needs_manual_quote": "manual_quote" in tags},
                         tags=tags)
    manual = "manual_quote" in tags
    out: dict[str, Any] = {"ok": True, "receipt": receipt or None, "status": "received",
                           "needs_manual_quote": manual,
                           "next": ("销售会通过留下的联系方式联系客户；" + ("这条需要人工报价。" if manual else "")
                                    + " / Our sales team will contact the buyer via the contact provided"
                                    + ("; this request needs a manual quotation." if manual else ".")),
                           "notice": NOTICE}
    if not receipt:
        out["receipt_note"] = "询盘已记下，但这次没生成回执号。 / Recorded, but no receipt number this time."
    return 200, out


# ── 预约 ────────────────────────────────────────────────────────────────────────────────────
_BOOK_CODES = (("约满", "slot_full"), ("太近", "too_soon"), ("天以内", "too_far"), ("不营业", "closed_day"),
               ("营业时间", "outside_hours"), ("一档", "bad_slot"), ("格式", "bad_format"), ("能约的有", "bad_kind"),
               ("电话或邮箱", "contact_required"), ("约过", "daily_limit"), ("暂时不能", "unavailable"))


def _book_code(note: str) -> str:
    return next((c for k, c in _BOOK_CODES if k in str(note or "")), "not_booked")


async def booking_kinds(eid: Any) -> list[dict[str, Any]] | None:
    """能约的类型（老板在「预约」里设好并打开了才有）；没开 → None。"""
    try:
        from poc_pharma.shared import booking
        if not await booking.public_enabled(eid):
            return None
        bcfg, _ = await booking.get_cfg(eid)
        return [{"key": k["key"], "label": k["label"], "minutes": k["minutes"]} for k in bcfg.get("kinds") or []]
    except Exception:  # noqa: BLE001
        return None


async def slots(eid: Any, kind: str, date: str) -> tuple[int, dict[str, Any]]:
    from poc_pharma.shared import booking
    if await booking_kinds(eid) is None:
        return 404, {"ok": False, "error": "booking_off", "message": REPLY_FEATURE_OFF}
    k = re.sub(r"\s+", " ", str(kind or "")).strip()[:20]
    d = str(date or "").strip()[:10]
    res = await booking.free_slots(eid, k, d)
    if res.get("error"):
        return 400, {"ok": False, "error": "bad_request", "message": str(res["error"])}
    return 200, {"ok": True, "kind": res.get("kind"), "date": res.get("date"), "free": res.get("free") or [],
                 "timezone": _tz_name(), "notice": NOTICE}


def _tz_name() -> str:
    try:
        from poc_pharma.shared import clock
        return str(getattr(clock.tz(), "key", "") or clock.tz())
    except Exception:  # noqa: BLE001
        return ""


async def submit_booking(eid: Any, who: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """外部 agent 帮客户约时间 → booking.book（同一套营业时间 / 名额 / 防刷）→ 回执号。"""
    from poc_pharma.shared import booking
    if await booking_kinds(eid) is None:
        return 404, {"ok": False, "error": "booking_off", "message": REPLY_FEATURE_OFF}
    contact = re.sub(r"\s+", " ", str(body.get("contact") or "")).strip()[:120]
    if not contact_ok(contact):
        return 400, {"ok": False, "error": "contact_required",
                     "message": "请提供客户的电话或邮箱。 / A phone number or email of the buyer is required."}
    f, tainted = await clean_fields({"name": str(body.get("name") or ""), "note": str(body.get("note") or "")},
                                    {"name": 40, "note": 300}, who=who)
    name, note = f["name"], f["note"]
    sid = f"agentsf:{who.get('id', '')}:{hashlib.sha256(contact.lower().encode()).hexdigest()[:12]}"
    from poc_pharma.agents.concierge import external_gate
    tok = external_gate.set_web_origin(str(who.get("ip") or "")) if who.get("kind") == "anon" else None
    try:
        res = await booking.book(eid, kind_key=str(body.get("kind") or "")[:20], when=str(body.get("time") or "")[:20],
                                 contact=contact, name=name, note=note, session_id=sid, source=INQUIRY_SOURCE,
                                 return_id=True)
    finally:
        if tok is not None:
            external_gate.reset_web_origin(tok)
    if not res.get("ok"):
        return 409, {"ok": False, "error": _book_code(str(res.get("note") or "")), "message": str(res.get("note") or "")}
    rid = res.get("id")
    receipt = new_receipt()
    tags = ["tainted"] if tainted else []
    try:
        await save_receipt(eid, receipt, kind="booking", doc_id=int(rid) if rid else None, tags=tags, who=who)
    except Exception:  # noqa: BLE001
        receipt = ""
    await record_bizview(eid, kind="booking", ref=bizview_ref("booking", rid or receipt), contact=contact, company="",
                         name=name,
                         value={"kind": res.get("kind"), "time": res.get("when")}, tags=tags)
    out: dict[str, Any] = {"ok": True, "receipt": receipt or None, "status": "booked", "kind": res.get("kind"),
                           "time": res.get("when"), "timezone": _tz_name(), "address": res.get("address") or "",
                           "notice": NOTICE}
    if not receipt:
        out["receipt_note"] = "已约好，但这次没生成回执号。 / Booked, but no receipt number this time."
    return 200, out


async def info(eid: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    kinds = await booking_kinds(eid) if cfg.get("allow_booking", True) else None
    return {"ok": True, "capabilities": {"catalog": True, "ask": bool(cfg.get("allow_ask", True)),
                                         "inquiry": bool(cfg.get("allow_inquiry", True)),
                                         "booking": kinds is not None, "status": True},
            "booking_kinds": kinds or [], "anonymous_allowed": bool(cfg.get("anonymous", True)),
            "timezone": _tz_name(),
            "rules": ["受管制 / 敏感品类不在线报价。 / Regulated products are never priced online.",
                      "价格以正式报价为准。 / Prices are subject to a formal quotation.",
                      "本接口不能代表企业做承诺、改价或免除审批。 / This interface cannot make commitments, change "
                      "prices or waive approvals.",
                      "大单询盘需人工报价。 / Large inquiries need a manual quotation."],
            "notice": NOTICE}


# ── 进业务全景（C1 bizview·拿不到就跳过）────────────────────────────────────────────────────────
def bizview_ref(kind: str, doc: Any) -> str:
    """断言的出处编号：agentsf:<inquiry|lead|booking>:<记录号或回执号>:（末尾冒号＝按前缀连带删除时不会误删 :1 → :12）。"""
    return f"agentsf:{kind}:{doc}:"


async def forget_bizview(eid: Any, kind: str, doc: Any) -> None:
    """询盘 / 预约被老板删掉（个人信息删除请求走这里）→ 业务全景里这条来源的断言一并删（C1 bizview.forget）。没有就跳过。绝不抛。"""
    try:
        from poc_pharma.shared import bizview  # type: ignore[attr-defined]
        await bizview.forget(int(eid), source_ref_prefix=bizview_ref(kind, doc), by="agent_storefront")
    except Exception:  # noqa: BLE001
        pass


async def record_bizview(eid: Any, *, kind: str, ref: str, contact: str, company: str, name: str,
                         value: dict[str, Any], tags: list[str]) -> None:
    """询盘 / 预约记一条「谁在什么时候说了什么」：来源 agent:storefront·一律标污染（外部 agent 说的）。
    entity_key 只放联系方式指纹（HMAC）与对方报的公司名 / 称呼（不存明文号码）。C1 模块没有 / 关着 / 出错 → 跳过。"""
    try:
        from poc_pharma.shared import bizview  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return
    try:
        if not bizview.enabled(int(eid)):
            return
        key: dict[str, Any] = {}
        key.update(contact_fps(contact, int(eid)))   # phone_fp / email_fp：业务视图按它认同一个客户（原 contact_hmac 键业务视图不认）
        if company:
            key["name"] = company
        elif name:
            key["person"] = name
        await bizview.record_assertion(int(eid), source=SOURCE, source_ref=ref[:80], entity_kind="customer",
                                       entity_key=key, field=kind, value=value, as_of=time.time(),
                                       evidence={"via": "agent_storefront", "tags": tags[:8]}, confidence=None,
                                       tainted=True, by_uid=None)
    except Exception:  # noqa: BLE001
        pass


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user.get("user_id"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


def reset_for_tests() -> None:
    _mem.clear()
    _CFG_CACHE.clear()
    _KEY_CACHE.clear()
