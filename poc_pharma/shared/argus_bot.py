"""Argus 的飞书机器人（第 7 个企业自建应用）。

和六位同事同一套接法：凭证 env `FEISHU_ARGUS_APP_ID/SECRET` 或配置助手存的 role=argus（`feishu_provision`）；
main 的多机器人分发器按 app_id 认出是它后，交给 `handle_message`——**不走**六位同事的分诊、审批口令、认领绑定、
自动记忆、对话历史、语义缓存。

只认老板：私聊里只认已绑定账号的在职老板（union_id 对得上·多租户只认中央自家企业的老板），其他人只回一句礼貌说明；
群里只在**老板本人** @ 它（按机器人自己的 open_id 比对·不比名字）时私信老板一句「请私聊我」，外部群一律不接。

（防冒充老板）：
  · 回复一律发到**认出的老板本人**（他私聊 Argus 时、且那条推送签过名时记下的 open_id；没有就用 union_id），绝不发到事件里的 chat_id；
  · 事件头 token 必须是 **Argus 自己的** Verification Token（`FEISHU_ARGUS_VERIFICATION_TOKEN` 或配置助手存的）——别的应用的 token 不能替它背书；
  · 「确认锁定 / 踢人」只在推送**签过名**（Argus 自己的 Encrypt Key 验签通过、解得开）时才认；没配 Encrypt Key 时飞书里只能发起，确认到网页里点；
  · 每分钟提问上限按人分桶（先认人再限速）；固定话术按老板说话的语言出中 / 英 / 马。
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any

APP_ID_ENV = "FEISHU_ARGUS_APP_ID"
APP_SECRET_ENV = "FEISHU_ARGUS_APP_SECRET"
VERIFY_TOKEN_ENV = "FEISHU_ARGUS_VERIFICATION_TOKEN"
ENCRYPT_KEY_ENV = "FEISHU_ARGUS_ENCRYPT_KEY"
ROLE = "argus"

REPLIES: dict[str, dict[str, str]] = {
    "not_boss": {
        "zh": "你好，我是 Argus，负责公司系统的安全与隐私值守，只为老板服务。工作上的事可以找 Nova 或其他同事。",
        "en": "Hi, I'm Argus. I look after the company's system security and privacy and work only for the owner. "
              "For everyday work, please ask Nova or another teammate.",
        "ms": "Hai, saya Argus. Saya menjaga keselamatan dan privasi sistem syarikat dan hanya berkhidmat untuk pemilik. "
              "Untuk kerja harian, sila tanya Nova atau rakan sekerja lain.",
    },
    "group": {
        "zh": "你在群里叫了我：安全值守的事请在这里私聊我（只对老板）。",
        "en": "You mentioned me in a group: for security matters, please message me here privately (owner only).",
        "ms": "Anda menyebut saya dalam kumpulan: untuk hal keselamatan, sila hantar mesej peribadi kepada saya di sini (pemilik sahaja).",
    },
    "bind": {
        "zh": "绑定账号请发给 Nova（或其他同事）。我这里只负责安全值守。",
        "en": "To link your account, please send the code to Nova (or another teammate). I only handle security here.",
        "ms": "Untuk memaut akaun, sila hantar kod kepada Nova (atau rakan sekerja lain). Saya hanya mengurus keselamatan di sini.",
    },
    "non_text": {
        "zh": "我只看文字。直接打字问我：系统现在安全吗、最近有没有异常、数据都去了哪里。",
        "en": "I only read text. Just type your question: are we secure, anything unusual lately, where has our data gone.",
        "ms": "Saya hanya membaca teks. Taip sahaja soalan anda: adakah kita selamat, ada apa-apa luar biasa, ke mana data kita pergi.",
    },
    "empty": {
        "zh": "想问什么？比如：系统现在安全吗、最近有没有异常登录、数据都去了哪里。",
        "en": "What would you like to know? For example: are we secure, any unusual logins lately, where has our data gone.",
        "ms": "Apa yang anda ingin tahu? Contohnya: adakah kita selamat, ada log masuk luar biasa, ke mana data kita pergi.",
    },
    "rate": {
        "zh": "问得太快了，稍等一分钟。",
        "en": "That's a lot of questions at once — please wait a minute.",
        "ms": "Terlalu banyak soalan sekaligus — sila tunggu seminit.",
    },
    "unsigned_confirm": {
        "zh": "飞书这边还没给我配加密推送，确认锁定 / 踢人只能在 Lucia 网页版或桌面端的「安全值守」页里点（会再验一次身份）。",
        "en": "Encrypted push isn't set up for me on Feishu yet, so lockdown and sign-out confirmations can only be made on "
              "the Security Watch page in Lucia (web or desktop), with one more identity check.",
        "ms": "Tolakan tersulit belum disediakan untuk saya di Feishu, jadi pengesahan kunci dan log keluar hanya boleh "
              "dibuat di halaman Pengawal Keselamatan dalam Lucia (web atau desktop), dengan satu lagi semakan identiti.",
    },
}
# 旧名（中文）——调用方 / 测试仍可直接用
NOT_BOSS_REPLY = REPLIES["not_boss"]["zh"]
GROUP_REPLY = REPLIES["group"]["zh"]
BIND_REPLY = REPLIES["bind"]["zh"]
NON_TEXT_REPLY = REPLIES["non_text"]["zh"]
EMPTY_REPLY = REPLIES["empty"]["zh"]
RATE_REPLY = REPLIES["rate"]["zh"]
_REPLY_LIMIT = 4000
_BOSS_OID_KEY = "argus:boss_oid:{uid}"     # 老板在 Argus 这个应用里的 open_id（只从签过名的私聊推送里记）
_BOSS_LANG_KEY = "argus:boss_lang:{uid}"   # 老板最近跟 Argus 说话用的语言（推送署名与固定话术按它出）
_BOT_OID_KEY = "argus:bot_open_id"         # 机器人自己的 open_id（判断群里是不是 @ 了它）
_EVT_KEY = "argus:evt:{mid}"               # 自己通道（签名推送）收的事件去重
_NOTE_KEY = "argus:note:{who}"             # 给非老板的礼貌说明：每人每小时最多一次
# 本条推送是否签过名（Argus 自己的 Encrypt Key 验签 + 解密通过）——问答里的「发起锁定 / 踢人」按它决定能不能在飞书里确认
_SIGNED: contextvars.ContextVar[bool] = contextvars.ContextVar("argus_feishu_signed", default=False)
_CONFIRM_LIKE = re.compile(r"^\s*(确认|confirm|sahkan)[^\n\d]{0,12}\d{6}\s*[。.!！]?\s*$", re.I)
_RATE_NOTE_KEY = "argus:rl_note:{who}:{minute}"   # 「问得太快了」每人每分钟最多回一次（之后静默丢弃）
_rate_note_mem: dict[str, int] = {}


def text_lang(text: str) -> str:
    """这条消息该用哪种语言回：确认口令按那个词（确认 / confirm / sahkan——「sahkan」本身判不出马来语）；其余按文字判。"""
    m = _CONFIRM_LIKE.match(text or "")
    if m:
        from poc_pharma.shared import lockdown
        return lockdown.confirm_word_lang(m.group(1))
    from poc_pharma.shared import reply_lang
    return reply_lang.lang_of(text)


def feishu_signed() -> bool:
    """当前这条飞书消息签过名吗（问答里决定「确认锁定 / 踢人」能不能在飞书里做）。不在飞书处理里 → False。"""
    return _SIGNED.get()


def say(kind: str, lang: str) -> str:
    from poc_pharma.shared import reply_lang
    return reply_lang.pick(REPLIES.get(kind, {}), lang)


def _ceq(a: Any, b: Any) -> bool:
    """常量时间比较（字节）；任一边不是字符串或含非 ASCII 也不抛——按不相等处理。"""
    try:
        return hmac.compare_digest(str(a or "").encode("utf-8"), str(b or "").encode("utf-8"))
    except Exception:  # noqa: BLE001
        return False


_STORED: dict[str, Any] = {"at": 0.0, "c": {}}
_STORED_TTL = 20.0


async def _stored() -> dict[str, str]:
    """配置助手存的 Argus 凭证（20 秒缓存：webhook 每条都会问一次，别每条都去读缓存库）。"""
    now = time.monotonic()
    if now - float(_STORED["at"]) < _STORED_TTL:
        return dict(_STORED["c"])
    c: dict[str, str] = {}
    try:
        from poc_pharma.shared import feishu_provision
        c = dict((await feishu_provision.load_all()).get(ROLE) or {})
    except Exception:  # noqa: BLE001
        c = {}
    _STORED.update(at=now, c=c)
    return dict(c)


def reset_cache() -> None:
    _STORED.update(at=0.0, c={})


async def credentials() -> tuple[str, str]:
    aid, sec = os.getenv(APP_ID_ENV, "").strip(), os.getenv(APP_SECRET_ENV, "").strip()
    if aid and sec:
        return aid, sec
    c = await _stored()
    return str(c.get("app_id") or "").strip(), str(c.get("app_secret") or "").strip()


async def verify_token() -> str:
    """Argus 自己的 Verification Token：env `FEISHU_ARGUS_VERIFICATION_TOKEN` 优先，其次配置助手存的。没有 → ""（一律不认它的事件）。"""
    v = os.getenv(VERIFY_TOKEN_ENV, "").strip()
    if v:
        return v
    return str((await _stored()).get("verify_token") or "").strip()


async def encrypt_key() -> str:
    """Argus 自己的 Encrypt Key：env `FEISHU_ARGUS_ENCRYPT_KEY` 优先，其次配置助手存的。没有 → ""（飞书里只能发起，不能确认）。"""
    v = os.getenv(ENCRYPT_KEY_ENV, "").strip()
    if v:
        return v
    return str((await _stored()).get("encrypt_key") or "").strip()


def _token_of(body: dict[str, Any]) -> str:
    hdr = body.get("header") if isinstance(body.get("header"), dict) else {}
    return str(body.get("token") or (hdr or {}).get("token") or "")


async def event_token_ok(body: dict[str, Any]) -> bool:
    """这条事件的 token 是 Argus **自己的** Verification Token 吗（别的应用的 token 不算）。没配 → False。"""
    want = await verify_token()
    if not want or not isinstance(body, dict):
        return False
    return _ceq(_token_of(body), want)


async def configured() -> bool:
    """Argus 机器人配了吗（中央多租户：只有中央自家企业有·托管企业没有飞书机器人）。"""
    aid, sec = await credentials()
    return aid.startswith("cli_") and bool(sec)


_client_box: dict[str, Any] = {}


async def _client() -> Any:
    aid, sec = await credentials()
    if not aid or not sec:
        return None
    key = f"{aid}|{hashlib.sha256(sec.encode()).hexdigest()[:12]}"
    fc = _client_box.get(key)
    if fc is None:
        from poc_pharma.feishu.client import FeishuClient
        fc = FeishuClient(app_id=aid, app_secret=sec, mock_mode=False)
        _client_box.clear()
        _client_box[key] = fc
    return fc


async def _redis() -> Any:
    from poc_pharma.shared import argus
    return await argus.redis()


# ── 认老板 ────────────────────────────────────────────────────────────────────
async def boss_user(union_id: str, open_id: str) -> dict[str, Any] | None:
    """发消息的人是不是在职老板（本系统账号表·不调通讯录）。多租户只认中央自家企业。认不出 → None。"""
    uni, oid = (union_id or "").strip(), (open_id or "").strip()
    if not uni and not oid:
        return None
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant
        multi = await tenant.is_multi_tenant()
        home = tenant.home_eid_sync() if multi else None
        if multi and home is None:
            return None
        q = ("SELECT user_id, account, name, role, enterprise_id, COALESCE(feishu_union_id,'') AS uni, "
             "COALESCE(feishu_open_id,'') AS oid FROM app_users WHERE role='boss' "
             "AND COALESCE(status,'active')='active'")
        args: list[Any] = []
        if multi:
            q += " AND enterprise_id=$1"
            args.append(int(home))   # type: ignore[arg-type]
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(q, *args)
    except Exception:  # noqa: BLE001 - 库抖动/列没补：认不出（不放行）
        return None
    for r in rows:
        if (uni and r["uni"] and _ceq(uni, r["uni"])) or (oid and r["oid"] and _ceq(oid, r["oid"])):
            return {"user_id": int(r["user_id"]), "account": r["account"], "name": r["name"] or "",
                    "role": "boss", "enterprise_id": r["enterprise_id"], "union_id": str(r["uni"] or "")}
    return None


async def remember_boss_open_id(uid: int, open_id: str) -> None:
    if not open_id.startswith("ou_"):
        return
    try:
        await (await _redis()).set(_BOSS_OID_KEY.format(uid=int(uid)), open_id, ex=400 * 86400)
    except Exception:  # noqa: BLE001
        pass


async def remember_lang(uid: int, lang: str) -> None:
    if lang not in ("zh", "en", "ms"):
        return
    try:
        await (await _redis()).set(_BOSS_LANG_KEY.format(uid=int(uid)), lang, ex=400 * 86400)
    except Exception:  # noqa: BLE001
        pass


async def boss_lang(uid: Any) -> str:
    """老板最近跟 Argus 说话的语言；没有记录 → zh。"""
    try:
        v = await (await _redis()).get(_BOSS_LANG_KEY.format(uid=int(uid)))
    except Exception:  # noqa: BLE001
        v = None
    v = str(v or "")
    return v if v in ("zh", "en", "ms") else "zh"


async def bot_open_id() -> str:
    """机器人自己的 open_id（GET /bot/v3/info·缓存 1 天）。拿不到 → 空串（群里就当没 @ 它）。"""
    try:
        r = await _redis()
        v = await r.get(_BOT_OID_KEY)
        if v:
            return str(v)
    except Exception:  # noqa: BLE001
        r = None
    fc = await _client()
    if fc is None:
        return ""
    try:
        res = await fc.call_api("GET", "/bot/v3/info", None)
        oid = str(((res or {}).get("bot") or {}).get("open_id") or "")
    except Exception:  # noqa: BLE001
        return ""
    if oid and r is not None:
        try:
            await r.set(_BOT_OID_KEY, oid, ex=86400)
        except Exception:  # noqa: BLE001
            pass
    return oid


def mentioned_ids(message: dict[str, Any]) -> list[str]:
    out = []
    for m in message.get("mentions") or []:
        if isinstance(m, dict):
            oid = str(((m.get("id") or {}) if isinstance(m.get("id"), dict) else {}).get("open_id") or "")
            if oid:
                out.append(oid)
    return out


def message_text(message: dict[str, Any]) -> str | None:
    """文字（text / 富文本）；其它类型 → None。去掉 @ 占位。"""
    import re
    mtype = str(message.get("message_type") or "")
    try:
        c = json.loads(message.get("content") or "{}")
    except Exception:  # noqa: BLE001
        c = {}
    if not isinstance(c, dict):
        c = {}
    if mtype == "text":
        txt = str(c.get("text") or "")
    elif mtype == "post":
        parts = [str(c.get("title") or "")]
        for line in c.get("content") or []:
            for seg in line if isinstance(line, list) else []:
                if isinstance(seg, dict) and seg.get("tag") == "text":
                    parts.append(str(seg.get("text") or ""))
        txt = " ".join(p for p in parts if p)
    else:
        return None
    return re.sub(r"@_user_\d+|@_all", "", txt).strip()


_rl_mem: dict[str, int] = {}


def _rate_limit() -> int:
    try:
        return max(1, int(os.getenv("ARGUS_RATE_PER_MIN", "10")))
    except ValueError:
        return 10


async def rate_ok(channel: str) -> bool:
    minute = int(time.time() // 60)
    key = f"argus:rl:{channel}:{minute}"
    try:
        r = await _redis()
        n = int(await r.incr(key))
        if n == 1:
            await r.expire(key, 120)
    except Exception:  # noqa: BLE001 - 缓存库挂了：进程内计数（绝不放开）
        for k in [k for k in _rl_mem if not k.endswith(f":{minute}")]:
            _rl_mem.pop(k, None)
        _rl_mem[key] = n = _rl_mem.get(key, 0) + 1
    return n <= _rate_limit()


async def rate_note_once(channel: str) -> bool:
    """超过每分钟上限后，「问得太快了」这句同一个人每分钟只回第一次；之后 → False（静默丢弃·防刷屏也防借它刷飞书配额）。"""
    minute = int(time.time() // 60)
    who = hashlib.sha256(str(channel or "").encode()).hexdigest()[:16]
    key = _RATE_NOTE_KEY.format(who=who, minute=minute)
    try:
        return bool(await (await _redis()).set(key, "1", nx=True, ex=120))
    except Exception:  # noqa: BLE001 - 缓存库挂了：进程内记
        for k in [k for k in _rate_note_mem if not k.endswith(f":{minute}")]:
            _rate_note_mem.pop(k, None)
        if key in _rate_note_mem:
            return False
        _rate_note_mem[key] = 1
        return True


# ── 发消息 ────────────────────────────────────────────────────────────────────
async def reply(chat_id: str, text: str) -> bool:
    fc = await _client()
    if fc is None or not chat_id or not text:
        return False
    try:
        from poc_pharma.feishu.group_post import _send_rich
        return await _send_rich(fc, chat_id, "chat_id", text[:_REPLY_LIMIT])
    except Exception:  # noqa: BLE001
        return False


async def _send_to_identity(uid: int, union_id: str, text: str) -> bool:
    """发给一位老板本人：先用签过名时记下的 Argus 侧 open_id，再用 union_id。绝不用事件里的 chat_id。"""
    fc = await _client()
    if fc is None or not text:
        return False
    from poc_pharma.feishu.group_post import _send_rich
    oid = ""
    try:
        oid = str(await (await _redis()).get(_BOSS_OID_KEY.format(uid=int(uid))) or "")
    except Exception:  # noqa: BLE001
        oid = ""
    try:
        if oid.startswith("ou_") and await _send_rich(fc, oid, "open_id", text[:_REPLY_LIMIT]):
            return True
        uni = str(union_id or "")
        return bool(uni) and await _send_rich(fc, uni, "union_id", text[:_REPLY_LIMIT])
    except Exception:  # noqa: BLE001
        return False


async def reply_to_boss(boss: dict[str, Any], text: str) -> bool:
    """回复认出的老板（问答回答、固定话术、确认结果都走这里）。"""
    try:
        uid = int(boss.get("user_id") or 0)
    except (TypeError, ValueError):
        return False
    return await _send_to_identity(uid, str(boss.get("union_id") or ""), text)


async def send_to_boss(eid: Any, text: str, *, sign: Any = None) -> int:
    """以 Argus 的身份私信本企业在职老板。返回送达人数。没配 / 认不出 → 0（调用方借别的机器人）。
    sign：可选的 (lang) → 署名前缀 函数——每位老板按他自己说话的语言署名（argus_notify 传进来）。"""
    fc = await _client()
    if fc is None or not text:
        return 0
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant
        multi = await tenant.is_multi_tenant()
        q = ("SELECT user_id, COALESCE(feishu_union_id,'') AS uni FROM app_users WHERE role='boss' "
             "AND COALESCE(status,'active')='active'")
        args: list[Any] = []
        if multi:
            if eid is None or not tenant.is_home(eid):
                return 0
            q += " AND enterprise_id=$1"
            args.append(int(eid))
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(q, *args)
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for row in rows:
        body = text
        if sign is not None:
            try:
                body = str(sign(await boss_lang(int(row["user_id"])))) + text
            except Exception:  # noqa: BLE001
                body = text
        if await _send_to_identity(int(row["user_id"]), str(row["uni"] or ""), body):
            n += 1
    return n


# ── 收消息 ──────────────────────────────────────────────────────────────────
_SIG_MAX_SKEW = int(os.getenv("WEBHOOK_SIG_MAX_SKEW", "300"))
_seen_mem: list[str] = []


def _ts_fresh(ts: str) -> bool:
    v = str(ts or "").strip()
    if not v.isdigit():
        return False
    n = int(v)
    if n > 10_000_000_000:
        n //= 1000
    return abs(int(time.time()) - n) <= _SIG_MAX_SKEW


def _resp(payload: dict[str, Any], status: int = 200) -> Any:
    from fastapi.responses import JSONResponse
    return JSONResponse(payload, status_code=status)


async def intercept_webhook(raw: bytes, headers: Any, body: Any, background_tasks: Any) -> Any:
    """main /webhook 的第一道（在六位同事的验签之前）：用 **Argus 自己的** Encrypt Key 签名且解得开、
    事件头 app_id 是它、token 是它自己的 → 在这里处理完返回响应（这类推送算「签过名」，锁定 / 踢人的确认才认）；
    不是它的 → None（原路逐字节照旧·明文体也交给原路，按未签名处理）。绝不抛。"""
    try:
        if not isinstance(body, dict) or "encrypt" not in body:
            return None
        key = await encrypt_key()
        aid = (await credentials())[0]
        if not key or not aid:
            return None
        from poc_pharma.feishu import encryption
        sig = str(headers.get("X-Lark-Signature", "") or "")
        ts = str(headers.get("X-Lark-Request-Timestamp", "") or "")
        nonce = str(headers.get("X-Lark-Request-Nonce", "") or "")
        signed = bool(sig and ts and nonce)
        if signed and not encryption.signature_ok(ts, nonce, raw, sig, key):
            return None                                  # 不是用 Argus 的 Encrypt Key 签的 → 不是它的
        try:
            from lark_oapi.core.utils.decryptor import AESCipher
            inner = json.loads(AESCipher(key).decrypt_str(str(body.get("encrypt") or "")))
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(inner, dict):
            return None
        if inner.get("type") == "url_verification":
            if await event_token_ok(inner):
                return _resp({"challenge": str(inner.get("challenge", ""))})
            return None
        hdr = inner.get("header")
        if not isinstance(hdr, dict) or not isinstance(inner.get("event"), dict):
            return None
        if not _ceq(hdr.get("app_id"), aid):
            return None                                  # 共用了密钥的别家应用 → 原路自己再验
        if not await event_token_ok(inner):
            return _resp({"code": 1, "msg": "invalid verification token"}, 401)
        if not signed:
            return _resp({"code": 1, "msg": "signature required"}, 401)
        if not _ts_fresh(ts):
            return _resp({"code": 1, "msg": "stale timestamp"}, 401)
        if hdr.get("event_type") == "im.message.receive_v1":
            background_tasks.add_task(handle_event, inner, signed=True)
        return _resp({"code": 0, "msg": "argus"})
    except Exception as exc:  # noqa: BLE001 - 拦截出错 = 不是它的事件（交给原路·绝不打成 500）
        print(f"[argus] 飞书拦截出错(按不是它的事件处理): {type(exc).__name__}")
        return None


async def _first_time(mid: str) -> bool:
    if not mid:
        return True
    try:
        return bool(await (await _redis()).set(_EVT_KEY.format(mid=mid), "1", nx=True, ex=86400))
    except Exception:  # noqa: BLE001 - 缓存库挂了 → 进程内去重
        if mid in _seen_mem:
            return False
        _seen_mem.append(mid)
        del _seen_mem[:-2000]
        return True


def _is_external(body: dict[str, Any]) -> bool:
    hdr_tk = str((body.get("header") or {}).get("tenant_key") or "").strip()
    snd_tk = str(((body.get("event") or {}).get("sender") or {}).get("tenant_key") or "").strip()
    return bool(hdr_tk and snd_tk and hdr_tk != snd_tk)


async def handle_event(body: dict[str, Any], *, signed: bool) -> None:
    """自己通道（签名推送）收到的一条消息：先做原路在 main 里做的那几道（机器人发的不接 / 外部租户不接 / 去重）。绝不抛。"""
    try:
        def _d(v: Any) -> dict[str, Any]:
            return v if isinstance(v, dict) else {}
        ev = _d(body.get("event"))
        msg = _d(ev.get("message"))
        sender = _d(ev.get("sender"))
        if str(sender.get("sender_type") or "") != "user" or _is_external(body):
            return
        if not await _first_time(str(msg.get("message_id") or "")):
            return
        sid = _d(sender.get("sender_id"))
        await handle_message(body, msg, raw_open_id=str(sid.get("open_id") or ""),
                             union_id=str(sid.get("union_id") or ""), signed=signed)
    except Exception as exc:  # noqa: BLE001
        print(f"[argus] 飞书事件处理失败(忽略): {type(exc).__name__}")


async def _note_once(who: str) -> bool:
    """给非老板的礼貌说明：同一个人每小时最多一次（防有人借它刷屏）。"""
    h = hashlib.sha256(str(who or "anon").encode()).hexdigest()[:16]
    try:
        return bool(await (await _redis()).set(_NOTE_KEY.format(who=h), "1", nx=True, ex=3600))
    except Exception:  # noqa: BLE001
        return False


async def handle_message(body: dict[str, Any], message: dict[str, Any], *, raw_open_id: str,
                         union_id: str, signed: bool = False) -> None:
    """后台处理一条发给 Argus 机器人的消息。绝不抛。
    signed=这条推送用 Argus 自己的 Encrypt Key 验过签、解得开（main 原路进来的一律 False）。"""
    try:
        chat_id = str(message.get("chat_id") or "")
        chat_type = str(message.get("chat_type") or "")
        boss = await boss_user(union_id, raw_open_id)
        text = message_text(message)
        lang = text_lang(text) if text else (await boss_lang(boss["user_id"]) if boss else "zh")
        if chat_type == "group":
            # 只在老板本人 @ 它（按机器人自己的 open_id）时私信他一句；外部群由 main 先挡掉；群里不出声
            if boss is None:
                return
            me = await bot_open_id()
            if not me or not any(_ceq(me, x) for x in mentioned_ids(message)):
                return
            if await rate_ok(f"feishu:u{int(boss['user_id'])}"):
                await reply_to_boss(boss, say("group", lang))
            return
        if chat_type != "p2p":
            return
        if boss is None:
            # 不是老板：一句礼貌说明（不含任何数据·每人每小时最多一次）
            if await _note_once(raw_open_id or union_id):
                await reply(chat_id, say("bind" if text and text.strip().startswith("绑定") else "not_boss", lang))
            return
        uid = int(boss["user_id"])
        if signed:
            await remember_boss_open_id(uid, raw_open_id)   # 只有签过名的推送才记「老板在 Argus 侧的 open_id」
        if text:
            await remember_lang(uid, lang)
        if not await rate_ok(f"feishu:u{uid}"):
            if await rate_note_once(f"feishu:u{uid}"):     # 这句提示每人每分钟最多一次，之后静默丢弃
                await reply_to_boss(boss, say("rate", lang))
            return
        if text is None:
            await reply_to_boss(boss, say("non_text", lang))
            return
        if not text:
            await reply_to_boss(boss, say("empty", lang))
            return
        # 紧急锁定 / 定点下线的确认：只认签过名的推送（没签名的一律请他到网页里确认）
        if signed:
            try:
                from poc_pharma.shared import lockdown
                done = await lockdown.feishu_confirm(boss, text)   # 回话语言按口令里那个词（确认 / confirm / sahkan）
                if done:
                    await reply_to_boss(boss, done)
                    return
            except Exception:  # noqa: BLE001 - 锁定模块不在 / 出错：照常问答
                pass
        elif _CONFIRM_LIKE.match(text):
            await reply_to_boss(boss, say("unsigned_confirm", lang))
            return
        from poc_pharma.agents.argus import agent as argus_agent
        tok = _SIGNED.set(bool(signed))
        try:
            res = await argus_agent.ask(text, user=boss, channel="feishu")
        finally:
            _SIGNED.reset(tok)
        await reply_to_boss(boss, str(res.get("answer") or ""))
    except Exception as exc:  # noqa: BLE001
        print(f"[argus] 飞书消息处理失败(忽略): {type(exc).__name__}")


__all__ = ["APP_ID_ENV", "APP_SECRET_ENV", "ENCRYPT_KEY_ENV", "REPLIES", "ROLE", "VERIFY_TOKEN_ENV", "boss_lang",
           "boss_user", "configured", "credentials", "encrypt_key", "event_token_ok", "feishu_signed", "handle_event",
           "handle_message", "intercept_webhook", "rate_note_once", "reply_to_boss", "say", "send_to_boss", "text_lang",
           "verify_token"]
