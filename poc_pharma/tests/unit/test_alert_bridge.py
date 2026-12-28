"""告警桥 + 多 token 验签测试（待运营两件的可操作化）。"""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from poc_pharma.feishu.webhook import FeishuWebhook
from poc_pharma.shared.alert_bridge import format_alerts

AM_PAYLOAD = {
    "alerts": [
        {
            "status": "firing",
            "labels": {"alertname": "LLMBudgetExhausted", "severity": "critical"},
            "annotations": {"summary": "LLM 月预算已耗尽"},
        },
        {
            "status": "resolved",
            "labels": {"alertname": "ServiceDown"},
            "annotations": {},
        },
    ]
}


def test_format_alerts_文本汇总():
    text = format_alerts(AM_PAYLOAD)
    assert "🔥 [firing] LLMBudgetExhausted (critical)：LLM 月预算已耗尽" in text
    assert "✅ [resolved] ServiceDown" in text
    assert text.startswith("Lucia 告警")   # 品牌改名


def test_format_alerts_空与风暴封顶():
    assert format_alerts({}) == ""
    storm = {"alerts": [{"status": "firing", "labels": {"alertname": f"A{i}"}} for i in range(15)]}
    text = format_alerts(storm)
    assert "另有 5 条同批告警省略" in text


async def test_多token验签_任一匹配放行():
    wh = FeishuWebhook(verification_token="tok-a, tok-b,tok-c")
    ok = await wh.receive({"type": "url_verification", "token": "tok-b", "challenge": "x"})
    assert ok == {"challenge": "x"}
    bad = await wh.receive({"type": "url_verification", "token": "tok-z", "challenge": "x"})
    assert bad["msg"] == "invalid verification token"
    # 单 token 旧行为不变
    wh1 = FeishuWebhook(verification_token="only")
    ok1 = await wh1.receive({"type": "url_verification", "token": "only", "challenge": "y"})
    assert ok1 == {"challenge": "y"}


async def _post_bridge(token_qs: str | None, monkeypatch_env: dict | None = None):
    from poc_pharma.main import app

    url = "/alert_bridge" + (f"?token={token_qs}" if token_qs else "")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        return await ac.post(url, json=AM_PAYLOAD)


async def test_桥_未配token_403(monkeypatch):
    import poc_pharma.main  # noqa: F401 —— 先导入（导入时 load_dotenv 会把开发机 .env 的令牌读回来），再删
    monkeypatch.delenv("ALERT_BRIDGE_TOKEN", raising=False)
    resp = await _post_bridge("whatever")
    assert resp.status_code == 403


async def test_桥_错token_401(monkeypatch):
    monkeypatch.setenv("ALERT_BRIDGE_TOKEN", "right")
    resp = await _post_bridge("wrong")
    assert resp.status_code == 401


async def test_桥_对token_未配飞书hook_503(monkeypatch):
    monkeypatch.setenv("ALERT_BRIDGE_TOKEN", "right")
    monkeypatch.delenv("FEISHU_ONCALL_WEBHOOK", raising=False)
    resp = await _post_bridge("right")
    assert resp.status_code == 503


async def test_桥_全配齐_转发飞书(monkeypatch):
    monkeypatch.setenv("ALERT_BRIDGE_TOKEN", "right")
    monkeypatch.setenv("FEISHU_ONCALL_WEBHOOK", "https://open.feishu.cn/open-apis/bot/v2/hook/fake")

    sent = {}

    class FakeResp:
        status_code = 200

    class FakeClient:
        async def post(self, url, json=None):
            sent["url"] = url
            sent["json"] = json
            return FakeResp()

    import poc_pharma.shared.alert_bridge as ab

    monkeypatch.setattr(ab, "format_alerts", format_alerts)
    import poc_pharma.shared.http_client as hc

    monkeypatch.setattr(hc, "get_client", lambda: FakeClient())
    resp = await _post_bridge("right")
    assert resp.status_code == 200
    assert resp.json()["sent"] is True
    assert sent["json"]["msg_type"] == "text"
    assert "LLMBudgetExhausted" in sent["json"]["content"]["text"]
