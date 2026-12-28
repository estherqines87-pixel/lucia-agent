"""紧急锁定 + 定点下线（Argus）。

紧急锁定（企业级开关·缓存库 `lockdown{sfx}` + 数据库 `argus_lockdown` 两份·进程内 3 秒缓存）：上锁 → 停对外客服（网页
  客服 / Ann 对外面 / 海外公开通道）、作废除老板（与厂商账号）以外所有人的会话、暂停自动对外发送（内容中心自动发布 /
  定时群里冒泡 / 长期目标续跑）、暂停数据导出；锁定期间员工在飞书 / 企微 / 海外员工通道找 AI 同事统一回「系统已临时锁
  定，请联系老板」（按对方说话的语言出中 / 英 / 马）。**老板账号也一并收紧**（防老板账号被盗）：除了确认锁定的那位老板
  正在用的这台设备，所有老板会话（含其他老板）一律退出；飞书里确认的（没有网页设备）→ 所有老板的网页 / 桌面登录都退出，
  老板重新登录即可（锁定不挡老板登录）。各入口统一查 `is_locked(eid)` / `is_locked_sync(eid)`。上锁：Dashboard 确认卡
  + 再验身（sys_actions_api 的 argus_lock）；飞书只认老板本人私聊、点一次性确认链接或回确认码。解锁更严：只能在
  Dashboard（确认卡 + 再验身）；飞书里一律不能解；Argus 问答也提不出解锁卡（只能页面按钮）。状态存两份（缓存库被清 /
  被改不能悄悄解锁）：
  · 缓存库键在 → 以它为准；键里 JSON 坏了 → 按锁着处理；
  · 键不在 → 看数据库那份（30 秒缓存）：数据库说锁着 → 按锁着处理，巡查项 `lock.integrity` 发高危告警并自动重新上锁；
  · 缓存库连不上 → 沿用本进程上次读到的状态，没有就看数据库那份；都拿不到才按没锁（没有任何锁定记录可依）。
  · 解锁先改数据库那份，改不成就不解（不留「一半解了」）。定点下线：只处理那一个人（他所有设备上退出登录）或那一台设备
（移出受信任 + 退出这台设备上的会话）；其他老板的账号和设备也能处理（老板账号被盗时用·要再验身），但**不能对自己**（不
能踢自己、不能移除自己正在用的这台）。并经所有已接入渠道告诉老板。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Any

from poc_pharma.shared import argus as _argus

LOCKED_STAFF_REPLIES: dict[str, str] = {
    "zh": "系统已临时锁定，请联系老板。",
    "en": "The system is temporarily locked. Please contact the owner.",
    "ms": "Sistem dikunci buat sementara. Sila hubungi pemilik.",
}
LOCKED_STAFF_REPLY = LOCKED_STAFF_REPLIES["zh"]
SESSION_LOCKED = "系统已临时锁定，请联系老板。"
EXPORT_PAUSED = "系统处于紧急锁定状态，数据导出已暂停；老板在「安全值守」页解锁后即可导出。"
PUBLISH_PAUSED = "系统处于紧急锁定状态，对外发布已暂停；解锁后会自动继续。"
PUBLIC_PAUSED: dict[str, str] = {
    "zh": "客服暂时休息中，请稍后再来；需要的话请留下联系方式，我们会尽快联系您。",
    "en": "Our customer service is taking a short break. Please come back later, or leave your contact details "
          "and we will get back to you soon.",
    "ms": "Khidmat pelanggan kami sedang berehat sebentar. Sila kembali kemudian, atau tinggalkan maklumat "
          "hubungan anda dan kami akan menghubungi anda secepat mungkin.",
}
UNLOCK_ONLY_DASHBOARD = "解锁只能在 Lucia 网页版或桌面端的「安全值守」页里操作（还要再验证一次身份），飞书里不能解锁。"
FEISHU_ONLY_LOCK_KICK = "这个操作不能在飞书里做，请到 Lucia 网页版或桌面端的「安全值守」页操作。"
# 锁定时暂停导出的接口（与确认卡文案、测试同一份·安全值守的体检报告与数据去向表不在内）
EXPORT_GATED = ("/api/dashboard/export-all", "/api/dashboard/me/export", "/api/dashboard/prices/changes.csv",
                "/api/dashboard/orders/recent", "/api/dashboard/prices/pricelist", "/api/dashboard/kb/research-export")
CONFIRM_TTL = 600
_CACHE_SEC = 3.0
_DURABLE_SEC = 30.0
_MAX_CODE_TRIES = 5
# 飞书私聊里的确认口令：中文「确认 123456」/ 英文「confirm 123456」/ 马来文「sahkan 123456」（大小写不敏感·后接 6 位码）。
# 与 argus_bot._CONFIRM_LIKE 认同一组词（原来只认中文，英马老板回 confirm / sahkan 会被当成普通提问）
_CONFIRM_RE = re.compile(
    r"^\s*(?P<kw>确认\s*(?:锁定|下线|移除)?|confirm|sahkan)\s*[:：]?\s*(?P<code>\d{6})\s*[。.!！]?\s*$", re.I)
CONFIRM_WORD_LANG: dict[str, str] = {"确认": "zh", "confirm": "en", "sahkan": "ms"}


def confirm_word_lang(word: str) -> str:
    """确认口令里的那个词 → 语言（「确认锁定」也算中文）。认不出 → zh。"""
    w = str(word or "").strip().lower()
    for k, lang in CONFIRM_WORD_LANG.items():
        if w.startswith(k):
            return lang
    return "zh"


_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_durable_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}


# 飞书里跟老板说的固定话术（发起确认 / 回确认码 / 执行结果·按老板说话的语言出中 / 英 / 马·原来只有中文）
_FS: dict[str, dict[str, str]] = {
    "unlock_only": {
        "zh": UNLOCK_ONLY_DASHBOARD,
        "en": "Unlocking can only be done on the Security Watch page in Lucia (web or desktop), with one more "
              "identity check. It can't be done in Feishu.",
        "ms": "Kunci hanya boleh dibuka di halaman Pengawal Keselamatan dalam Lucia (web atau desktop), dengan satu "
              "lagi semakan identiti. Ia tidak boleh dibuat di Feishu.",
    },
    "lock_kick_only": {
        "zh": FEISHU_ONLY_LOCK_KICK,
        "en": "This can't be done in Feishu. Please use the Security Watch page in Lucia (web or desktop).",
        "ms": "Ini tidak boleh dibuat di Feishu. Sila gunakan halaman Pengawal Keselamatan dalam Lucia (web atau desktop).",
    },
    "boss_only": {"zh": "只有老板能做这个操作。", "en": "Only the owner can do this.",
                  "ms": "Hanya pemilik boleh melakukan ini."},
    "propose_head": {"zh": "【请确认】要{what}吗？", "en": "[Please confirm] Do you want to {what}?",
                     "ms": "[Sila sahkan] Adakah anda mahu {what}?"},
    "propose_link": {
        "zh": "点这个链接确认（10 分钟内有效，只能用一次）：{link}\n也可以直接回复「确认 {code}」。",
        "en": "Open this link to confirm (valid for 10 minutes, one use only): {link}\nOr just reply \"confirm {code}\".",
        "ms": "Buka pautan ini untuk mengesahkan (sah selama 10 minit, sekali guna sahaja): {link}\n"
              "Atau balas sahaja \"sahkan {code}\".",
    },
    "propose_code": {"zh": "请在 10 分钟内回复「确认 {code}」。", "en": "Please reply \"confirm {code}\" within 10 minutes.",
                     "ms": "Sila balas \"sahkan {code}\" dalam masa 10 minit."},
    "propose_tail": {"zh": "不是你本人发起的请忽略这条消息，10 分钟后自动作废。",
                     "en": "If you didn't request this, ignore this message. It expires in 10 minutes.",
                     "ms": "Jika bukan anda yang meminta, abaikan mesej ini. Ia tamat tempoh dalam 10 minit."},
    "confirm_boss_only": {"zh": "只有老板能确认这个操作。", "en": "Only the owner can confirm this.",
                          "ms": "Hanya pemilik boleh mengesahkan ini."},
    "no_pending": {"zh": "没有待确认的操作（可能已过期），请重新说一次要做什么。",
                   "en": "There's nothing waiting for confirmation (it may have expired). Please tell me again what you want to do.",
                   "ms": "Tiada apa-apa yang menunggu pengesahan (mungkin sudah tamat tempoh). Sila beritahu saya sekali "
                         "lagi apa yang anda mahu lakukan."},
    "not_initiator": {"zh": "只有发起的人能确认这个操作。", "en": "Only the person who requested this can confirm it.",
                      "ms": "Hanya orang yang memintanya boleh mengesahkannya."},
    "too_many": {"zh": "确认码错了太多次，这次操作已作废，请重新发起。",
                 "en": "The confirmation code was wrong too many times, so this request has been cancelled. Please start again.",
                 "ms": "Kod pengesahan salah terlalu banyak kali, jadi permintaan ini telah dibatalkan. Sila mulakan semula."},
    "wrong_code": {"zh": "确认码不对，请核对后再回复。", "en": "That confirmation code isn't right. Please check it and reply again.",
                   "ms": "Kod pengesahan itu tidak betul. Sila semak dan balas semula."},
    "already": {"zh": "这个操作已经确认过了。", "en": "This has already been confirmed.", "ms": "Ini sudah disahkan."},
    "lock_done": {
        "zh": "已紧急锁定。员工已全部退出登录（{n} 个会话），老板账号在网页和桌面上的登录也已退出"
              "（{nb} 个·请重新登录），对外客服、自动发布与数据导出已暂停。解锁请到「安全值守」页操作。",
        "en": "The system is now locked down. All staff have been signed out ({n} sessions), and owner accounts have been "
              "signed out on web and desktop too ({nb}, please sign in again). Customer service, auto-publishing and "
              "data export are paused. To unlock, use the Security Watch page.",
        "ms": "Sistem kini dikunci. Semua pekerja telah dilog keluar ({n} sesi), dan akaun pemilik juga telah dilog "
              "keluar di web dan desktop ({nb}, sila log masuk semula). Khidmat pelanggan, penerbitan automatik dan "
              "eksport data dihentikan sementara. Untuk membuka kunci, gunakan halaman Pengawal Keselamatan.",
    },
    "kick_person": {
        "zh": "已让{name}在所有设备上退出登录（{n} 个会话）。如果是密码泄露，请让他尽快改密码。",
        "en": "{name} has been signed out on all devices ({n} sessions). If the password may have leaked, "
              "ask them to change it soon.",
        "ms": "{name} telah dilog keluar pada semua peranti ({n} sesi). Jika kata laluan mungkin terdedah, "
              "minta mereka menukarnya segera.",
    },
    "kick_device": {
        "zh": "已移除{name}的设备「{label}」：这台设备上的登录已退出（{n} 个会话）{trusted}。建议尽快修改密码。",
        "en": "Removed {name}'s device \"{label}\": it has been signed out ({n} sessions){trusted}. "
              "We suggest changing the password soon.",
        "ms": "Peranti \"{label}\" milik {name} telah dibuang: ia telah dilog keluar ({n} sesi){trusted}. "
              "Disarankan menukar kata laluan segera.",
    },
    "kick_device_trusted": {"zh": "，并已移出受信任设备", "en": ", and removed from trusted devices",
                            "ms": ", dan dibuang daripada peranti dipercayai"},
    # 认不出的失败原因（英 / 马）——宁可说「没执行」也不把中文原因硬塞给英马老板，更不能说成「已执行」
    "not_done": {"zh": "没有执行。", "en": "This was not done. Please try again on the Security Watch page in Lucia.",
                 "ms": "Ini tidak dilaksanakan. Sila cuba lagi di halaman Pengawal Keselamatan dalam Lucia."},
}
# 执行 / 发起失败时的原因（中文原句 → 英 / 马）：find_target / lock / kick / _perform 里会回到飞书或确认页的那几句
_ERR_I18N: dict[str, dict[str, str]] = {
    "没找到这位员工。": {"en": "Couldn't find this employee.", "ms": "Pekerja ini tidak ditemui."},
    "没找到这位员工（只能处理本企业的账号）。": {
        "en": "Couldn't find this employee (only accounts in your company can be handled).",
        "ms": "Pekerja ini tidak ditemui (hanya akaun dalam syarikat anda boleh diuruskan)."},
    "服务方账号不能在这里处理。": {"en": "The service provider's account can't be handled here.",
                         "ms": "Akaun pembekal perkhidmatan tidak boleh diuruskan di sini."},
    "不能把自己踢下线；如果是手机丢了，请选择移除那一台设备。": {
        "en": "You can't sign yourself out here. If you lost your phone, choose to remove that device instead.",
        "ms": "Anda tidak boleh log keluar diri sendiri di sini. Jika telefon anda hilang, pilih untuk membuang peranti itu."},
    "要处理哪个人或哪一台设备？": {"en": "Which person or device should be handled?",
                        "ms": "Orang atau peranti yang mana perlu diuruskan?"},
    "没找到这台设备（只能处理本企业账号的设备）。": {
        "en": "Couldn't find this device (only devices of accounts in your company can be handled).",
        "ms": "Peranti ini tidak ditemui (hanya peranti akaun dalam syarikat anda boleh diuruskan)."},
    "服务方账号的设备不能在这里处理。": {"en": "Devices of the service provider's account can't be handled here.",
                            "ms": "Peranti akaun pembekal perkhidmatan tidak boleh diuruskan di sini."},
    "这是你正在使用的这台设备，不能在这里移除自己。": {
        "en": "This is the device you're using right now, so it can't be removed here.",
        "ms": "Ini peranti yang sedang anda gunakan, jadi ia tidak boleh dibuang di sini."},
    "只有老板能锁定系统。": {"en": "Only the owner can lock the system.", "ms": "Hanya pemilik boleh mengunci sistem."},
    "认不出所属企业，没有锁定。": {"en": "Couldn't tell which company this is, so nothing was locked.",
                        "ms": "Syarikat tidak dapat dikenal pasti, jadi sistem tidak dikunci."},
    "只有老板能让别人下线。": {"en": "Only the owner can sign others out.", "ms": "Hanya pemilik boleh log keluar orang lain."},
    "没有锁定。": {"en": "The system was not locked.", "ms": "Sistem tidak dikunci."},
    "没有执行。": {"en": "Nothing was done.", "ms": "Tiada apa yang dilakukan."},
    "这个操作不能执行。": {"en": "This action can't be carried out.", "ms": "Tindakan ini tidak boleh dilaksanakan."},
}


def _lang3(lang: Any) -> str:
    v = str(lang or "zh")
    return v if v in ("zh", "en", "ms") else "zh"


def fs_text(key: str, lang: str = "zh", **kw: Any) -> str:
    """飞书 / 确认页固定话术（缺该语种 → 中文）。"""
    texts = _FS.get(key) or {}
    s = texts.get(_lang3(lang)) or texts.get("zh") or ""
    return s.format(**kw) if kw else s


def err_text(msg: str, lang: str = "zh") -> str:
    """失败原因按语言出：中文原样；英 / 马查表，查不到 → 一句「没有执行」（绝不说成已执行）。"""
    lang = _lang3(lang)
    if lang == "zh":
        return str(msg or "") or fs_text("not_done", "zh")
    hit = _ERR_I18N.get(str(msg or ""))
    return (hit or {}).get(lang) or fs_text("not_done", lang)


async def _boss_lang(boss: dict[str, Any]) -> str:
    """老板最近跟 Argus 说话用的语言（argus_bot 记的）；读不到 → zh。"""
    try:
        from poc_pharma.shared import argus_bot
        return _lang3(await argus_bot.boss_lang(boss.get("user_id")))
    except Exception:  # noqa: BLE001
        return "zh"


def locked_staff_reply(lang: str = "zh") -> str:
    """员工入口的锁定话术（按对方语言·认不出 → 中文）。"""
    return LOCKED_STAFF_REPLIES.get(str(lang or "zh"), LOCKED_STAFF_REPLIES["zh"])


def locked_staff_reply_for(text: str) -> str:
    """按对方这条消息的语言回锁定话术（飞书 / 企微 / 海外员工通道共用）。"""
    try:
        from poc_pharma.shared.reply_lang import lang_of
        return locked_staff_reply(lang_of(text or "") if str(text or "").strip() else "zh")
    except Exception:  # noqa: BLE001
        return LOCKED_STAFF_REPLY


def _ceq(a: Any, b: Any) -> bool:
    try:
        return hmac.compare_digest(str(a or "").encode("utf-8"), str(b or "").encode("utf-8"))
    except Exception:  # noqa: BLE001
        return False


def _h(s: str) -> str:
    return hashlib.sha256(str(s or "").encode("utf-8")).hexdigest()


async def _redis() -> Any:
    return await _argus.redis()


def _sfx_sync(eid: Any) -> str | None:
    from poc_pharma.shared import tenant
    if not tenant.is_multi_tenant_sync():
        return ""
    try:
        return f":{int(eid)}" if eid is not None and int(eid) > 0 else None
    except (TypeError, ValueError):
        return None


def _key(sfx: str) -> str:
    return f"lockdown{sfx}"


def _ekey(sfx: str) -> str:
    return sfx.lstrip(":") or "local"


def _off() -> dict[str, Any]:
    return {"on": False, "since": None, "by_uid": None, "by_name": "", "channel": "", "reason": ""}


# ── 数据库那一份────────────────────────────────────────────────────
_DDL = ("CREATE TABLE IF NOT EXISTS argus_lockdown (ekey TEXT PRIMARY KEY, locked BOOLEAN NOT NULL DEFAULT FALSE, "
        "since DOUBLE PRECISION, by_uid INTEGER, channel TEXT NOT NULL DEFAULT '', "
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())")
_DDL_DONE = {"v": False}


async def _durable_read(sfx: str) -> dict[str, Any] | None:
    """数据库那份：有行 → {locked, since, by_uid, channel}；没行 → None。连不上 → 抛（调用方决定）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        if not _DDL_DONE["v"]:
            await conn.execute(_DDL)
            _DDL_DONE["v"] = True
        row = await conn.fetchrow("SELECT locked, since, by_uid, channel FROM argus_lockdown WHERE ekey=$1", _ekey(sfx))
    if not row:
        return None
    return {"locked": bool(row["locked"]), "since": row["since"], "by_uid": row["by_uid"],
            "channel": str(row["channel"] or "")}


async def _durable(sfx: str, *, fresh: bool = False) -> dict[str, Any] | None:
    """带 30 秒缓存的读；读不到 → 上次读到的（没有 → None）。绝不抛。"""
    now = time.monotonic()
    hit = _durable_cache.get(sfx)
    if not fresh and hit is not None and now - hit[0] < _DURABLE_SEC:
        return hit[1]
    try:
        d = await asyncio.wait_for(_durable_read(sfx), timeout=3.0)
    except Exception:  # noqa: BLE001
        return hit[1] if hit is not None else None
    _durable_cache[sfx] = (now, d)
    return d


async def _durable_write(sfx: str, st: dict[str, Any]) -> bool:
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            if not _DDL_DONE["v"]:
                await conn.execute(_DDL)
                _DDL_DONE["v"] = True
            await conn.execute(
                "INSERT INTO argus_lockdown(ekey, locked, since, by_uid, channel, updated_at) "
                "VALUES($1,$2,$3,$4,$5,now()) ON CONFLICT (ekey) DO UPDATE SET locked=EXCLUDED.locked, "
                "since=EXCLUDED.since, by_uid=EXCLUDED.by_uid, channel=EXCLUDED.channel, updated_at=now()",
                _ekey(sfx), bool(st.get("on")), st.get("since"),
                int(st["by_uid"]) if st.get("by_uid") is not None else None, str(st.get("channel") or "")[:16])
        _durable_cache[sfx] = (time.monotonic(), {"locked": bool(st.get("on")), "since": st.get("since"),
                                                  "by_uid": st.get("by_uid"), "channel": str(st.get("channel") or "")})
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[lockdown] 数据库那份没写成: {type(exc).__name__}")
        return False


async def _durable_backfill(sfx: str, st: dict[str, Any], *, older_than: float | None) -> bool:
    """巡查把「锁着」补记进数据库那份——**绝不盖掉解锁刚写的那一行**（解锁是先写库、再删缓存库的键，巡查恰好夹在中间时，读到「
    缓存库还锁着、库已解锁」，原来会把库改回锁着 → 5 分钟后又被重新锁上、全员重新登录、高危告警）。
      · older_than=None：只在库里**没有这一行**时插入（ON CONFLICT DO NOTHING·原子；解锁先写了行就不动）；
      · older_than=上锁时刻：只改「没锁、且最后一次改动早于这把锁」的那一行（上锁时写库失败留下的旧行）；
        解锁写的行一定晚于这把锁 → 不动。
    返回改没改成。绝不抛。"""
    try:
        from poc_pharma.db import db_client
        by = int(st["by_uid"]) if st.get("by_uid") is not None else None
        ch = str(st.get("channel") or "")[:16]
        async with db_client.get_connection() as conn:
            if not _DDL_DONE["v"]:
                await conn.execute(_DDL)
                _DDL_DONE["v"] = True
            if older_than is None:
                res = await conn.execute(
                    "INSERT INTO argus_lockdown(ekey, locked, since, by_uid, channel, updated_at) "
                    "VALUES($1,$2,$3,$4,$5,now()) ON CONFLICT (ekey) DO NOTHING",
                    _ekey(sfx), True, st.get("since"), by, ch)
            else:
                res = await conn.execute(
                    "UPDATE argus_lockdown SET locked=TRUE, since=$2, by_uid=$3, channel=$4, updated_at=now() "
                    "WHERE ekey=$1 AND locked=FALSE AND updated_at < to_timestamp($5)",
                    _ekey(sfx), st.get("since"), by, ch, float(older_than))
    except Exception as exc:  # noqa: BLE001
        print(f"[lockdown] 数据库那份没补记成: {type(exc).__name__}")
        return False
    _durable_cache.pop(sfx, None)
    return str(res or "").split()[-1:] not in ([], ["0"])


def _from_durable(d: dict[str, Any]) -> dict[str, Any]:
    return {**_off(), "on": True, "since": d.get("since"), "by_uid": d.get("by_uid"),
            "channel": str(d.get("channel") or ""), "restored": True}


async def state(eid: Any) -> dict[str, Any]:
    """{on, since, by_uid, by_name, channel, reason}。多租户没企业号 → 未锁。"""
    sfx = _sfx_sync(eid)
    if sfx is None:
        return _off()
    hit = _cache.get(sfx)
    now = time.monotonic()
    if hit is not None and now - hit[0] < _CACHE_SEC:
        return dict(hit[1])
    try:
        raw = await (await _redis()).get(_key(sfx))
    except Exception:  # noqa: BLE001 - 缓存库连不上：沿用上次读到的；没有 → 数据库那份（不放开）
        if hit is not None:
            return dict(hit[1])
        d = await _durable(sfx)
        return _from_durable(d) if d and d.get("locked") else _off()
    if raw:
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("not a dict")
            st = {**_off(), **parsed}
            st["on"] = bool(st.get("on"))
        except Exception:  # noqa: BLE001 - 记录坏了：按锁着处理（宁可多锁一会儿，不悄悄放开）
            st = {**_off(), "on": True, "corrupt": True}
    else:
        d = await _durable(sfx)
        st = _from_durable(d) if d and d.get("locked") else _off()
    _cache[sfx] = (now, st)
    return dict(st)


async def is_locked(eid: Any) -> bool:
    return bool((await state(eid)).get("on"))


def is_locked_sync(eid: Any) -> bool:
    """只看进程内缓存（同步上下文用）。没读过 → 未锁。"""
    sfx = _sfx_sync(eid)
    if sfx is None:
        return False
    hit = _cache.get(sfx)
    return bool(hit and hit[1].get("on"))


async def home_locked() -> bool:
    """本机全局渠道（飞书机器人 / 企业微信 / 海外通道 / 网页客服）归属的那家企业锁了没。"""
    from poc_pharma.shared import tenant
    if not tenant.is_multi_tenant_sync():
        return await is_locked(None)      # 单租户只有一把锁（键不带企业号）——不必去库里解析本机企业号
    return await is_locked(tenant.home_eid_sync())


async def background_paused(job: str) -> bool:
    """锁定期间暂停的后台自动动作（晨会 / 日间冒泡 / 遗漏巡检往群里发、长期目标续跑）。判不了 → False（照常跑）。"""
    try:
        if await home_locked():
            print(f"[lockdown] 紧急锁定中，{job} 本轮暂停")
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


async def staff_blocked(eid: Any, role: Any) -> bool:
    """员工入口（飞书 / 企微 / 海外员工通道）：锁着且不是老板（也不是厂商账号）→ 挡。"""
    if str(role or "") in ("boss", "vendor"):
        return False
    return await is_locked(eid)


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


async def _tell_boss(eid: Any, text: str) -> bool:
    try:
        from poc_pharma.shared import argus_notify
        return bool(await argus_notify.deliver(eid, text, severity="high"))
    except Exception:  # noqa: BLE001
        return False


def _who(user: dict[str, Any]) -> str:
    return str(user.get("name") or user.get("account") or "老板")[:40]


def _when(ts: float) -> str:
    try:
        from datetime import datetime

        from poc_pharma.shared import clock
        return datetime.fromtimestamp(float(ts), clock.tz()).strftime("%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return time.strftime("%m-%d %H:%M", time.localtime(ts))


async def _members(eid: Any) -> list[dict[str, Any]]:
    """本企业账号（单租户=本机全部账号）。读不到 → []。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import tenant
    multi = await tenant.is_multi_tenant()
    q = "SELECT user_id, account, name, role, status, enterprise_id FROM app_users"
    args: list[Any] = []
    if multi:
        if eid is None:
            return []
        q += " WHERE enterprise_id=$1"
        args.append(int(eid))
    try:
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(q + " ORDER BY user_id", *args)
        return [dict(r) for r in rows]
    except Exception:  # noqa: BLE001
        return []


async def _revoke_except_device(uid: int, keep_dh: str) -> int:
    """退出这个人除 keep_dh 那台设备以外的所有登录（只动会话台账里的会话·不写作废水位）。返回退出数。"""
    from poc_pharma.shared import account_security, webauth
    r = await account_security._redis()
    h = await r.hgetall(f"qk_usess:{uid}") or {}
    n = 0
    for sid, raw in h.items():
        try:
            d = json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        if keep_dh and _ceq(d.get("dh") or "", keep_dh):
            continue
        tok = str(d.get("tok") or "")
        if tok:
            n += int(bool(await r.delete(f"{webauth._SESS_PREFIX}{tok}")))
        await r.hdel(f"qk_usess:{uid}", sid)
    return n


async def _revoke_for_lock(eid: Any, user: dict[str, Any]) -> tuple[int, int]:
    """上锁时收会话：员工 / 经理全部退出；老板（含其他老板）也全部退出——只留下确认这次锁定的老板正在用的这台设备。
    返回 (员工会话数, 老板会话数)。"""
    from poc_pharma.shared import account_security
    me = int(user.get("user_id") or -1)
    keep = str(user.get("dh") or "")
    staff = bosses = 0
    for m in await _members(eid):
        role = str(m.get("role") or "")
        if role == "vendor":
            continue
        uid = int(m["user_id"])
        try:
            if role == "boss":
                if uid == me and keep:
                    bosses += await _revoke_except_device(uid, keep)
                else:
                    bosses += int(await account_security.revoke_all(uid) or 0)
            else:
                staff += int(await account_security.revoke_all(uid) or 0)
        except Exception:  # noqa: BLE001
            continue
    return staff, bosses


# ── 上锁 / 解锁 ───────────────────────────────────────────────────────────────
async def lock(user: dict[str, Any], *, reason: str = "", channel: str = "dashboard") -> dict[str, Any]:
    """上锁（调用方已核过：老板本人 + 确认卡/确认链接）。幂等：已锁着 → 照常再作废一遍会话。"""
    if str(user.get("role") or "") != "boss":
        return {"ok": False, "error": "只有老板能锁定系统。"}
    eid = user.get("enterprise_id")
    sfx = _sfx_sync(eid)
    if sfx is None:
        return {"ok": False, "error": "认不出所属企业，没有锁定。"}
    now = time.time()
    cur = await state(eid)
    st = {"on": True, "since": cur.get("since") if cur.get("on") and cur.get("since") else now,
          "by_uid": user.get("user_id"), "by_name": _who(user), "channel": channel[:16], "reason": str(reason or "")[:100]}
    r = await _redis()
    await r.set(_key(sfx), json.dumps(st, ensure_ascii=False))
    _cache[sfx] = (time.monotonic(), dict(st))
    durable = await _durable_write(sfx, st)
    if not durable:
        # 数据库那份没写成：在缓存库这把锁上记一笔，巡查下一趟按「比这把锁旧的那一行」补记（见 integrity·不碰解锁写的新行）
        st["durable_pending"] = True
        try:
            await r.set(_key(sfx), json.dumps(st, ensure_ascii=False))
            _cache[sfx] = (time.monotonic(), dict(st))
        except Exception:  # noqa: BLE001 - 记不上：库里没这一行时巡查照样补记；有旧行时缓存库这把锁仍然管用
            pass
    revoked, revoked_boss = await _revoke_for_lock(eid, user)
    _audit("argus_lock", uid=user.get("user_id"), channel=channel[:16], revoked=revoked, revoked_boss=revoked_boss,
           already=bool(cur.get("on")), durable=durable)
    await _audit_cache_set(True)   # 上锁（巡查兜底读缓存·不再倒扫审计表）
    keep_note = ("其他老板账号与你其他设备上的登录也已退出（你现在这台设备保留）" if user.get("dh")
                 else "所有老板账号在网页和桌面上的登录也已退出，请重新登录")
    detail = (f"{_who(user)}于 {_when(now)} 锁定：对外客服已暂停，员工已全部退出登录（{revoked} 个会话），"
              f"{keep_note}；自动对外发布与数据导出已暂停。解锁只能在「安全值守」页操作。")
    pushed = False
    try:
        ctx = await _argus.make_ctx(eid)
        if ctx is not None:
            rec = await _argus.raise_finding(ctx, _argus.Finding(code="lock.state", key="lock.state", severity="high",
                                                                 title="系统已紧急锁定", detail=detail))
            pushed = bool(rec.get("pushed"))
    except Exception:  # noqa: BLE001
        pushed = False
    if not pushed and not cur.get("on"):
        await _tell_boss(eid, f"系统已紧急锁定：{detail}")
    return {"ok": True, "state": st, "revoked": revoked, "revoked_boss": revoked_boss}


async def unlock(user: dict[str, Any], *, channel: str = "dashboard") -> dict[str, Any]:
    """解锁（只认 Dashboard：确认卡 + 再验身由 sys_actions 确认接口负责）。先改数据库那份，改不成就不解。"""
    if channel != "dashboard":
        return {"ok": False, "error": UNLOCK_ONLY_DASHBOARD}
    if str(user.get("role") or "") != "boss":
        return {"ok": False, "error": "只有老板能解除锁定。"}
    eid = user.get("enterprise_id")
    sfx = _sfx_sync(eid)
    if sfx is None:
        return {"ok": False, "error": "认不出所属企业。"}
    cur = await state(eid)
    if not await _durable_write(sfx, {**_off(), "by_uid": user.get("user_id"), "channel": channel}):
        return {"ok": False, "error": "这次没能解锁（数据库暂时连不上），系统仍保持锁定，请稍后再试。"}
    r = await _redis()
    await r.delete(_key(sfx))
    _cache[sfx] = (time.monotonic(), _off())
    _audit("argus_unlock", uid=user.get("user_id"), channel=channel[:16], was_locked=bool(cur.get("on")))
    await _audit_cache_set(False)
    try:
        ctx = await _argus.make_ctx(eid)
        if ctx is not None:
            await _argus.resolve(ctx, "lock.state", silent=True)
            await _argus.resolve(ctx, "lock.integrity", silent=True)
    except Exception:  # noqa: BLE001
        pass
    if cur.get("on"):
        await _tell_boss(eid, f"系统已解除紧急锁定：{_who(user)}于 {_when(time.time())} 解锁，对外客服、员工登录、"
                              "自动发布与数据导出已恢复（员工需要重新登录）。")
    return {"ok": True, "state": _off(), "was_locked": bool(cur.get("on"))}


# ── 巡查：锁定记录对得上吗──────────────────────────────────────────
_AUDIT_CACHE_KEY = "lockdown:audit_last"   # 上锁 / 解锁记录的结果（"1" 上锁 / "0" 解锁 / "n" 没有）
_AUDIT_CACHE_TTL = 7 * 86400


async def _audit_cache_set(v: bool | None) -> None:
    try:
        r = await _redis()
        await r.set(_AUDIT_CACHE_KEY, {True: "1", False: "0", None: "n"}[v], ex=_AUDIT_CACHE_TTL)
    except Exception:  # noqa: BLE001
        pass


async def _last_audit_locked(eid: Any) -> bool | None:
    """审计里最后一条上锁 / 解锁记录：上锁 → True；解锁 → False；没有 / 读不到 → None。
    从没上过锁的客户机（数据库没有锁定行＝巡查每 5 分钟走到这里）上，这条查询找不到任何一条匹配，会把整张审计表倒着扫
    一遍。现在结果记进缓存库 7 天：升级后第一趟兜底查一次，之后读缓存；上锁 / 解锁时当场改成新结果。"""
    try:
        r = await _redis()
        v = await r.get(_AUDIT_CACHE_KEY)
        if v is not None:
            t = v.decode() if isinstance(v, (bytes, bytearray)) else str(v)
            return {"1": True, "0": False}.get(t)
    except Exception:  # noqa: BLE001 - 缓存库抖动：照原来查库
        pass
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT event FROM audit_log WHERE event IN ('argus_lock','argus_unlock') ORDER BY audit_id DESC LIMIT 1")
    except Exception:  # noqa: BLE001
        return None
    res = (str(row["event"]) == "argus_lock") if row else None
    await _audit_cache_set(res)
    return res


@_argus.check("lock.integrity", category="settings", every=300, label="紧急锁定记录")
async def integrity(ctx: _argus.Ctx) -> list[_argus.Finding] | None:
    """数据库那份说锁着、缓存库里的键却没了 → 高危 + 自动重新上锁；缓存库说锁着、数据库没记 → 补记。"""
    sfx = _sfx_sync(ctx.eid)
    if sfx is None:
        return []
    try:
        raw = await ctx.r.get(_key(sfx))
    except Exception:  # noqa: BLE001
        return None
    try:
        d = await asyncio.wait_for(_durable_read(sfx), timeout=3.0)
    except Exception:  # noqa: BLE001
        return None
    if raw:
        if d is None or not d.get("locked"):
            try:
                st = json.loads(raw)
            except Exception:  # noqa: BLE001
                st = {"on": True}
            if isinstance(st, dict) and st.get("on"):
                full = {**_off(), **st, "on": True}
                if d is None:
                    await _durable_backfill(sfx, full, older_than=None)   # 升级前上的锁：库里没这一行才插
                elif st.get("durable_pending") and isinstance(st.get("since"), (int, float)):
                    await _durable_backfill(sfx, full, older_than=float(st["since"]))   # 上锁时写库失败：只改比这把锁旧的行
                # 其余（库里那一行已是「没锁」、这把锁当初也写成了库）= 解锁正在进行（先写库后删键）→ 不动，等它删键
        return []
    # 多租户审计不分企业 → 不拿它推断（宁可不报，不错锁别家）
    want = bool(d.get("locked")) if d is not None else (False if ctx.multi else bool(await _last_audit_locked(ctx.eid)))
    if not want:
        return []
    st = {**_off(), "on": True, "since": (d or {}).get("since") or ctx.now, "by_uid": (d or {}).get("by_uid"),
          "channel": "restore", "restored": True}
    try:
        await ctx.r.set(_key(sfx), json.dumps(st, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        return None
    _cache[sfx] = (time.monotonic(), dict(st))
    if d is None:
        await _durable_backfill(sfx, st, older_than=None)   # 只在库里仍没这一行时插（同时有人解锁写了行 → 不盖）
    revoked, revoked_boss = await _revoke_for_lock(ctx.eid, {})
    _audit("argus_lock_restored", revoked=revoked, revoked_boss=revoked_boss)
    return [_argus.Finding("lock.integrity", "lock.integrity", "high", "紧急锁定记录被改动",
                           "系统处于紧急锁定，但锁定记录被清掉或改动过，已自动重新锁上并让所有人重新登录。"
                           "如果不是服务方在维护，请检查服务器的访问情况；要解锁请在「安全值守」页操作。")]


# ── 定点下线 ──────────────────────────────────────────────────────────────────
def _pid(v: Any) -> str:
    p = re.sub(r"[^0-9a-f]", "", str(v or "").lower())[:16]
    return p if len(p) == 16 else ""


async def find_target(user: dict[str, Any], *, target_uid: Any = None, device_id: str = "") -> dict[str, Any]:
    """校验定点下线的对象 → {kind, uid, name, role, device_hash?, label?} 或 {error}。只在本企业里找。"""
    eid = user.get("enterprise_id")
    members = {int(m["user_id"]): m for m in await _members(eid) if m.get("user_id") is not None}
    if target_uid not in (None, "", 0):
        try:
            uid = int(target_uid)
        except (TypeError, ValueError):
            return {"error": "没找到这位员工。"}
        m = members.get(uid)
        if m is None:
            return {"error": "没找到这位员工（只能处理本企业的账号）。"}
        if str(m.get("role") or "") == "vendor":
            return {"error": "服务方账号不能在这里处理。"}
        if uid == int(user.get("user_id") or -1):
            return {"error": "不能把自己踢下线；如果是手机丢了，请选择移除那一台设备。"}
        return {"kind": "person", "uid": uid, "name": str(m.get("name") or m.get("account") or f"员工#{uid}"),
                "role": str(m.get("role") or "")}
    pid = _pid(device_id)
    if not pid:
        return {"error": "要处理哪个人或哪一台设备？"}
    from poc_pharma.db import db_client
    from poc_pharma.shared import account_security
    try:
        async with db_client.get_connection() as conn:
            await account_security.ensure_tables(conn)
            rows = await conn.fetch(
                "SELECT user_id, device_hash, label, platform FROM user_devices WHERE left(device_hash, 16)=$1", pid)
    except Exception:  # noqa: BLE001
        rows = []
    rows = [dict(r) for r in rows if int(r["user_id"]) in members]
    if len(rows) != 1:
        return {"error": "没找到这台设备（只能处理本企业账号的设备）。"}
    row = rows[0]
    m = members[int(row["user_id"])]
    if str(m.get("role") or "") == "vendor":
        return {"error": "服务方账号的设备不能在这里处理。"}
    if int(row["user_id"]) == int(user.get("user_id") or -1):
        cur = str(user.get("dh") or "")
        if cur and _ceq(cur, row["device_hash"]):
            return {"error": "这是你正在使用的这台设备，不能在这里移除自己。"}
    return {"kind": "device", "uid": int(row["user_id"]), "device_hash": str(row["device_hash"]),
            "label": str(row.get("label") or "未知设备"), "platform": str(row.get("platform") or ""),
            "name": str(m.get("name") or m.get("account") or f"员工#{row['user_id']}"), "role": str(m.get("role") or "")}


async def _revoke_device_sessions(uid: int, dh: str) -> int:
    from poc_pharma.shared import account_security, webauth
    r = await account_security._redis()
    h = await r.hgetall(f"qk_usess:{uid}") or {}
    n = 0
    for sid, raw in h.items():
        try:
            d = json.loads(raw)
        except Exception:  # noqa: BLE001
            continue
        if not _ceq(d.get("dh") or "", dh):
            continue
        tok = str(d.get("tok") or "")
        if tok:
            n += int(bool(await r.delete(f"{webauth._SESS_PREFIX}{tok}")))
        await r.hdel(f"qk_usess:{uid}", sid)
    return n


async def kick(user: dict[str, Any], *, target_uid: int | None = None, device_id: str = "",
               channel: str = "dashboard") -> dict[str, Any]:
    """定点下线（调用方已核过老板本人 + 确认卡/确认链接）。"""
    if str(user.get("role") or "") != "boss":
        return {"ok": False, "error": "只有老板能让别人下线。"}
    t = await find_target(user, target_uid=target_uid, device_id=device_id)
    if t.get("error"):
        return {"ok": False, "error": t["error"]}
    from poc_pharma.shared import account_security
    eid = user.get("enterprise_id")
    untrusted = False
    if t["kind"] == "person":
        n = int(await account_security.revoke_all(int(t["uid"])) or 0)
        _audit("argus_kick", uid=user.get("user_id"), channel=channel[:16], kind="person", target=t["uid"], revoked=n)
    else:
        n = await _revoke_device_sessions(int(t["uid"]), t["device_hash"])
        try:
            untrusted = await account_security.remove_trusted(int(t["uid"]), t["device_hash"][:16])
        except Exception:  # noqa: BLE001
            untrusted = False
        _audit("argus_kick", uid=user.get("user_id"), channel=channel[:16], kind="device", target=t["uid"],
               revoked=n, untrusted=untrusted)
    res = {"ok": True, "kind": t["kind"], "revoked": n, "name": str(t.get("name") or ""),
           "label": str(t.get("label") or ""), "untrusted": bool(untrusted)}
    text = kick_receipt(res, "zh")
    await _tell_boss(eid, text)
    return {**res, "message": text}


def kick_receipt(res: dict[str, Any], lang: str = "zh") -> str:
    """定点下线的回执（按语言）：res = kick() 的返回。"""
    n = int(res.get("revoked") or 0)
    if res.get("kind") == "person":
        return fs_text("kick_person", lang, name=res.get("name") or "", n=n)
    trusted = fs_text("kick_device_trusted", lang) if res.get("untrusted") else ""
    return fs_text("kick_device", lang, name=res.get("name") or "", label=res.get("label") or "", n=n, trusted=trusted)


def describe(action: str, t: dict[str, Any] | None = None) -> str:
    if action == "lock":
        return ("紧急锁定整个系统（停对外客服、让员工和所有老板账号在网页与桌面上退出登录、暂停自动发布与数据导出；"
                "锁定后请重新登录）")
    if action == "kick" and t:
        if t.get("kind") == "person":
            return f"让{t.get('name')}在所有设备上退出登录"
        return f"移除{t.get('name')}的设备「{t.get('label')}」并退出这台设备上的登录"
    return action


# ── 飞书里的确认（只认老板本人私聊）───────────────────────────────────────────
def _link(cid: str, key: str) -> str:
    base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    ok = base.startswith("https://") or (base.startswith("http://") and os.getenv("APP_ENV", "") == "dev")
    return f"{base}/api/argus/confirm/{cid}?k={key}" if ok else ""


async def feishu_propose(boss: dict[str, Any], action: str, params: dict[str, Any] | None = None, *,
                         lang: str | None = None) -> str:
    """老板在飞书私聊里要锁定 / 定点下线 → 回一条确认（一次性链接 10 分钟 + 6 位确认码）。不执行。
    lang：回话语言（zh / en / ms）；不给 → 按老板最近跟 Argus 说话的语言。"""
    params = dict(params or {})
    lg = _lang3(lang) if lang else await _boss_lang(boss)
    if action == "unlock":
        return fs_text("unlock_only", lg)
    if action not in ("lock", "kick"):
        return fs_text("lock_kick_only", lg)
    if str(boss.get("role") or "") != "boss" or boss.get("user_id") is None:
        return fs_text("boss_only", lg)
    t: dict[str, Any] | None = None
    clean: dict[str, Any] = {}
    if action == "kick":
        t = await find_target(boss, target_uid=params.get("target_uid"), device_id=str(params.get("device_id") or ""))
        if t.get("error"):
            return err_text(str(t["error"]), lg)
        clean = {"target_uid": t["uid"]} if t["kind"] == "person" else {"device_id": t["device_hash"][:16]}
    else:
        clean = {"reason": str(params.get("reason") or "")[:100]}
    cid = secrets.token_urlsafe(9)
    key = secrets.token_urlsafe(18)
    code = f"{secrets.randbelow(1_000_000):06d}"
    rec = {"uid": int(boss["user_id"]), "eid": boss.get("enterprise_id"), "action": action, "params": clean,
           "kh": _h(key), "ch": _h(code), "created": time.time(), "tries": 0}
    r = await _redis()
    await r.set(f"argus:fconf:{cid}", json.dumps(rec, ensure_ascii=False), ex=CONFIRM_TTL)
    await r.set(f"argus:fconf_u:{int(boss['user_id'])}", cid, ex=CONFIRM_TTL)
    _audit("argus_confirm_proposed", uid=boss.get("user_id"), action=action, channel="feishu")
    link = _link(cid, key)
    info = {"what": describe(action, t), "action": action, "kind": (t or {}).get("kind") or "",
            "name": (t or {}).get("name") or "", "label": (t or {}).get("label") or ""}
    head = fs_text("propose_head", lg, what=what_text(info, lg))
    tail = fs_text("propose_tail", lg)
    if link:
        return f"{head}\n{fs_text('propose_link', lg, link=link, code=code)}\n{tail}"
    return f"{head}\n{fs_text('propose_code', lg, code=code)}\n{tail}"


async def _boss_by_uid(uid: int) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    try:
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow(
                "SELECT user_id, account, name, role, status, enterprise_id FROM app_users WHERE user_id=$1", int(uid))
    except Exception:  # noqa: BLE001
        return None
    if not row or str(row["role"] or "") != "boss" or str(row["status"] or "active") != "active":
        return None
    return {"user_id": int(row["user_id"]), "account": row["account"], "name": row["name"] or "", "role": "boss",
            "enterprise_id": row["enterprise_id"]}


async def _perform(rec: dict[str, Any], boss: dict[str, Any], channel: str, lang: str = "zh") -> tuple[bool, str]:
    """执行一次确认过的锁定 / 定点下线 → (成没成, 回执)。回执按 lang 出中 / 英 / 马；失败就说没执行（绝不说成已执行）。"""
    if rec.get("action") == "lock":
        res = await lock(boss, reason=str((rec.get("params") or {}).get("reason") or ""), channel=channel)
        if res.get("ok"):
            return True, fs_text("lock_done", lang, n=int(res.get("revoked") or 0), nb=int(res.get("revoked_boss") or 0))
        return False, err_text(str(res.get("error") or "没有锁定。"), lang)
    if rec.get("action") == "kick":
        p = rec.get("params") or {}
        res = await kick(boss, target_uid=p.get("target_uid"), device_id=str(p.get("device_id") or ""), channel=channel)
        if res.get("ok"):
            return True, kick_receipt(res, lang)
        return False, err_text(str(res.get("error") or "没有执行。"), lang)
    return False, err_text("这个操作不能执行。", lang)


async def _claim(cid: str) -> bool:
    try:
        return bool(await (await _redis()).set(f"argus:fconf_done:{cid}", "1", nx=True, ex=CONFIRM_TTL * 2))
    except Exception:  # noqa: BLE001
        return False


async def feishu_confirm(boss: dict[str, Any], text: str, *, lang: str | None = None) -> str | None:
    """飞书私聊里的「确认 123456」/「confirm 123456」/「sahkan 123456」：不是确认口令 → None（照常问答）；
    是 → 执行一次并回结果。只认发起的那位老板。回话语言：给了 lang 用它，否则按口令里那个词（确认 / confirm / sahkan）。"""
    m = _CONFIRM_RE.match(str(text or ""))
    if not m:
        return None
    lg = _lang3(lang) if lang else confirm_word_lang(m.group("kw"))
    uid = boss.get("user_id")
    if uid is None or str(boss.get("role") or "") != "boss":
        return fs_text("confirm_boss_only", lg)
    r = await _redis()
    cid = await r.get(f"argus:fconf_u:{int(uid)}")
    raw = await r.get(f"argus:fconf:{cid}") if cid else None
    if not raw:
        return fs_text("no_pending", lg)
    rec = json.loads(raw)
    if int(rec.get("uid") or -1) != int(uid):
        return fs_text("not_initiator", lg)
    if not _ceq(_h(m.group("code")), rec.get("ch")):
        rec["tries"] = int(rec.get("tries") or 0) + 1
        if rec["tries"] >= _MAX_CODE_TRIES:
            await r.delete(f"argus:fconf:{cid}")
            return fs_text("too_many", lg)
        await r.set(f"argus:fconf:{cid}", json.dumps(rec, ensure_ascii=False), ex=CONFIRM_TTL)
        return fs_text("wrong_code", lg)
    if not await _claim(str(cid)):
        return fs_text("already", lg)
    await r.delete(f"argus:fconf:{cid}")
    _audit("argus_confirm_used", uid=uid, action=rec.get("action"), channel="feishu", via="code")
    return (await _perform(rec, boss, "feishu", lg))[1]


async def peek_link(cid: str, key: str) -> dict[str, Any] | None:
    """一次性链接的确认页（GET 不改状态·防链接预览抓取误执行）。"""
    if not cid or not key or len(cid) > 40 or len(key) > 100:
        return None
    raw = await (await _redis()).get(f"argus:fconf:{cid}")
    if not raw:
        return None
    rec = json.loads(raw)
    if not _ceq(_h(key), rec.get("kh")):
        return None
    t = None
    if rec.get("action") == "kick":
        boss = await _boss_by_uid(int(rec.get("uid") or 0))
        if boss is None:
            return None
        p = rec.get("params") or {}
        t = await find_target(boss, target_uid=p.get("target_uid"), device_id=str(p.get("device_id") or ""))
        if t.get("error"):
            return None
    return {"what": describe(str(rec.get("action")), t), "time": _when(float(rec.get("created") or time.time())),
            "action": str(rec.get("action") or ""), "kind": (t or {}).get("kind") or "",
            "name": (t or {}).get("name") or "", "label": (t or {}).get("label") or ""}


# 飞书一次性确认页的三语文字（按浏览器语言）
CONFIRM_PAGE_TEXT: dict[str, dict[str, str]] = {
    "zh": {"title": "Lucia · 安全值守确认", "confirm_h": "请确认", "confirm_q": "要{what}吗？", "time": "发起时间：{t}",
           "btn": "确认执行", "ignore": "不是你本人发起的请直接关掉这个页面。", "gone_h": "链接已失效",
           "gone": "这条确认链接已使用或已过期（10 分钟内有效）。需要的话请在飞书里重新跟 Argus 说一次。",
           "cancel_h": "已取消", "cancel": "没有执行任何操作。", "done_h": "已执行", "done_time": "时间：{t}", "done_body": "已{what}。",
           "fail_h": "没有执行"},
    "en": {"title": "Lucia · Security Watch confirmation", "confirm_h": "Please confirm", "confirm_q": "Do you want to {what}?",
           "time": "Requested at: {t}", "btn": "Confirm", "ignore": "If you didn't request this, just close this page.",
           "gone_h": "Link expired",
           "gone": "This confirmation link has been used or has expired (valid for 10 minutes). Ask Argus again in Feishu if needed.",
           "cancel_h": "Cancelled", "cancel": "Nothing was done.", "done_h": "Done", "done_time": "Time: {t}", "done_body": "Done: {what}.",
           "fail_h": "Not done"},
    "ms": {"title": "Lucia · Pengesahan Pengawal Keselamatan", "confirm_h": "Sila sahkan", "confirm_q": "Adakah anda mahu {what}?",
           "time": "Diminta pada: {t}", "btn": "Sahkan", "ignore": "Jika bukan anda yang meminta, tutup sahaja halaman ini.",
           "gone_h": "Pautan tamat tempoh",
           "gone": "Pautan pengesahan ini sudah digunakan atau tamat tempoh (sah selama 10 minit). Minta Argus sekali lagi di Feishu jika perlu.",
           "cancel_h": "Dibatalkan", "cancel": "Tiada apa yang dilakukan.", "done_h": "Selesai", "done_time": "Masa: {t}", "done_body": "Selesai: {what}.",
           "fail_h": "Tidak dilaksanakan"},
}
_WHAT_I18N: dict[str, dict[str, str]] = {
    "en": {"lock": "lock down the whole system (pause customer service, sign staff and all owner accounts out on web and "
                   "desktop, pause auto-publishing and data export)",
           "person": "sign {name} out on all devices", "device": "remove {name}'s device \"{label}\" and sign it out"},
    "ms": {"lock": "mengunci seluruh sistem (hentikan khidmat pelanggan, log keluar pekerja dan semua akaun pemilik di web "
                   "dan desktop, hentikan penerbitan automatik dan eksport data)",
           "person": "log keluar {name} pada semua peranti", "device": "membuang peranti \"{label}\" milik {name} dan log keluar"},
}


def page_lang(accept_language: str) -> str:
    """浏览器语言 → zh / en / ms（认不出 → zh）。"""
    al = str(accept_language or "").lower()
    for part in al.split(","):
        code = part.split(";")[0].strip()
        if code.startswith("zh"):
            return "zh"
        if code.startswith(("ms", "id")):
            return "ms"
        if code.startswith("en"):
            return "en"
    return "zh"


def what_text(info: dict[str, Any], lang: str) -> str:
    if lang == "zh" or lang not in _WHAT_I18N:
        return str(info.get("what") or "")
    w = _WHAT_I18N[lang]
    if info.get("action") == "lock":
        return w["lock"]
    key = "person" if info.get("kind") == "person" else "device"
    return w[key].format(name=info.get("name") or "", label=info.get("label") or "")


async def confirm_link(cid: str, key: str, lang: str = "zh") -> dict[str, Any] | None:
    """一次性链接确认：执行一次 → {"ok": 成没成, "message": 按 lang 出的回执}；链接无效 / 已用 / 过期 → None。（原来只回一句
    话，确认页分不清成没成，英 / 马页面一律写成「Done」。）"""
    if not cid or not key or len(cid) > 40 or len(key) > 100:
        return None
    r = await _redis()
    raw = await r.get(f"argus:fconf:{cid}")
    if not raw:
        return None
    rec = json.loads(raw)
    if not _ceq(_h(key), rec.get("kh")):
        return None
    boss = await _boss_by_uid(int(rec.get("uid") or 0))
    if boss is None:
        return None
    if not await _claim(cid):
        return None
    await r.delete(f"argus:fconf:{cid}")
    _audit("argus_confirm_used", uid=boss["user_id"], action=rec.get("action"), channel="feishu", via="link")
    ok, msg = await _perform(rec, boss, "feishu", _lang3(lang))
    return {"ok": ok, "message": msg}


def reset_cache() -> None:
    """单测用。"""
    _cache.clear()
    _durable_cache.clear()


__all__ = ["CONFIRM_PAGE_TEXT", "CONFIRM_WORD_LANG", "background_paused", "confirm_word_lang", "err_text", "fs_text",
           "kick_receipt", "EXPORT_GATED", "EXPORT_PAUSED", "LOCKED_STAFF_REPLIES", "LOCKED_STAFF_REPLY", "PUBLIC_PAUSED",
           "PUBLISH_PAUSED", "SESSION_LOCKED", "UNLOCK_ONLY_DASHBOARD", "confirm_link", "describe", "feishu_confirm",
           "feishu_propose", "find_target", "home_locked", "integrity", "is_locked", "is_locked_sync", "kick", "lock",
           "locked_staff_reply", "locked_staff_reply_for", "page_lang", "peek_link", "staff_blocked", "state", "unlock", "what_text"]
