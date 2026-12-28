"""Dashboard 单任务流式 + 粘性快路（应用端提速）。

钉死：①无歧义续轮短答（序号/确认词）走快路不进拆分 LLM ②含糊短答/新指令仍走 LLM
③_stream_task 正常解析 snapshot/done 帧 ④流式挂了回退非流式、回复绝不丢。
"""
from __future__ import annotations

import pytest

from poc_pharma import dashboard_api as dapi

# ---------------- 1. 粘性快路 ----------------

@pytest.mark.parametrize("msg", ["1", "2", "第一个", "第2个", "好的", "嗯", "确认", "继续",
                                 "不要", "是的", "没问题", "开吧", "取消"])
def test_续轮短答白名单命中(msg) -> None:
    assert dapi._CONT_RE.match(msg)


@pytest.mark.parametrize("msg", ["查库存", "出个报价", "维C", "优品", "给客户发邮件", "13盒"])
def test_可能是新指令或品名_不进白名单(msg) -> None:
    assert not dapi._CONT_RE.match(msg)      # 含糊的仍交给 LLM 带语境判定


async def test_快路不调拆分LLM(monkeypatch) -> None:
    def _boom():
        raise AssertionError("快路不该调 LLM")
    monkeypatch.setattr(dapi, "_multi_client", _boom)
    tasks = await dapi._split_tasks("好的", locked=None, stick="sales")
    assert tasks == [{"agent": "sales", "task": "好的"}]     # 原话直达粘性同事


# ---------------- 2. 流式任务解析 ----------------

class _FakeStreamResp:
    status_code = 200

    def __init__(self, lines):
        self._lines = lines

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FakeClient:
    def __init__(self, lines):
        self._lines = lines

    def stream(self, *a, **k):
        return _FakeStreamResp(self._lines)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


async def test_流式帧解析_快照加终帧(monkeypatch) -> None:
    import httpx
    lines = [
        'data: {"snapshot": "您好，"}',
        'data: {"snapshot": "您好，维C 有货。"}',
        'data: {"done": true, "full": "您好，维C 有货，需要来点吗？", "attachments": [{"n": 1}]}',
    ]
    monkeypatch.setattr(httpx, "AsyncClient", lambda **k: _FakeClient(lines))
    out = [x async for x in dapi._stream_task("http://sales:8000/ask", "维C 有货吗", "op", "chat")]
    kinds = [k for k, _ in out]
    assert kinds == ["snap", "snap", "done"]
    assert out[0][1] == "您好，"
    done = out[-1][1]
    assert done["ok"] is True and "需要来点吗" in done["reply"]
    assert done["attachments"] == [{"n": 1}]


async def test_流式挂了_回退非流式_回复不丢(monkeypatch) -> None:
    import httpx

    class _BoomClient:
        def stream(self, *a, **k):
            raise RuntimeError("connect refused")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    async def _fallback(url, task_text, operator, chat_id, content=None, web_uid="", plan_only=False):
        return {"ok": True, "reply": "整段回退的回复", "attachments": []}

    monkeypatch.setattr(httpx, "AsyncClient", lambda **k: _BoomClient())
    monkeypatch.setattr(dapi, "_run_task", _fallback)
    out = [x async for x in dapi._stream_task("http://sales:8000/ask", "你好", "op", "chat")]
    assert out[-1][0] == "done" and out[-1][1]["reply"] == "整段回退的回复"


async def test_收到过帧后断流_不整单重放(monkeypatch) -> None:
    # 下游已开工（可能已写台账/出文件）——断流后绝不回退重跑（副作用防重），诚实收尾
    import httpx
    lines = ['data: {"snapshot": "半截就断了"}']     # 服务端中途断流

    async def _boom(url, task_text, operator, chat_id, content=None):
        raise AssertionError("已收到帧就不该整单重放")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **k: _FakeClient(lines))
    monkeypatch.setattr(dapi, "_run_task", _boom)
    out = [x async for x in dapi._stream_task("http://sales:8000/ask", "你好", "op", "chat")]
    assert out[0] == ("snap", "半截就断了")
    assert out[-1][0] == "done" and "历史会话" in out[-1][1]["reply"]   # 诚实提示去确认，不重跑
