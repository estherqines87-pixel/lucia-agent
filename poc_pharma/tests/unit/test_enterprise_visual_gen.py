"""企业视觉物料能力测试（Skill: enterprise-visual-ppt-poster 接入 Aria）。

重点守两件事：
1. 价格红线——单价在 spec 构建层被代码抹掉（GPT-Image-2 把字烤进图，文本过滤抓不到，必须前移）。
2. 未配 OPENAI_API_KEY 时自动 dry-run：只产 spec、不触网、不崩。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from poc_pharma.agents.sales.capabilities import enterprise_visual_gen as ev
from poc_pharma.agents.sales.capabilities.enterprise_visual_gen import (
    _redact_prices,
    generate_enterprise_visual,
)

# ---------------- 价格红线：单价代码兜底 ----------------

def test_redact_unit_price_label_always() -> None:
    """单价标签（出厂价/批发价/...）任何场景都抹——含 BP。"""
    out, hit = _redact_prices("出厂价：¥3.5", allow_money=True)
    assert hit is True
    assert "3.5" not in out and "¥" not in out
    assert "详询" in out


def test_redact_money_in_non_bp() -> None:
    """非 BP 类：¥/元 金额一律抹（海报/PPT/招商不该带价）。"""
    out, hit = _redact_prices("阿莫西林 ¥3.5/盒，下单 99元", allow_money=False)
    assert hit is True
    assert "3.5" not in out and "99" not in out
    assert "阿莫西林" in out  # 只抹价，不伤药名/正文


def test_money_kept_in_bp() -> None:
    """路演 BP：放行 ¥/元 财务大数（正当用途），不算命中。"""
    out, hit = _redact_prices("目标年化 ¥2亿，收入线一 5000元", allow_money=True)
    assert hit is False
    assert "¥2亿" in out and "5000元" in out


# ---------------- 入口校验 ----------------

@pytest.mark.asyncio
async def test_unknown_output_type_returns_error() -> None:
    result = await generate_enterprise_visual(output_type="不存在", company_name="健康药业")
    assert "error" in result


# ---------------- dry-run 端到端（无 key、不触网） ----------------

# ---------------- 台账写入：字段形状（不触网） ----------------

@pytest.mark.asyncio
async def test_to_bitable_record_shape(monkeypatch) -> None:
    """企业视觉物料台账：字段名/类型正确、表 ID 正确，且不触网。"""
    from poc_pharma.agents.sales.capabilities import enterprise_visual_to_bitable as evb

    captured: dict = {}

    class _FakeClient:
        def __init__(self, **_kw: object) -> None:
            pass

        async def write_bitable_records(self, app_token, table_id, records):  # noqa: ANN001
            captured.update(app_token=app_token, table_id=table_id, records=records)
            return {"code": 0}

    monkeypatch.setattr(evb, "FeishuClient", _FakeClient)
    r = await evb.record_enterprise_visual_to_bitable(
        company_name="健康药业",
        output_type="企业海报",
        slides_count=3,
        redacted_price=True,
    )
    assert r["recorded"] is True
    assert captured["app_token"] == evb.EV_APP_TOKEN
    assert captured["table_id"] == evb.EV_TABLE_ID
    rec = captured["records"][0]
    assert rec["企业名称"] == "健康药业"
    assert rec["物料类型"] == "企业海报"
    assert rec["页数"] == 3 and isinstance(rec["页数"], int)
    # 字段类型化：价格合规抹除=复选框(bool)、生成日期=日期(毫秒)
    assert rec["价格合规抹除"] is True
    assert isinstance(rec["生成日期"], int)


# ---------------- 异步分流：有 key + 飞书会话 → 秒回，后台出图 ----------------

@pytest.mark.asyncio
async def test_async_dispatch_when_chat_id(monkeypatch, tmp_path: Path) -> None:
    """有 key 且传了 feishu_chat_id → 立刻返回 generating_async，重活丢后台（不卡回复链路）。"""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    captured: dict = {}

    async def _fake_deliver(spec_path, out_dir, **kw):  # noqa: ANN001
        captured.update(kw)
        captured["ran"] = True

    # 把后台真出图+推送整体换成桩，避免触网
    monkeypatch.setattr(ev, "_generate_and_deliver", _fake_deliver)

    r = await generate_enterprise_visual(
        output_type="company_ppt",
        company_name="健康药业",
        slides=[{"title": "核心能力", "points": ["A", "B"]}],
        feishu_chat_id="oc_test_chat",
        output_dir=tmp_path,
    )
    # 回复链路必须秒回、且不带可发送文件路径
    assert r["status"] == "generating_async"
    assert r["slides_count"] == 1
    assert not any(k.endswith("_path") for k in r)

    await asyncio.sleep(0.05)  # 让后台任务跑一下
    assert captured.get("ran") is True
    assert captured.get("feishu_chat_id") == "oc_test_chat"
