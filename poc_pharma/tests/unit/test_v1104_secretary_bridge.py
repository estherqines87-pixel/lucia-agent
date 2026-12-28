"""秘书接入（WorkBuddy / 微信 OpenClaw → /api/secretary/ask）四处问题。

①没配 SECRETARY_OPERATOR → 原来按「系统」身份执行（权限全放、底价不裁）→ 现在拒绝；
②所有桥、所有人共用会话 `workbuddy-secretary` → 按来源（再按发送人）分开；令牌/代办身份也可按来源分开；
③桥带了发送人 → 后端核对白名单；
④MCP 桥超时 120 秒短于后端 300 秒 → AI 一重试后端就再办一遍 → MCP 改 330 秒 + 后端按「来源+发送人+原话」短时去重。
"""
from __future__ import annotations

import asyncio
import importlib
from typing import Any

import fastapi
import pytest

from poc_pharma import dashboard_api as d


class _Redis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)

    async def delete(self, k):
        self.kv.pop(k, None)


class _Resp:
    def __init__(self, status: int, reply: str) -> None:
        self.status_code = status
        self._reply = reply

    def json(self):
        return {"reply": self._reply}


@pytest.fixture
def bridge(monkeypatch):
    """假 Redis + 记录每次转发（url/json）；转发结果可调。"""
    for k in ("SECRETARY_TOKEN_WECHAT", "SECRETARY_OPERATOR_WECHAT", "SECRETARY_ALLOWED_SENDERS",
              "SECRETARY_ALLOWED_SENDERS_WECHAT", "SECRETARY_OPERATOR"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SECRETARY_TOKEN", "S3CRET")
    monkeypatch.setenv("SECRETARY_OPERATOR", "ou_boss")
    r = _Redis()

    async def _get_redis():
        return r

    async def _active(op):
        return True
    monkeypatch.setattr(d.webauth, "_get_redis", _get_redis)
    monkeypatch.setattr(d, "_secretary_operator_active", _active)
    d._SECRETARY_LOCAL_DEDUP.clear()
    state: dict[str, Any] = {"posts": [], "status": 200, "reply": "本周销售额已发你", "gate": None}
    import httpx

    class _Client:
        def __init__(self, **k):
            state["timeout"] = k.get("timeout")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **k):
            state["posts"].append(k["json"])
            if state["gate"] is not None:
                await state["gate"].wait()
            if state["status"] == "boom":
                raise httpx.ConnectError("down")
            return _Resp(state["status"], state["reply"])

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    state["redis"] = r
    return state


async def _ask(msg: str = "本周销售额多少", **kw: Any) -> dict[str, Any]:
    token = kw.pop("token", "S3CRET")
    return await d.secretary_ask(body=d.SecretaryAskBody(message=msg, **kw), x_secretary_token=token)


# ── ① 没配代办身份 → 拒绝 ────────────────────────────────────────────────────
async def test_missing_operator_refuses_instead_of_system_identity(bridge, monkeypatch) -> None:
    monkeypatch.delenv("SECRETARY_OPERATOR", raising=False)
    with pytest.raises(fastapi.HTTPException) as ei:
        await _ask()
    assert ei.value.status_code == 503 and "SECRETARY_OPERATOR" in str(ei.value.detail)
    assert bridge["posts"] == [], "一个字都不转给团队"


async def test_boss_open_id_is_fallback_operator(bridge, monkeypatch) -> None:
    """没单配 SECRETARY_OPERATOR 时用装机配好的老板飞书身份（SECRETARY_BOSS_OPEN_ID）——老部署的 WorkBuddy
    桥上线后不至于整个 503；仍是老板本人身份，不退回系统调用。两样都没配才拒。"""
    monkeypatch.delenv("SECRETARY_OPERATOR", raising=False)
    monkeypatch.setenv("SECRETARY_BOSS_OPEN_ID", "ou_boss_secretary_app")
    await _ask("fb1", token="S3CRET")
    assert bridge["posts"][-1]["operator"] == "ou_boss_secretary_app"


async def test_disabled_operator_refuses(bridge, monkeypatch) -> None:
    async def _gone(op):
        return False
    monkeypatch.setattr(d, "_secretary_operator_active", _gone)
    with pytest.raises(fastapi.HTTPException) as ei:
        await _ask()
    assert ei.value.status_code == 403 and bridge["posts"] == []


async def test_operator_active_lookup(monkeypatch) -> None:
    seen: list[tuple[str, tuple]] = []

    class _C:
        async def fetchval(self, q, *a):
            seen.append((q, a))
            return "disabled"

    class _CM:
        async def __aenter__(self):
            return _C()

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(d.db_client, "get_connection", lambda: _CM())
    assert await d._secretary_operator_active("ou_boss") is False
    assert "feishu_open_id=$1 OR account=$1" in seen[0][0] and seen[0][1] == ("ou_boss",)


# ── ② 会话 / 令牌 / 身份按来源分开 ───────────────────────────────────────────
async def test_session_split_by_source_and_sender(bridge, monkeypatch) -> None:
    monkeypatch.setenv("SECRETARY_ALLOWED_SENDERS_WECHAT", "wx_boss,wx_wife")
    await _ask("a1")
    await _ask("a2", source="wechat", sender="wx_boss")
    await _ask("a3", source="wechat", sender="wx_wife")
    cids = [p["chat_id"] for p in bridge["posts"]]
    assert cids[0] == "workbuddy-secretary:workbuddy"
    assert cids[1].startswith("workbuddy-secretary:wechat:") and cids[2].startswith("workbuddy-secretary:wechat:")
    assert len(set(cids)) == 3 and "workbuddy-secretary" not in cids, "不再所有人共用一条会话"
    assert all(len(c) <= 80 for c in cids), "审批单 chat_id 列宽 80"
    assert "wx_boss" not in cids[1], "发送人只以哈希出现在会话号里"
    assert all(p["operator"] == "ou_boss" for p in bridge["posts"])


async def test_per_source_token_and_operator(bridge, monkeypatch) -> None:
    monkeypatch.setenv("SECRETARY_TOKEN_WECHAT", "WX-ONLY")
    monkeypatch.setenv("SECRETARY_OPERATOR_WECHAT", "ou_wechat_proxy")
    with pytest.raises(fastapi.HTTPException):   # WorkBuddy 那把通用令牌冒充不了微信桥
        await _ask(source="wechat", token="S3CRET")
    await _ask("b1", source="wechat", token="WX-ONLY")
    assert bridge["posts"][-1]["operator"] == "ou_wechat_proxy"
    await _ask("b2", token="S3CRET")   # WorkBuddy 不受影响
    assert bridge["posts"][-1]["operator"] == "ou_boss"
    with pytest.raises(fastapi.HTTPException):
        await _ask(token="WX-ONLY")   # 微信那把令牌也冒充不了 WorkBuddy


def test_source_is_sanitized() -> None:
    assert d._secretary_source("WeChat") == "wechat"
    assert d._secretary_source("") == "workbuddy"
    assert d._secretary_source("../../etc") == "workbuddy"
    assert d._secretary_source("x" * 40) == "workbuddy"


# ── ③ 发送人白名单 ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("allow,sender,ok", [
    ("", "", True),                    # 老 WorkBuddy 桥：令牌即身份
    ("", "wx_stranger", False),        # 桥说了是谁，但后端没法核对 → 拒
    ("wx_boss", "wx_boss", True),
    ("wx_boss", "wx_stranger", False),
    ("wx_boss", "", False),            # 配了名单就必须带发送人（不能靠不带来绕过）
])
async def test_sender_whitelist(bridge, monkeypatch, allow: str, sender: str, ok: bool) -> None:
    if allow:
        monkeypatch.setenv("SECRETARY_ALLOWED_SENDERS_WECHAT", allow)
    if ok:
        await _ask("c1", source="wechat", sender=sender)
        assert len(bridge["posts"]) == 1
    else:
        with pytest.raises(fastapi.HTTPException) as ei:
            await _ask("c1", source="wechat", sender=sender)
        assert ei.value.status_code == 403 and bridge["posts"] == []


# ── ④ 不重复执行 ─────────────────────────────────────────────────────────────
async def test_same_message_running_returns_pending(bridge) -> None:
    """MCP 超时重试：第一遍还在办，第二遍不再转发，直接说「正在办」。"""
    bridge["gate"] = asyncio.Event()
    first = asyncio.create_task(_ask("出一份华康的报价单"))
    await asyncio.sleep(0.05)
    second = await _ask("出一份华康的报价单")
    assert second.get("pending") is True and "正在办" in second["reply"]
    bridge["gate"].set()
    out = await first
    assert out["reply"] == "本周销售额已发你"
    assert len(bridge["posts"]) == 1, "同一条只真办一次"


async def test_same_message_just_done_returns_same_result(bridge) -> None:
    a = await _ask("出一份华康的报价单")
    b = await _ask("出一份华康的报价单")
    assert b.get("deduped") is True and b["reply"] == a["reply"]
    assert len(bridge["posts"]) == 1
    await _ask("出一份康泰的报价单")              # 不同的话照常办
    await _ask("出一份华康的报价单", source="wechat")   # 不同来源照常办
    assert len(bridge["posts"]) == 3


async def test_failure_releases_claim_for_retry(bridge) -> None:
    bridge["status"] = "boom"
    out = await _ask("出一份华康的报价单")
    assert "没接住" in out["reply"]
    bridge["status"] = 200
    out2 = await _ask("出一份华康的报价单")
    assert out2["reply"] == "本周销售额已发你" and len(bridge["posts"]) == 2, "没办成的不占位，重试照办"


async def test_dedup_falls_back_in_process_without_redis(bridge, monkeypatch) -> None:
    async def _no_redis():
        raise RuntimeError("down")
    monkeypatch.setattr(d.webauth, "_get_redis", _no_redis)
    await _ask("出一份华康的报价单")
    again = await _ask("出一份华康的报价单")
    assert again.get("deduped") is True and len(bridge["posts"]) == 1


def test_backend_forward_timeout_not_longer_than_bridge() -> None:
    """后端转发超时 300 秒；MCP 桥必须等得更久（否则先超时、AI 重试=重复执行）。"""
    import pathlib
    src = pathlib.Path(d.__file__).read_text(encoding="utf-8")
    seg = src[src.index("async def secretary_ask("):src.index('@router.get("/api/secretary/updates")')]
    assert "timeout=300" in seg
    mcp = importlib.import_module("poc_pharma.integrations.workbuddy_mcp_server")
    assert mcp.ASK_TIMEOUT >= 300


async def test_mcp_bridge_sends_source_sender_and_long_timeout(monkeypatch) -> None:
    monkeypatch.setenv("SECRETARY_BRIDGE_SOURCE", "WeChat")
    mcp = importlib.reload(importlib.import_module("poc_pharma.integrations.workbuddy_mcp_server"))
    got: dict[str, Any] = {}

    class _R:
        status_code = 200

        def json(self):
            return {"reply": "好的"}

    class _Client:
        def __init__(self, **k):
            got["timeout"] = k.get("timeout")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **k):
            got["json"] = k["json"]
            return _R()

    monkeypatch.setattr(mcp.httpx, "AsyncClient", _Client)
    assert await mcp.ask_team("本周销售额", sender=" wx_boss ") == "好的"
    assert got["timeout"] >= 300
    assert got["json"]["source"] == "wechat" and got["json"]["sender"] == "wx_boss"

    class _R403:
        status_code = 403

        def json(self):
            return {"detail": "发送人不在秘书接入白名单里"}

    class _Client403(_Client):
        async def post(self, url, **k):
            return _R403()

    monkeypatch.setattr(mcp.httpx, "AsyncClient", _Client403)
    assert "白名单" in await mcp.ask_team("本周销售额")
    monkeypatch.delenv("SECRETARY_BRIDGE_SOURCE")
    importlib.reload(mcp)


async def test_updates_endpoint_token_by_source(bridge, monkeypatch) -> None:
    """拉消息端点与 /ask 同一套按来源认令牌（合并时补）：微信配了自己的令牌，拉消息也只认那一把；
    不带来源 = workbuddy（老桥零变化）；桥端请求头带上来源。"""
    from poc_pharma.shared import secretary_outbox

    async def _drain():
        return [{"from": "team", "text": "出图好了"}]
    monkeypatch.setattr(secretary_outbox, "drain_workbuddy", _drain)
    monkeypatch.setenv("SECRETARY_TOKEN_WECHAT", "WX-ONLY")
    monkeypatch.setenv("SECRETARY_UPDATES_SOURCES", "workbuddy,wechat")   # 微信桥要显式放进拉取名单
    assert (await d.secretary_updates(x_secretary_token="WX-ONLY", x_secretary_source="wechat"))["updates"]
    with pytest.raises(fastapi.HTTPException):   # 通用令牌冒充不了微信桥
        await d.secretary_updates(x_secretary_token="S3CRET", x_secretary_source="wechat")
    assert (await d.secretary_updates(x_secretary_token="S3CRET", x_secretary_source=""))["updates"]
    with pytest.raises(fastapi.HTTPException):   # 微信那把也冒充不了 WorkBuddy
        await d.secretary_updates(x_secretary_token="WX-ONLY", x_secretary_source="")
    from poc_pharma.integrations import workbuddy_mcp_server as mcp
    assert mcp._headers()["X-Secretary-Source"] == mcp.SOURCE
