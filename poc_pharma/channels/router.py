"""入站总编排：去重 → 窗口 → 群里叫没叫我 → 读媒体 → 按模式分流 → 回复。

两种模式（每个通道/每个号可配·见 base.mode_for）：
- staff（对内）：老板/员工找 AI 团队干活——同企业微信：绑定拦截 → 停机三闸（instance_gate / go_live / 积分）
  → 转 Nova 分诊（价格红线/风控/RBAC 在 /ask 里正交照旧）；注入防护「只扫+告警」（内部通道不误伤老板说话）。
  没绑账号：默认只回绑定指引（base.unbound_policy 说明 why），可配成只读默认身份。
- public（对外）：客户咨询——走 Ann 对外面（与网页客服同一张嘴同一套隔离：只有查产品/对客资料库/留资/认老客
  四个工具，结构上碰不到内部数据）；注入防护**拦截**口径；按发送方哈希刷量屏蔽 + 按通道全局限流；
  垃圾/辱骂前置（Jev）、要找真人 → 通知同事 + 给人工联系方式；对外回复照常按积分计到本企业。
  发送方 id 永远不当内部身份（不带 operator），会话键是哈希。

价格红线：staff 回复由 Nova/worker 的 filter_rx_price 兜；public 回复由 Ann `_ask_once` 的 filter_rx_price 兜；
本层出口再过 rx_scrub（受管制品名 + 价格同现 → 抹价·防御纵深·不改任何承重逻辑）。
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from poc_pharma.channels import base, bindings, messenger, meta, telegram, whatsapp
from poc_pharma.channels.base import InboundMessage, MediaItem

# ── 固定话术（对外面按客户语种中/英/马；对内面中文）──
T: dict[str, dict[str, str]] = {
    "busy": {"zh": "现在咨询的人有点多，请稍等一分钟再发～",
             "en": "We're getting a lot of messages right now — please try again in a minute.",
             "ms": "Kami sedang menerima banyak mesej sekarang — sila cuba lagi dalam seminit."},
    "gate": {"zh": "您好～这里是客服窗口，请直接说说您想了解的产品或需要的帮助，我会尽快回复。",
             "en": "Hi! This is our customer service chat — just tell us what product or help you need "
                   "and we'll reply shortly.",
             "ms": "Hai! Ini ialah saluran khidmat pelanggan kami — sila beritahu produk atau bantuan yang anda "
                   "perlukan, kami akan membalas secepat mungkin."},
    "unavailable": {"zh": "抱歉，在线客服暂时无法答复，已通知同事尽快联系您。",
                    "en": "Sorry, our online assistant can't answer right now — we've let our team know "
                          "and they'll get back to you.",
                    "ms": "Maaf, pembantu dalam talian kami tidak dapat menjawab sekarang — kami telah memaklumkan "
                          "pasukan kami dan mereka akan menghubungi anda."},
    "handoff": {"zh": "好的，已为您通知真人同事，会尽快联系您。",
                "en": "Sure — I've let a member of our team know, and they'll get back to you shortly.",
                "ms": "Baik — saya telah memaklumkan kakitangan kami, dan mereka akan menghubungi anda tidak lama lagi."},
    "contact": {"zh": "您也可以直接联系我们：{c}", "en": "You can also reach us directly: {c}",
                "ms": "Anda juga boleh terus menghubungi kami: {c}"},
    "leave": {"zh": "方便的话请留下您的电话或邮箱，方便同事联系您。",
              "en": "If you like, leave your phone number or email so we can reach you.",
              "ms": "Jika sudi, sila tinggalkan nombor telefon atau e-mel anda supaya kami boleh menghubungi anda."},
    "disclosure": {"zh": "（您好，我是 AI 客服助手；需要真人随时回复「人工」。）",
                   "en": "(Hi! I'm an AI assistant. Reply \"human\" anytime to reach a person.)",
                   "ms": "(Hai! Saya pembantu AI. Balas \"manusia\" bila-bila masa untuk bercakap dengan kakitangan.)"},
    "ack": {"zh": "收到，正在处理，请稍等…", "en": "Got it — working on it, one moment…",
            "ms": "Baik, sedang diproses, sila tunggu sebentar…"},
    "media_fail": {"zh": "这个文件我没收到（可能太大、格式不支持或已过期），麻烦再发一次或直接打字。",
                   "en": "I couldn't open that file (it may be too large or an unsupported format) — "
                         "please resend it or type your question.",
                   "ms": "Saya tidak dapat membuka fail itu (mungkin terlalu besar atau format tidak disokong) — "
                         "sila hantar semula atau taip soalan anda."},
    "files_cap": {"zh": "这一小时发来的文件有点多，后面几个先不看了，请直接打字说明您的问题～",
                  "en": "You've sent quite a few files this hour — I'll skip the rest for now. "
                        "Please type your question instead.",
                  "ms": "Anda telah menghantar agak banyak fail dalam sejam ini — saya akan langkau yang selebihnya "
                        "buat masa ini. Sila taip soalan anda."},
}
_FALLBACK_STAFF = "抱歉，这条我暂时没接住，请稍后再试一次。"
_STAFF_SLOW = "你这几分钟发的消息有点多，系统先暂停处理几分钟，稍后再发就好（已通知管理员留意）。"
_GROUP_DM_OK = "结果已私聊发你，请查看和我的私聊。"
_GROUP_DM_FAIL = ("这条结果涉及公司数据，不在群里发。请先私聊我一次（打开我的资料页点「开始」），"
                  "再在群里叫我，我就把结果私聊发你。")
_FILE_FALLBACK = ("文件「{n}」已经生成，但这个通道没能把文件发过来。请在 Lucia 网页版或桌面端的「对话中枢」"
                  "把这句话再发一次，文件会直接显示在回复里，点一下就能下载。")
# 员工面这几句原来只有中文——海外通道的员工（英文 / 马来语）收到的是看不懂的中文。按员工这句话的语种选（中文常量照旧是
# zh 那一份·没有文字可判时默认中文=与原来一样）。
_STAFF_T: dict[str, dict[str, str]] = {
    "fallback": {"zh": _FALLBACK_STAFF,
                 "en": "Sorry, I couldn't handle that one just now — please try again in a moment.",
                 "ms": "Maaf, saya tidak dapat mengendalikan yang itu sebentar tadi — sila cuba lagi sebentar lagi."},
    "slow": {"zh": _STAFF_SLOW,
             "en": "You've sent quite a few messages in the last few minutes, so I'm pausing for a few minutes — "
                   "please send it again shortly (an admin has been notified to keep an eye on it).",
             "ms": "Anda telah menghantar agak banyak mesej dalam beberapa minit ini, jadi saya berhenti seketika — "
                   "sila hantar semula sebentar lagi (pentadbir telah dimaklumkan untuk memantau)."},
    "dm_ok": {"zh": _GROUP_DM_OK,
              "en": "I've sent the result to you in a private chat — please check your private chat with me.",
              "ms": "Saya telah menghantar hasilnya kepada anda secara peribadi — sila semak sembang peribadi anda dengan saya."},
    "dm_fail": {"zh": _GROUP_DM_FAIL,
                "en": "This result includes company data, so I won't post it in the group. Please message me privately once "
                      "(open my profile and tap \"Start\"), then mention me in the group again and I'll send it to you privately.",
                "ms": "Hasil ini mengandungi data syarikat, jadi saya tidak akan menghantarnya dalam kumpulan. Sila hantar mesej "
                      "peribadi kepada saya sekali (buka profil saya dan tekan \"Mula\"), kemudian panggil saya dalam kumpulan "
                      "sekali lagi dan saya akan menghantarnya kepada anda secara peribadi."},
    "file": {"zh": _FILE_FALLBACK,
             "en": "The file \"{n}\" is ready, but this channel couldn't deliver it. Please send the same message again in "
                   "Chat Hub on the Lucia web or desktop app — the file will appear in the reply, ready to download.",
             "ms": "Fail \"{n}\" sudah siap, tetapi saluran ini tidak dapat menghantarnya. Sila hantar mesej yang sama sekali "
                   "lagi di Pusat Perbualan dalam aplikasi web atau desktop Lucia — fail akan muncul dalam balasan, sedia untuk dimuat turun."},
}


def _staff_text(key: str, text: str = "") -> str:
    """员工面固定话术按这句话的语种选；没有文字可判 → 中文（与原来一样）。"""
    lang = base.lang_of(text) if (text or "").strip() else "zh"
    return _STAFF_T[key].get(lang) or _STAFF_T[key]["zh"]


def wants_human(text: str) -> bool:
    """确定性「要找真人」识别（中/英/马来常见说法；整句短词或明确短语，不吃普通句子里的 agent）。
    与网页客服同一份规则（external_gate.wants_human）。"""
    from poc_pharma.agents.concierge import external_gate
    return external_gate.wants_human(text)


def callback_url_meta() -> str:
    explicit = base.env("META_WEBHOOK_URL")
    if explicit:
        return explicit
    pub = base.env("PUBLIC_BASE_URL").rstrip("/")
    return f"{pub}/meta/webhook" if pub else ""


# ── 适配器（统一接口：configured / missing / accounts / parse / send_text / typing / fetch_media /
#    register / callback_url / on_inbound）──
class _WhatsAppAdapter:
    key = "whatsapp"
    typing_every = 0.0          # 平台的输入中提示一次管 25 秒，且顺带标已读——发一次即可

    def configured(self) -> bool:
        return whatsapp.configured()

    def missing(self) -> list[str]:
        return whatsapp.missing()

    def accounts(self) -> list[str]:
        return whatsapp.phone_ids()

    def parse(self, payload: dict[str, Any]) -> list[InboundMessage]:
        return whatsapp.parse(payload)

    async def send_text(self, msg: InboundMessage, text: str) -> bool:
        return await whatsapp.send_text_to(msg.account, msg.sender_id, text)

    async def send_file(self, msg: InboundMessage, name: str, data: bytes, mime: str) -> bool:
        return await whatsapp.send_document_bytes(msg.account, msg.sender_id, name, data, mime)

    async def typing(self, msg: InboundMessage) -> None:
        await whatsapp.typing(msg.account, msg.msg_id)

    async def fetch_media(self, item: MediaItem) -> tuple[bytes, str]:
        return await whatsapp.fetch_media(item)

    async def register(self) -> tuple[bool, str]:
        return await whatsapp.subscribe_app()

    def callback_url(self) -> str:
        return callback_url_meta()

    async def on_inbound(self, msg: InboundMessage) -> None:
        """窗口重开：把窗口外暂存的回复补发过去。"""
        pending = await whatsapp.pop_pending(msg.account, msg.sender_id)
        if pending:
            await whatsapp.send_text_to(msg.account, msg.sender_id, pending)


class _MetaDMAdapter:
    typing_every = 15.0

    def __init__(self, dm: messenger.MetaDM) -> None:
        self.dm = dm
        self.key = dm.key

    def configured(self) -> bool:
        return self.dm.configured()

    def missing(self) -> list[str]:
        return self.dm.missing()

    def accounts(self) -> list[str]:
        return self.dm.accounts()

    def parse(self, payload: dict[str, Any]) -> list[InboundMessage]:
        return self.dm.parse(payload)

    async def send_text(self, msg: InboundMessage, text: str) -> bool:
        return await self.dm.send_text_to(msg.account, msg.sender_id, text)

    async def send_file(self, msg: InboundMessage, name: str, data: bytes, mime: str) -> bool:
        return False      # 主页私信发文件需另走附件上传；本通道默认对外，员工面产出的文件改走「去网页版下载」提示

    async def typing(self, msg: InboundMessage) -> None:
        await self.dm.typing(msg.account, msg.sender_id)

    async def fetch_media(self, item: MediaItem) -> tuple[bytes, str]:
        return await self.dm.fetch_media(item)

    async def register(self) -> tuple[bool, str]:
        return await self.dm.subscribe_app()

    def callback_url(self) -> str:
        return callback_url_meta()

    async def on_inbound(self, msg: InboundMessage) -> None:
        return None


class _TelegramAdapter:
    key = "telegram"
    typing_every = 4.5          # 平台的「正在输入」只持续 5 秒

    def configured(self) -> bool:
        return telegram.configured()

    def missing(self) -> list[str]:
        return telegram.missing()

    def accounts(self) -> list[str]:
        b = telegram.bot_id()
        return [b] if b else []

    def parse(self, payload: dict[str, Any]) -> list[InboundMessage]:
        m = telegram.parse(payload)
        return [m] if m is not None else []

    async def send_text(self, msg: InboundMessage, text: str) -> bool:
        return await telegram.send_text_to(msg.conversation_id, text,
                                           reply_to=msg.reply_to_msg if msg.is_group else "")

    async def send_file(self, msg: InboundMessage, name: str, data: bytes, mime: str) -> bool:
        return await telegram.send_document_bytes(msg.conversation_id, name, data, mime)

    async def typing(self, msg: InboundMessage) -> None:
        await telegram.typing(msg.conversation_id)

    async def fetch_media(self, item: MediaItem) -> tuple[bytes, str]:
        return await telegram.fetch_media(item)

    async def register(self) -> tuple[bool, str]:
        return await telegram.set_webhook()

    def callback_url(self) -> str:
        return telegram.webhook_url()

    async def on_inbound(self, msg: InboundMessage) -> None:
        return None


ADAPTERS: dict[str, Any] = {
    "whatsapp": _WhatsAppAdapter(),
    "messenger": _MetaDMAdapter(messenger.MESSENGER),
    "instagram": _MetaDMAdapter(messenger.INSTAGRAM),
    "telegram": _TelegramAdapter(),
}


# 钉钉 / LINE / Zalo / Slack / Teams 的适配器在 adapters_extra.py，并进同一张表（入站后走同一条链路）
from poc_pharma.channels import adapters_extra as _adapters_extra  # noqa: E402

ADAPTERS.update(_adapters_extra.ADAPTERS)


def adapter(channel: str) -> Any:
    return ADAPTERS.get(channel)


# ── 后台派发（webhook 立即 200；同一会话串行处理，回复不乱序）──
_TASKS: set[asyncio.Task[Any]] = set()
_LOCKS: dict[str, asyncio.Lock] = {}
_MEDIA_SEM: asyncio.Semaphore | None = None


def _media_sem() -> asyncio.Semaphore:
    global _MEDIA_SEM
    if _MEDIA_SEM is None:
        _MEDIA_SEM = asyncio.Semaphore(max(1, base.env_int("CHANNEL_MEDIA_CONCURRENCY", 2)))
    return _MEDIA_SEM


def dispatch(msg: InboundMessage) -> None:
    """丢后台处理（持引用防 GC）。没有事件循环（同步测试）→ 什么也不做。"""
    try:
        t = asyncio.get_running_loop().create_task(process(msg))
    except RuntimeError:
        return
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)


def _lock_for(key: str) -> asyncio.Lock:
    lk = _LOCKS.get(key)
    if lk is None:
        if len(_LOCKS) > 5000:          # 防无界增长：清掉没人持有的
            for k in [k for k, v in _LOCKS.items() if not v.locked()]:
                _LOCKS.pop(k, None)
        lk = _LOCKS[key] = asyncio.Lock()
    return lk


async def _typing_loop(ad: Any, msg: InboundMessage) -> None:
    try:
        await ad.typing(msg)
        every = float(getattr(ad, "typing_every", 0.0) or 0.0)
        if every <= 0:
            return
        for _ in range(int(120 / every)):
            await asyncio.sleep(every)
            await ad.typing(msg)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - 输入中提示是锦上添花
        return


async def _ack_later(ad: Any, msg: InboundMessage, lang: str) -> None:
    delay = base.env_float("CHANNEL_ACK_AFTER_SEC", 20.0)
    if delay <= 0:
        return
    await asyncio.sleep(delay)
    await ad.send_text(msg, T["ack"][lang])


async def process(msg: InboundMessage) -> None:
    """一条入站消息的完整处理（后台任务里跑·绝不抛）。"""
    ad = adapter(msg.channel)
    if ad is None or not ad.configured():
        return
    try:
        if await base.seen_before(msg.dedup_key()):
            return
        if msg.system:                      # 平台系统事件（换号等）：只做绑定维护，不进 AI、不回话
            await _on_system(msg)
            return
        base.bump(msg.channel, "recv")
        await base.touch_inbound(msg.channel, msg.account, msg.sender_id, msg.ts)
        await ad.on_inbound(msg)
        if msg.is_group and not msg.addressed:
            return                          # 群里没叫我：不抢话
        from poc_pharma.shared import (
            channel_trial,  # 试运行中只接待测试名单（别人的消息不进 AI）
        )
        if await channel_trial.intercept(ad, msg):
            return
        mode = base.mode_for(msg.channel, msg.account)
        conv = f"{msg.channel}:{msg.account}:{msg.conversation_id}"
        async with _lock_for(conv):
            await _handle(ad, msg, mode)
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] {msg.channel} 处理失败(忽略): {type(exc).__name__}")
        try:
            from poc_pharma.shared import error_signatures
            await error_signatures.record(exc, "task")
        except Exception:  # noqa: BLE001
            pass


async def _on_system(msg: InboundMessage) -> None:
    """WhatsApp 用户换号（user_changed_number）：旧号码上的员工绑定立即解除——旧号以后可能被运营商回收给别人，
    留着绑定=新机主直接拿到员工身份。换号的人用新号发「绑定 认领码」重新绑一次即可。"""
    if msg.system != "number_changed":
        return
    try:
        n = await bindings.unbind(msg.channel, msg.sender_id)
    except Exception:  # noqa: BLE001
        n = 0
    if n:
        await _notify_once(f"numchg:{msg.channel}:{base.sender_hash(msg.channel, msg.sender_id)}",
                           f"{base.CHANNEL_NAMES.get(msg.channel, msg.channel)} 上已绑定员工的号码 "
                           f"{base.mask_id(msg.sender_id)} 换号了：旧号码的绑定已自动解除，请提醒本人用新号码重新绑定。",
                           ttl=86400)


async def _bound_staff(msg: InboundMessage) -> dict[str, Any] | None:
    """对内模式下这个发信人是不是已绑定、在职的员工（查不到/停用/待审批 → None）。"""
    try:
        user = await bindings.lookup(msg.channel, msg.sender_id)
    except Exception:  # noqa: BLE001
        return None
    if not user or str(user.get("status") or "active") != "active":
        return None
    return user


def public_sid(msg: InboundMessage) -> str:
    """对外面会话号（Ann 的记忆键 / 预算会话键 / 污染标记键同一个）：通道 + 发信人哈希，不含原始 id。"""
    return f"{msg.channel}:{base.sender_hash(msg.channel, msg.sender_id)}"


def _omni_public(msg: InboundMessage, text: str, reply: str | None) -> None:
    """对外面一条客户消息 → 业务视图：①认这个渠道身份是哪位客户（WhatsApp 的号码是平台核实过的·按指纹）；
    ②记一条往来（谁 / 什么时候 / 哪个渠道 / 一句确定性摘要·**不放原文**·同一人 30 分钟一条）。
    丢后台、绝不影响回复；业务视图地基不在 / 关着 → 什么也不做。原文与原始 id 不出本层（shared/omni_link 只拿指纹与标签）。"""
    try:
        from poc_pharma.shared import omni_link
        if not omni_link.on():
            return
        lang = base.lang_of(text)
        r = str(reply or "")
        if wants_human(text):
            outcome = "handoff"
        elif T["gate"][lang] in r:
            outcome = "gated"
        elif T["unavailable"][lang] in r:
            outcome = "unavailable"
        else:
            outcome = "ai_replied" if r.strip() else ""
        kinds = [m.kind for m in msg.media if m.kind] or ["text"]
        if msg.text.strip() and msg.media:
            kinds = ["text", *kinds]

        async def _run() -> None:
            eid = await omni_link.home_eid()
            if eid is None:
                return
            wa = msg.channel == "whatsapp"
            lk = await omni_link.observe(eid, channel=msg.channel, uid=public_sid(msg),
                                         phone=msg.sender_id if wa else "", name=msg.sender_name,
                                         strong="verified" if wa else "")
            await omni_link.interaction(eid, channel=msg.channel, uid=public_sid(msg), direction="in", kinds=kinds,
                                        text=text, chars=len(msg.text.strip()), outcome=outcome,
                                        as_of=msg.ts or None, origin="concierge", link=lk)
            if outcome != "gated":   # C11-3 只抽客户说的话（广告 / 刷屏不抽）：话题预筛命中才进缓冲，静下来后台整理
                from poc_pharma.shared import biz_facts
                await biz_facts.enqueue(eid, channel=msg.channel, uid=public_sid(msg), text=text, as_of=msg.ts or None,
                                        phone=msg.sender_id if wa else "")
        omni_link.spawn(_run())
    except Exception:  # noqa: BLE001 - 接业务视图绝不反噬渠道主链路
        pass


async def _budget_hit(msg: InboundMessage) -> str:
    """对外客服当日预算 / 本会话这小时上限（与网页客服同一本账）。"" = 放行；判不了 → 放行（Ann 那边还会再判）。"""
    try:
        from poc_pharma.shared import kefu_budget
        hit = await kefu_budget.check(public_sid(msg))
    except Exception:  # noqa: BLE001
        return ""
    if not hit:
        return ""
    from poc_pharma.shared import kefu_budget as _kb
    return _kb.REPLY_DAY if hit == "day" else _kb.REPLY_SESSION


async def precheck(msg: InboundMessage, mode: str) -> str | None:
    """进 AI 之前的便宜闸：None=放行；""=静默丢弃（被临时屏蔽/刷量——回话等于给刷子反馈）；
    其它=直接回这句（对外通道全局限流 / 当日名额用完 / 员工发太快的提示）。放在「正在输入」之前，被拦的人看不到任何动静。

    ①已绑定员工（对内模式）不吃陌生人的 30 条封禁，按放宽的线限流、到线回一句提示并告警；
    ②对外模式先判当日预算——名额用完后原来每条还要过注入语义判断、垃圾判断、读文件、审查员，外人几个号能一直刷。"""
    staff = mode == "staff" and (await _bound_staff(msg)) is not None
    try:
        from poc_pharma.shared import abuse_guard
        if await abuse_guard.channel_inbound(msg.channel, msg.sender_id, staff=staff):
            if staff and await _first_in_window(f"slowhint:{msg.channel}:{msg.sender_id}", 300):
                return _staff_text("slow", msg.text)
            return ""
    except Exception:  # noqa: BLE001 - 防护绝不反噬主链路
        pass
    if mode == "public":
        if base.global_limited(msg.channel):
            return T["busy"][base.lang_of(msg.text)]
        hit = await _budget_hit(msg)
        if hit:
            return hit
    return None


async def _first_in_window(key: str, ttl: int) -> bool:
    """这一窗口第一次吗（通道层自己的缓存库连接；不通 → 进程内·认 TTL，过了窗口重新算第一次）。"""
    full = f"chan:once:{base.sender_hash('k', key)}"
    try:
        r = await base.redis()
        return bool(await r.set(full, "1", nx=True, ex=max(1, int(ttl))))
    except Exception:  # noqa: BLE001
        return base.mem_first(full, ttl)


async def _staff_media_policy(msg: InboundMessage) -> str:
    """对内模式下这条消息带的文件怎么办：read=照常下载识别（在职已绑定员工）；cap=下载识别但按人每小时限量
    （没绑账号、老板设了只读）；skip=不下载不识别（没绑账号的默认策略·停用·待审批·绑定待重新确认）。

    原来不管是谁，先下载、先占本机识别，最后才回「请先绑定」——陌生号码发几十个视频就能占满识别资源。"""
    try:
        user = await bindings.lookup(msg.channel, msg.sender_id)
    except Exception:  # noqa: BLE001
        user = None
    if user is None:
        return "cap" if base.unbound_policy(msg.channel) == "readonly" else "skip"
    if str(user.get("status") or "active") != "active" or bindings.needs_reconfirm(msg.channel, user):
        return "skip"
    return "read"


async def _handle(ad: Any, msg: InboundMessage, mode: str) -> None:
    lang = "zh" if mode == "staff" else base.lang_of(msg.text)
    early = await precheck(msg, mode)
    if early is not None:
        if early:
            await ad.send_text(msg, early)
        return
    cap_files = mode == "public"
    if mode == "staff" and msg.media:
        policy = await _staff_media_policy(msg)
        if policy == "skip":
            # 没绑账号（默认只回绑定指引）/ 停用 / 待审批 / 待重新确认：文件一律不下载、不识别，只看打的字——
            # 认领码照常认，其余照常回绑定指引 / 已停用 / 等审批等提示（staff_reply 里判）。
            quick = await staff_reply(msg, msg.text)
            if quick:
                await ad.send_text(msg, quick)
            return
        cap_files = policy == "cap"
    typing_task = asyncio.create_task(_typing_loop(ad, msg))
    ack_task = asyncio.create_task(_ack_later(ad, msg, lang))
    try:
        text, notes = await materialize(ad, msg, mode, cap_files=cap_files)
        if not text.strip():
            reply: str | None = "；".join(notes) if (notes and mode == "staff") else (
                notes[0] if notes and mode == "public" else T["media_fail"][lang])
        elif mode == "staff":
            reply = await staff_reply(msg, text)
            cap_note = T["files_cap"]["zh"]
            if reply and cap_note in notes:   # 只读陌生人超了每小时文件数：告诉他后面的文件没看
                reply = StaffReply(f"{reply}\n\n{cap_note}", list(getattr(reply, "attachments", None) or []))
        else:
            reply = await public_reply(msg, text)
            _omni_public(msg, text, reply)
            if notes and mode == "public" and reply:
                reply = f"{reply}\n\n{notes[0]}"
    finally:
        for t in (typing_task, ack_task):
            t.cancel()
    if reply:
        atts = list(getattr(reply, "attachments", None) or [])
        await ad.send_text(msg, reply)
        if atts:
            note = await deliver_files(ad, msg, atts)
            if note:
                await ad.send_text(msg, note)


class StaffReply(str):
    """员工面回复（文字）+ 本轮产出的文件（/ask 带回的 attachments）。文字照常发，文件由 deliver_files 发。"""
    attachments: list[dict[str, Any]]

    def __new__(cls, text: str, attachments: list[dict[str, Any]] | None = None) -> StaffReply:
        obj = super().__new__(cls, text)
        obj.attachments = list(attachments or [])
        return obj


async def deliver_files(ad: Any, msg: InboundMessage, atts: list[dict[str, Any]], *,
                        failed_out: list[dict[str, Any]] | None = None) -> str:
    """员工面产出的文件（报价单 / 合同 / PPT / 图）按平台能力发过去；发不了的 → 返回一句「去网页版下载」的提示。原来海外通道
    只取了 /ask 的文字，文件整个丢了，员工只看到「已生成」却拿不到。failed_out：传了就把没发出去的那几份原样追加进去（
    审批回执另有拿法·不用这句「再发一次」的提示）。"""
    import base64
    failed: list[str] = []
    send = getattr(ad, "send_file", None)
    for a in atts[:6]:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "文件").replace("/", "_")[:120]
        ok = False
        if send is not None and a.get("b64") and not a.get("too_large"):
            try:
                data = base64.b64decode(str(a["b64"]))
                ok = bool(await send(msg, name, data, str(a.get("mime") or "application/octet-stream")))
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            failed.append(name)
            if failed_out is not None:
                failed_out.append(a)
    if not failed:
        return ""
    lang = base.lang_of(msg.text) if (msg.text or "").strip() else "zh"
    return _staff_text("file", msg.text).format(n="」「".join(failed) if lang == "zh" else '", "'.join(failed))


# ── 媒体 → 文字（统一读取层：照片认字+图意 / 语音转写 / 视频转写+画面 / 文档全格式）──

def _frame(kind: str, content: str, name: str, lang: str) -> str:
    body = content.strip()[:12000]
    if lang == "zh":
        if kind == "voice":
            return f"用户语音说（语音转写，同音字按业务词理解）：{body}"
        label = {"image": "一张图片", "video": "一段视频", "audio": "一段音频"}.get(kind, f"文件「{name}」")
        return f"用户发来{label}，识别出的内容如下：\n{body}"
    if kind == "voice":
        return f"[Voice message from the customer, transcribed]: {body}"
    label = {"image": "an image", "video": "a video", "audio": "an audio clip"}.get(kind, f'a file "{name}"')
    return f"[The customer sent {label}; recognized content below]\n{body}"


def _files_per_hour() -> int:
    return max(0, base.env_int("CHANNEL_PUBLIC_FILES_PER_HOUR", 10))


async def _public_file_slots(msg: InboundMessage, want: int) -> int:
    """外人（对外模式的客户 / 对内模式没绑账号的只读陌生人）这一小时还能让本机识别几个文件（外人发的文件原来不限量，一个人连
    发几十个视频就能占满本机识别资源，员工自己的识别排在后面·对内只读陌生人同样限）。上限
    CHANNEL_PUBLIC_FILES_PER_HOUR；计数按发信人哈希；不通 → 进程内。"""
    cap = _files_per_hour()
    if cap <= 0 or want <= 0:
        return want
    import time as _time
    key = f"chan:files:{msg.channel}:{base.sender_hash(msg.channel, msg.sender_id)}:{int(_time.time() // 3600)}"
    try:
        r = await base.redis()
        used = int(await r.incrby(key, want))
        if used == want:
            await r.expire(key, 2 * 3600)
    except Exception:  # noqa: BLE001
        used = int(_FILE_MEM.get(key, 0)) + want
        if len(_FILE_MEM) > 5000:
            _FILE_MEM.clear()
        _FILE_MEM[key] = used
    before = used - want
    return max(0, min(want, cap - before))


_FILE_MEM: dict[str, int] = {}


async def materialize(ad: Any, msg: InboundMessage, mode: str,
                      cap_files: bool | None = None) -> tuple[str, list[str]]:
    """正文 + 媒体识别出的文字 → 一条文字消息（之后与打字消息走同一条链路）。

    对外模式：返回的 notes 只放给客户看的话（按客户语种）；读取层的技术说明不外露。当日名额用完的已在 precheck
    拦下（不下载不识别）；每人每小时文件数有上限，超出的文件不下载、不识别。
    cap_files：按人每小时限量（不给 = 对外模式才限；对内只读陌生人由 _handle 显式传 True）。"""
    parts: list[str] = [msg.text.strip()] if msg.text.strip() else []
    notes: list[str] = []
    items = msg.media[: (10 if msg.group_key else 3)]
    if (mode == "public" if cap_files is None else cap_files) and items:
        slots = await _public_file_slots(msg, len(items))
        if slots < len(items):
            notes.append(T["files_cap"]["zh" if mode == "staff" else base.lang_of(msg.text)])
        items = items[:slots]
    for item in items:
        try:
            async with _media_sem():
                raw, name = await asyncio.wait_for(ad.fetch_media(item), timeout=90)
        except Exception:  # noqa: BLE001 - 超时/网络
            raw, name = b"", ""
        if not raw:
            if mode == "staff":
                notes.append(T["media_fail"]["zh"])
            continue
        from poc_pharma.shared import universal_reader
        # 先查毒再识别（统一读取层 scan_first·永不抛）——拦下了不识别；对内告诉员工，对外不外露技术说明
        _scan = await universal_reader.scan_first(name, raw, source="channel")
        if _scan.get("blocked"):
            if mode == "staff":
                notes.append(str(_scan.get("message") or ""))
            continue
        try:
            content, rnotes = await asyncio.wait_for(
                universal_reader.read_any(name, raw, purpose="chat"),
                timeout=base.env_float("CHANNEL_MEDIA_READ_TIMEOUT", 180.0))
        except Exception:  # noqa: BLE001
            content, rnotes = "", []
        if content.strip():
            lang = "zh" if mode == "staff" else base.lang_of(msg.text or content)
            parts.append(_frame(item.kind, content, name, lang))
        elif mode == "staff":
            notes.extend(rnotes or [])
    return "\n\n".join(parts), notes


# ── 对内（staff）──

def _bind_prompt(channel: str) -> str:
    name = base.CHANNEL_NAMES.get(channel, channel)
    return (f"这里是本企业 AI 团队的内部 {name} 通道，需要先绑定账号才能派活："
            "请到中控台「员工管理」拿认领码，然后在这里发送「绑定 认领码」。")


async def ask_nova(text: str, operator: str, web_uid: str, chat_id: str, *, plan_only: bool = False) -> str:
    """转 Nova 分诊。返回 StaffReply（文字 + 本轮产出的文件）；失败 → 空串。
    plan_only=True：这一轮只出方案 / 建议（plan_mode 工具闸·只放行查询）——企业微信侧边栏推荐回复用；不传 = 请求体与原来逐字节一样。"""
    url = os.getenv("ORCHESTRATOR_URL", "http://localhost:8104/ask")
    try:
        from poc_pharma.shared import internal_auth
        payload: dict[str, Any] = {"message": text, "operator": operator, "web_uid": web_uid, "chat_id": chat_id}
        if plan_only:
            payload["plan_only"] = True
        async with base.http_client(timeout=300) as c:
            r = await c.post(url, json=payload,
                             headers=await internal_auth.headers())   # 内部服务令牌
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            reply = str(body.get("reply") or (body.get("detail") if r.status_code != 200 else "") or "")
            atts = [a for a in (body.get("attachments") or []) if isinstance(a, dict)] if r.status_code == 200 else []
            return StaffReply(reply, atts)
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 转 Nova 失败(忽略): {type(exc).__name__}")
        return ""


def _group_reply_allowed(msg: InboundMessage) -> bool:
    """群里能不能直接回结果：只有老板显式放行的群（`{通道}_GROUP_REPLY_CHATS=群号1,群号2`）。原来 Telegram 对内群里叫一声，经
    营数据就整群可见（群里可能有外人 / 合作方）。"""
    if not msg.is_group:
        return True
    allow = {x.strip() for x in base.env(f"{msg.channel.upper()}_GROUP_REPLY_CHATS").split(",") if x.strip()}
    return msg.conversation_id in allow


def _private_of(msg: InboundMessage) -> InboundMessage:
    """同一个人的私聊会话（Telegram 私聊会话号=用户 id·前提是本人先私聊过机器人）。"""
    import dataclasses
    return dataclasses.replace(msg, conversation_id=msg.sender_id, is_group=False, reply_to_msg="")


async def _deliver_private(msg: InboundMessage, reply: str) -> str:
    """群里叫的、结果不宜群发 → 私聊发给本人（Telegram 私聊会话号=用户 id·前提是本人先私聊过机器人）。
    发成功 → 群里只回「已私聊发你」；发不了 → 群里只回怎么开私聊，不带任何数据。"""
    ad = adapter(msg.channel)
    if ad is None:
        return _staff_text("dm_fail", msg.text)
    priv = _private_of(msg)
    try:
        ok = bool(await ad.send_text(priv, reply))
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        return _staff_text("dm_fail", msg.text)
    atts = list(getattr(reply, "attachments", None) or [])
    if atts:
        note = await deliver_files(ad, priv, atts)
        if note:
            await ad.send_text(priv, note)
    return _staff_text("dm_ok", msg.text)


def _reconfirm_prompt(channel: str, days: int) -> str:
    name = base.CHANNEL_NAMES.get(channel, channel)
    return (f"为了账号安全，这个 {name} 绑定已满 {days} 天，需要重新确认一次本人："
            "请到中控台「员工管理」重新拿认领码，然后在这里发送「绑定 认领码」。")


_DISABLED_REPLY = "你的账号已停用，暂时不能在这里使用 AI 同事；如有疑问请联系管理员。"


def staff_chat_id(msg: InboundMessage, *, readonly: bool = False) -> str:
    """对内会话号（Nova 的对话记忆 / 历史会话 / 审批单 / 污染标记都按它）。

    私聊按人。群里只有「老板放行在群里回结果」的群（`{通道}_GROUP_REPLY_CHATS`）、且发信人是已绑定员工时才按群共用（结
    果本来就发在群里）；群没放行（结果私聊本人）或发信人是只读陌生人时，按「群 + 本人」分开——原来一律按群取，历史会话
    那一行归第一个开口的人、6 小时内全群续写进去，A 能在历史会话里看到 B 私聊收到的结果（B 有权限而 A 没有的经营数据也
    在内），对话记忆全群共享，群里的外人能让 Nova 复述同事之前的结果。形如 `telegram-<16 位哈希>`（远短于审批单会话号
    列宽）。"""
    ch = msg.channel
    if not msg.is_group:
        who = msg.sender_id
    elif _group_reply_allowed(msg) and not readonly:
        who = msg.conversation_id
    else:
        who = f"{msg.conversation_id}|{msg.sender_id}"
    return f"{ch}-{base.sender_hash(ch, who)}"


async def staff_reply(msg: InboundMessage, text: str) -> str | None:
    ch = msg.channel
    # Argus 紧急锁定：锁着时除老板以外一律回「系统已临时锁定」（私聊回一句·群里不出声·认领绑定也不接）
    from poc_pharma.shared import lockdown
    if await lockdown.home_locked():
        _lu = await bindings.lookup(ch, msg.sender_id)
        if str((_lu or {}).get("role") or "") != "boss" or str((_lu or {}).get("status") or "active") != "active":
            return None if msg.is_group else lockdown.locked_staff_reply(base.lang_of(text))
    code = await bindings.detect_bind_code(text)
    if code:
        receipt = await bindings.do_bind(ch, code, msg.sender_id)
        return receipt if _group_reply_allowed(msg) else await _deliver_private(msg, receipt)
    from poc_pharma.shared import go_live, instance_gate, points
    if not instance_gate.is_active():
        return instance_gate.suspend_message()
    if not go_live.is_online():
        return go_live.offline_message()
    user = await bindings.lookup(ch, msg.sender_id)
    if user is not None and str(user.get("status") or "active") not in ("active", "pending"):
        # 停用（离职）账号：与飞书 / 企业微信同口径——一律不接，私聊回一句已停用、群里不出声。原来降成「没绑」——只读策略下照样能
        # 查公司资料，默认策略下回「请先绑定」（像是换个码就能接着用）。认领码在上面照常认。
        return None if msg.is_group else _DISABLED_REPLY
    if user is not None and bindings.needs_reconfirm(ch, user):
        return _reconfirm_prompt(ch, bindings.max_bind_days(ch))
    if user is None:
        if base.unbound_policy(ch) == "deny":
            # 同一个陌生号码 10 分钟内只回一次指引（别被当成回声机器人刷）；缓存库不通 → 进程内同样 10 分钟一次
            if await _first_in_window(f"bindhint:{ch}:{base.sender_hash(ch, msg.sender_id)}", 600):
                return _bind_prompt(ch)
            return None
        # 只读身份「通道:哈希」——rbac.is_stranger_readonly 认这个形状：不论权限管控开没开都按只读判、不能建审批单、不写自动记忆
        operator, web_uid, eid = f"{ch}:{base.sender_hash(ch, msg.sender_id)}", "", None
    else:
        if str(user.get("status") or "active") == "pending":
            return "你的账号还在等老板审批，审批通过后就能在这里派活了。"
        operator = str(user.get("feishu_open_id") or "")
        web_uid = str(user.get("user_id") or "")
        eid = user.get("enterprise_id")
    if eid and not points.is_projection_client():
        try:
            if not (await points.points_state(int(eid))).get("ok", True):
                return "本企业 AI 额度（积分）已用尽，请联系管理员充值后继续使用。"
        except Exception:  # noqa: BLE001 - 积分查询失败放行（与 operator_state 同口径 fail-open）
            pass
    chat_id = staff_chat_id(msg, readonly=user is None)
    try:   # 内部员工通道：只扫+告警不拦（同飞书/企业微信）；带上会话号 → 命中时给该会话打污染标记
        from poc_pharma.shared import injection_guard
        await injection_guard.inspect(text, source=f"{ch}_internal", chat_id=chat_id)
    except Exception:  # noqa: BLE001
        pass
    if msg.is_group:   # 「群聊里不让改价」原只对飞书打标记——海外通道群同样打（fail-open）
        try:
            from poc_pharma.feishu import colleague as _col
            await _col.mark_chat_kind(chat_id, "group")
        except Exception:  # noqa: BLE001
            pass
    # 审批回执要发回这条通道。群会话号按群算、群里人人共用——回信地址按「会话 × 本人账号」存，否则后叫机器人的人会把前一个人
    # 的地址盖掉（批完回执私聊给了别人）；群没放行的，回执也只私聊本人。
    await remember_route(chat_id, msg if _group_reply_allowed(msg) else _private_of(msg),
                         uid=web_uid if msg.is_group else "", group=msg.is_group)
    raw = await ask_nova(text, operator, web_uid, chat_id)
    atts = list(getattr(raw, "attachments", None) or [])
    reply = StaffReply(await _rx_scrub(str(raw or "")) or _staff_text("fallback", text), atts)
    if not _group_reply_allowed(msg):
        return await _deliver_private(msg, reply)
    return reply


# ── 对内会话的回信地址（海外通道发起的审批单，批完替他办了但结果发不回去）──
# 会话键是发送方哈希、反推不出原始 id——在本层记一份「这个会话怎么回」：原始 id 加密存 Redis、8 天过期
# （审批单 7 天内可核销），只在本层用（send_to_chat），原始 id 照旧不出本层。只记对内（staff）会话。
_ROUTE_KEY = "chan:route:"
_ROUTE_TTL = 8 * 86400


async def remember_route(chat_id: str, msg: InboundMessage, *, uid: str = "", group: bool = False) -> None:
    """记下「这个会话怎么回」。群会话（group=True）只按「会话 × 本人账号 uid」记，没有账号的人不记
    （没绑账号的发不了审批单·免得覆盖别人的地址）；私聊会话一人一个，按会话号记。"""
    if not chat_id or (group and not uid):
        return
    try:
        import json

        from poc_pharma.shared import field_crypto
        blob = field_crypto.encrypt(json.dumps(
            {"ch": msg.channel, "account": msg.account, "sender": msg.sender_id,
             "conv": msg.conversation_id, "group": bool(msg.is_group)}, ensure_ascii=False))
        r = await base.redis()
        await r.set(_ROUTE_KEY + chat_id + (f":u{uid}" if uid else ""), blob, ex=_ROUTE_TTL)
    except Exception:  # noqa: BLE001 - 记不下只影响审批回执（老板那边会收到「没能送达经办人」）
        pass


async def send_to_chat(chat_id: str, text: str, *, uid: Any = None) -> bool:
    """往一个对内会话（whatsapp-<哈希> 等）主动发一条（审批回执用）。没记过 / 通道没接通 / 发送失败 → False。绝不抛。
    uid=单子的发起人账号：先找「会话 × 本人」的地址（群里发起的单）；再找私聊会话的地址。群会话从不按会话号记，
    所以认不出本人时绝不会发给群里别的人。"""
    if not chat_id or not (text or "").strip():
        return False
    try:
        import json

        from poc_pharma.shared import field_crypto
        r = await base.redis()
        raw = await r.get(_ROUTE_KEY + chat_id + f":u{uid}") if uid else None
        if not raw:
            raw = await r.get(_ROUTE_KEY + chat_id)
        if not raw:
            return False
        d = json.loads(field_crypto.decrypt(raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)))
        ad = adapter(str(d.get("ch") or ""))
        if ad is None or not ad.configured():
            return False
        msg = InboundMessage(channel=str(d["ch"]), account=str(d.get("account") or ""),
                             sender_id=str(d.get("sender") or ""), conversation_id=str(d.get("conv") or ""),
                             is_group=bool(d.get("group")))
        return bool(await ad.send_text(msg, await _rx_scrub(text)))
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 主动发送失败(忽略): {type(exc).__name__}")
        return False


# ── 对外（public）──

def _concierge_url() -> str:
    explicit = base.env("CONCIERGE_CHANNEL_URL")
    if explicit:
        return explicit
    inner = base.env("CONCIERGE_URL") or "http://concierge:8000/ask"
    return re.sub(r"/ask/?$", "", inner) + "/channel/ask"


BUDGET_STATUS = 429   # Ann 那边判了「今日名额用完 / 本会话这小时超限」（回包带 budget 字段）


async def ask_ann(text: str, session_id: str) -> tuple[str, int]:
    """Ann 对外面（concierge 容器 /channel/ask·只走内网）。返回 (回复, 状态码)；网络异常 → ("", 0)。
    回包带 budget（名额用完的固定话术）→ 状态码记成 BUDGET_STATUS，出口直接原样发、不过审查员。"""
    try:
        from poc_pharma.shared import internal_auth
        async with base.http_client(timeout=180) as c:
            r = await c.post(_concierge_url(), json={"message": text[:4000], "session_id": session_id},
                             headers=await internal_auth.headers())   # 内部服务令牌
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            if r.status_code == 200 and body.get("budget"):
                return str(body.get("reply") or ""), BUDGET_STATUS
            return str(body.get("reply") or ""), r.status_code
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 调对外客服失败(忽略): {type(exc).__name__}")
        return "", 0


async def _rx_scrub(text: str) -> str:
    if not text:
        return text
    try:
        from poc_pharma.shared.rx_scrub import scrub_text
        return await scrub_text(text)
    except Exception:  # noqa: BLE001 - 承重门在上游，这里是纵深
        return text


def _human_contact() -> str:
    return base.env("CHANNEL_HUMAN_CONTACT")[:200]


def _handoff_text(lang: str) -> str:
    from poc_pharma.agents.concierge import external_gate
    return external_gate.handoff_text(lang, _human_contact())


async def _notify_once(key: str, text: str, ttl: int = 3600, *, home: bool = False) -> None:
    """同一件事一小时只喊一次老板（防刷屏）。Redis 不通 → 退进程内去重（原来「照发」——外人一刷就是告警风暴）。home=True：对外
    客服面的事（客户在咨询但答不了）——带上本机自家企业号（单租户=本机那一家，结果与原来一样·中央多租户下不带企业号会被
    整条丢掉）。"""
    if not await _first_in_window(f"notified:{key}", ttl):
        return
    try:
        from poc_pharma.shared import ops_notify
        if home:
            from poc_pharma.shared import tenant
            await ops_notify.notify_oncall(text, eid=await tenant.home_eid())
        else:
            await ops_notify.notify_oncall(text)
    except Exception:  # noqa: BLE001
        pass


async def _handoff(msg: InboundMessage, text: str) -> None:
    """客户要找真人：通知同事 + 记一条外部线索（与网页客服同一套·external_gate.notify_handoff）。内部通知里只放打码身份（不放
    客户昵称——昵称是客户自己起的，属外部数据）；原话标成「外部数据」；同一会话一小时只喊一次、只记一条。WhatsApp 的号
    码记在哪（飞书线索台账 / 老板通知中心 / 没记上）按实际写（原来固定写「已记进外部线索台账」，没接飞书的实例里其实没
    人看得到）。"""
    ch = msg.channel
    name = base.CHANNEL_NAMES.get(ch, ch)
    who = base.mask_id(msg.sender_id)
    # 线索台账（给销售跟进用·不是推送通知）：WhatsApp 记号码；其它平台记打码 id + 截短的昵称，方便在平台收件箱里找到人
    nick = " ".join((msg.sender_name or "").split())[:30]
    contact = f"+{msg.sender_id}" if ch == "whatsapp" else f"{name}:{who}" + (f"（昵称：{nick}）" if nick else "")
    from poc_pharma.agents.concierge import external_gate
    await external_gate.notify_handoff(source=name, who=who, text=text, session_id=public_sid(msg),
                                       contact=contact, once=_first_in_window,
                                       contact_label="客户的 WhatsApp 号码" if ch == "whatsapp" else "")


async def _own_points_ok() -> bool:
    """自托管（本机计费权威）才看本企业积分；投射态由中央网关 402 把关。fail-open。判定搬到 kefu_budget.points_ok（网页 /chat
    与这里同一道对外面积分闸），这里只转一手（名字留给测试打桩）。"""
    from poc_pharma.shared import kefu_budget
    return await kefu_budget.points_ok()


async def _with_disclosure(msg: InboundMessage, reply: str, lang: str) -> str:
    """第一次对话先说明「我是 AI」（各地法规常见要求·Messenger 政策：法律要求时须在会话开头说明）。"""
    if base.env("CHANNEL_AI_DISCLOSURE", "1") == "0":
        return reply
    key = f"chan:hello:{msg.channel}:{msg.account}:{base.sender_hash(msg.channel, msg.sender_id)}"
    first = True
    try:
        r = await base.redis()
        first = bool(await r.set(key, "1", nx=True, ex=30 * 86400))
    except Exception:  # noqa: BLE001
        first = base.mem_first(key, 30 * 86400)
    return f"{T['disclosure'][lang]}\n\n{reply}" if first else reply


async def public_reply(msg: InboundMessage, text: str) -> str | None:
    """对外回复（刷量/全局限流已在 precheck 过；这里从软停门开始）。"""
    ch = msg.channel
    lang = base.lang_of(text)
    from poc_pharma.shared import abuse_guard, go_live, instance_gate
    # 停用/未上线：不露内部停机话术。计费只按积分：对外客服不再看月度许可（instance_gate.is_active 里的license_ok），只看厂
    # 商停用 / 封禁——与网页 /chat、Ann 那边 /channel/ask 同一判定。
    if instance_gate.is_suspended() or not go_live.is_online():
        return await _with_disclosure(msg, T["unavailable"][lang], lang)
    # Argus 紧急锁定：对外客服暂停（固定话术·不进大模型）
    from poc_pharma.shared import lockdown
    if await lockdown.home_locked():
        return await _with_disclosure(msg, lockdown.PUBLIC_PAUSED.get(lang) or lockdown.PUBLIC_PAUSED["zh"], lang)
    if not await _own_points_ok():
        await _notify_once(f"points:{ch}", f"{base.CHANNEL_NAMES.get(ch, ch)} 有客户在咨询，但本企业 AI 额度"
                                           "（积分）已用尽，AI 客服暂停答复，请尽快充值。", home=True)
        return await _with_disclosure(msg, f"{T['unavailable'][lang]}\n{_handoff_text(lang)}", lang)
    session_id = public_sid(msg)
    # ① 注入防护（对外不可信面=拦截口径：恶意片段中和后再喂模型；命中计入该发送方的套话次数；
    #    带上会话号 → 命中时给这段对外会话打污染标记，记忆/沉淀管道见标记跳过）
    ask_text = text
    try:
        from poc_pharma.shared import injection_guard
        from poc_pharma.shared.feature_flags import ff
        verdict = await injection_guard.inspect(text, source=f"concierge:{ch}", chat_id=session_id)
        if verdict.risk != "none":
            await abuse_guard.note_channel(ch, "ann_probe", msg.sender_id)
        if verdict.blocked() and ff("INJECTION_GUARD") and injection_guard.enforce_for(f"concierge:{ch}"):
            ask_text = injection_guard.neutralize(text)
    except Exception:  # noqa: BLE001 防护绝不反噬主链路
        pass
    # ② 明确要找真人：不进模型，直接转人工
    if wants_human(text):
        await _handoff(msg, ask_text)
        return await _with_disclosure(msg, _handoff_text(lang), lang)
    # ③ 垃圾/辱骂前置（Jev·拿不准=照常进 Ann）
    handoff = False
    try:
        from poc_pharma.shared.judge_slots import kefu_gate
        g = await kefu_gate(ask_text)
        if g.get("gate") in ("spam", "abuse"):
            return await _with_disclosure(msg, T["gate"][lang], lang)
        handoff = g.get("wants_human") is True
    except Exception:  # noqa: BLE001 判断层非承重
        handoff = False
    # ④ Ann 对外面
    reply, status = await ask_ann(ask_text, session_id)
    if status == BUDGET_STATUS and reply.strip():
        return reply          # 名额用完：固定话术原样发（不过审查员、不再花一次大模型、不转人工）
    if status != 200 or not reply.strip():
        await _notify_once(f"ann_down:{ch}:{status}",
                           f"{base.CHANNEL_NAMES.get(ch, ch)} 有客户在咨询，但 AI 客服暂时没能答复"
                           f"（{'已停用或积分已用尽' if status == 402 else '服务未就绪'}），请同事留意人工跟进。", home=True)
        return await _with_disclosure(msg, f"{T['unavailable'][lang]}\n{_handoff_text(lang)}", lang)
    # ⑤ 出口：审查员（Ann 强制审·用量计入对外客服当日预算；固定话术不审）→ 藏模型/内部术语 → 受管制品类抹价（纵深）
    from poc_pharma.agents.concierge.external_gate import is_fixed_reply
    if not is_fixed_reply(reply):
        try:
            from poc_pharma.shared import output_reviewer
            reply = await output_reviewer.review(ask_text, reply, agent="concierge", kefu=True)
        except Exception:  # noqa: BLE001
            pass
    try:
        from poc_pharma.shared.identity_guard import scrub
        scrubbed = scrub(reply)
        if scrubbed != reply:
            await abuse_guard.note_channel(ch, "ann_probe", msg.sender_id)
        reply = scrubbed
    except Exception:  # noqa: BLE001
        pass
    reply = await _rx_scrub(reply)
    if handoff:
        await _handoff(msg, ask_text)
        reply = f"{reply}\n\n{_handoff_text(lang)}"
    return await _with_disclosure(msg, reply, lang)


# ── 回调入口（main.py 只做一行转发）──

async def handle_telegram(raw: bytes, secret_header: str) -> tuple[int, str]:
    if not telegram.verify_secret(secret_header):
        base.bump("telegram", "verify_fail")
        return 403, "bad secret"
    payload = meta.parse_body(raw)
    if payload is None:
        return 400, "bad request"
    upd = payload.get("update_id")
    if upd is not None and await base.seen_before(f"telegram:upd:{upd}"):
        return 200, "ok"
    try:
        t = asyncio.get_running_loop().create_task(_telegram_bg(payload))
        _TASKS.add(t)
        t.add_done_callback(_TASKS.discard)
    except RuntimeError:
        pass
    return 200, "ok"


async def _telegram_bg(payload: dict[str, Any]) -> None:
    """后台：没配用户名先 getMe 取一次（群里判 @ 要用），再解析处理——不拖慢回调应答。"""
    try:
        await telegram.ensure_me()
    except Exception:  # noqa: BLE001
        pass
    for m in ADAPTERS["telegram"].parse(payload):
        if m.group_key:
            await _album_add(m)
        else:
            await process(m)


# ── Telegram 相册：同一组（media_group_id）的几张图平台是分开推的——原来每张各算一条消息，各回一次、各花一次。
#    现在第一张到了等一小会儿（TELEGRAM_ALBUM_WAIT_SEC·默认 1.5 秒），同组后到的并进来，合成一条处理一次。──
_ALBUMS: dict[str, list[InboundMessage]] = {}


def _album_wait() -> float:
    return max(0.0, min(10.0, base.env_float("TELEGRAM_ALBUM_WAIT_SEC", 1.5)))


def merge_album(msgs: list[InboundMessage]) -> InboundMessage:
    """同组消息合一：按平台消息号排序；文字（相册说明通常只在第一张）拼起来；媒体全收（最多 10 个）。"""
    def _order(m: InboundMessage) -> int:
        return int(m.reply_to_msg) if str(m.reply_to_msg).isdigit() else 0
    ms = sorted(msgs, key=_order)
    head = ms[0]
    texts = [m.text.strip() for m in ms if m.text.strip()]
    media = [it for m in ms for it in m.media][:10]
    import dataclasses
    return dataclasses.replace(head, text="\n".join(dict.fromkeys(texts)), media=media,
                               addressed=any(m.addressed for m in ms))


async def _album_add(m: InboundMessage) -> None:
    key = f"{m.channel}:{m.account}:{m.conversation_id}:{m.group_key}"
    box = _ALBUMS.get(key)
    if box is not None:
        box.append(m)
        return
    if len(_ALBUMS) > 1000:          # 防无界增长（正常情况下每组几秒内就清掉）
        _ALBUMS.clear()
    _ALBUMS[key] = [m]
    await asyncio.sleep(_album_wait())
    msgs = _ALBUMS.pop(key, [m])
    await process(merge_album(msgs))
