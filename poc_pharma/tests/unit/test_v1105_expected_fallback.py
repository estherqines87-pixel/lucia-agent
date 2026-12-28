"""已兜底的控制流异常不记成代码 Bug 签名（巡检把发版重启窗口里「流式不可用→改走非流式」当 Bug 排队修）。"""
from __future__ import annotations

import pathlib

from poc_pharma.shared import error_signatures

ROOT = pathlib.Path(__file__).resolve().parents[3]


async def test_expected_fallback_not_recorded() -> None:
    assert await error_signatures.record(error_signatures.ExpectedFallbackError("status 503"), "alert") is None


def test_expected_fallback_is_runtime_error() -> None:
    """仍是 RuntimeError：现有 except Exception / RuntimeError 的兜底照常接住。"""
    assert issubclass(error_signatures.ExpectedFallbackError, RuntimeError)


def test_stream_task_uses_expected_fallback() -> None:
    src = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    i = src.index("async def _stream_task(")
    body = src[i:src.index("\nasync def ", i + 10)]
    assert 'raise ExpectedFallbackError(f"status {r.status_code}")' in body
    assert 'raise ExpectedFallbackError("stream ended without done frame")' in body
    assert "raise RuntimeError(" not in body
