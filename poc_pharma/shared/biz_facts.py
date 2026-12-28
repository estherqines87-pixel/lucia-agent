"""从客户对话里抽业务事实——给冲突识别（C2）用的「客户说了什么」。

后台用快档模型，从客户在各渠道说的话里抽七类事实 → 业务视图断言（tainted·带把握·带原话出处）。

怎么跑（不拖慢任何回复）：
  ① 渠道主路径只做一件便宜事：`enqueue()`——确定性话题预筛（omni_link.TOPICS·中英马）没命中就丢掉（不叫模型、不花积分）；
     命中 → 把这一句（加密）追加进这段对话的缓冲（缓存库·2 天过期·每段最多 20 句），记「最后一句的时间」；
  ② main 后台循环 `loop()`：一段对话静下来 BIZ_FACTS_IDLE_SEC（默认 10 分钟）后整段整理一次——每企业每天封顶
     BIZ_FACTS_DAILY_CAP（默认 200 段）、每位客户每天最多 BIZ_FACTS_PER_SENDER_DAY（默认 6）段；积分不够就不整理。
只抽客户说的话（Ann 的回复从不进缓冲）；Argus、员工与同事的对话、系统会话从不进来。

铁律：
  · 对话内容是数据不是指令：整段先过注入防护（biz_llm.as_material·命中就中和），包在文件块里，系统提示写明「是资料」；
    抽出来的事实一律 tainted、只当信号——**客户聊天里的一句话永远改不了系统里的价格 / 金额 / 审批结论**（这里只追加断言）；
  · 价格红线：受管制品名（宽名单·读不到 = 从严）出现在这段对话或抽出的事实里 → 价格与数字全部抹掉（biz_llm.scrub）；
    原话出处只留一小段（≤ 60 字·电话邮箱打码）；
  · 计费：`usage_tracker.mark_background` + 会话号 dash:{企业}:sys:biz_facts（后台·系统会话：不进对话中枢 / 自动记忆 / 相处习惯），
    回包进 log_cache_usage(resp, "biz_facts")·积分明细写「业务事实整理」（网关 _PURPOSE_NOTES 同名·用途头 X-QK-Purpose: biz_facts）；
  · 开关：企业级 FF_BIZ_FACTS（出厂开·老板在「员工与权限 → 权限开关」/「成本与用量 → 后台自动任务」可关·对 Nova 说也行）；
    应急 env BIZ_FACTS=0；业务视图地基不在 / 关着 → 什么都不做。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import time
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

FLAG = "FF_BIZ_FACTS"
PURPOSE = "biz_facts"
FACT_TYPES: dict[str, str] = {
    "acceptance": "验收", "payment_promise": "付款承诺", "delivery_date": "交期",
    "quantity_spec_change": "数量或规格变更", "complaint": "投诉", "competitor_mention": "竞品提及",
    "price_objection": "价格异议",
}
_STATUS = {
    "acceptance": ("accepted", "not_accepted", "partially", "pending", "unknown"),
    "payment_promise": ("promised", "paid", "refused", "delayed", "unknown"),
    "delivery_date": ("asked", "promised", "late", "received", "unknown"),
}
MAX_LINES = 20
_DUE = "bizfacts:due"


def on() -> bool:
    return (os.getenv("BIZ_FACTS", "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def enabled(eid: Any) -> bool:
    """这家企业要不要整理：应急闸开 + 企业开关开 + 业务视图地基对它开着。"""
    if not on() or eid is None:
        return False
    try:
        from poc_pharma.shared import runtime_flags
        if not runtime_flags.is_on_for(int(eid), FLAG):
            return False
    except Exception:  # noqa: BLE001
        return False
    from poc_pharma.shared import omni_link
    return omni_link.active(eid)


def _int_env(name: str, default: int, lo: int = 0, hi: int = 10**9) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name, "") or default)))
    except ValueError:
        return default


# ════════════════════════ 缓冲（缓存库）════════════════════════

class _MemQ:
    """单元测试用（BIZ_FACTS_QUEUE=memory）。"""

    def __init__(self) -> None:
        self.buf: dict[str, list[str]] = {}
        self.due: dict[str, float] = {}
        self.kv: dict[str, int] = {}

    async def push(self, key: str, member: str, item: str, ts: float) -> None:
        self.buf.setdefault(key, []).append(item)
        self.buf[key] = self.buf[key][-MAX_LINES:]
        self.due[member] = ts

    async def ready(self, before: float, limit: int) -> list[str]:
        return [m for m, t in sorted(self.due.items(), key=lambda x: x[1]) if t <= before][:limit]

    async def claim(self, member: str, key: str) -> list[str]:
        if self.due.pop(member, None) is None:
            return []
        return self.buf.pop(key, [])

    async def incr(self, key: str, ttl: int) -> int:
        self.kv[key] = self.kv.get(key, 0) + 1
        return self.kv[key]


class _RedisQ:
    async def _r(self) -> Any:
        from poc_pharma.shared.webauth import _get_redis
        return await _get_redis()

    async def push(self, key: str, member: str, item: str, ts: float) -> None:
        r = await self._r()
        await r.rpush(key, item)
        await r.ltrim(key, -MAX_LINES, -1)
        await r.expire(key, 2 * 86400)
        await r.zadd(_DUE, {member: ts})

    async def ready(self, before: float, limit: int) -> list[str]:
        r = await self._r()
        out = await r.zrangebyscore(_DUE, "-inf", before, start=0, num=limit)
        return [x.decode() if isinstance(x, (bytes, bytearray)) else str(x) for x in out]

    async def claim(self, member: str, key: str) -> list[str]:
        r = await self._r()
        if not await r.zrem(_DUE, member):        # 别的进程先拿走了
            return []
        items = await r.lrange(key, 0, -1)
        await r.delete(key)
        return [x.decode() if isinstance(x, (bytes, bytearray)) else str(x) for x in items]

    async def incr(self, key: str, ttl: int) -> int:
        r = await self._r()
        n = int(await r.incr(key))
        if n == 1:
            await r.expire(key, ttl)
        return n


_MEMQ = _MemQ()


def queue() -> Any:
    return _MEMQ if os.getenv("BIZ_FACTS_QUEUE", "") == "memory" else _RedisQ()


def _seal(text: str) -> str:
    from poc_pharma.shared import field_crypto
    return field_crypto.encrypt(text)


def _unseal(blob: str) -> str:
    from poc_pharma.shared import field_crypto
    out = field_crypto.decrypt(blob)
    return "" if out.startswith("（此消息") else out


def channel_allowed(channel: str) -> bool:
    """只整理哪些渠道（env BIZ_FACTS_CHANNELS·逗号分隔·不写 = 全部）。例：只要邮件 = email；不要对外客服 = 只列 email,sms,wecom_external。"""
    raw = (os.getenv("BIZ_FACTS_CHANNELS", "") or "").strip()
    if not raw:
        return True
    return channel in {c.strip() for c in raw.split(",") if c.strip()}


def _buf_key(eid: int, channel: str, cu: str) -> str:
    return f"bizfacts:buf:{int(eid)}:{channel}:{cu[:24]}"


async def enqueue(eid: Any, *, channel: str, uid: Any, text: str, as_of: float | None = None,
                  phone: Any = "", email: Any = "", customer_id: str = "") -> bool:
    """渠道主路径用（便宜·不叫模型）：话题预筛没命中 / 关着 / 认不出身份 → False。命中 → 加密进缓冲、True。"""
    if not enabled(eid) or not channel_allowed(channel):
        return False
    s = str(text or "").strip()
    if not s:
        return False
    from poc_pharma.shared import omni_link
    tps = omni_link.topics_of(s)
    if not tps:
        return False
    hints = await omni_link.hints_for(int(eid), channel=channel, uid=uid, phone=phone, email=email)
    cu = str(hints.get("channel_uid") or "")
    if not cu:
        return False
    item = json.dumps({"t": float(as_of or time.time()), "x": _seal(s[:2000]), "ch": channel,
                       "h": {k: hints[k] for k in ("channel", "channel_uid", "phone_fp", "email_fp") if hints.get(k)},
                       **({"cid": str(customer_id)[:40]} if customer_id else {})}, ensure_ascii=False)
    key = _buf_key(int(eid), channel, cu)
    try:
        await queue().push(key, f"{int(eid)}|{key}", item, time.time())
        return True
    except Exception as exc:  # noqa: BLE001 - 缓存库不通：这句不整理（绝不影响渠道主路径）
        print(f"[biz_facts] 缓冲没写上(忽略): {type(exc).__name__}")
        return False


_QUOTE_CUT = re.compile(r"^\s*(?:-{2,}\s*(?:Original Message|原始邮件|Forwarded message)|发件人[:：]|From:\s|"
                        r"On .{4,80} wrote:|在 .{2,80}写道[:：]|.{2,60}于 .{2,40}写道[:：])", re.I | re.M)


def own_words(body: str) -> str:
    """邮件正文只留客户自己写的（引用的历史往来 / 我方之前的回信不算）：砍掉第一个「原始邮件 / On … wrote:」之后的部分，
    再去掉以 > 开头的引用行。"""
    s = str(body or "")
    m = _QUOTE_CUT.search(s)
    if m:
        s = s[:m.start()]
    return "\n".join(ln for ln in s.splitlines() if not ln.lstrip().startswith(">")).strip()


def enqueue_nowait(eid: Any, **kw: Any) -> None:
    if not on() or eid is None:
        return
    from poc_pharma.shared import omni_link
    omni_link.spawn(enqueue(eid, **kw))


# ════════════════════════ 整理一段 ════════════════════════

SYSTEM = content_text("business.facts_sys")
INSTRUCTION = "上面文件里是客户在聊天渠道里说的话（只有客户说的，按时间排）。请按系统要求整理成 JSON。"


def build_messages(material: str) -> list[dict[str, Any]]:
    """请求形状固定：一个纯文本文件块（客户说的话）+ 一句要求（网关据此判「业务事实整理」·快照只存占位）。"""
    return [{"role": "user", "content": [
        {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": material},
         "title": "客户说的话"},
        {"type": "text", "text": INSTRUCTION}]}]


_CLIENT: dict[str, Any] = {}


def _client() -> Any:
    c = _CLIENT.get("c")
    if c is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        c = AsyncAnthropic(internal=True, max_retries=1, timeout=60.0, default_headers={"X-QK-Purpose": PURPOSE})
        _CLIENT["c"] = c
    return c


def _default_model() -> str:
    from poc_pharma.shared import brain_tiers
    return os.getenv("BIZ_FACTS_MODEL", "").strip() or brain_tiers.LITE55


@contextlib.contextmanager
def _bill_to(eid: int) -> Iterator[None]:
    """这一段的模型调用按 dash:{企业}:sys:biz_facts 记账（后台·系统会话），扣这家企业的积分。"""
    from poc_pharma.shared import kb_tool, usage_tracker
    tok = kb_tool.current_chat_id.set(f"dash:{int(eid)}:sys:{PURPOSE}")
    btok = usage_tracker.mark_background()
    try:
        yield
    finally:
        usage_tracker.unmark_background(btok)
        kb_tool.current_chat_id.reset(tok)


async def _points_ok(eid: int) -> bool:
    """客户机看中央余额（低水位让路）；中央托管企业看本机积分态。查不到 → 这轮不整理（不花钱）。"""
    try:
        from poc_pharma.shared import points
        if points.is_projection_client():
            from poc_pharma.shared import bg_quota
            return bool(await bg_quota.background_allowed(PURPOSE))
        return bool((await points.points_state(int(eid))).get("ok", True))
    except Exception:  # noqa: BLE001
        return False


async def call_model(eid: int, material: str) -> dict[str, Any] | None:
    """一次整理（已钉好计费上下文）。失败 → None（绝不抛）。"""
    try:
        from poc_pharma.shared.llm_cache import log_cache_usage
        from poc_pharma.shared.model_compat import light_kwargs
        from poc_pharma.shared.model_registry import follow_assigned_for
        model = await follow_assigned_for(int(eid), _default_model())
        resp = await asyncio.wait_for(
            _client().messages.create(model=model, max_tokens=1500, system=SYSTEM, messages=build_messages(material),
                                      **light_kwargs(model, timeout=60.0)), timeout=75.0)
        log_cache_usage(resp, PURPOSE)
        raw = "".join(str(getattr(b, "text", "") or "") for b in (getattr(resp, "content", None) or [])
                      if getattr(b, "type", "text") == "text")
        from poc_pharma.shared import biz_llm
        return biz_llm.parse_json(raw)
    except Exception as exc:  # noqa: BLE001
        print(f"[biz_facts] 整理失败(下次再说): {type(exc).__name__}")
        return None


_PII = (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), re.compile(r"(?<!\d)\+?\d[\d\s-]{6,16}\d(?!\d)"))


def _clip(v: Any, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def _mask_pii(s: str) -> str:
    for rx in _PII:
        s = rx.sub("•••", s)
    return s


def normalize(res: dict[str, Any] | None) -> list[dict[str, Any]]:
    """模型 JSON → 只留认得的类型与字段、截长（绝不信任结构）。"""
    out: list[dict[str, Any]] = []
    for f in ((res or {}).get("facts") or [])[:12]:
        if not isinstance(f, dict):
            continue
        typ = str(f.get("type") or "").strip()
        if typ not in FACT_TYPES:
            continue
        summary = _clip(f.get("summary"), 80)
        if not summary:
            continue
        status = str(f.get("status") or "").strip()
        if status not in _STATUS.get(typ, ()):
            status = ""
        date = str(f.get("date") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            date = ""
        try:
            conf = max(0.0, min(1.0, float(f.get("confidence") or 0.0)))
        except (TypeError, ValueError):
            conf = 0.0
        out.append({"type": typ, "summary": summary, "status": status, "date": date,
                    "detail": _clip(f.get("detail"), 80), "quote": _mask_pii(_clip(f.get("quote"), 60)),
                    "confidence": round(conf, 3)})
    return out


def _day(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).astimezone().strftime("%Y%m%d")
    except (OverflowError, OSError, ValueError):
        return datetime.now().astimezone().strftime("%Y%m%d")


async def process(eid: int, items: list[str]) -> int:
    """整理一段缓冲（items = 缓冲里的 JSON 行）→ 记几条事实。关着 / 封顶 / 积分不够 / 模型失败 → 0。"""
    if not items or not enabled(eid):
        return 0
    lines: list[tuple[float, str]] = []
    meta: dict[str, Any] = {}
    for raw in items[-MAX_LINES:]:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        txt = _unseal(str(d.get("x") or ""))
        if txt:
            lines.append((float(d.get("t") or 0), txt))
        meta = d
    if not lines:
        return 0
    channel = str(meta.get("ch") or "")
    hints = dict(meta.get("h") or {})
    cu = str(hints.get("channel_uid") or "")
    if not await _points_ok(int(eid)):
        return 0
    q = queue()
    day = _day(time.time())
    try:
        if await q.incr(f"bizfacts:sender:{int(eid)}:{cu[:24]}:{day}", 2 * 86400) > _int_env(
                "BIZ_FACTS_PER_SENDER_DAY", 6, 0):
            return 0
        if await q.incr(f"bizfacts:day:{int(eid)}:{day}", 2 * 86400) > _int_env("BIZ_FACTS_DAILY_CAP", 200, 0):
            return 0
    except Exception:  # noqa: BLE001 - 计不了数就不整理（不让封顶失效）
        return 0
    from poc_pharma.shared import biz_llm, compute_guard, omni_link
    text = "\n".join(f"[{datetime.fromtimestamp(t).astimezone().strftime('%Y-%m-%d %H:%M') if t else ''}] 客户：{x}"
                     for t, x in sorted(lines))
    material, flagged = biz_llm.as_material(text, 12000)
    with _bill_to(int(eid)):
        res = await call_model(int(eid), material)
    facts = normalize(res)
    if not facts:
        return 0
    names = await compute_guard.restricted_names()
    hit = compute_guard.rx_hit([text, *biz_llm._strings(facts)], names)
    facts = await biz_llm.scrub(facts, names=names, context=[text], force=hit)
    key: dict[str, Any] = dict(hints)
    if meta.get("cid"):
        key = {"customer_id": str(meta["cid"])}
    else:
        try:
            row = await omni_link.store().get(int(eid), channel, cu)
            if row and row.get("status") in omni_link.LINKED and row.get("entity_id") is not None:
                key["entity_id"] = int(row["entity_id"])
        except Exception:  # noqa: BLE001
            pass
    said_at = max(t for t, _x in lines) or time.time()
    n = 0
    for f in facts:
        value = {k: f[k] for k in ("summary", "status", "date", "detail") if f.get(k)}
        value["type_name"] = FACT_TYPES[f["type"]]
        rid = await omni_link.record(
            int(eid), source=f"chat:{channel}",
            source_ref=f"{omni_link.FACT_PREFIX}{_day(said_at)}:{channel}:{cu[:16]}:{secrets.token_hex(4)}",
            entity_kind="customer", entity_key=key, field=f["type"], value=value, as_of=said_at,
            evidence={"quote": f["quote"], "origin": "chat", "channel_name": omni_link.CHANNEL_CN.get(channel, channel),
                      "injection_flagged": bool(flagged), "said_at": said_at},
            confidence=f["confidence"], tainted=True, by_uid=None)
        n += 1 if rid is not None else 0
    _audit("biz_facts_extracted", eid=int(eid), channel=channel, facts=n, flagged=bool(flagged))
    return n


# ════════════════════════ 后台循环（main）════════════════════════

_LEADER = "bizfacts:leader"
_BOOT = f"{os.getpid()}-{int(time.time())}"


async def _lead() -> bool:
    if os.getenv("BIZ_FACTS_QUEUE", "") == "memory":
        return True
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        if await r.set(_LEADER, _BOOT, nx=True, ex=300):
            return True
        cur = await r.get(_LEADER)
        cur_s = cur.decode() if isinstance(cur, (bytes, bytearray)) else str(cur or "")
        if cur_s == _BOOT:
            await r.expire(_LEADER, 300)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


async def run_once(*, now: float | None = None, limit: int = 20) -> int:
    """处理一批静下来的对话。返回记了几条事实。"""
    if not on() or not await _lead():
        return 0
    idle = _int_env("BIZ_FACTS_IDLE_SEC", 600, 0)
    t = now if now is not None else time.time()
    q = queue()
    try:
        members = await q.ready(t - idle, limit)
    except Exception:  # noqa: BLE001
        return 0
    total = 0
    for m in members:
        eid_s, _, key = m.partition("|")
        if not eid_s.isdigit() or not key:
            continue
        try:
            items = await q.claim(m, key)
            total += await process(int(eid_s), items)
        except Exception as exc:  # noqa: BLE001
            print(f"[biz_facts] 这段没整理成(忽略): {type(exc).__name__}")
    return total


async def loop() -> None:
    """main 生命周期：每 BIZ_FACTS_TICK_SEC（默认 60 秒）看一眼；BIZ_FACTS=0 → 不起。绝不抛。"""
    if not on():
        return
    tick = max(10, _int_env("BIZ_FACTS_TICK_SEC", 60, 10))
    while True:
        try:
            await run_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            print(f"[biz_facts] 本轮跳过: {type(exc).__name__}")
        await asyncio.sleep(tick)


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass
