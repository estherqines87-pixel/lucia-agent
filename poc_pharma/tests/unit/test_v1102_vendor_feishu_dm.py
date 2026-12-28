"""厂商告警第二条路：飞书应用私信厂商本人。

锁三件事：
① 没配 VENDOR_ONCALL_FEISHU_OPEN_ID → 行为与原来逐字一致（只走 webhook·没 webhook 返回 False·绝不碰飞书客户端）；
② 配了 open_id → webhook 没配 / 失效（HTTP 200 但正文 code=19001）/ 网络异常 时，用 FeishuClient 以 open_id 私信；
③ 私信被拒 / 抛异常 → False，绝不抛到调用方。
"""
from __future__ import annotations

import json
from typing import Any

import pytest

from poc_pharma.shared import ops_notify


@pytest.fixture(autouse=True)
def _vendor_dm_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """借 Nova 私信 默认关（VENDOR_ALERT_DM）；本文件测的就是这条通道本身 → 显式打开。"""
    monkeypatch.setenv("VENDOR_ALERT_DM", "1")


class _Resp:
    def __init__(self, status: int, body: Any):
        self.status_code = status
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class _Client:
    def __init__(self, resp: Any):
        self.resp = resp
        self.calls: list[tuple[str, dict]] = []

    async def post(self, url, json=None, timeout=None):  # noqa: A002
        self.calls.append((url, json))
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


class _FC:
    created = 0
    calls: list[tuple[str, str, dict]] = []
    answer: Any = {"code": 0}

    def __init__(self, *a, **kw):
        type(self).created += 1
        assert kw.get("mock_mode") is False, "必须真发（mock_mode=False）"

    async def call_api(self, method, path, data=None):
        type(self).calls.append((method, path, data or {}))
        if isinstance(type(self).answer, Exception):
            raise type(self).answer
        return type(self).answer


@pytest.fixture
def fc(monkeypatch):
    _FC.created = 0
    _FC.calls = []
    _FC.answer = {"code": 0}
    import poc_pharma.feishu.client as c
    monkeypatch.setattr(c, "FeishuClient", _FC)
    return _FC


def _hook(monkeypatch, resp):
    client = _Client(resp)
    import poc_pharma.shared.http_client as h
    monkeypatch.setattr(h, "get_client", lambda: client)
    return client


async def test_没配open_id时行为不变_只走webhook(monkeypatch, fc):
    monkeypatch.delenv("VENDOR_ONCALL_FEISHU_OPEN_ID", raising=False)
    monkeypatch.delenv("VENDOR_ONCALL_WEBHOOK", raising=False)
    assert await ops_notify.notify_vendor("x") is False
    monkeypatch.setenv("VENDOR_ONCALL_WEBHOOK", "https://hook.example/x")
    client = _hook(monkeypatch, _Resp(200, {"code": 0}))
    assert await ops_notify.notify_vendor("hello") is True
    assert client.calls and client.calls[0][1]["content"]["text"] == "hello"
    assert fc.created == 0, "没配 open_id 绝不碰飞书客户端"


async def test_webhook失效回200但code19001_视为失败_转私信(monkeypatch, fc):
    monkeypatch.setenv("VENDOR_ONCALL_WEBHOOK", "https://hook.example/x")
    monkeypatch.setenv("VENDOR_ONCALL_FEISHU_OPEN_ID", "ou_abc")
    _hook(monkeypatch, _Resp(200, {"code": 19001, "msg": "token invalid"}))
    assert await ops_notify.notify_vendor("告警") is True
    assert fc.created == 1
    m, path, data = fc.calls[0]
    assert m == "POST" and path == "/im/v1/messages?receive_id_type=open_id"
    assert data["receive_id"] == "ou_abc" and data["msg_type"] == "text"
    assert json.loads(data["content"])["text"] == "告警"


async def test_没配webhook只配open_id_直接私信(monkeypatch, fc):
    monkeypatch.delenv("VENDOR_ONCALL_WEBHOOK", raising=False)
    monkeypatch.setenv("VENDOR_ONCALL_FEISHU_OPEN_ID", "ou_abc")
    assert await ops_notify.notify_vendor("告警") is True
    assert fc.created == 1


async def test_webhook网络异常_转私信(monkeypatch, fc):
    monkeypatch.setenv("VENDOR_ONCALL_WEBHOOK", "https://hook.example/x")
    monkeypatch.setenv("VENDOR_ONCALL_FEISHU_OPEN_ID", "ou_abc")
    _hook(monkeypatch, RuntimeError("boom"))
    assert await ops_notify.notify_vendor("告警") is True


async def test_webhook成功就不再私信(monkeypatch, fc):
    monkeypatch.setenv("VENDOR_ONCALL_WEBHOOK", "https://hook.example/x")
    monkeypatch.setenv("VENDOR_ONCALL_FEISHU_OPEN_ID", "ou_abc")
    _hook(monkeypatch, _Resp(200, ValueError("not json")))   # 别家 webhook 正文不是 JSON → 按 200 算送达
    assert await ops_notify.notify_vendor("告警") is True
    assert fc.created == 0


async def test_私信被拒或异常_返回False不抛(monkeypatch, fc):
    monkeypatch.delenv("VENDOR_ONCALL_WEBHOOK", raising=False)
    monkeypatch.setenv("VENDOR_ONCALL_FEISHU_OPEN_ID", "ou_abc")
    fc.answer = {"code": 230001, "msg": "no permission"}
    assert await ops_notify.notify_vendor("告警") is False
    fc.answer = RuntimeError("down")
    assert await ops_notify.notify_vendor("告警") is False
    monkeypatch.setenv("VENDOR_ONCALL_FEISHU_OPEN_ID", "not-an-open-id")
    fc.created = 0
    assert await ops_notify.notify_vendor("告警") is False and fc.created == 0


def test_客户机样例配置不列这个变量():
    """边界：这条路只给中央；客户交付的 .env.example 绝不出现它。"""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[3]
    for p in (root / "deploy" / "customer").rglob("*.env.example"):
        assert "VENDOR_ONCALL_FEISHU_OPEN_ID" not in p.read_text(encoding="utf-8"), p


async def test_告警桥没配网址时私信Boss(monkeypatch, fc):
    from poc_pharma.shared import alert_bridge
    monkeypatch.delenv("FEISHU_ONCALL_WEBHOOK", raising=False)
    monkeypatch.setenv("VENDOR_ONCALL_FEISHU_OPEN_ID", "ou_abc")
    payload = {"alerts": [{"status": "firing", "labels": {"alertname": "X", "severity": "critical"},
                           "annotations": {"summary": "s"}}]}
    r = await alert_bridge.forward_to_feishu(payload)
    assert r.get("sent") is True and r.get("via") == "dm" and fc.created == 1
    monkeypatch.delenv("VENDOR_ONCALL_FEISHU_OPEN_ID", raising=False)
    r = await alert_bridge.forward_to_feishu(payload)
    assert r == {"sent": False, "reason": "FEISHU_ONCALL_WEBHOOK unset"}   # 原有语义不变（main 据此回 503）
