"""渠道试运行：新接的渠道先只对测试名单说话，真客户的消息先不回，老板确认没问题再正式上线。

管的是对外接待的 IM 通道（`channels()`：海外四通道 + 默认 / 配置成对外模式的 LINE / Zalo 等·`channels/router.process`）：
- **试运行中**：只有「测试名单」里的会话照常由 AI 接待；别人发来的消息**不回、不进 AI**（只计数·老板能看到「试运行期间有 N 条真实消息没回」）；
- **怎么进测试名单**：老板在「隔离与演练 › 渠道试运行」拿一个 8 位测试码（24 小时有效），自己（或同事）用手机在这个渠道里把测试码发过去 →
  这个会话进测试名单，并收到一句「已进入测试名单」。不用老板去查各平台的会话号；
- **新接的渠道进不进试运行**：`CHANNEL_TRIAL_ON_CONNECT=1` 时，一键开通（`connect._save_and_check`）与粘贴凭证接入（
  `connect_creds`）成功后自动打开；**出厂默认 0 = 不自动进**（与原来一样接通即接待·默认开不开待定）。老板随时可以在面
  板里手动开始；已经在用的渠道不受影响（没有试运行记录 = 照常；老渠道重新授权 / 换令牌 / 断开再连也不会被放进试运行·
  connect._was_live + `served_before`）；
- **正式上线**：老板点「结束试运行」（要再验身）→ 之后所有人照常接待；测试名单留着备查。
存在缓存库（`chan:trial:*`·重启不丢）；会话号只存哈希（`base.sender_hash` 同口径）。缓存库读不到 → 当作没开试运行（照常接待·与原来一样）。
"""
from __future__ import annotations

import os
import secrets
import time
from typing import Any

SERVED_DAYS = 30        # 近 N 天里接待过（收发成功过）的渠道 = 老渠道（断开再连不进试运行）


def channels() -> tuple[str, ...]:
    """能试运行的渠道：海外四通道（原来就有）+ 此刻是对外模式的其它 IM 通道（LINE / Zalo 默认对外；钉钉 / Slack / Teams 默认
    对内，配成对外模式才算）。原来只认海外四个，LINE / Zalo 一接通就对真客户开放。"""
    from poc_pharma.shared import im_channels
    try:
        from poc_pharma.channels import base
        pub = tuple(c for c in im_channels.EXTRA if base.mode_for(c) == "public")
    except Exception:  # noqa: BLE001
        pub = ()
    return tuple(im_channels.OVERSEAS) + pub


CHANNELS = ("whatsapp", "messenger", "instagram", "telegram")   # 旧名字（只读兼容）；判断一律用 channels()
CODE_TTL = 24 * 3600
_ALPHA = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
MSG: dict[str, str] = {
    # 发进渠道里的一句（测试的人多半是自己的员工·海外通道也可能说英文 / 马来语）：三语一条
    "joined": ("已进入测试名单：试运行期间这个对话会照常由 AI 接待。\n"
               "You're on the test list: during the trial, this chat will be answered by AI as usual.\n"
               "Anda dalam senarai ujian: semasa percubaan, sembang ini akan dijawab oleh AI seperti biasa."),
    "bad_channel": "不认识这个渠道",
    "not_on": "这个渠道没在试运行",
}


def _k(ch: str) -> str:
    return f"chan:trial:{ch}"


def _kt(ch: str) -> str:
    return f"chan:trial:testers:{ch}"


def _ks(ch: str) -> str:
    return f"chan:trial:served:{ch}"


async def _r() -> Any:
    from poc_pharma.channels import base
    return await base.redis()


def _hash(ch: str, conv: str) -> str:
    from poc_pharma.channels import base
    return base.sender_hash(ch, conv)


def new_code() -> str:
    return "T" + "".join(secrets.choice(_ALPHA) for _ in range(7))


async def state(ch: str) -> dict[str, Any]:
    """{on, code, code_exp, started_at, testers, ignored}；读不到 → on=False（照常接待）。"""
    try:
        r = await _r()
        h = await r.hgetall(_k(ch)) or {}
        d = {str(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v) for k, v in h.items()}
        testers = int(await r.scard(_kt(ch)) or 0)
    except Exception:  # noqa: BLE001
        return {"on": False, "testers": 0, "ignored": 0, "unknown": True}
    exp = int(d.get("code_exp") or 0)
    code = d.get("code") or ""
    return {"on": d.get("on") == "1", "code": code if code and exp > time.time() else "", "code_exp": exp or None,
            "started_at": int(d.get("started_at") or 0) or None, "testers": testers, "ignored": int(d.get("ignored") or 0)}


async def start(ch: str, *, by: str = "") -> dict[str, Any]:
    if ch not in channels():
        raise ValueError(MSG["bad_channel"])
    r = await _r()
    code = new_code()
    await r.hset(_k(ch), mapping={"on": "1", "code": code, "code_exp": str(int(time.time()) + CODE_TTL),
                                   "started_at": str(int(time.time())), "by": str(by)[:80], "ignored": "0"})
    _log("channel_trial_start", channel=ch, by=by)
    return await state(ch)


async def new_test_code(ch: str) -> dict[str, Any]:
    r = await _r()
    if (await state(ch)).get("on") is not True:
        raise ValueError(MSG["not_on"])
    await r.hset(_k(ch), mapping={"code": new_code(), "code_exp": str(int(time.time()) + CODE_TTL)})
    return await state(ch)


async def stop(ch: str, *, by: str = "") -> dict[str, Any]:
    """结束试运行＝正式上线（测试名单留着备查）。"""
    if ch not in channels():
        raise ValueError(MSG["bad_channel"])
    r = await _r()
    await r.hset(_k(ch), mapping={"on": "0", "code": "", "ended_at": str(int(time.time())), "ended_by": str(by)[:80]})
    _log("channel_trial_stop", channel=ch, by=by)
    return await state(ch)


def on_connect_default() -> bool:
    """新接的渠道自动进试运行？出厂 0 = 不进（与原来一样接通即接待）；=1 才进。默认开不开待定（第 6 条）。"""
    return (os.getenv("CHANNEL_TRIAL_ON_CONNECT", "0") or "0").strip() == "1"


async def mark_served(ch: str) -> None:
    """断开前调：这个渠道接待过真客户（没在试运行）→ 留一个「接待过」标记，断开再连当老渠道。绝不抛。"""
    try:
        if (await state(ch)).get("on"):
            return                           # 试运行中断开：试运行记录本身留着，再连照旧在试运行
        r = await _r()
        await r.set(_ks(ch), str(int(time.time())))
    except Exception:  # noqa: BLE001
        pass


async def served_before(ch: str) -> bool:
    """这个渠道以前接待过：断开时留过标记，或近 SERVED_DAYS 天里收发成功过（base 健康计数）。判不了 → True（当老渠道·照常接待）。"""
    try:
        r = await _r()
        if await r.get(_ks(ch)):
            return True
        from poc_pharma.channels import base
        last_ok = (await base.health_snapshot(ch)).get("last_ok")
        return bool(last_ok and time.time() - float(last_ok) < SERVED_DAYS * 86400)
    except Exception:  # noqa: BLE001
        return True


async def on_connected(ch: str, *, by: str = "", was_live: bool = False) -> None:
    """接入成功时调（一键开通 + 粘贴凭证）：开关开着时新接的渠道先进试运行（已有试运行记录的不动·开关关了不动）。绝不抛。
    was_live＝这次接入前渠道已经在接待（老渠道重新授权 / 换令牌 / 原来靠环境变量配的 / 断开再连）→ 不进试运行，否则升
    级后第一次重新授权就会把正在接待真客户的渠道变成「只回测试名单」。"""
    if ch not in channels() or not on_connect_default() or was_live:
        return
    try:
        r = await _r()
        if await r.exists(_k(ch)):
            return
        await start(ch, by=by or "connect")
    except Exception:  # noqa: BLE001
        pass


async def intercept(ad: Any, msg: Any) -> bool:
    """router.process 里调：True = 这条消息被试运行拦下（不进 AI）；False = 照常处理。绝不抛（出错 = False·照常）。"""
    ch = str(getattr(msg, "channel", "") or "")
    if ch not in channels():
        return False
    try:
        st = await state(ch)
        if not st.get("on"):
            return False
        r = await _r()
        conv = str(getattr(msg, "conversation_id", "") or getattr(msg, "sender_id", ""))
        hk = _hash(ch, conv)
        text = str(getattr(msg, "text", "") or "").strip().upper()
        if st.get("code") and text == str(st["code"]).upper():
            await r.sadd(_kt(ch), hk)
            try:
                await ad.send_text(msg, MSG["joined"])
            except Exception:  # noqa: BLE001
                pass
            _log("channel_trial_joined", channel=ch)
            return True
        if await r.sismember(_kt(ch), hk):
            return False
        await r.hincrby(_k(ch), "ignored", 1)
        return True
    except Exception:  # noqa: BLE001
        return False


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["CHANNELS", "MSG", "channels", "intercept", "mark_served", "new_test_code", "on_connected", "served_before",
           "start", "state", "stop"]
