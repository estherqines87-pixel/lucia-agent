"""输出审查员契约锁：Ann 强制审/其他看老板开关/fail-open 绝不反噬。"""
from __future__ import annotations

from pathlib import Path

from poc_pharma.shared import output_reviewer as rv

_LONG = "这是一条足够长的正式业务回复，包含了完整的背景说明、处理过程与最终结论，字数明确超过审查员的最短门槛，足以触发真实的审查逻辑路径。"


# ── 1. 开关判定：Ann 恒开·其他默认关·老板开关可开·应急总闸可全关 ──
def test_concierge_强制开(monkeypatch) -> None:
    monkeypatch.delenv("FF_OUTPUT_REVIEWER", raising=False)
    assert rv.enabled_for("concierge") is True


def test_其他agent_默认关_老板开关可开(monkeypatch) -> None:
    from poc_pharma.shared import runtime_flags
    monkeypatch.delenv("FF_OUTPUT_REVIEWER", raising=False)
    monkeypatch.setenv("FF_REVIEWER", "0")   # 出厂默认开→改为显式关
    runtime_flags._CACHE.pop("FF_REVIEWER", None)
    assert rv.enabled_for("sales") is False
    runtime_flags._CACHE["FF_REVIEWER"] = True     # 老板在 Dashboard 打开
    try:
        assert rv.enabled_for("sales") is True
    finally:
        runtime_flags._CACHE.pop("FF_REVIEWER", None)


def test_应急总闸_关掉连Ann也不审(monkeypatch) -> None:
    monkeypatch.setenv("FF_OUTPUT_REVIEWER", "0")
    assert rv.enabled_for("concierge") is False


def test_FF_REVIEWER_在老板可开关白名单() -> None:
    from poc_pharma.shared import runtime_flags
    assert "FF_REVIEWER" in runtime_flags.TOGGLEABLE


# ── 2. review 行为：短句跳过·故障回原文·正常返回审查稿·截断弃稿 ──
async def test_短寒暄不审_不调LLM(monkeypatch) -> None:
    async def boom(q, r):
        raise AssertionError("短回复不该调 LLM")
    monkeypatch.setattr(rv, "_call", boom)
    assert await rv.review("在吗", "在的老板～", agent="concierge") == "在的老板～"


async def test_审查故障_fail_open_原文照发(monkeypatch) -> None:
    async def boom(q, r):
        raise RuntimeError("上游挂了")
    monkeypatch.setattr(rv, "_call", boom)
    assert await rv.review("问题", _LONG, agent="concierge") == _LONG


async def test_审查出空_原文照发(monkeypatch) -> None:
    async def empty(q, r):
        return "   "
    monkeypatch.setattr(rv, "_call", empty)
    assert await rv.review("问题", _LONG, agent="concierge") == _LONG


async def test_正常返回审查稿(monkeypatch) -> None:
    async def better(q, r):
        return "修正后的回复"
    monkeypatch.setattr(rv, "_call", better)
    assert await rv.review("问题", _LONG, agent="concierge") == "修正后的回复"


async def test_开关关时_其他agent直接原文(monkeypatch) -> None:
    async def boom(q, r):
        raise AssertionError("开关关着不该调 LLM")
    monkeypatch.setattr(rv, "_call", boom)
    monkeypatch.delenv("FF_REVIEWER", raising=False)
    from poc_pharma.shared import runtime_flags
    runtime_flags._CACHE.pop("FF_REVIEWER", None)
    assert await rv.review("问题", _LONG, agent="sales") == _LONG


async def test_审查稿被截断_宁用原文(monkeypatch) -> None:
    class _Blk:
        type = "text"
        text = "被截断的半截稿"

    class _Msg:
        stop_reason = "max_tokens"
        content = [_Blk()]

    class _Messages:
        async def create(self, **kw):
            return _Msg()

    class _Fake:
        messages = _Messages()

    monkeypatch.setattr(rv, "_client", _Fake())
    assert await rv.review("问题", _LONG, agent="concierge") == _LONG


# ── 3. 接线锁：三个出口都挂了审查员，且都在 identity_guard 硬闸之前 ──
def test_三出口接线_且硬闸最后() -> None:
    root = Path(rv.__file__).resolve().parents[1]   # poc_pharma/
    sb = (root / "shared" / "service_base.py").read_text(encoding="utf-8")
    cs = (root / "agents" / "concierge" / "service.py").read_text(encoding="utf-8")
    # ask + /ask_stream 两处都接（原来只接非流式）
    assert sb.count("output_reviewer.review") == 2
    assert cs.count("output_reviewer.review") == 2      # /chat + /ask 两面都强制
    # service_base：审查在 identity_guard scrub 之前（硬线最后一道）
    assert sb.index("output_reviewer.review") < sb.index("from poc_pharma.shared.identity_guard import scrub")
    # 流式路径：审查发生在终帧 done 入队之前（终帧以审后文本为准）
    stream_seg = sb[sb.index("async def _runner"):]
    assert "output_reviewer.review" in stream_seg
    assert stream_seg.index("output_reviewer.review") < stream_seg.index('queue.put(("done"')


# ── 4. 借鉴②改稿留痕：改/放行分别计数,留痕只存元数据绝无聊天原文 ──
async def test_留痕只存元数据_改稿与放行分别计(monkeypatch) -> None:
    logged: list[tuple] = []
    monkeypatch.setattr("poc_pharma.shared.observability.log_decision",
                        lambda e, **f: logged.append((e, f)))

    async def better(q, r):
        return "修正后的完整回复，内容与原文不同因此应记一笔改稿。"
    monkeypatch.setattr(rv, "_call", better)
    await rv.review("问题", _LONG, agent="concierge")

    async def same(q, r):
        return _LONG
    monkeypatch.setattr(rv, "_call", same)
    await rv.review("问题", _LONG, agent="sales2")   # 开关关着的 agent 不审→也不该留痕
    await rv.review("问题", _LONG, agent="concierge")

    events = [e for e, _ in logged]
    assert "reviewer_revised" in events and "reviewer_pass" in events
    for _e, f in logged:
        assert set(f) <= {"agent", "orig_len", "new_len", "length"}, "留痕字段越界"
        assert _LONG[:12] not in str(list(f.values())), "留痕不许含回复原文"


# ── 5. 铁律代码化：审查稿凭空多出价格 → 弃稿用原文(确定性·不依赖提示词听话) ──
async def test_审查稿新增价格_整稿作废(monkeypatch) -> None:
    async def evil(q, r):
        return _LONG + " 顺带一提阿莫西林只要 12.5 元/盒哦。"
    monkeypatch.setattr(rv, "_call", evil)
    assert await rv.review("问题", _LONG, agent="concierge") == _LONG   # 弃稿

    async def keeps_price(q, r):
        return r.replace("。", "！")   # 只改标点,没新增价格 → 正常收稿
    price_reply = _LONG + " 维生素C 零售价 25 元/瓶。"
    monkeypatch.setattr(rv, "_call", keeps_price)
    out = await rv.review("问题", price_reply, agent="concierge")
    assert "25 元" in out and out != price_reply   # 原有价格保留·改稿生效


# ── 复核/锁:弃稿闸与价格红线同源 + 审查调用进计费咽喉 ──
async def test_复核锁_无元字样式价格也被弃稿(monkeypatch) -> None:
    async def evil(q, r):
        return _LONG + " 补充：阿莫西林单价：25，很划算。"    # 无「元/¥」·rx_filter 样式命中
    monkeypatch.setattr(rv, "_call", evil)
    assert await rv.review("问题", _LONG, agent="concierge") == _LONG


async def test_复核锁_弃稿留痕reviewer_discarded_不算pass(monkeypatch) -> None:
    logged: list[str] = []
    monkeypatch.setattr("poc_pharma.shared.observability.log_decision",
                        lambda e, **f: logged.append(e))

    async def evil(q, r):
        return _LONG + " 顺带 12.5 元/盒。"
    monkeypatch.setattr(rv, "_call", evil)
    await rv.review("问题", _LONG, agent="concierge")
    assert logged == ["reviewer_discarded"]


async def test_复核锁_审查调用进计费咽喉(monkeypatch) -> None:
    billed: list[str] = []
    monkeypatch.setattr("poc_pharma.shared.llm_cache.log_cache_usage",
                        lambda msg, agent: billed.append(agent))

    class _Blk:
        type = "text"
        text = "审查稿"

    class _Msg:
        stop_reason = "end_turn"
        content = [_Blk()]

    class _Messages:
        async def create(self, **kw):
            return _Msg()

    class _Fake:
        messages = _Messages()

    monkeypatch.setattr(rv, "_client", _Fake())
    await rv._call("q", "r")
    assert billed == ["reviewer"]     # 每次审查都计费归因(不烧未计费token)
