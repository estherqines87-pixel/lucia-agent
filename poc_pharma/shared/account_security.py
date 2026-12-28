"""账户安全（追加「Claude 设置那样的账户/设备与会话」）。

四件事，全在本模块（登录端点/鉴权依赖只各接一行钩子）：
1. **会话台账**：每次登录把会话登记进 Redis hash `qk_usess:{user_id}`（设备/系统/浏览器/位置/创建/最近活动），
   列「活跃会话」、单个退出、**全部退出**。全部退出=写「此刻之前签发的会话一律作废」水位 `qk_sess_min:{uid}`
   （webauth.get_session 每次比对）+ 删台账里的令牌——功能上线前签发、没进台账的老会话也一并失效。
2. **设备登记**（Postgres user_devices·只存设备号哈希）：设备号=登录时服务端发的长期 httpOnly cookie `qk_did`
   （桌面端/跨站用 SameSite=None;Secure）。由此出「本机应用」（桌面端）与「受信任的设备」两张表。
3. **要求使用受信任的设备**：本人开关（app_users.require_trusted_device）或老板为全员开（FF_TRUSTED_DEVICES·
   企业覆盖层）。开启后从新设备登录：密码对了也**不发会话**，返回 428 + 人话；同时
   ①给本人在受信任设备上的「待确认的登录」（应用内允许/拒绝·只认受信任设备上的会话来批）；
   ②给已绑定的飞书/企业微信私信一条一次性确认链接（只存哈希·10 分钟·一次有效）。
   批准后同一设备再点登录 → 放行并把该设备记为受信任。
4. **新设备登录提醒**：登录成功且是此前没见过的设备（且不是第一次登录）→ 本人安全提示 + 飞书/企业微信私信。

位置只用 Cloudflare 传来的 cf-ipcountry / cf-ipcity 头（取不到写「未知」），**不调任何第三方 IP 定位服务**。
全部 fail-soft：登记/提醒失败绝不影响登录本身；唯有「已开启受信任设备要求」时判不了 → 按未受信处理（安全侧）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

DEVICE_COOKIE = "qk_did"
_DID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_COOKIE_MAX_AGE = 400 * 24 * 3600
CHALLENGE_TTL = 600
_MAX_ACTIVE_CHALLENGES = 5
_NOTICE_CAP = 30
_NOTICE_TTL = 90 * 24 * 3600
_TOUCH_SEC = 60
_DEVICE_TOUCH_SEC = 600

MSG_VERIFY = ("新设备登录需要确认。请在已登录的受信任设备上点「允许」，或打开飞书/企业微信里的确认消息，"
              "然后再次登录。")
MSG_NO_CHANNEL = ("新设备登录需要确认，但您目前没有可用于确认的受信任设备或绑定的飞书/企业微信，"
                  "请联系管理员协助。")
MSG_DENIED = "此次登录已被拒绝。如果不是您本人操作，请尽快修改密码。"

_DEVICES_DDL = (
    "CREATE TABLE IF NOT EXISTS user_devices ("
    " id BIGSERIAL PRIMARY KEY, user_id INTEGER NOT NULL, enterprise_id INTEGER,"
    " device_hash VARCHAR(64) NOT NULL, client VARCHAR(16) NOT NULL DEFAULT 'browser',"
    " label VARCHAR(80) NOT NULL DEFAULT '', platform VARCHAR(40) NOT NULL DEFAULT '',"
    " trusted BOOLEAN NOT NULL DEFAULT FALSE, trusted_at TIMESTAMPTZ,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " UNIQUE (user_id, device_hash))"
)
_DDL_DONE = False
_BG: set[Any] = set()

_COUNTRY_CN = {
    "CN": "中国", "HK": "中国香港", "MO": "中国澳门", "TW": "中国台湾", "SG": "新加坡", "MY": "马来西亚",
    "ID": "印度尼西亚", "TH": "泰国", "VN": "越南", "PH": "菲律宾", "JP": "日本", "KR": "韩国", "IN": "印度",
    "AU": "澳大利亚", "NZ": "新西兰", "US": "美国", "CA": "加拿大", "GB": "英国", "DE": "德国", "FR": "法国",
    "NL": "荷兰", "IT": "意大利", "ES": "西班牙", "AE": "阿联酋", "SA": "沙特阿拉伯", "RU": "俄罗斯",
    "BR": "巴西", "MX": "墨西哥", "BN": "文莱", "KH": "柬埔寨", "MM": "缅甸", "LA": "老挝",
}


class DeviceVerifyRequired(Exception):  # noqa: N818 - 语义=「需要确认」而非错误
    """登录被「受信任设备」拦下（message=给用户看的人话；set_cookie=要随 428 下发的设备号 cookie）。"""

    def __init__(self, message: str, set_cookie: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.set_cookie = set_cookie


async def _redis() -> Any:
    from poc_pharma.shared import webauth
    return await webauth._get_redis()


def _spawn(coro: Any) -> None:
    try:
        t = asyncio.get_running_loop().create_task(coro)
        _BG.add(t)
        t.add_done_callback(_BG.discard)
    except Exception:  # noqa: BLE001
        pass


# ── 设备号 ──────────────────────────────────────────────────────────────────
def new_device_id() -> str:
    return secrets.token_urlsafe(24)


def valid_device_id(v: Any) -> bool:
    return isinstance(v, str) and bool(_DID_RE.match(v))


def device_hash(did: str) -> str:
    return hashlib.sha256(("qk-device:" + did).encode()).hexdigest()[:40]


def public_id(dh: str) -> str:
    return (dh or "")[:16]


def _cookie_secure() -> bool:
    return os.getenv("COOKIE_SECURE", "1") == "1"


def device_cookie_header(did: str) -> str:
    """Set-Cookie 头串。https 下 SameSite=None;Secure（桌面端/跨站前端也带得回）；本地 http 退 Lax。"""
    tail = "; Secure; SameSite=None" if _cookie_secure() else "; SameSite=Lax"
    return f"{DEVICE_COOKIE}={did}; Max-Age={_COOKIE_MAX_AGE}; Path=/; HttpOnly{tail}"


def set_device_cookie(resp: Any, did: str) -> None:
    try:
        resp.set_cookie(DEVICE_COOKIE, did, max_age=_COOKIE_MAX_AGE, path="/", httponly=True,
                        secure=_cookie_secure(), samesite="none" if _cookie_secure() else "lax")
    except Exception:  # noqa: BLE001
        pass


def read_device_cookie(cookies: Mapping[str, str] | None) -> str | None:
    v = (cookies or {}).get(DEVICE_COOKIE)
    return v if valid_device_id(v) else None


# ── 设备/位置描述 ───────────────────────────────────────────────────────────
def describe_client(ua: str | None) -> dict[str, str]:
    """User-Agent → {client: desktop|browser, os, browser, label}。只做粗分类，认不出写「未知」。"""
    u = ua or ""
    if "Windows" in u:
        os_ = "Windows"
    elif re.search(r"iPhone|iPad|iPod", u):
        os_ = "iOS"
    elif "Android" in u:
        os_ = "Android"
    elif "Macintosh" in u or "Mac OS X" in u:
        os_ = "macOS"
    elif "CrOS" in u:
        os_ = "ChromeOS"
    elif "Linux" in u:
        os_ = "Linux"
    else:
        os_ = "未知系统"
    if "Electron/" in u:
        return {"client": "desktop", "os": os_, "browser": "Lucia 桌面端", "label": f"Lucia 桌面端（{os_}）"}
    if "MicroMessenger" in u:
        br = "微信"
    elif "Lark/" in u or "Feishu" in u:
        br = "飞书"
    elif re.search(r"Edg(?:e|A|iOS)?/", u):
        br = "Edge"
    elif "OPR/" in u or "Opera" in u:
        br = "Opera"
    elif "Firefox/" in u or "FxiOS" in u:
        br = "Firefox"
    elif "Chrome/" in u or "CriOS" in u:
        br = "Chrome"
    elif "Safari/" in u:
        br = "Safari"
    else:
        br = "浏览器"
    return {"client": "browser", "os": os_, "browser": br, "label": f"{br}（{os_}）"}


def describe_location(headers: Mapping[str, str] | None) -> dict[str, str]:
    """只读 Cloudflare 头（cf-ipcountry / cf-ipcity）。取不到 → 「未知」。只在请求确实经过 Cloudflare 时采信（带 cf-ray 与
    cf-connecting-ip·直连打进来的请求自带的这两个头不认）；国家只认两位字母、城市只留字母 / 空格 / 连字符 / 点（防伪造
    头里夹网址或指令进安全提醒）。"""
    h = headers or {}
    via_cf = bool(str(h.get("cf-ray") or "").strip()) and bool(str(h.get("cf-connecting-ip") or "").strip())
    cc = str(h.get("cf-ipcountry") or "").strip().upper()[:2] if via_cf else ""
    if cc in ("", "XX", "T1") or not cc.isalpha():
        cc = ""
    city_raw = str(h.get("cf-ipcity") or "") if via_cf else ""
    city = re.sub(r"[^\w \-.'\u00c0-\u024f]", "", city_raw, flags=re.UNICODE)
    city = re.sub(r"\s+", " ", re.sub(r"https?|www", "", city, flags=re.I)).strip()[:40]
    country = _COUNTRY_CN.get(cc, cc)
    text = " · ".join(x for x in (city, country) if x) or "未知"
    return {"country": cc, "city": city, "text": text}


def _iso(ts: float | datetime | None) -> str | None:
    from poc_pharma.shared.clock import tz
    if ts is None:
        return None
    if isinstance(ts, datetime):
        dt = ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    else:
        try:
            dt = datetime.fromtimestamp(float(ts), UTC)
        except Exception:  # noqa: BLE001
            return None
    return dt.astimezone(tz()).isoformat(timespec="seconds")


def _fmt_local(ts: float) -> str:
    from poc_pharma.shared.clock import tz
    return datetime.fromtimestamp(ts, UTC).astimezone(tz()).strftime("%m-%d %H:%M")


# ── 会话台账（Redis）────────────────────────────────────────────────────────
def _idx(uid: Any) -> str:
    return f"qk_usess:{uid}"


def sid_of(token: str) -> str:
    from poc_pharma.shared import webauth
    return webauth.session_sid(token)


async def register_session(user: dict[str, Any], token: str, dh: str, client: dict[str, str],
                           loc: dict[str, str]) -> None:
    uid = user.get("user_id")
    if uid is None:
        return
    from poc_pharma.shared import webauth
    now = time.time()
    r = await _redis()
    rec = {"tok": token, "created": now, "last": now, "dh": dh, **{k: client.get(k, "") for k in
           ("client", "os", "browser", "label")}, "loc": loc.get("text", "未知"),
           "country": loc.get("country", ""), "city": loc.get("city", "")}
    await r.hset(_idx(uid), webauth.session_sid(token), json.dumps(rec, ensure_ascii=False))
    await r.expire(_idx(uid), webauth._SESSION_TTL + 86400)


async def touch(token: str, sess: dict[str, Any]) -> None:
    """最近活动：每会话每分钟最多写一次；设备 last_seen 每 10 分钟一次（后台写库）。绝不抛。"""
    try:
        uid = sess.get("user_id")
        if uid is None or not token:
            return
        r = await _redis()
        sid = sid_of(token)
        if await r.set(f"qk_stouch:{sid}", "1", nx=True, ex=_TOUCH_SEC):
            raw = await r.hget(_idx(uid), sid)
            if raw:
                d = json.loads(raw)
                d["last"] = time.time()
                await r.hset(_idx(uid), sid, json.dumps(d, ensure_ascii=False))
        dh = str(sess.get("dh") or "")
        if dh and await r.set(f"qk_dtouch:{dh}", "1", nx=True, ex=_DEVICE_TOUCH_SEC):
            _spawn(_touch_device(int(uid), dh))
    except Exception:  # noqa: BLE001
        pass


async def _touch_device(uid: int, dh: str) -> None:
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await conn.execute("UPDATE user_devices SET last_seen_at=now() WHERE user_id=$1 AND device_hash=$2",
                               uid, dh)
    except Exception:  # noqa: BLE001
        pass


async def list_sessions(uid: Any, current_token: str = "") -> list[dict[str, Any]]:
    """本人的活跃会话（只读自己的台账键·过期/被吊销的顺手清掉）。"""
    from poc_pharma.shared import webauth
    r = await _redis()
    cur = webauth.session_sid(current_token) if current_token else ""
    h = await r.hgetall(_idx(uid)) or {}
    mn_raw = await r.get(f"qk_sess_min:{uid}")
    mn = float(mn_raw) if mn_raw else 0.0
    out: list[dict[str, Any]] = []
    for sid, raw in h.items():
        try:
            d = json.loads(raw)
        except Exception:  # noqa: BLE001
            await r.hdel(_idx(uid), sid)
            continue
        tok = str(d.get("tok") or "")
        alive = bool(tok) and bool(await r.exists(f"{webauth._SESS_PREFIX}{tok}"))
        if not alive or float(d.get("created") or 0) < mn:
            await r.hdel(_idx(uid), sid)
            continue
        out.append({
            "sid": sid, "client": d.get("client") or "browser", "label": d.get("label") or "浏览器",
            "os": d.get("os") or "", "browser": d.get("browser") or "", "location": d.get("loc") or "未知",
            "country": d.get("country") or "", "city": d.get("city") or "",
            "created_at": _iso(d.get("created")), "last_active": _iso(d.get("last")),
            "current": sid == cur, "_last": float(d.get("last") or 0),
        })
    out.sort(key=lambda x: (not x["current"], -x["_last"]))
    for x in out:
        x.pop("_last", None)
    return out


async def revoke_one(uid: Any, sid: str) -> bool:
    """退出本人的某个会话（sid 只在本人台账里找·别人的 sid 查不到=无效）。"""
    from poc_pharma.shared import webauth
    r = await _redis()
    raw = await r.hget(_idx(uid), str(sid or ""))
    if not raw:
        return False
    try:
        tok = str(json.loads(raw).get("tok") or "")
    except Exception:  # noqa: BLE001
        tok = ""
    if tok:
        await r.delete(f"{webauth._SESS_PREFIX}{tok}")
    await r.hdel(_idx(uid), str(sid))
    return True


async def revoke_all(uid: Any) -> int:
    """全部退出（含本设备）：写作废水位（老会话一并失效）+ 删台账里的全部令牌。返回删掉的台账会话数。"""
    from poc_pharma.shared import webauth
    r = await _redis()
    await r.set(f"qk_sess_min:{uid}", f"{time.time():.6f}", ex=webauth._SESSION_TTL + 86400)
    h = await r.hgetall(_idx(uid)) or {}
    n = 0
    for _sid, raw in h.items():
        try:
            tok = str(json.loads(raw).get("tok") or "")
        except Exception:  # noqa: BLE001
            tok = ""
        if tok:
            n += int(bool(await r.delete(f"{webauth._SESS_PREFIX}{tok}")))
    await r.delete(_idx(uid))
    return n


# ── 设备登记（Postgres）─────────────────────────────────────────────────────
async def ensure_tables(conn: Any) -> None:
    global _DDL_DONE
    if _DDL_DONE:
        return
    try:
        await conn.execute(_DEVICES_DDL)
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_user_devices_user ON user_devices(user_id)")
        await conn.execute(
            "ALTER TABLE app_users ADD COLUMN IF NOT EXISTS require_trusted_device BOOLEAN DEFAULT FALSE")
        _DDL_DONE = True
    except Exception as exc:  # noqa: BLE001
        print(f"[account_security] 建表失败(忽略): {type(exc).__name__}")


async def upsert_device(uid: int, eid: Any, dh: str, client: dict[str, str]) -> tuple[bool, bool]:
    """登记/刷新设备。返回 (这台是新设备, 此前已有别的设备)。

    新登记的设备直接记为受信任：它已经过了登录时当下的全部检查（没开要求=密码对；开了要求=已被确认或是
    本人第一台设备）。已登记的设备**不改**信任状态——用户在「受信任的设备」里移除过的，下次再登录照样要确认。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        had = await conn.fetchval("SELECT count(*) FROM user_devices WHERE user_id=$1", uid)
        row = await conn.fetchrow(
            "INSERT INTO user_devices(user_id, enterprise_id, device_hash, client, label, platform, trusted, trusted_at) "
            "VALUES($1,$2,$3,$4,$5,$6,TRUE,now()) ON CONFLICT (user_id, device_hash) DO UPDATE SET "
            "last_seen_at=now(), label=EXCLUDED.label, platform=EXCLUDED.platform, client=EXCLUDED.client "
            "RETURNING (xmax = 0) AS inserted",
            uid, eid, dh, client.get("client", "browser")[:16], client.get("label", "")[:80],
            client.get("os", "")[:40])
    inserted = bool(row and row["inserted"])
    return inserted, int(had or 0) > (0 if inserted else 1)


async def list_devices(uid: int, current_dh: str = "") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        rows = await conn.fetch(
            "SELECT device_hash, client, label, platform, trusted, trusted_at, created_at, last_seen_at "
            "FROM user_devices WHERE user_id=$1 ORDER BY last_seen_at DESC LIMIT 100", uid)
    apps, trusted = [], []
    for r in rows:
        cur = bool(current_dh) and r["device_hash"] == current_dh
        base = {"id": public_id(r["device_hash"]), "label": r["label"] or "未知设备",
                "platform": r["platform"] or "", "created_at": _iso(r["created_at"]), "current": cur}
        if r["client"] == "desktop":
            apps.append({**base, "last_seen_at": _iso(r["last_seen_at"])})
        if r["trusted"]:
            trusted.append({**base, "trusted_at": _iso(r["trusted_at"]),
                            "last_seen_at": _iso(r["last_seen_at"])})
    return apps, trusted


async def is_trusted(uid: int, dh: str) -> bool:
    if not dh:
        return False
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        v = await conn.fetchval("SELECT trusted FROM user_devices WHERE user_id=$1 AND device_hash=$2", uid, dh)
    return bool(v)


async def device_state(uid: int, dh: str) -> str:
    """trusted（可直接登录）/ known（登记过但已被移出受信任）/ unknown（从没见过）。"""
    if not dh:
        return "unknown"
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        row = await conn.fetchrow("SELECT trusted FROM user_devices WHERE user_id=$1 AND device_hash=$2", uid, dh)
    if row is None:
        return "unknown"
    return "trusted" if row["trusted"] else "known"


async def device_count(uid: int) -> int:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        v = await conn.fetchval("SELECT count(*) FROM user_devices WHERE user_id=$1", uid)
    return int(v or 0)


async def has_trusted(uid: int) -> bool:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        v = await conn.fetchval("SELECT count(*) FROM user_devices WHERE user_id=$1 AND trusted", uid)
    return int(v or 0) > 0


async def mark_trusted(uid: int, eid: Any, dh: str, client: dict[str, str] | None = None) -> None:
    from poc_pharma.db import db_client
    c = client or {}
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        await conn.execute(
            "INSERT INTO user_devices(user_id, enterprise_id, device_hash, client, label, platform, trusted, trusted_at) "
            "VALUES($1,$2,$3,$4,$5,$6,TRUE,now()) ON CONFLICT (user_id, device_hash) DO UPDATE SET "
            "trusted=TRUE, trusted_at=COALESCE(user_devices.trusted_at, now())",
            uid, eid, dh, c.get("client", "browser")[:16], c.get("label", "")[:80], c.get("os", "")[:40])


async def remove_trusted(uid: int, pid: str) -> bool:
    """按公开 id（哈希前 16 位）取消信任——只在本人设备里匹配。"""
    p = re.sub(r"[^0-9a-f]", "", str(pid or ""))[:16]
    if len(p) != 16:
        return False
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        res = await conn.execute(
            "UPDATE user_devices SET trusted=FALSE, trusted_at=NULL WHERE user_id=$1 AND trusted "
            "AND left(device_hash, 16)=$2", uid, p)
    parts = str(res or "").split()
    return bool(parts) and parts[-1].isdigit() and int(parts[-1]) > 0


# ── 受信任设备要求 ──────────────────────────────────────────────────────────
def enterprise_forced(eid: Any) -> bool:
    """老板为全员开启（FF_TRUSTED_DEVICES·企业覆盖层优先·单租户=全局键）。默认关。"""
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(int(eid) if eid is not None else None, "FF_TRUSTED_DEVICES",
                                       default=False)
    except Exception:  # noqa: BLE001
        return False


async def personal_required(uid: int) -> bool:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        v = await conn.fetchval("SELECT require_trusted_device FROM app_users WHERE user_id=$1", uid)
    return bool(v)


async def set_personal_required(uid: int, on: bool) -> None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure_tables(conn)
        await conn.execute("UPDATE app_users SET require_trusted_device=$2 WHERE user_id=$1", uid, bool(on))


async def bindings(uid: int) -> dict[str, Any]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow("SELECT feishu_open_id, wecom_userid FROM app_users WHERE user_id=$1", uid)
    oid = str((row["feishu_open_id"] if row else "") or "")
    wid = str((row["wecom_userid"] if row else "") or "")
    return {"feishu": bool(oid), "wecom": bool(wid), "_open_id": oid, "_wecom": wid}


# ── 通知本人（安全提示 + 飞书/企业微信私信）────────────────────────────────
async def push_notice(uid: Any, kind: str, text: str) -> None:
    try:
        r = await _redis()
        item = {"id": int(time.time() * 1000), "kind": kind, "text": text[:300], "ts": int(time.time())}
        await r.lpush(f"qk_unotice:{uid}", json.dumps(item, ensure_ascii=False))
        await r.ltrim(f"qk_unotice:{uid}", 0, _NOTICE_CAP - 1)
        await r.expire(f"qk_unotice:{uid}", _NOTICE_TTL)
    except Exception:  # noqa: BLE001
        pass


async def list_notices(uid: Any, unread_only: bool = False) -> list[dict[str, Any]]:
    r = await _redis()
    raw = await r.lrange(f"qk_unotice:{uid}", 0, _NOTICE_CAP - 1) or []
    mark_raw = await r.get(f"qk_unotice_read:{uid}")
    mark = int(mark_raw) if mark_raw and str(mark_raw).isdigit() else 0
    out = []
    for x in raw:
        try:
            d = json.loads(x)
        except Exception:  # noqa: BLE001
            continue
        d["read"] = int(d.get("id") or 0) <= mark
        if unread_only and d["read"]:
            continue
        out.append(d)
    return out


async def mark_notices_read(uid: Any) -> None:
    r = await _redis()
    await r.set(f"qk_unotice_read:{uid}", str(int(time.time() * 1000)), ex=_NOTICE_TTL)


async def _dm(bind: dict[str, Any], text: str) -> bool:
    """给本人已绑定的飞书/企业微信发私信。任一通道成功即 True。绝不抛。"""
    sent = False
    if bind.get("_open_id"):
        try:
            from poc_pharma.feishu.group_post import dm_user
            sent = bool(await dm_user(str(bind["_open_id"]), text)) or sent   # 绑定所经的机器人发
        except Exception:  # noqa: BLE001
            pass
    if bind.get("_wecom"):
        try:
            from poc_pharma.wecom import client as wecom_client
            from poc_pharma.wecom.service import configured as wecom_on
            if wecom_on():
                sent = bool(await wecom_client.send_text(str(bind["_wecom"]), text)) or sent
        except Exception:  # noqa: BLE001
            pass
    return sent


# ── 登录确认（challenge）───────────────────────────────────────────────────
def _approve_link(cid: str, key: str) -> str:
    base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    return f"{base}/api/auth/device/approve?c={cid}&k={key}" if base.startswith("https://") or \
        (base.startswith("http://") and os.getenv("APP_ENV", "") == "dev") else ""


async def _load_chal(r: Any, cid: str) -> dict[str, Any] | None:
    raw = await r.get(f"qk_lchal:{cid}")
    if not raw:
        return None
    try:
        return dict(json.loads(raw))
    except Exception:  # noqa: BLE001
        return None


async def _save_chal(r: Any, cid: str, d: dict[str, Any]) -> None:
    ttl = await r.ttl(f"qk_lchal:{cid}")
    await r.set(f"qk_lchal:{cid}", json.dumps(d, ensure_ascii=False), ex=max(30, int(ttl) if ttl and ttl > 0 else CHALLENGE_TTL))


async def login_gate(user: dict[str, Any], did: str | None, headers: Mapping[str, str]) -> str:
    """密码已验过之后调用。放行 → 返回本次使用的设备号（新设备当场生成）；拦下 → 抛 DeviceVerifyRequired。"""
    uid = user.get("user_id")
    use: str = did if (did is not None and valid_device_id(did)) else new_device_id()
    if uid is None or user.get("role") == "vendor":
        return use
    uid = int(uid)
    eid = user.get("enterprise_id")
    try:
        required = enterprise_forced(eid) or await personal_required(uid)
    except Exception:  # noqa: BLE001 - 判不了要求=按没开（老库/DB 抖动不锁人）
        required = False
    if not required:
        return use
    dh = device_hash(use)
    cookie = device_cookie_header(use)
    try:
        state = await device_state(uid, dh)
        if state == "trusted":
            return use
        # 本人第一台设备（从没登记过任何设备·如新员工首登/功能上线后首登）→ 直接放行并记为受信任；
        # 否则企业一开全员强制，新员工就永远登不进来（没有任何可以确认的地方）。
        if state == "unknown" and await device_count(uid) == 0:
            return use
    except Exception:  # noqa: BLE001 - 已开要求却判不了 → 按未受信（安全侧）
        pass
    r = await _redis()
    cid0 = await r.get(f"qk_lchal_dev:{uid}:{dh}")
    if cid0:
        ch = await _load_chal(r, str(cid0))
        if ch and ch.get("status") == "approved":
            await mark_trusted(uid, eid, dh, describe_client(headers.get("user-agent")))
            await r.delete(f"qk_lchal:{cid0}", f"qk_lchal_dev:{uid}:{dh}")
            await r.srem(f"qk_lchal_u:{uid}", str(cid0))
            return use
        if ch and ch.get("status") == "denied":
            raise DeviceVerifyRequired(MSG_DENIED, cookie)
        if ch:
            raise DeviceVerifyRequired(MSG_VERIFY if ch.get("reachable") else MSG_NO_CHANNEL, cookie)
    # 新建确认请求（每人同时最多 5 个·防被拿密码的人刷屏）
    active = [c for c in (await r.smembers(f"qk_lchal_u:{uid}") or set()) if await r.exists(f"qk_lchal:{c}")]
    if len(active) >= _MAX_ACTIVE_CHALLENGES:
        raise DeviceVerifyRequired(MSG_VERIFY, cookie)
    client = describe_client(headers.get("user-agent"))
    loc = describe_location(headers)
    cid = secrets.token_urlsafe(12)
    key = secrets.token_urlsafe(24)
    trusted_other = False
    try:
        trusted_other = await has_trusted(uid)
    except Exception:  # noqa: BLE001
        trusted_other = False
    bind = {}
    try:
        bind = await bindings(uid)
    except Exception:  # noqa: BLE001
        bind = {}
    link = _approve_link(cid, key)
    chal = {"uid": uid, "eid": eid, "dh": dh, "label": client["label"], "client": client.get("client"),
            "os": client.get("os"), "loc": loc["text"], "created": time.time(), "status": "pending",
            "kh": hashlib.sha256(key.encode()).hexdigest(), "reachable": False}
    await r.set(f"qk_lchal:{cid}", json.dumps(chal, ensure_ascii=False), ex=CHALLENGE_TTL)
    await r.set(f"qk_lchal_dev:{uid}:{dh}", cid, ex=CHALLENGE_TTL)
    await r.sadd(f"qk_lchal_u:{uid}", cid)
    await r.expire(f"qk_lchal_u:{uid}", CHALLENGE_TTL)
    dm_ok = False
    if link and (bind.get("_open_id") or bind.get("_wecom")):
        text = (f"【Lucia 登录确认】有新设备正在登录您的账户：{client['label']} · {loc['text']} · "
                f"{_fmt_local(time.time())}。\n如果是您本人，请在 10 分钟内打开下面的链接确认：\n{link}\n"
                "如果不是您本人，请不要打开，并尽快修改密码。")
        dm_ok = await _dm(bind, text)
    reachable = dm_ok or trusted_other
    chal["reachable"] = reachable
    await _save_chal(r, cid, chal)
    await push_notice(uid, "login_request",
                      f"有新设备正在登录您的账户：{client['label']} · {loc['text']}，请在受信任的设备上确认。")
    raise DeviceVerifyRequired(MSG_VERIFY if reachable else MSG_NO_CHANNEL, cookie)


async def pending_challenges(uid: Any) -> list[dict[str, Any]]:
    r = await _redis()
    out = []
    for cid in sorted(await r.smembers(f"qk_lchal_u:{uid}") or set()):
        ch = await _load_chal(r, str(cid))
        if not ch:
            await r.srem(f"qk_lchal_u:{uid}", cid)
            continue
        if ch.get("status") != "pending" or str(ch.get("uid")) != str(uid):
            continue
        out.append({"id": str(cid), "label": ch.get("label") or "未知设备", "location": ch.get("loc") or "未知",
                    "created_at": _iso(ch.get("created"))})
    return out


async def decide_challenge(uid: int, cid: str, approve: bool, approver_dh: str) -> str:
    """应用内允许/拒绝。只认**受信任设备上**的本人会话。返回 ok / not_found / untrusted。"""
    r = await _redis()
    ch = await _load_chal(r, str(cid or ""))
    if not ch or str(ch.get("uid")) != str(uid) or ch.get("status") != "pending":
        return "not_found"
    if not approver_dh or approver_dh == ch.get("dh") or not await is_trusted(int(uid), approver_dh):
        return "untrusted"
    ch["status"] = "approved" if approve else "denied"
    await _save_chal(r, str(cid), ch)
    return "ok"


async def decide_by_link(cid: str, key: str, approve: bool) -> str:
    """飞书/企业微信里的一次性链接：key 只比哈希；用过即作废。返回 ok / invalid。"""
    if not cid or not key or len(key) > 100 or len(cid) > 40:
        return "invalid"
    r = await _redis()
    ch = await _load_chal(r, cid)
    if not ch or ch.get("status") != "pending" or not ch.get("kh"):
        return "invalid"
    if not secrets.compare_digest(str(ch["kh"]), hashlib.sha256(key.encode()).hexdigest()):
        return "invalid"
    ch["status"] = "approved" if approve else "denied"
    ch["kh"] = ""   # 一次有效
    await _save_chal(r, cid, ch)
    return "ok"


async def peek_link(cid: str, key: str) -> dict[str, Any] | None:
    """确认页展示用（不改状态）。"""
    if not cid or not key or len(key) > 100 or len(cid) > 40:
        return None
    r = await _redis()
    ch = await _load_chal(r, cid)
    if not ch or ch.get("status") != "pending" or not ch.get("kh"):
        return None
    if not secrets.compare_digest(str(ch["kh"]), hashlib.sha256(key.encode()).hexdigest()):
        return None
    return {"label": ch.get("label") or "未知设备", "location": ch.get("loc") or "未知",
            "time": _fmt_local(float(ch.get("created") or time.time()))}


# ── 登录成功钩子 ────────────────────────────────────────────────────────────
async def on_login_success(user: dict[str, Any], token: str, did: str, headers: Mapping[str, str]) -> None:
    """登记会话 + 设备；新设备（且不是第一次登录）→ 提醒本人。全程 fail-soft。"""
    uid = user.get("user_id")
    if uid is None:
        return
    client = describe_client(headers.get("user-agent"))
    loc = describe_location(headers)
    dh = device_hash(did)
    try:
        await register_session(user, token, dh, client, loc)
    except Exception as exc:  # noqa: BLE001
        print(f"[account_security] 会话登记失败(忽略): {type(exc).__name__}")
    try:
        is_new, had_other = await upsert_device(int(uid), user.get("enterprise_id"), dh, client)
    except Exception as exc:  # noqa: BLE001
        print(f"[account_security] 设备登记失败(忽略): {type(exc).__name__}")
        return
    role = str(user.get("role") or "")
    new_cc = await _note_country(int(uid), str(loc.get("country") or ""))
    new_dev = bool(is_new and had_other)
    if new_dev:
        text = (f"您的账户刚刚在新设备上登录：{client['label']} · {loc['text']} · {_fmt_local(time.time())}。"
                "如果不是您本人，请立即在「个人资料 › 设备与会话」中退出该会话并修改密码。")
        await push_notice(uid, "new_device", text)
        # 老板本人的这条改由 Argus（安全值守）发（同一件事不发两遍）；员工的照旧。Argus 关着（ARGUS_ENABLED=0）→ 老板的也照原路
        # 私信（改道的提醒不能丢）。
        if role != "boss" or not _argus_on():
            async def _bg() -> None:
                try:
                    await _dm(await bindings(int(uid)), "【Lucia 安全提醒】" + text)
                except Exception:  # noqa: BLE001
                    pass
            _spawn(_bg())
    if new_dev or new_cc:   # 同一次登录的新设备与新国家合成一条（取较高的严重度）
        _argus_login(user, dh, client, loc, new_device=new_dev, new_country=new_cc)


# ── 交给 Argus（安全值守·只告诉老板）────────────────────────────────────────────
_CC_KEY = "qk_ucc:{uid}"   # 这个人登录过的国家/地区（Cloudflare 头·只存两位代码）


async def _note_country(uid: int, cc: str) -> bool:
    """记下本次登录的国家；以前登录过别的国家、这次是第一次出现的国家 → True（异地）。取不到国家 → False。"""
    cc = (cc or "").strip().upper()[:2]
    if not cc or not cc.isalpha() or cc in ("XX", "T1"):
        return False
    try:
        r = await _redis()
        key = _CC_KEY.format(uid=uid)
        seen = await r.smembers(key) or set()
        await r.sadd(key, cc)
        await r.expire(key, 400 * 86400)
        return bool(seen) and cc not in {str(x) for x in seen}
    except Exception:  # noqa: BLE001
        return False


def _argus_on() -> bool:
    try:
        from poc_pharma.shared import argus
        return argus.enabled()
    except Exception:  # noqa: BLE001
        return False


def _argus_login(user: dict[str, Any], dh: str, client: dict[str, str], loc: dict[str, str], *,
                 new_device: bool = False, new_country: bool = False) -> None:
    """投一条给 Argus（同一次登录只一条）：老板/经理异地 = 高；老板本人新设备 = 推送；员工 = 只进 Argus 动态。绝不抛。"""
    try:
        from poc_pharma.shared import argus
        from poc_pharma.shared.argus_checks import staff_name
        role = str(user.get("role") or "")
        who = staff_name(user.get("name") or user.get("account"))
        where = f"{client.get('label') or '未知设备'} · {loc.get('text') or '未知'} · {_fmt_local(time.time())}"
        uid = int(user.get("user_id") or 0)
        if new_country:
            mgr = role in ("boss", "manager")
            extra = "，而且是一台新设备" if new_device else ""
            f = argus.Finding("acct.login", f"acct.login:{uid}:cc:{str(loc.get('country') or '')[:2]}",
                              "high" if mgr else "info",
                              "管理账号在新的国家或地区登录" if mgr else "员工账号在新的国家或地区登录",
                              f"{who}的账号第一次在这个国家或地区登录{extra}：{where}。如果不是本人，"
                              "可以让我把他踢下线或移除这台设备。", ttl=7 * 86400)
        elif role == "boss":
            f = argus.Finding("acct.login", f"acct.login:{uid}:{dh[:12]}", "medium", "老板账号在新设备上登录",
                              f"你的账号刚刚在新设备上登录：{where}。如果不是你本人，请立即在「个人资料 › 设备与会话」"
                              "里退出该会话并修改密码。", ttl=7 * 86400)
        else:
            f = argus.Finding("acct.login", f"acct.login:{uid}:{dh[:12]}", "info", "员工账号在新设备上登录",
                              f"{who}的账号在新设备上登录：{where}。", ttl=7 * 86400)
        argus.signal_nowait(user.get("enterprise_id"), f)
    except Exception:  # noqa: BLE001
        pass


async def forget_user(uid: int) -> None:
    """删除账户：全部会话作废 + 设备登记/确认请求/安全提示清掉。"""
    try:
        await revoke_all(uid)
    except Exception:  # noqa: BLE001
        pass
    try:
        r = await _redis()
        for cid in await r.smembers(f"qk_lchal_u:{uid}") or set():
            await r.delete(f"qk_lchal:{cid}")
        await r.delete(f"qk_lchal_u:{uid}", f"qk_unotice:{uid}", f"qk_unotice_read:{uid}")
    except Exception:  # noqa: BLE001
        pass
