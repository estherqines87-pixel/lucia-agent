"""Lucia PoC - 第 1 个 hello world 测试

骨架验证: main.py 能跑 + FastAPI 路由正常
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from poc_pharma.main import app


@pytest.fixture
def client() -> TestClient:
    """FastAPI 测试客户端"""
    return TestClient(app)


def test_root_returns_project_info(client: TestClient) -> None:
    """根路径返回项目信息"""
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "企业 AI 中控系统"
    assert data["version"] == "0.1.0"
    assert "sales" in data["agents"]
    assert len(data["agents"]) == 4


def test_health_check(client: TestClient) -> None:
    """健康检查返回 ok"""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_live_probe(client: TestClient) -> None:
    """存活探针：进程在就 200 alive。"""
    r = client.get("/live")
    assert r.status_code == 200 and r.json()["status"] == "alive"


def test_ready_probe(client: TestClient) -> None:
    """就绪探针：网关无状态，进程在即 ready。"""
    r = client.get("/ready")
    assert r.status_code == 200 and r.json()["status"] == "ready"


# ── P1-e：飞书「绑定 <认领码>」指令解析 ──
def test_parse_bind_code() -> None:
    import json as _json

    from poc_pharma.main import _parse_bind_code

    def mk(t: str) -> dict:
        return {"content": _json.dumps({"text": t})}

    assert _parse_bind_code(mk("绑定 AB3X9Z")) == "AB3X9Z"
    assert _parse_bind_code(mk("绑定码 abc123")) == "abc123"
    assert _parse_bind_code(mk("bind XY12")) == "XY12"
    assert _parse_bind_code(mk("绑定：AB3X9Z")) == "AB3X9Z"
    # 非绑定指令 → None（不误伤正常聊天）
    assert _parse_bind_code(mk("帮我查阿莫西林价格")) is None
    assert _parse_bind_code(mk("绑定")) is None
    assert _parse_bind_code(mk("我想绑定一下账号谢谢")) is None


async def test_detect_bind_code_bare(monkeypatch) -> None:
    """裸码（不带「绑定」）：是有效认领码才当绑定，否则当普通聊天。"""
    import json as _json

    from poc_pharma import main

    def mk(t: str) -> dict:
        return {"content": _json.dumps({"text": t})}

    async def fake_valid(code):
        return code.upper() == "XP3RU6"   # 只有这个是有效认领码

    monkeypatch.setattr("poc_pharma.shared.webauth.claim_code_valid", fake_valid)
    assert await main._detect_bind_code(mk("绑定 AB3X9Z")) == "AB3X9Z"   # 显式仍走
    assert await main._detect_bind_code(mk("XP3RU6")) == "XP3RU6"        # 有效裸码→绑定
    assert await main._detect_bind_code(mk("ABCDEF")) is None            # 6位但非有效码→普通聊天
    assert await main._detect_bind_code(mk("你好啊")) is None            # 普通消息


# ── P1-e：群里多 bot 抢同一条「绑定」只处理一次 ──
async def test_claim_bind_once_dedups(monkeypatch) -> None:
    import poc_pharma.main as m

    store: dict = {}

    class _R:
        async def set(self, k, v, nx=False, ex=None):
            if nx and k in store:
                return None
            store[k] = v
            return True

    async def _gr():
        return _R()

    monkeypatch.setattr(m, "_get_dedup_redis", _gr)
    assert await m._claim_bind_once("msg1") is True       # 第一个 bot 抢到
    assert await m._claim_bind_once("msg1") is False       # 其余 4 个抢不到→静默
    assert await m._claim_bind_once("") is True             # 空 id 放行(单 bot 场景)
