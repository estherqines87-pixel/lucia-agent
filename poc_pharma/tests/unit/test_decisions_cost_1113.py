"""3 件费用类决定（中央 `up -d gateway`）。

① 对话历史的缓存断点保留时间延长（A·附言「改成一个半小时吧」）：官方只有 5 分钟 / 1 小时两档 → 取 1 小时，与人设大段同
   一个开关（PROMPT_CACHE_TTL）、同一套写法；只把历史回到改前用 PROMPT_HISTORY_CACHE_TTL=5m；历史永远不比人设长（官方
   要求 1 小时断点排在 5 分钟前面）；1 小时写按 2×输入计（points.billable_cache_write）。
② 写满预算时一次压到八成（A）：余量内连续多轮前缀逐字节不变、越过余量才产生新摘要、摘要照旧过 rx_scrub、删会话等原逻辑
   不变；短窗口型号同口径（48000 判压缩）。
③ 服务方后台指派模型时哪些后台小活不跟着换：不换（带用途头·网关不改写·托管模式照旧写死便宜档）＝知识库段落背景 / 翻译/
   群聊分派 / 审查员细查 / 联网查后整理；跟着换（网关照旧改写·托管模式按企业指派取型号）＝自动记忆提炼 / 同事性格养成
   提炼 / 对话中枢拆任务与压摘要 / 旧聊天压缩 /审查员预检 / 内容工厂写营销文案（AI 连通检查是系统级、托管模式没有企业
   可跟，原样）。每类各锁：免改写的不被改写、跟着换的被改写、没指派时一切照旧、冒用用途头无效。数据库 / 缓存库 / 上游
   一律替身，不调任何真实模型接口。"""
from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from poc_pharma.shared import brain_tiers as bt
from poc_pharma.shared import chat_memory, llm_cache
from poc_pharma.shared import hub_transcript as ht

CHAT = "dash:7:3:c1"
H1 = {"type": "ephemeral", "ttl": "1h"}
M5 = {"type": "ephemeral"}


class FakeKV:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    async def get(self, k: str) -> Any:
        return self.store.get(k)

    async def set(self, k: str, v: Any, ex: Any = None, nx: bool = False) -> Any:
        if nx and k in self.store:
            return None
        self.store[k] = v
        return True

    async def delete(self, k: str) -> None:
        self.store.pop(k, None)


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("FF_CONVO_CONTINUITY", "1")
    monkeypatch.setenv("FF_CHAT_MEMORY", "1")
    for k in ("CONVO_HUB_BUDGET_CHARS", "CONVO_HUB_COMPACT_KEEP", "PROMPT_CACHE_TTL", "PROMPT_HISTORY_CACHE_TTL",
              "CONVO_HUB_REPLY_CLIP"):
        monkeypatch.delenv(k, raising=False)
    be = ht.MemBackend()
    kv = FakeKV()
    monkeypatch.setattr(ht, "_backend", be)

    async def _kv() -> FakeKV:
        return kv
    monkeypatch.setattr(ht, "_kv", _kv)
    monkeypatch.setattr(chat_memory, "_get_redis", _kv)

    async def _no_prime(agent: str, chat_id: Any) -> None:
        return None
    from poc_pharma.shared import auto_memory, upload_vault
    monkeypatch.setattr(auto_memory, "prime", _no_prime)

    async def _exp(eid: Any, uid: int, ids: list[str]) -> dict[str, datetime]:
        return {}
    monkeypatch.setattr(upload_vault, "expiry_of", _exp)
    scrubbed: list[str] = []
    from poc_pharma.shared import rx_scrub

    async def _scrub(t: str) -> str:
        scrubbed.append(t)
        return t
    monkeypatch.setattr(rx_scrub, "scrub_text", _scrub)
    model_calls: list[str] = []

    async def _no_db(eid: int) -> str:            # 默认不许查企业型号（各用例按需换）
        model_calls.append("x")
        return bt.MAX55
    monkeypatch.setattr(ht, "_enterprise_model", _no_db)
    ht._HIST_CACHE.set(None)
    ht.clear_files()
    return {"be": be, "kv": kv, "scrubbed": scrubbed, "model_calls": model_calls}


async def _turn(i: int, *, chat: str = CHAT, user_len: int = 300, reply_len: int = 200,
                at: datetime | None = None) -> int:
    p = ht.parse(chat)
    assert p
    rid = await ht.record_turn(eid=p[0], uid=p[1], conv=p[2], user_text=f"第{i}问" + "字" * user_len,
                               reply=f"第{i}答" + "答" * reply_len, speakers="sales", started_at=at)
    assert rid
    return rid


summaries: list[str] = []


async def _llm(system: str, text: str) -> str:
    summaries.append(text)
    return f"摘要第{len(summaries)}份：老板要每周一出周报"


def _plain(hist: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """跨轮比对口径（官方）：会移动的 cache_control 标记不算失效源；字符串内容与单个文字块等价。"""
    out = []
    for m in hist:
        c = m["content"]
        if isinstance(c, list):
            c = "".join(b["text"] for b in c)
        out.append({"role": m["role"], "content": c})
    return out


async def _read(agent: str = "sales") -> list[dict[str, Any]]:
    ht._HIST_CACHE.set(None)
    return await chat_memory.get_history(agent, CHAT)


async def _used(eid: int = 7, uid: int = 3, conv: str = "c1") -> int:
    """摘要 + 覆盖线之后全部轮次占的预算（与 maybe_compact 同一个算法）。"""
    be: ht.MemBackend = ht._backend      # type: ignore[assignment]
    summ = await be.latest_summary(eid, uid, conv)
    after = int((summ or {}).get("covers_upto") or 0)
    rows = await be.turns_after(eid, uid, conv, after, 10_000)
    return (int(summ["chars"]) + 40 if summ else 0) + sum(ht._row_cost(r) for r in rows)


# ════════════════════════ ① 历史断点 1 小时 ════════════════════════
async def test_历史断点默认1小时_与人设同一档(hub: dict[str, Any]) -> None:
    await _turn(0)
    got = await _read()
    assert got[-1]["content"][0]["cache_control"] == H1
    assert llm_cache.cached_system("P")[0]["cache_control"] == H1 == llm_cache.history_cache_control()


@pytest.mark.parametrize("persona_env,hist_env,persona,history", [
    (None, None, H1, H1),            # 出厂：两处都是 1 小时
    ("5m", None, M5, M5),            # 总开关回 5 分钟：两处一起回
    (None, "5m", H1, M5),            # 只把历史回到改前（人设 1 小时 + 历史 5 分钟＝状态）
    (None, "90m", H1, M5),           # 写坏（官方没有 1.5 小时）→ 按 5 分钟，不发上游不认的值
    ("5m", "1h", M5, M5),            # 历史不许比人设长（1 小时断点必须排在 5 分钟前面·否则上游 400）
    ("bad", "1h", M5, M5),
])
def test_回滚开关_历史永远不比人设长(monkeypatch: pytest.MonkeyPatch, persona_env: str | None,
                          hist_env: str | None, persona: dict[str, str], history: dict[str, str]) -> None:
    for k, v in (("PROMPT_CACHE_TTL", persona_env), ("PROMPT_HISTORY_CACHE_TTL", hist_env)):
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)
    assert llm_cache._cache_control() == persona
    assert llm_cache.history_cache_control() == history
    assert ht.mark_cache([{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}])[-1][
        "content"][0]["cache_control"] == history
    order = [persona.get("ttl", "5m"), history.get("ttl", "5m")]      # 请求里的先后：system 人设 → messages 历史
    assert order != ["5m", "1h"]
    assert set(history) <= {"type", "ttl"} and history.get("ttl", "1h") == "1h"   # 只发官方认的两档


def test_官方只有两档_文档写明一个半小时做不到() -> None:
    import inspect
    doc = inspect.getsource(llm_cache.history_cache_control)
    assert "只有 5 分钟和 1 小时两档" in doc and "1.5 小时" in doc


async def test_同一请求里断点不超4个_都是同一档(hub: dict[str, Any]) -> None:
    await _turn(0)
    await _turn(1)
    got = await _read()
    marks = [b["cache_control"] for b in llm_cache.cached_system("x") if "cache_control" in b]
    marks += [b["cache_control"] for m in got if isinstance(m["content"], list) for b in m["content"]
              if "cache_control" in b]
    assert marks == [H1, H1]


_HUB_TURN_USAGE = {   # 第 2 轮起的典型形状：人设 + 截至上一轮的历史全读，只写上一轮新增那一问一答（全在 1 小时档）
    "input_tokens": 300, "output_tokens": 500, "cache_read_input_tokens": 40_000,
    "cache_creation_input_tokens": 1_200,
    "cache_creation": {"ephemeral_1h_input_tokens": 1_200, "ephemeral_5m_input_tokens": 0},
}


def test_预算护栏_历史1小时写同口径() -> None:
    from types import SimpleNamespace

    from poc_pharma.shared import llm_budget
    u = _HUB_TURN_USAGE
    usage = SimpleNamespace(cache_creation_input_tokens=u["cache_creation_input_tokens"],
                            cache_creation=SimpleNamespace(**u["cache_creation"]))
    assert llm_budget._billable_cw(usage) == 1_920.0


# ════════════════════════ ② 写满一次压到八成 ════════════════════════
async def _simulate(n: int, *, compact: bool = True) -> tuple[list[list[dict[str, Any]]], list[int]]:
    """模拟 main：每轮先读历史（同事这一轮看到的）、写一行、再判压缩。返回每轮读到的历史 + 压缩发生在哪几轮之后。"""
    reads: list[list[dict[str, Any]]] = []
    folds: list[int] = []
    for i in range(n):
        reads.append(_plain(await _read()))
        await _turn(i)
        if compact and await ht.maybe_compact(7, 3, "c1", _llm):
            folds.append(i)
    return reads, folds


async def test_余量内前缀逐字节不变_越过余量才产生新摘要(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "6000")
    summaries.clear()
    reads, folds = await _simulate(40)
    assert len(folds) >= 3                                        # 40 轮 × 约 520 字：压了几次
    # 每轮前缀：没压缩的两轮之间，上一轮看到的历史原样是这一轮的前缀（只往后加）
    changed = []
    for k in range(1, len(reads)):
        prev, cur = reads[k - 1], reads[k]
        if cur[:len(prev)] != prev:
            changed.append(k)
    assert changed == [f + 1 for f in folds]                      # 前缀只在压缩之后那一轮变一次
    assert json.dumps(reads[folds[0] + 2][:len(reads[folds[0] + 1])], ensure_ascii=False) == \
        json.dumps(reads[folds[0] + 1], ensure_ascii=False)       # 逐字节
    assert len(hub["scrubbed"]) == len(folds)                     # 每份摘要都过了 rx_scrub
    assert hub["model_calls"] == []                               # 预算 ≤ 48000：两种窗口一样，不查企业型号


async def test_越线才压_一次压到八成_之后余量用完才折下一次(hub: dict[str, Any],
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "6000")
    summaries.clear()
    for i in range(40):
        await _turn(i)
        before = await _used()
        did = await ht.maybe_compact(7, 3, "c1", _llm)
        assert did is (before > 6000)                             # 不越线一个字不动；越线必压
        if did:
            assert await _used() <= int(6000 * 0.8)               # 压完 ≤ 预算的八成（留两成余量）
    s = await hub["be"].latest_summary(7, 3, "c1")
    assert s and len(ht._dec(s["user_enc"])) <= ht.SUMMARY_CAP


async def test_压缩后读取窗口起点就是覆盖线(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "6000")
    summaries.clear()
    ids = []
    for i in range(12):
        ids.append(await _turn(i))
    assert await ht.maybe_compact(7, 3, "c1", _llm) is True
    s = await hub["be"].latest_summary(7, 3, "c1")
    covers = int(s["covers_upto"])
    got = _plain(await _read())
    assert got[0]["content"].startswith(ht.SUMMARY_USER_PREFIX) and got[1]["content"] == ht.SUMMARY_ACK
    first_kept = ids.index(covers) + 1
    assert got[2]["content"].startswith(f"第{first_kept}问") and got[-1]["content"].startswith("第11答")
    assert len(got) == 2 + 2 * (12 - first_kept)                  # 覆盖线之后的轮次一个不少
    assert "第0问" in summaries[-1] and f"第{first_kept - 1}问" in summaries[-1]


async def test_刚越线压缩还没跑完_读取端滑窗兜底不撑爆(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "6000")
    for i in range(15):
        await _turn(i)
    got = _plain(await _read())
    assert got[-1]["content"].startswith("第14答")
    assert sum(len(m["content"]) for m in got) <= 6000


async def test_摘要模型挂了_原逻辑不变(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "6000")
    for i in range(14):
        await _turn(i)

    async def _empty(system: str, text: str) -> str:
        return ""
    assert await ht.maybe_compact(7, 3, "c1", _empty) is False
    assert await hub["be"].latest_summary(7, 3, "c1") is None
    assert hub["kv"].store.get("hubcompact:7:3:c1:fail")          # 10 分钟内不再试


async def test_轮次数到读取上限也算写满(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ht, "FETCH_TURNS", 10)
    summaries.clear()
    for i in range(9):
        await _turn(i, user_len=5, reply_len=5)
        assert await ht.maybe_compact(7, 3, "c1", _llm) is False
    await _turn(9, user_len=5, reply_len=5)
    assert await ht.maybe_compact(7, 3, "c1", _llm) is True
    s = await hub["be"].latest_summary(7, 3, "c1")
    left = await hub["be"].turns_after(7, 3, "c1", int(s["covers_upto"]), 100)
    assert len(left) == 8                                         # 压到上限的八成


async def test_删过的会话_删前的不进摘要(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "6000")
    old = datetime.now(UTC) - timedelta(hours=2)
    for i in range(14):
        await _turn(i, at=old)
    del_ms = (datetime.now(UTC) - timedelta(hours=1)).timestamp() * 1000
    assert await ht.forget_convs(7, 3, {"c1": del_ms}) == 14
    await _turn(99)

    async def _boom(system: str, text: str) -> str:
        raise AssertionError("删前的内容不该拿去压缩")
    assert await ht.maybe_compact(7, 3, "c1", _boom) is False
    got = _plain(await _read())
    assert [m["content"][:4] for m in got] == ["第99问", "第99答"]


async def test_老对话_放得下时整段在且稳定_越线时折进第一份摘要(hub: dict[str, Any],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_HUB_BUDGET_CHARS", "6000")
    summaries.clear()
    t0 = datetime.now(UTC) - timedelta(days=30)

    def _m(i: int, role: str, text: str) -> dict[str, Any]:
        return {"id": i, "conversation_id": 10, "role": role, "content_enc": field_crypto.encrypt(text),
                "created_at": t0 + timedelta(seconds=i), "agent": "sales"}
    hub["be"].legacy_rows[CHAT] = [_m(1, "user", "老问题" + "老" * 900), _m(2, "assistant", "老回答" + "答" * 600)]
    reads, folds = await _simulate(12)
    assert folds, "越线应当压缩"
    first = folds[0]
    for k in range(1, first + 1):                                 # 压缩前每轮：老对话整段在最前、前缀不变
        assert reads[k][0]["content"].startswith("老问题") and reads[k][:len(reads[k - 1])] == reads[k - 1]
    assert "老问题" in summaries[0]                                # 第一份摘要把老对话折进去
    after = _plain(await _read())
    assert after[0]["content"].startswith(ht.SUMMARY_USER_PREFIX) and not any(
        m["content"].startswith("老问题") for m in after)


async def test_短窗口型号_按48000判压缩_与读取端同口径(hub: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import model_registry as mr
    summaries.clear()

    async def _lite(eid: int) -> str:
        return bt.LITE
    monkeypatch.setattr(ht, "_enterprise_model", _lite)
    tok = mr.current_model.set(bt.LITE)                          # 同事进程按企业解析出来的也是短窗口型号
    try:
        assert ht.reader_budget() == 48000 and await ht.budget_for(7) == 48000
        reads: list[list[dict[str, Any]]] = []
        folds = []
        for i in range(14):
            reads.append(_plain(await _read()))
            await _turn(i, user_len=9000, reply_len=1000)
            before = await _used()
            did = await ht.maybe_compact(7, 3, "c1", _llm)
            assert did is (before > 48000)
            if did:
                folds.append(i)
                assert await _used() <= int(48000 * 0.8)
        assert folds
        for k in range(1, len(reads)):
            if k - 1 not in folds:
                assert reads[k][:len(reads[k - 1])] == reads[k - 1]
    finally:
        mr.current_model.reset(tok)


async def test_长窗口型号_6万字不压(hub: dict[str, Any]) -> None:
    async def _max(eid: int) -> str:
        return bt.MAX55
    ht._enterprise_model = _max                                   # type: ignore[assignment]  # fixture 会还原
    for i in range(6):
        await _turn(i, user_len=9000, reply_len=1000)

    async def _boom(system: str, text: str) -> str:
        raise AssertionError("30 万字预算还远没满")
    assert await ht.maybe_compact(7, 3, "c1", _boom) is False
    assert await ht.budget_for(7) == 300000


async def test_没写满不查企业型号(hub: dict[str, Any]) -> None:
    for i in range(3):
        await _turn(i, user_len=9000, reply_len=1000)              # 3 万字 ≤ 48000：两种窗口都没满
    assert await ht.maybe_compact(7, 3, "c1", _llm) is False
    assert hub["model_calls"] == []


async def test_企业型号解析与同事进程同序(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import model_registry as mr
    monkeypatch.delenv("AGENT_MODEL", raising=False)

    async def _assigned(eid: int) -> str | None:
        return bt.LITE if eid == 5 else None
    monkeypatch.setattr(mr, "resolve_for_enterprise", _assigned)
    assert await ht._enterprise_model(5) == bt.LITE
    assert await ht._enterprise_model(6) == bt.agent_model() == bt.MAX55

    async def _boom(eid: int) -> str | None:
        raise RuntimeError("db down")
    monkeypatch.setattr(mr, "resolve_for_enterprise", _boom)
    assert await ht._enterprise_model(5) == bt.MAX55


@pytest.mark.parametrize("raw,want", [(None, 0.8), ("0.7", 0.7), ("0.1", 0.5), ("1", 0.95), ("x", 0.8)])
def test_保留比例_默认八成_env可调有夹(monkeypatch: pytest.MonkeyPatch, raw: str | None, want: float) -> None:
    if raw is None:
        monkeypatch.delenv("CONVO_HUB_COMPACT_KEEP", raising=False)
    else:
        monkeypatch.setenv("CONVO_HUB_COMPACT_KEEP", raw)
    assert ht.keep_ratio() == want


# ════════════════════════ ③ 指派模型时哪些小活不跟着换 ════════════════════════
class _Resp:
    def __init__(self, data: dict[str, Any]) -> None:
        self.status_code = 200
        self._data = data
        self.text = json.dumps(data)

    def json(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)


class _FakeHTTP:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def post(self, url: str, json: Any = None, headers: Any = None) -> _Resp:  # noqa: A002
        self.calls.append(copy.deepcopy(json))
        return _Resp({"id": "m", "type": "message", "model": json["model"], "stop_reason": "end_turn",
                      "content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 10, "output_tokens": 5}})

    async def aclose(self) -> None:
        pass


def _body(model: str, **extra: Any) -> dict[str, Any]:
    return {"model": model, "max_tokens": 400, "system": "S", "messages": [{"role": "user", "content": "x"}], **extra}


class _Rec:
    """客户端替身：记下构造参数（用途头）与每次 messages.create 的参数（型号）。"""

    def __init__(self, text: str = "ok", **kw: Any) -> None:
        self.kw = kw
        self.creates: list[dict[str, Any]] = []
        self._text = text
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        from types import SimpleNamespace
        self.creates.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self._text)], stop_reason="end_turn",
                               model=kw.get("model"), usage=None)


def _rec_factory(monkeypatch: pytest.MonkeyPatch, text: str = "ok") -> list[_Rec]:
    made: list[_Rec] = []

    def _mk(*_a: Any, **kw: Any) -> _Rec:
        made.append(_Rec(text, **kw))
        return made[-1]
    from poc_pharma.shared import llm_client
    monkeypatch.setattr(llm_client, "AsyncAnthropic", _mk)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    return made


@pytest.fixture
def assigned55() -> Any:
    """本请求的企业指派了新旗舰（/ask 入口 set_request_model 解析进 current_model 的样子）。"""
    from poc_pharma.shared import model_registry as mr
    tok = mr.current_model.set(bt.MAX55)
    yield bt.MAX55
    mr.current_model.reset(tok)


# ── 网关：五类免改写的真实请求形状都不被改写；指派了更便宜的、冒用头、跟着换的都照旧改写 ──
async def _real_shapes(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[dict[str, Any], dict[str, str]]]:
    """各类客户端真实发出去的请求（型号 + 工具形状 + 用途头）——拿替身客户端截下来，再喂给网关。"""
    from poc_pharma.shared import auto_translate, output_reviewer, web_lookup
    from poc_pharma.shared import kb_contextual as kc
    made = _rec_factory(monkeypatch, text='{"a": "b"}')
    monkeypatch.setattr(auto_translate, "_client", None)
    monkeypatch.setattr(output_reviewer, "_client", None)
    import poc_pharma.main as main_mod
    monkeypatch.setattr(main_mod, "_intent_client_box", {})
    shapes: dict[str, tuple[dict[str, Any], dict[str, str]]] = {}

    async def _none(*_a: Any, **_k: Any) -> None:
        return None
    from poc_pharma.shared import judge_slots
    monkeypatch.setattr(judge_slots, "group_role", _none)
    await auto_translate._llm_translate(["你好"], "en")
    await output_reviewer._call("问", "答")
    await main_mod._classify_group_intent("Aria 出个报价")
    await web_lookup._call(_rec_web(made), "今天天气")    # 真实入口按调用新建带用途头的客户端（源码锁见下）
    for rec in made:
        hdr = (rec.kw.get("default_headers") or {})
        p = hdr.get("X-QK-Purpose", "")
        if p and rec.creates:
            shapes[p] = (rec.creates[-1], {"X-QK-Purpose": p})
    kw = {"model": kc.model(), "max_tokens": 600, "system": [{"type": "text", "text": kc.SYSTEM}],
          "messages": [{"role": "user", "content": "x"}], "thinking": {"type": "disabled"},
          "output_config": {"effort": "low"}}
    shapes["kb_context"] = (kw, {"X-QK-Purpose": "kb_context"})
    return shapes


def _rec_web(made: list[_Rec]) -> _Rec:
    made.append(_Rec("ok", default_headers={"X-QK-Purpose": "web_lookup"}))
    return made[-1]


def _gw_body(create_kw: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps({k: v for k, v in create_kw.items() if k not in ("timeout",)}, default=str))


_TOOL = {"name": "route_to_aria", "description": "d", "input_schema": {"type": "object", "properties": {}}}


# ── 客户机 / 托管：不换的五类写死便宜档并带用途头；跟着换的按企业指派取型号 ──
async def test_不换_群聊分派带用途头_托管照旧便宜档(monkeypatch: pytest.MonkeyPatch, assigned55: str) -> None:
    import poc_pharma.main as main_mod
    from poc_pharma.shared import judge_slots
    made = _rec_factory(monkeypatch, text="sales")
    monkeypatch.setattr(main_mod, "_intent_client_box", {})

    async def _none(*_a: Any, **_k: Any) -> None:
        return None
    monkeypatch.setattr(judge_slots, "group_role", _none)
    assert await main_mod._classify_group_intent("Aria 出个报价") == "sales"
    assert made[0].kw["default_headers"] == {"X-QK-Purpose": "triage"} and made[0].kw["internal"] is True
    assert made[0].creates[0]["model"] == main_mod._INTENT_MODEL == bt.STD


async def test_不换_审查员细查带用途头_预检不带且跟着换(monkeypatch: pytest.MonkeyPatch, assigned55: str) -> None:
    from poc_pharma.shared import judge_slots, output_reviewer
    made = _rec_factory(monkeypatch, text="low")
    monkeypatch.setattr(output_reviewer, "_client", None)
    monkeypatch.setattr(output_reviewer, "_pre_client", None)

    async def _none(*_a: Any, **_k: Any) -> None:
        return None
    monkeypatch.setattr(judge_slots, "precheck_severity", _none)
    await output_reviewer._call("问", "答")
    assert await output_reviewer._severity("问", "答") == "low"
    review, pre = made
    assert review.kw["default_headers"] == {"X-QK-Purpose": "review"}
    assert review.creates[0]["model"] == bt.STD                       # 细查：托管也照旧便宜档
    assert "default_headers" not in pre.kw                             # 预检：不带用途头（网关照旧改写）
    assert pre.creates[0]["model"] == bt.MAX55                         # 预检：托管按企业指派走


def test_不换_段落背景照旧便宜档(monkeypatch: pytest.MonkeyPatch, assigned55: str) -> None:
    from poc_pharma.shared import kb_contextual as kc
    monkeypatch.delenv("KB_CTX_MODEL", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    assert kc.model() == bt.LITE55
    assert kc.CloudWriter()._client_get().default_headers.get("X-QK-Purpose") == "kb_context"


async def _run_follow(monkeypatch: pytest.MonkeyPatch, which: str) -> list[str]:
    """跑一次「跟着换」那类调用，返回发出去的型号。"""
    rec = _Rec('[{"kind":"preference","scope":"personal","content":"叫他老王"}]')
    if which == "auto_memory":
        from poc_pharma.shared import auto_memory
        monkeypatch.setattr(auto_memory, "_client_get", lambda: rec)
        await auto_memory._extract("以后叫我老王")
    elif which == "habits":
        from poc_pharma.shared import colleague_habits
        monkeypatch.setattr(colleague_habits, "_client_get", lambda: rec)
        await colleague_habits._llm_detect("以后跟我说话简短点")
    elif which == "squeeze":
        from poc_pharma.shared import context_squeeze
        monkeypatch.setattr(context_squeeze, "_client_get", lambda: rec)
        await context_squeeze._summarize("sales", "oc_x", [{"role": "user", "content": "早先的话"}])
    elif which == "precheck":
        from poc_pharma.shared import judge_slots, output_reviewer

        async def _none(*_a: Any, **_k: Any) -> None:
            return None
        monkeypatch.setattr(judge_slots, "precheck_severity", _none)
        monkeypatch.setattr(output_reviewer, "_pre_client", rec)
        await output_reviewer._severity("问", "答")
    elif which == "content_factory":
        from poc_pharma.agents.sales.capabilities import content_factory
        monkeypatch.setattr(content_factory, "_client_get", lambda: rec)
        await content_factory._draft_topics("一家做茶叶的公司", 2)
    return [c["model"] for c in rec.creates]


_FOLLOW_DEFAULT = {"auto_memory": bt.LITE, "habits": bt.LITE, "squeeze": bt.LITE, "precheck": bt.LITE,
                   "content_factory": bt.LITE}


@pytest.mark.parametrize("which", list(_FOLLOW_DEFAULT))
async def test_跟着换_托管有指派用指派_没指派原便宜档_别家原便宜档(monkeypatch: pytest.MonkeyPatch, which: str) -> None:
    from poc_pharma.shared import model_registry as mr
    for k in ("AUTO_MEMORY_MODEL", "COLLEAGUE_HABITS_MODEL", "CTX_SQUEEZE_MODEL", "REVIEWER_PRECHECK_MODEL",
              "CONTENT_FACTORY_MODEL"):
        monkeypatch.delenv(k, raising=False)
    for cur, want in ((bt.MAX55, bt.MAX55), ("", _FOLLOW_DEFAULT[which]), ("deepseek-chat", _FOLLOW_DEFAULT[which])):
        tok = mr.current_model.set(cur)
        try:
            got = await _run_follow(monkeypatch, which)
        finally:
            mr.current_model.reset(tok)
        assert got and all(m == want for m in got), (which, cur, got)


async def test_跟着换_对话中枢拆任务与压摘要_按会话企业查指派(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.dashboard_api as dapi
    from poc_pharma.shared import model_registry as mr

    async def _assigned(eid: int) -> str | None:
        return {7: bt.MAX55, 8: "deepseek-chat"}.get(eid)
    monkeypatch.setattr(mr, "resolve_for_enterprise", _assigned)
    rec = _Rec('[{"agent":"sales","task":"出报价"},{"agent":"cockpit","task":"看经营"}]')
    monkeypatch.setattr(dapi, "_multi_client", lambda: rec)
    msg = "给宝丰出报价，然后看本月经营，再写个话术"
    for eid, want in ((7, bt.MAX55), (9, dapi._MULTI_MODEL), (8, dapi._MULTI_MODEL), (None, dapi._MULTI_MODEL)):
        rec.creates.clear()
        await dapi._split_tasks(msg, None, eid=eid)
        assert rec.creates[-1]["model"] == want, eid
        rec.creates.clear()
        await dapi._hub_summarize("S", "T", eid=eid)
        assert rec.creates[-1]["model"] == want, eid
    import inspect
    src = inspect.getsource(dapi)
    assert "return await _hub_summarize(system, text, eid=eid)" in src
    assert src.count("eid=eid)") >= 2                                   # 两处拆任务调用都传了企业号


def test_AI连通检查_系统级_没有企业可跟_原样() -> None:
    import inspect

    from poc_pharma.shared import health_probe
    src = inspect.getsource(health_probe._check_llm)
    assert "follow_assigned" not in src and "X-QK-Purpose" not in src   # 客户机经网关照旧被改写＝跟着换
