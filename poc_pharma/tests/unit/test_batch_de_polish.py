"""E 行为锁：压缩交接契约 / 经验 no-op 门 / 联网域名白名单 /企业开关白名单不含安全闸 / 语音 ASR 容错标记。"""
from __future__ import annotations

import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_d3_压缩prompt成对契约() -> None:
    src = (_ROOT / "shared" / "context_squeeze.py").read_text()
    assert "交接" in src and "原文" in src, "压缩 prompt 应含交接契约+保词原则"
    assert "早前对话交接摘要" in src, "读方注入前缀应声明这是交接摘要"


def test_e4_联网域名过滤_白名单优先(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import deep_research as dr

    monkeypatch.setenv("RESEARCH_WEB_ALLOWED_DOMAINS", "gov.cn, nmpa.gov.cn")
    monkeypatch.setenv("RESEARCH_WEB_BLOCKED_DOMAINS", "evil.com")
    assert dr._web_domain_filter() == {"allowed_domains": ["gov.cn", "nmpa.gov.cn"]}
    monkeypatch.setenv("RESEARCH_WEB_ALLOWED_DOMAINS", "")
    assert dr._web_domain_filter() == {"blocked_domains": ["evil.com"]}
    monkeypatch.setenv("RESEARCH_WEB_BLOCKED_DOMAINS", "")
    assert dr._web_domain_filter() == {}   # 都没配=行为与今天一致


def test_e6_企业可设开关白名单不含安全闸() -> None:
    """防线/运维闸绝不进老板面板可设名单——企业只能加保护不能关防线。"""
    from poc_pharma.shared.runtime_flags import TOGGLEABLE

    for guard in ("FF_OUTPUT_REVIEWER", "FF_INJECTION_GUARD", "FF_SOUL_SEAL",
                  "FF_MULTI_TENANT", "FF_SIGNUP_INVITE"):
        assert guard not in TOGGLEABLE, f"安全/运维闸 {guard} 不许进面板可设白名单"


def test_e2_语音转写带ASR容错标记() -> None:
    src = (_ROOT / "feishu" / "ingest.py").read_text()
    assert "语音转写，同音字按业务词理解" in src, "语音轮应给模型 ASR 容错指令（终审A17 精简版·防指令噪音进对话史）"


async def test_e3_公告通道_env不配返回空(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as da

    monkeypatch.delenv("ANNOUNCEMENTS_URL", raising=False)
    assert await da.dashboard_announcements() == {"announcements": []}


async def test_e3_公告通道_拉取失败静默空(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api as da

    monkeypatch.setenv("ANNOUNCEMENTS_URL", "http://127.0.0.1:1/none.json")  # 必然连接失败
    da._ANN_CACHE.update(ts=0.0, data=None)
    assert await da.dashboard_announcements() == {"announcements": []}
