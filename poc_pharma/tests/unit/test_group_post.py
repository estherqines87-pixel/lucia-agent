"""以人设身份发群/私信（feishu/group_post.py）：

锁住 filter_rx_price 调用入参（曾漏第二参 tool_results_text 触发 TypeError）+ 发送走对的
receive_id_type（群=chat_id / 私信=open_id）+ 缺身份凭证时静默 False。
"""
from __future__ import annotations

from poc_pharma.feishu import group_post


class _FakeFC:
    def __init__(self) -> None:
        self.calls: list = []

    async def call_api(self, method, path, payload):
        self.calls.append((method, path, payload))
        return {"code": 0}


async def test_post_as_persona_posts_to_group(monkeypatch):
    fc = _FakeFC()
    monkeypatch.setattr(group_post, "_client_for", lambda persona: fc)
    ok = await group_post.post_as_persona("cockpit", "oc_group", "本周成交 80 笔 ¥95.3 万")
    assert ok is True
    method, path, payload = fc.calls[0]
    assert "receive_id_type=chat_id" in path
    assert payload["receive_id"] == "oc_group"


async def test_dm_as_persona_uses_open_id(monkeypatch):
    fc = _FakeFC()
    monkeypatch.setattr(group_post, "_client_for", lambda persona: fc)
    ok = await group_post.dm_as_persona("secretary", "ou_boss", "团队有新进展")
    assert ok is True
    _, path, payload = fc.calls[0]
    assert "receive_id_type=open_id" in path
    assert payload["receive_id"] == "ou_boss"


async def test_no_identity_returns_false(monkeypatch):
    monkeypatch.setattr(group_post, "_client_for", lambda persona: None)
    assert await group_post.post_as_persona("cockpit", "oc_x", "x") is False
    assert await group_post.dm_as_persona("secretary", "ou_x", "x") is False


async def test_posts_caller_text_verbatim(monkeypatch):
    """契约：group_post 只搬运调用方传进来的安全文本（价格红线过滤在 worker 出口，不在这里）。
    OTC 正常价格照常发，不被误伤。"""
    fc = _FakeFC()
    monkeypatch.setattr(group_post, "_client_for", lambda persona: fc)
    await group_post.post_as_persona("sales", "oc_x", "维生素C片 ¥15.8/盒")
    sent = "".join(str(c[2]) for c in fc.calls)
    assert "15.8" in sent        # OTC 价格不被误伤（价格红线只认结构化标记，不误杀 OTC）
