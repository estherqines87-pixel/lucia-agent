"""WorkBuddy 秘书接入测试：出站队列 + 后端端点鉴权/转发。

价格红线正交：本层只搬运/转发，不碰价格(转发经 /ask 才过价格红线)。可靠性：队列 fail-open、转发失败友好兜底。
"""
from __future__ import annotations

import fastapi
import pytest

from poc_pharma import dashboard_api
from poc_pharma.shared import secretary_outbox


class _FakeRedis:
    """按 key 分队列（小秘双队列：WorkBuddy _KEY / 主动汇报 _KEY_REPORT 互不干扰）。"""

    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.kv: dict[str, str] = {}

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None          # 去重键已存在 → 判定为重复
        self.kv[k] = v
        return True

    async def lpush(self, k, v):
        self.lists.setdefault(k, []).insert(0, v)

    async def ltrim(self, k, a, b):
        if k in self.lists:
            self.lists[k] = self.lists[k][a:b + 1]

    async def rpop(self, k):
        lst = self.lists.get(k) or []
        return lst.pop() if lst else None


# ── 出站队列：入队→拉取(时间正序)→取走即清 + fail-open ──
async def test_outbox_enqueue_drain_order(monkeypatch):
    fake = _FakeRedis()

    async def gr():
        return fake

    monkeypatch.setattr(secretary_outbox, "_get_redis", gr)
    monkeypatch.delenv("WECOM_SECRETARY_WEBHOOK", raising=False)
    await secretary_outbox.notify_secretary("第一条", "Aria")
    await secretary_outbox.notify_secretary("第二条", "Atlas")
    ups = await secretary_outbox.drain_updates()
    assert [u["text"] for u in ups] == ["第一条", "第二条"]   # lpush+rpop = 时间正序
    assert ups[0]["from"] == "Aria"
    assert await secretary_outbox.drain_updates() == []        # 取走即清
    await secretary_outbox.notify_secretary("", "x")           # 空文本不入队
    assert await secretary_outbox.drain_updates() == []


async def test_outbox_dedup_no_duplicate(monkeypatch):
    """同一条(from+text)短窗口内只入一次——杜绝"自己通知自己"式重复。"""
    fake = _FakeRedis()

    async def gr():
        return fake

    monkeypatch.setattr(secretary_outbox, "_get_redis", gr)
    monkeypatch.delenv("WECOM_SECRETARY_WEBHOOK", raising=False)
    # 模拟前端 POST 自动重试 3 次 → 同一条推 3 遍
    for _ in range(3):
        await secretary_outbox.notify_secretary("【续费申请】企业#1 申请续费 12 个月", "运维")
    ups = await secretary_outbox.drain_updates()
    assert len(ups) == 1                                       # 只入 1 条，另外 2 条被去重
    # 不同内容不受影响
    await secretary_outbox.notify_secretary("另一条不同的", "运维")
    assert len(await secretary_outbox.drain_updates()) == 1


async def test_dashboard_queue_independent(monkeypatch):
    """#2 Dashboard 桌面通知队列：notify 同时入 _KEY_DASH，与 WorkBuddy 队列独立、各取各的互不抢。"""
    fake = _FakeRedis()

    async def gr():
        return fake

    monkeypatch.setattr(secretary_outbox, "_get_redis", gr)
    monkeypatch.delenv("WECOM_SECRETARY_WEBHOOK", raising=False)
    await secretary_outbox.notify_secretary("出图完成", "Aria")
    dash = await secretary_outbox.drain_dashboard()
    assert [u["text"] for u in dash] == ["出图完成"]            # Dashboard 队列收到
    wb = await secretary_outbox.drain_updates()                # WorkBuddy 队列也独立收到
    assert [u["text"] for u in wb] == ["出图完成"]
    assert await secretary_outbox.drain_dashboard() == []      # 各取走即清，互不抢


async def test_outbox_failopen(monkeypatch):
    async def boom():
        raise RuntimeError("redis down")

    monkeypatch.setattr(secretary_outbox, "_get_redis", boom)
    monkeypatch.delenv("WECOM_SECRETARY_WEBHOOK", raising=False)
    await secretary_outbox.notify_secretary("x", "y")          # 入队失败不抛
    assert await secretary_outbox.drain_updates() == []        # 取失败→空(fail-open)


# ── 端点鉴权：未配/不符 token → 403(fail-closed) ──
def test_secretary_token_guard(monkeypatch):
    monkeypatch.setenv("SECRETARY_TOKEN", "S3CRET")
    dashboard_api._require_secretary_token("S3CRET")            # 不抛
    with pytest.raises(fastapi.HTTPException):
        dashboard_api._require_secretary_token("wrong")
    monkeypatch.delenv("SECRETARY_TOKEN", raising=False)
    with pytest.raises(fastapi.HTTPException):                  # 未配 token → fail-closed
        dashboard_api._require_secretary_token("anything")


# ── /api/secretary/ask：鉴权后转发到 /ask，回 reply ──
async def test_secretary_ask_forwards(monkeypatch):
    monkeypatch.setenv("SECRETARY_TOKEN", "S3CRET")
    # 没配代办身份一律拒绝（不再按系统身份执行）——这里配上；去重占位走进程内兜底（不连真 Redis）
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_boss")
    monkeypatch.delenv("SECRETARY_ALLOWED_SENDERS", raising=False)

    async def _active(op):
        return True

    async def _no_redis():
        raise RuntimeError("no redis in unit test")
    monkeypatch.setattr(dashboard_api, "_secretary_operator_active", _active)
    monkeypatch.setattr(dashboard_api.webauth, "_get_redis", _no_redis)
    dashboard_api._SECRETARY_LOCAL_DEDUP.clear()
    import httpx

    class _Resp:
        status_code = 200

        def json(self):
            return {"reply": "Nova：已转给 Aria 处理"}

    class _Client:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **k):
            assert url.endswith("/ask") and k["json"]["message"] == "给示例连锁药店B出方案"
            # /ask 的 AskRequest extra=forbid：只能发 message/chat_id/operator，绝不能发 session_id
            assert "chat_id" in k["json"] and "session_id" not in k["json"]
            return _Resp()

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    out = await dashboard_api.secretary_ask(
        body=dashboard_api.SecretaryAskBody(**{"message": "给示例连锁药店B出方案"}), x_secretary_token="S3CRET")
    assert "已转给 Aria" in out["reply"]
    # 空消息直接回，不转发
    assert "空" in (await dashboard_api.secretary_ask(
        body=dashboard_api.SecretaryAskBody(**{"message": "  "}), x_secretary_token="S3CRET"))["reply"]


async def test_secretary_updates_drains(monkeypatch):
    monkeypatch.setenv("SECRETARY_TOKEN", "S3CRET")

    async def fake_drain(limit=50):
        return [{"from": "Atlas", "text": "本周销售额 ¥95万"}]

    monkeypatch.setattr(secretary_outbox, "drain_updates", fake_drain)
    out = await dashboard_api.secretary_updates(x_secretary_token="S3CRET")
    assert out["updates"][0]["from"] == "Atlas"
    # 无 token → 403
    with pytest.raises(fastapi.HTTPException):
        await dashboard_api.secretary_updates(x_secretary_token="")
