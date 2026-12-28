"""LLM 客户端 UA 疫苗。

三道锁：
1. 包装类默认带中性 UA（不含 anthropic 字样，防 AI-Bot 名单误杀）。
2. 调用方自带 default_headers/UA 不被覆盖（合并语义）。
3. 契约锁：生产代码禁止直接 `from anthropic import AsyncAnthropic`（必须走咽喉）。
"""
from __future__ import annotations

import re
from pathlib import Path

from poc_pharma.shared.llm_client import AsyncAnthropic, neutral_ua

REPO = Path(__file__).resolve().parents[3]


def _ua_of(client) -> str:
    return dict(getattr(client, "_custom_headers", {}) or {}).get("User-Agent", "")


def test_default_neutral_ua(monkeypatch):
    monkeypatch.delenv("QK_LLM_UA", raising=False)
    monkeypatch.setenv("CLIENT_LATEST_VERSION", "9.9.9")
    c = AsyncAnthropic(api_key="test-key")
    ua = _ua_of(c)
    assert ua == "LuciaOS/9.9.9"   # 品牌迁移
    assert "anthropic" not in ua.lower() and "claude" not in ua.lower()


def test_env_override_and_caller_headers_kept(monkeypatch):
    monkeypatch.setenv("QK_LLM_UA", "MyBox/1.0")
    assert neutral_ua() == "MyBox/1.0"
    # 调用方显式给了 UA → 尊重调用方，不强改
    c = AsyncAnthropic(api_key="k", default_headers={"User-Agent": "Caller/2.0", "X-Extra": "1"})
    h = dict(getattr(c, "_custom_headers", {}) or {})
    assert h.get("User-Agent") == "Caller/2.0" and h.get("X-Extra") == "1"


def test_no_direct_sdk_import_in_prod_code():
    """契约锁：生产代码必须走 shared/llm_client 咽喉（tests/scripts 豁免）。"""
    bad: list[str] = []
    pat = re.compile(r"from anthropic import .*AsyncAnthropic")
    for p in (REPO / "poc_pharma").rglob("*.py"):
        rel = p.relative_to(REPO).as_posix()
        if "/tests/" in rel or "/scripts/" in rel or rel.endswith("shared/llm_client.py"):
            continue
        if pat.search(p.read_text(encoding="utf-8", errors="ignore")):
            bad.append(rel)
    assert not bad, f"这些文件绕开了 llm_client UA 咽喉：{bad}"
