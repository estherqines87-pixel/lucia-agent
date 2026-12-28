"""行为锁：CDK 作废/充值封顶+归因/厂商留痕/引导收权/技术腔清理。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DASH = (ROOT / "dashboard_api.py").read_text(encoding="utf-8")
PTS = (ROOT / "shared/points.py").read_text(encoding="utf-8")


def test_引导三端点_收权boss():
    for ep in ("feishu-registered", "uploaded-done", "skip-feishu"):
        seg = DASH[DASH.index(f'onboarding/{ep}"'):][:400]
        assert "_boss_only" in seg, ep


def test_客户可见面_无异常类名直出():
    kbm = (ROOT / "shared/kb_media.py").read_text(encoding="utf-8")
    # note/notes 里不许再拼 type(e).__name__（真实异常只进 print 日志）
    for line in kbm.splitlines():
        if ("note" in line and "__name__" in line and "print" not in line):
            raise AssertionError(f"kb_media 客户可见 note 残留异常类名: {line.strip()}")
    assert "语音转写暂时排不上队" in DASH   # transcribe 503 人话化
