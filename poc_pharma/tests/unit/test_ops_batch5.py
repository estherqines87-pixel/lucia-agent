"""第五章 test：webhook 验签（修「token 读了从不比对」的公网洞）。

四态：配了 token 的 假token拒/真token收（v2 header 位）/url_verification（顶层位）；
没配 token 保持宽松（本地/单测行为不变）。
"""
from __future__ import annotations

from poc_pharma.feishu.webhook import FeishuWebhook, mock_message_event


async def test_configured_rejects_bad_token() -> None:
    wh = FeishuWebhook(verification_token="real-secret")
    evt = mock_message_event()  # header.token = mock_token ≠ real-secret
    out = await wh.receive(evt)
    assert out["code"] == 1 and "token" in out["msg"]


async def test_configured_accepts_good_token_v2_header() -> None:
    wh = FeishuWebhook(verification_token="real-secret")

    @wh.on("im.message.receive_v1")
    async def _h(evt):  # type: ignore[no-untyped-def]
        return {"ok": True}

    evt = mock_message_event()
    evt["header"]["token"] = "real-secret"
    out = await wh.receive(evt)
    assert out["code"] == 0 and out["result"]["ok"] is True


async def test_url_verification_checks_top_level_token() -> None:
    wh = FeishuWebhook(verification_token="real-secret")
    ok = await wh.receive({"type": "url_verification", "challenge": "c1", "token": "real-secret"})
    assert ok == {"challenge": "c1"}
    bad = await wh.receive({"type": "url_verification", "challenge": "c1", "token": "wrong"})
    assert bad["code"] == 1  # 假来源连 challenge 都不给


async def test_unconfigured_stays_permissive(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv("FEISHU_VERIFICATION_TOKEN", raising=False)
    wh = FeishuWebhook()  # 未配置 → 不校验（本地/mock 流程不变）
    out = await wh.receive({"type": "url_verification", "challenge": "c2"})
    assert out == {"challenge": "c2"}
