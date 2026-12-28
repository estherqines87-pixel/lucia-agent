"""快速判断模型统一客户端。

接的是 TypeSafe AI 的 Jev（System One 模型）：**只答选择题、不生成文字**——给它一段「状态」和
若干「带选项的问题」，它回每个选项的概率（choice / score 另带 confidence）。价格按输入 token
计（$0.042 / 百万·输出免费），速度毫秒级。接口与聊天模型不是一个形状，所以不走
llm_openai_adapter，这里单独一个薄客户端。

本模块是全系统**唯一**出口（各落点在 judge_slots.py 里只组问题、不碰 HTTP）。四条铁律：
1. **非承重**：价格红线 / 合规 / 风控放行永远是代码判定；本模块任何结果只能让系统「更谨慎」
   （多审一道、多留一笔痕），绝不能让系统「更放松」——落点侧用 decide_* 的门槛兜，拿不准=None。
2. **fail-open 回现行**：没配 key / 超时 / 4xx / 5xx / 解析失败 → Verdict(ok=False)，调用方照旧走
   原来的路（大模型或正则），绝不因它停摆。超时默认 1.5s，不重试。
3. **送出去的先脱敏**：手机 / 身份证 / 邮箱 / 银行卡 / open_id / 密钥形状一律打码；只送判断所需
   的片段（上限 _STATE_CLIP 字）。价格金额**不抹**（「要不要审批」正要看金额）。
4. **进账本**：按真实 token 走 usage_tracker.record_judge（独立家族 jev·不碰大脑余额水位）。

中继：钥匙只在中央。客户实例本机没钥匙、但接着中央（`SOUL_REMOTE_URL`+实例令牌）→ 同一份请求改发中央 `/judge/ask`，中
央拿钥匙去问、按企业扣积分（中央是唯一计费方·客户机本地不扣）。`JEV_RELAY=0` 可关。中继超时多给 `JEV_RELAY_EXTRA_S`（
默认 0.6 秒）往返余量（中央上游等待比客户端短，客户端放弃后中央不再扣）；熔断/fail-open 同一套，但只把「中央/上游不可
用」类（401/402/403/429/5xx/超时/连不上）计入熔断，请求本身有问题（400/413/422）不计（审计 C/D /5）。公网客服落点带
`x-qk-judge-src: public` 走中央单独限额。

开关：`TYPESAFE_API_KEY` 没配且没接中央=整体静默；`FF_JEV`（默认开）总闸；`FF_JEV_<SLOT>`（默认开）
按落点关。全部走 runtime_flags.is_on → 老板企业覆盖 / Redis / env 三层都认。
"""
from __future__ import annotations

import asyncio
import contextvars
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

MODEL = "jev-latest"
_ENDPOINT_DEFAULT = "https://api.typesafe.ai/v1/systemone"
_STATE_CLIP = int(os.getenv("JEV_STATE_CLIP", "6000"))          # 字；32k token 上限远未到
_TIMEOUT_DEFAULT = float(os.getenv("JEV_TIMEOUT_S", "1.5"))

# 脱敏（只打码身份类，金额保留）。顺序：先长后短，防止身份证被手机正则先咬一截。
_MASKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:sk|cfast|xoxb|ghp)[-_][A-Za-z0-9_\-]{16,}"), "[密钥]"),
    (re.compile(r"\bou_[a-z0-9]{20,}"), "[open_id]"),
    (re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}"), "[邮箱]"),   # 有界量词：防长串回溯
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[身份证]"),
    (re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "[卡号]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[手机]"),
)


def api_key() -> str:
    return os.getenv("TYPESAFE_API_KEY", "").strip()


def endpoint() -> str:
    return os.getenv("TYPESAFE_BASE_URL", "").strip() or _ENDPOINT_DEFAULT


_RELAY_EXTRA = float(os.getenv("JEV_RELAY_EXTRA_S", "0.6"))
# 公网面落点（访客可无限触发）：中央单独限额，刷公网客服不会把内部安全落点的配额打满（审计 C/D）
PUBLIC_SLOTS = frozenset({"kefu"})
_SLOT_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("qk_judge_slot", default="")
_RELAY_BREAK_CODES = frozenset({401, 402, 403, 429})


def _relay_target() -> tuple[str, str]:
    """(中央地址, 实例令牌)；不满足中继条件 → ("", "")。"""
    if (os.getenv("JEV_RELAY", "1") or "1").strip() == "0":
        return "", ""
    from poc_pharma.shared import edition
    if edition.is_community():   # 没有中央可中继：没填自己的钥匙就整个静默
        return "", ""
    url = (os.getenv("SOUL_REMOTE_URL") or "").strip().rstrip("/")
    tok = (os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not url.startswith(("https://", "http://")) or not tok:
        return "", ""
    return url, tok


def relaying() -> bool:
    """本机没钥匙、改走中央中继。中央/开发机有钥匙 → 永远直连（不会自己转给自己）。"""
    return not api_key() and bool(_relay_target()[0])


def configured() -> bool:
    """有 key 或能经中央中继才算接上；都没有 → 整个模块静默（所有落点零改变）。"""
    return bool(api_key()) or relaying()


def enabled(slot: str) -> bool:
    """某落点是否启用：key 存在 ∧ FF_JEV ∧ FF_JEV_<SLOT>（后两者默认开）。"""
    if not configured():
        return False
    from poc_pharma.shared.runtime_flags import is_on
    if not is_on("FF_JEV", default=True):
        return False
    return is_on(f"FF_JEV_{slot.upper()}", default=True)


def mask(text: str) -> str:
    """送出前截断 + 脱敏。纯函数。先截断再跑正则（原来先对整段原文跑正则，超长输入让中央网关单进程卡死）；多截 64 字给被截断
    处的号码/邮箱留完整匹配的余量。"""
    s = str(text or "")[:_STATE_CLIP + 64]
    for pat, repl in _MASKS:
        s = pat.sub(repl, s)
    return s[:_STATE_CLIP]


# ── 问题构造（与 TypeSafe 请求体同形·字段名照官方 API 参考）──────────────────────────
def noul(instructions: str, *, true: str = "", false: str = "") -> dict[str, Any]:
    """是/否题：回 yes 的概率。criteria 可选（写清楚「真」「假」各指什么，判得更稳）。"""
    q: dict[str, Any] = {"type": "noul", "instructions": instructions}
    if true or false:
        q["criteria"] = {"true": true, "false": false}
    return q


def choice(instructions: str, criteria: dict[str, str]) -> dict[str, Any]:
    """单选题：criteria={选项名: 该选项的定义}。回选中项 + 各项概率 + confidence。"""
    return {"type": "choice", "instructions": instructions, "criteria": dict(criteria)}


def score(instructions: str, levels: list[str]) -> dict[str, Any]:
    """有序打分：levels 从低到高的描述。回加权位置 + 各档概率 + confidence。"""
    return {"type": "score", "instructions": instructions, "criteria": list(levels)}


# ── 结果 ─────────────────────────────────────────────────────────────────────────
@dataclass
class Answer:
    type: str = ""
    choice: str = ""
    noul: float | None = None
    score: float | None = None
    probabilities: dict[str, float] = field(default_factory=dict)
    confidence: float | None = None


@dataclass
class Verdict:
    ok: bool = False
    answers: dict[str, Answer] = field(default_factory=dict)
    input_tokens: int = 0
    latency_ms: int = 0
    error: str = ""

    def yes_p(self, name: str) -> float | None:
        a = self.answers.get(name)
        return None if a is None or a.noul is None else float(a.noul)

    def picked(self, name: str) -> tuple[str, float, float] | None:
        """choice 题 → (选中项, 该项概率, confidence)；没有 → None。"""
        a = self.answers.get(name)
        if a is None or not a.choice:
            return None
        p = float(a.probabilities.get(a.choice, 0.0) or 0.0)
        return a.choice, p, float(a.confidence if a.confidence is not None else 0.0)


def decide_yes(v: Verdict, name: str, *, yes_at: float = 0.85, no_at: float = 0.15) -> bool | None:
    """是/否题三态判定：p≥yes_at→True；p≤no_at→False；中间=拿不准→None（调用方走原路）。"""
    p = v.yes_p(name) if v.ok else None
    if p is None:
        return None
    if p >= yes_at:
        return True
    if p <= no_at:
        return False
    return None


def decide_choice(v: Verdict, name: str, *, allowed: tuple[str, ...] | None = None,
                  p_at: float = 0.80, conf_at: float = 0.70) -> str | None:
    """单选题判定：选中项概率≥p_at 且 confidence≥conf_at 才采信；否则 None。allowed 限定合法项。"""
    got = v.picked(name) if v.ok else None
    if got is None:
        return None
    label, p, conf = got
    if allowed is not None and label not in allowed:
        return None
    if p < p_at or conf < conf_at:
        return None
    return label


# ── HTTP ─────────────────────────────────────────────────────────────────────────
_client_box: dict[str, Any] = {}


class RelayUnavailableError(RuntimeError):
    """中继回非 200（中央没钥匙/本企业欠费停用/限速/上游挂）——计入熔断，别让每条消息都白等一趟往返。"""


def _client() -> Any:
    """模块级单例（别每次新建连接池弃置）。"""
    if "c" not in _client_box:
        import httpx
        _client_box["c"] = httpx.AsyncClient(timeout=httpx.Timeout(_TIMEOUT_DEFAULT))
    return _client_box["c"]


async def _post(payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    """真正发请求（测试只需 monkeypatch 这一处）。有钥匙直连；没钥匙走中央中继（同一份请求体）。"""
    if api_key():
        url, headers = endpoint(), {"Authorization": f"Bearer {api_key()}",
                                    "Content-Type": "application/json"}
    else:
        base, tok = _relay_target()
        if not base:
            raise RuntimeError("not configured")
        from poc_pharma.shared.central_headers import instance_headers
        url = f"{base}/judge/ask"
        headers = {**instance_headers(tok), "Content-Type": "application/json",
                   "x-qk-judge-src": "public" if _SLOT_CTX.get() in PUBLIC_SLOTS else "internal"}
    r = await _client().post(url, json=payload, timeout=timeout, headers=headers)
    if r.status_code != 200:
        # 中继：中央/上游不可用类才计入熔断；请求本身有问题（400 等）只让这一次回原路
        if not api_key() and (r.status_code in _RELAY_BREAK_CODES or r.status_code >= 500):
            raise RelayUnavailableError(f"http {r.status_code}")
        raise RuntimeError(f"http {r.status_code}")
    data = r.json()
    if not isinstance(data, dict):
        raise RuntimeError("bad body")
    return data


def _parse(data: dict[str, Any]) -> dict[str, Answer]:
    out: dict[str, Answer] = {}
    for name, a in (data.get("answers") or {}).items():
        if not isinstance(a, dict):
            continue
        probs = a.get("probabilities") or {}
        if not isinstance(probs, dict):
            probs = {}
        out[str(name)] = Answer(
            type=str(a.get("type") or ""),
            choice=str(a.get("choice") or ""),
            noul=(float(a["noul"]) if a.get("noul") is not None else None),
            score=(float(a["score"]) if a.get("score") is not None else None),
            probabilities={str(k): float(v) for k, v in probs.items()
                           if isinstance(v, (int, float))},
            confidence=(float(a["confidence"]) if a.get("confidence") is not None else None),
        )
    return out


def _account(slot: str, in_tokens: int) -> None:
    try:
        from poc_pharma.shared import usage_tracker
        usage_tracker.record_judge(in_tokens, slot=slot)
    except Exception:  # noqa: BLE001 记账 best-effort
        pass


def _observe(slot: str, v: Verdict) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        if v.ok:
            brief = {k: (a.choice or (round(a.noul, 2) if a.noul is not None else a.score))
                     for k, a in v.answers.items()}
            log_decision("judge", slot=slot, ok=True, ms=v.latency_ms, tokens=v.input_tokens,
                         answers=str(brief)[:200])
        else:
            log_decision("judge", slot=slot, ok=False, error=v.error[:80])
    except Exception:  # noqa: BLE001
        pass


# ── 当日统计（老板面板「快速判断」卡片）──────────────────────────────────
# Redis hash `judge:stats:{应用时区日期}:{桶}` → calls / ms / in_tokens / fails；TTL 3 天。
# 桶：单租户客户机恒 "all"（整机=一家）；多租户中央栈按请求归属企业 eid（解析不出 → "none"）。
# 全部 fire-and-forget + 吞异常：统计失败绝不拖慢、更不影响判断本身。
_STATS_PREFIX = "judge:stats"
_STATS_TTL = 3 * 86400
_STAT_FIELDS = ("calls", "ms", "in_tokens", "fails")
_STAT_TASKS: set[Any] = set()


def stats_bucket(eid: int | None = None) -> str:
    """统计分桶名。显式 eid（读端用）优先；写端从请求上下文推。"""
    try:
        from poc_pharma.shared.tenant import is_multi_tenant_sync
        if not is_multi_tenant_sync():
            return "all"
    except Exception:  # noqa: BLE001
        return "all"
    if eid is not None:
        return str(int(eid))
    try:
        from poc_pharma.shared import runtime_flags
        cur = runtime_flags._current_eid.get()
        if cur is not None:
            return str(int(cur))
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.usage_tracker import _dash_eid
        d = _dash_eid()
        if d:
            return str(int(d))
    except Exception:  # noqa: BLE001
        pass
    return "none"


def stats_key(bucket: str, day: str | None = None) -> str:
    if day is None:
        from poc_pharma.shared.clock import today_str
        day = today_str()
    return f"{_STATS_PREFIX}:{day}:{bucket}"


async def _bump_stats(key: str, ms: int, in_tokens: int, ok: bool) -> None:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.hincrby(key, "calls", 1)
        await r.hincrby(key, "ms", max(0, int(ms)))
        if in_tokens:
            await r.hincrby(key, "in_tokens", int(in_tokens))
        if not ok:
            await r.hincrby(key, "fails", 1)
        await r.expire(key, _STATS_TTL)
    except Exception:  # noqa: BLE001 统计 best-effort
        pass


def _count(v: Verdict) -> None:
    """记一笔当日统计（成功/失败都记·disabled 不走到这里）。不阻塞调用方。"""
    try:
        key = stats_key(stats_bucket())
        t = asyncio.get_running_loop().create_task(
            _bump_stats(key, v.latency_ms, v.input_tokens, v.ok))
        _STAT_TASKS.add(t)
        t.add_done_callback(_STAT_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


async def read_stats(bucket: str, day: str | None = None) -> dict[str, int]:
    """读某桶当日统计 {calls, ms, in_tokens, fails}；读不到 → 全 0。"""
    out = dict.fromkeys(_STAT_FIELDS, 0)
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        h = await r.hgetall(stats_key(bucket, day)) or {}
        for k, raw in h.items():
            ks = k.decode() if isinstance(k, (bytes, bytearray)) else str(k)
            if ks in out:
                try:
                    out[ks] = int(raw or 0)
                except (TypeError, ValueError):
                    pass
    except Exception:  # noqa: BLE001
        pass
    return out


_BREAKER: dict[str, float] = {"fails": 0, "until": 0.0}


def _mask_q(q: dict[str, Any]) -> dict[str, Any]:
    out = dict(q)
    if isinstance(out.get("instructions"), str):
        out["instructions"] = mask(out["instructions"])
    c = out.get("criteria")
    if isinstance(c, dict):
        out["criteria"] = {k: (mask(v) if isinstance(v, str) else v) for k, v in c.items()}
    elif isinstance(c, list):
        out["criteria"] = [mask(v) if isinstance(v, str) else v for v in c]
    return out


async def ask(state: str | dict[str, Any] | list[str], questions: dict[str, dict[str, Any]], *,
              slot: str, timeout: float | None = None) -> Verdict:
    """发一次判断。state 为 str 时先 mask()；dict/list 逐值 mask。任何异常 → Verdict(ok=False)。"""
    if not enabled(slot) or not questions:
        return Verdict(ok=False, error="disabled")
    if isinstance(state, str):
        st: Any = mask(state)
    elif isinstance(state, dict):
        st = {str(k): mask(str(v)) for k, v in state.items()}
    else:
        st = [mask(str(x)) for x in state][:50]
    # 题干/选项定义也脱敏（审计 C/D ：记忆召回/作废等落点把旧记忆原文拼进 instructions）
    questions = {k: (_mask_q(v) if isinstance(v, dict) else v) for k, v in questions.items()}
    payload = {"state": st, "model": os.getenv("JEV_MODEL", "").strip() or MODEL,
               "questions": questions}
    to = (timeout or _TIMEOUT_DEFAULT) + (_RELAY_EXTRA if relaying() else 0.0)
    t0 = time.monotonic()
    # 熔断——连续 3 次超时/连不上 → 60 秒内不再发（一条消息串行经过 2~5 个落点，不然每条多等 4~10 秒）
    if _BREAKER["until"] > t0:
        return Verdict(ok=False, error="circuit")
    try:
        _tok = _SLOT_CTX.set(slot)
        try:
            data = await asyncio.wait_for(_post(payload, to), timeout=to + 0.5)
        finally:
            _SLOT_CTX.reset(_tok)
        _BREAKER["fails"] = 0
        usage = data.get("usage") or {}
        v = Verdict(ok=True, answers=_parse(data),
                    input_tokens=int(usage.get("input_tokens") or 0),
                    latency_ms=int((time.monotonic() - t0) * 1000))
        if not v.answers:
            v = Verdict(ok=False, error="no answers", latency_ms=v.latency_ms)
    except Exception as exc:  # noqa: BLE001 fail-open：任何异常都回现行做法
        v = Verdict(ok=False, error=type(exc).__name__,
                    latency_ms=int((time.monotonic() - t0) * 1000))
        if type(exc).__name__ in ("TimeoutError", "ConnectError", "ConnectTimeout", "ReadTimeout",
                                  "RelayUnavailableError"):
            _BREAKER["fails"] += 1
            if _BREAKER["fails"] >= 3:
                _BREAKER["until"] = time.monotonic() + 60.0
                _BREAKER["fails"] = 0
    if v.input_tokens:   # 中继=投射客户端：本地只记一行用量（0 分），扣分只在中央（usage_tracker 已按 is_projection_client 跳过）
        _account(slot, v.input_tokens)
    _count(v)
    _observe(slot, v)
    return v
