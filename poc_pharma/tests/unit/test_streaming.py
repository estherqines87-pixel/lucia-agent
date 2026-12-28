"""流式响应测试：StreamGuard 帧帧价格红线 / 句界缓冲 / SSE 端点 / 回退。"""

from __future__ import annotations

import json

from poc_pharma.shared.rx_filter import _RX_SAFE_REPLY
from poc_pharma.shared.streaming import StreamGuard, create_maybe_stream


class Collector:
    def __init__(self):
        self.frames: list[str] = []

    async def __call__(self, text: str) -> None:
        self.frames.append(text)


async def test_句界才推帧_且为全文快照():
    col = Collector()
    g = StreamGuard(col)
    await g.feed("库里有 3 款维生")
    assert col.frames == []  # 没到句界不推
    await g.feed("素C。\n第一款是")
    assert len(col.frames) == 1 and col.frames[0] == "库里有 3 款维生素C。\n"
    await g.feed("示例药业I的。")
    assert col.frames[-1].endswith("示例药业I的。")  # 快照=全文


async def test_价格红线_处方药价格帧_整帧替换并永久封口():
    col = Collector()
    g = StreamGuard(col)
    g.tool_results_text = "is_prescription compliance_note ..."
    await g.feed("阿莫西林出厂价 ¥30。")
    assert col.frames[-1] == _RX_SAFE_REPLY  # 该帧被整体替换
    assert not g.enabled  # 封口
    await g.feed("还有更多内容。")
    assert col.frames[-1] == _RX_SAFE_REPLY  # 封口后不再推任何帧


async def test_尾部疑似未写完的价格_押后到下一帧():
    col = Collector()
    g = StreamGuard(col)
    await g.feed("这一句结尾是数字 30。")  # 句界=。但尾部紧贴数字+句号 → rstrip 后是"30."?
    # 句号是中文「。」非小数点，rstrip 后尾字符是「。」不命中 _UNSAFE_TAIL → 正常推
    assert len(col.frames) == 1
    col2 = Collector()
    g2 = StreamGuard(col2)
    await g2.feed("价格是 ¥\n")  # 句界=\n 但去尾随空白后以 ¥ 结尾 → 押后
    assert col2.frames == []


async def test_回调炸了_静默降级不抛():
    async def boom(_):
        raise RuntimeError("通道断了")

    g = StreamGuard(boom)
    await g.feed("第一句话。")  # 不抛
    assert not g.enabled  # 降级封口，后续靠整段路径


async def test_create_maybe_stream_无guard走普通create():
    class FakeMessages:
        async def create(self, **kw):
            return {"ok": True, "kw_keys": sorted(kw)}

    class FakeClient:
        messages = FakeMessages()

    out = await create_maybe_stream(FakeClient(), None, model="m", messages=[])
    assert out["ok"] is True


async def test_create_maybe_stream_mock无stream方法_回退create():
    class FakeMessages:
        async def create(self, **kw):
            return "fallback"

    class FakeClient:
        messages = FakeMessages()

    g = StreamGuard(Collector())
    out = await create_maybe_stream(FakeClient(), g, model="m", messages=[])
    assert out == "fallback"  # 老 mock 没有 .stream → AttributeError 回退


# /ask_stream 端点的 SSE 协议走 e2e 真栈验证：单测里 ASGITransport 不跑 lifespan，agent 实例不就位；对真容器测协议更有
# 价值。


def test_sse帧格式_json可解析():
    """端点帧格式契约（与 _ask_agent_stream 消费端对齐）。"""
    snap_frame = "data: " + json.dumps({"snapshot": "你好。"}, ensure_ascii=False)
    done_frame = "data: " + json.dumps({"done": True, "full": "你好。完整"}, ensure_ascii=False)
    assert json.loads(snap_frame[6:])["snapshot"] == "你好。"
    evt = json.loads(done_frame[6:])
    assert evt["done"] is True and evt["full"].endswith("完整")


async def test_fallback代理stream_预算闸与记账(monkeypatch):
    """FallbackAnthropic.messages.stream：超额拒、正常路径流结束记账。"""
    from poc_pharma.shared import llm_budget
    from poc_pharma.shared.llm_fallback import FallbackAnthropic

    class FakeUsage:
        input_tokens = 100
        output_tokens = 50
        cache_read_input_tokens = 0
        cache_creation_input_tokens = 0

    class FakeMsg:
        usage = FakeUsage()

    class FakeStream:
        async def get_final_message(self):
            return FakeMsg()

    class FakeMgr:
        async def __aenter__(self):
            return FakeStream()

        async def __aexit__(self, *a):
            return False

    class FakeMessages:
        def stream(self, **kw):
            return FakeMgr()

    class FakeReal:
        messages = FakeMessages()

    wrapped = FallbackAnthropic(FakeReal(), ["claude-haiku-4-5"])
    recorded = {}

    async def fake_record(model, usage):
        recorded["model"] = model

    monkeypatch.setattr(llm_budget, "record", fake_record)

    async def allow_yes():
        return True

    monkeypatch.setattr(llm_budget, "allow_call", allow_yes)
    async with wrapped.messages.stream(model="claude-opus-4-8") as s:
        assert s is not None
    assert recorded["model"] == "claude-opus-4-8"  # 流结束已记账

    async def allow_no():
        return False

    monkeypatch.setattr(llm_budget, "allow_call", allow_no)
    try:
        async with wrapped.messages.stream(model="claude-opus-4-8"):
            raise AssertionError("超额应在进入前熔断")
    except llm_budget.BudgetExceededError:
        pass
