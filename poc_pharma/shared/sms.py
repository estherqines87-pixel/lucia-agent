"""短信渠道·发送底层：通知短信 / 营销短信。

第一家适配器：**阿里云短信（Dysmsapi SendSms·RPC 签名 HMAC-SHA1）**。国内短信只能按「已备案的签名 + 已审核的模板」发——
所以这里**只按模板发**（模板编号 + 参数），绝不发自由文本；签名和模板要客户先在阿里云短信控制台申请并审核通过（写进交
接「需要 办」）。

营销短信额外规矩（工信部《通信短信息服务管理规定》+ 运营商口径）：
  - 模板里必须带退订方式（阿里云营销模板本身要求「拒收请回复R」之类）——这里再核一次模板样例里有退订字样，没有不让当营销模板用；
  - 退订名单（表 sms_optout·迁移 0040·只存手机号指纹）里的号码营销短信一律跳过（通知短信不受影响：发货 / 验证类属于服务通知）；
  - 只在本地时间 08:00–21:00 发（夜间不发营销）。
上行退订：阿里云「上行消息」HTTP 推送到 `/sms/uplink?token=…`（阿里云这条推送不带签名，靠只有本机知道的令牌 `SMS_UPLINK_TOKEN`），
回复 R / T / TD / 退订 / STOP 的号码自动进退订名单。

纪律：手机号**不进日志**（只记条数与模板编号）；每个号码每天最多 `SMS_PER_PHONE_DAY`（默认 5）条、每企业每天最多 `SMS_DAILY_CAP`（默认 1000）条；
凭证（AccessKey）只从环境变量读——没配齐就是「未开通」，绝不调外部。
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Any
from urllib.parse import quote

ENDPOINT = "https://dysmsapi.aliyuncs.com/"
REQUIRED = ("ALIYUN_SMS_ACCESS_KEY_ID", "ALIYUN_SMS_ACCESS_KEY_SECRET", "SMS_SIGN_NAME")
_PHONE = re.compile(r"^(?:\+?86)?(1[3-9]\d{9})$")
_UNSUB_WORDS = ("拒收", "退订", "td", "t", "r", "n", "stop", "unsubscribe", "0000")
UNSUB_HINT = re.compile(r"(拒收|退订|回复\s*[RrTtNn]|回[RrTtNn]退|TD退)")
_daily: dict[str, int] = {}

DDL = """
CREATE TABLE IF NOT EXISTS sms_optout (
    phone_hash    VARCHAR(64) NOT NULL,
    enterprise_id INTEGER     NOT NULL DEFAULT 0,
    source        TEXT        NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, phone_hash)
);
"""
_DDL_DONE = False


def configured() -> bool:
    return all(os.getenv(k, "").strip() for k in REQUIRED)


def missing() -> list[str]:
    return [k for k in REQUIRED if not os.getenv(k, "").strip()]


def enabled() -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on("FF_SMS")
    except Exception:  # noqa: BLE001
        return True


def normalize_phone(p: str) -> str:
    m = _PHONE.match(re.sub(r"[\s-]", "", str(p or "")))
    return m.group(1) if m else ""


def _legacy_hash(phone: str) -> str:
    return hashlib.sha256(b"sms:" + phone.encode()).hexdigest()


def phone_hash(phone: str) -> str:
    """手机号指纹（带本机钥匙的 HMAC·没钥匙退 sha256）：退订名单只存它，库被拿走也反推不出号码（号码空间小，裸 sha256 可穷举）。"""
    key = b""
    try:
        from poc_pharma.shared import field_crypto
        key = field_crypto.subkey("sms-phone") or b""
    except Exception:  # noqa: BLE001
        key = b""
    if key:
        return hmac.new(key, phone.encode(), hashlib.sha256).hexdigest()
    return _legacy_hash(phone)


def phone_hashes(phone: str) -> list[str]:
    """比对退订名单用的全部指纹：当前算法 + 没钥匙时的旧算法（没配钥匙时退订的号码，补配钥匙后指纹变了、原来只按当前算法比 →
    给已退订的号码发营销短信）。新写入只存当前算法那一个。"""
    cur = phone_hash(phone)
    old = _legacy_hash(phone)
    return [cur] if cur == old else [cur, old]


def is_unsubscribe(text: str) -> bool:
    t = re.sub(r"\s+", "", str(text or "")).lower()
    return t in _UNSUB_WORDS or "退订" in t or "拒收" in t


def templates() -> list[dict[str, Any]]:
    """老板登记的模板：`SMS_TEMPLATES` = JSON 列表 [{code, kind: notify|marketing, name, params: [..], text: 模板样例}]。
    营销模板的样例里没有退订字样 → 不收（不能当营销模板用）。"""
    try:
        raw = json.loads(os.getenv("SMS_TEMPLATES", "") or "[]")
    except ValueError:
        return []
    out: list[dict[str, Any]] = []
    for t in raw if isinstance(raw, list) else []:
        if not isinstance(t, dict):
            continue
        code = str(t.get("code") or "").strip()
        kind = str(t.get("kind") or "notify").strip()
        if not re.fullmatch(r"SMS_\d{4,20}", code) or kind not in ("notify", "marketing"):
            continue
        text = str(t.get("text") or "")[:500]
        if kind == "marketing" and not UNSUB_HINT.search(text):
            continue
        params = [str(x) for x in (t.get("params") or []) if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,30}", str(x))][:10]
        out.append({"code": code, "kind": kind, "name": str(t.get("name") or code)[:40], "params": params, "text": text})
    return out[:50]


def render(tpl: dict[str, Any], params: dict[str, str]) -> str:
    """按模板样例把 ${参数} 填进去（只给确认卡与风控看·真正发出去的文字由运营商按审核过的模板生成）。"""
    text = str(tpl.get("text") or "")
    for k in tpl.get("params") or []:
        text = text.replace("${" + k + "}", str(params.get(k, "")))
    return f"【{os.getenv('SMS_SIGN_NAME', '').strip()}】{text}"


def marketing_hours_ok(now: _dt.datetime | None = None) -> bool:
    t = now or _dt.datetime.now()
    start = int(os.getenv("SMS_MARKETING_START", "8") or 8)
    end = int(os.getenv("SMS_MARKETING_END", "21") or 21)
    return start <= t.hour < end


def daily_ok(key: str, cap: int) -> bool:
    """进程内计数（缓存库不可用时的退路·重启清零）。"""
    k = f"{key}:{time.strftime('%Y%m%d')}"
    if len(_daily) > 20000:
        _daily.clear()
    if _daily.get(k, 0) >= cap:
        return False
    _daily[k] = _daily.get(k, 0) + 1
    return True


async def daily_take(key: str, cap: int) -> bool:
    """每天上限（每号 / 每企业）记进缓存库（原来只在进程内存，重启 / 多进程就清零）。先加一再比：超了就不发（这一次也算一次尝
    试·与原来同口径）。缓存库不可用 → 退回进程内计数。"""
    k = f"sms:day:{key}:{time.strftime('%Y%m%d')}"
    try:
        from poc_pharma.channels import base
        r = await base.redis()
        n = int(await r.incr(k))
        if n == 1:
            await r.expire(k, 2 * 86400)
        return n <= cap
    except Exception:  # noqa: BLE001
        return daily_ok(key, cap)


# ── 阿里云 RPC 签名 ───────────────────────────────────────────────────────────
def _pe(s: str) -> str:
    return quote(str(s), safe="~")


def signed_query(params: dict[str, str], secret: str) -> str:
    """阿里云 RPC 签名 v1：StringToSign = GET&%2F&percentEncode(按键排序的 query)；Signature = base64(HMAC-SHA1(secret + "&", …))。"""
    canon = "&".join(f"{_pe(k)}={_pe(v)}" for k, v in sorted(params.items()))
    to_sign = f"GET&{_pe('/')}&{_pe(canon)}"
    sig = base64.b64encode(hmac.new((secret + "&").encode(), to_sign.encode(), hashlib.sha1).digest()).decode()  # nosec B324 —— 阿里云短信 RPC 签名 v1 官方规定用 HMAC-SHA1（协议要求·非自选弱哈希）
    return f"Signature={_pe(sig)}&{canon}"


async def send_one(phone: str, template_code: str, params: dict[str, str]) -> tuple[bool, str]:
    """发一条。返回 (成功, 失败类别)：auth / template / limited / rejected / network / other。"""
    q = {"AccessKeyId": os.getenv("ALIYUN_SMS_ACCESS_KEY_ID", "").strip(), "Action": "SendSms", "Format": "JSON",
         "PhoneNumbers": phone, "RegionId": os.getenv("ALIYUN_SMS_REGION", "cn-hangzhou"),
         "SignName": os.getenv("SMS_SIGN_NAME", "").strip(), "SignatureMethod": "HMAC-SHA1",
         "SignatureNonce": secrets.token_hex(12), "SignatureVersion": "1.0", "TemplateCode": template_code,
         "TemplateParam": json.dumps(params, ensure_ascii=False, separators=(",", ":")),
         "Timestamp": _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "Version": "2017-05-25"}
    url = ENDPOINT + "?" + signed_query(q, os.getenv("ALIYUN_SMS_ACCESS_KEY_SECRET", "").strip())
    try:
        from poc_pharma.channels import base
        async with base.http_client(timeout=10.0) as c:
            r = await c.get(url)
            d = r.json() if r.content else {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名（URL 里有 AccessKeyId）
        print(f"[sms] 发送失败: {type(exc).__name__}")
        return False, "network"
    code = str((d or {}).get("Code") or "") if isinstance(d, dict) else ""
    if code == "OK":
        return True, ""
    if code.startswith(("InvalidAccessKeyId", "SignatureDoesNotMatch", "Forbidden")):
        return False, "auth"
    if "TEMPLATE" in code or "SIGNATURE" in code or "SIGN_NAME" in code:
        return False, "template"
    if "BUSINESS_LIMIT_CONTROL" in code or "DAY_LIMIT" in code:
        return False, "limited"
    if "MOBILE" in code or "BLACK" in code:
        return False, "rejected"
    return False, "other"


# ── 退订名单 ──────────────────────────────────────────────────────────────────
async def _conn() -> Any:
    from poc_pharma.db import db_client
    return db_client.get_connection()


async def _ensure(conn: Any) -> None:
    global _DDL_DONE
    if not _DDL_DONE:
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, DDL, label="短信退订")
        _DDL_DONE = True


async def optout_add(eid: int, phone: str, source: str) -> bool:
    p = normalize_phone(phone)
    if not p:
        return False
    async with await _conn() as conn:
        await _ensure(conn)
        await conn.execute("INSERT INTO sms_optout (phone_hash, enterprise_id, source) VALUES ($1, $2, $3) "
                           "ON CONFLICT (enterprise_id, phone_hash) DO NOTHING", phone_hash(p), int(eid or 0), source[:20])
    return True


async def optout_remove(eid: int, phone: str) -> bool:
    p = normalize_phone(phone)
    if not p:
        return False
    async with await _conn() as conn:
        await _ensure(conn)
        for h in phone_hashes(p):        # 新旧两种指纹都删（只删一种 = 移出名单后营销短信仍被跳过 / 或反过来）
            await conn.execute("DELETE FROM sms_optout WHERE enterprise_id=$1 AND phone_hash=$2", int(eid or 0), h)
    return True


async def optout_phones(eid: int, phones: list[str]) -> set[str]:
    """这批号码里在退订名单上的（新旧两种指纹任一命中就算）。返回号码本身（只在内存里用·不落库不进日志）。"""
    by_hash: dict[str, str] = {}
    for p in phones:
        for h in phone_hashes(p):
            by_hash[h] = p
    hit = await optout_hashes(eid, list(by_hash))
    return {by_hash[h] for h in hit if h in by_hash}


async def optout_hashes(eid: int, hashes: list[str]) -> set[str]:
    if not hashes:
        return set()
    async with await _conn() as conn:
        await _ensure(conn)
        rows = await conn.fetch("SELECT phone_hash FROM sms_optout WHERE enterprise_id=$1 AND phone_hash = ANY($2::text[])",
                                int(eid or 0), hashes)
    return {str(r["phone_hash"]) for r in rows}


async def optout_count(eid: int) -> int:
    async with await _conn() as conn:
        await _ensure(conn)
        return int(await conn.fetchval("SELECT count(*) FROM sms_optout WHERE enterprise_id=$1", int(eid or 0)) or 0)
