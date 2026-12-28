"""「今天几号」注入（时间戳批）行为锁。

- 开关开：本轮用户消息末尾的「系统附加」块里带今天日期（不再排在 system 末尾——那里会把对话中枢历史上的缓存断点每分钟打
  掉一次）；system 逐字节不变。
- 开关关：system 与 messages 都与原来完全一致（前缀缓存/旧测试零影响）。
- clock 工具函数：时区回落、相对时间人话。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from poc_pharma.shared import clock, clock_context, runtime_flags
from poc_pharma.shared.llm_cache import cached_system


def _reset_flags() -> None:
    runtime_flags._CACHE.clear()
    runtime_flags._ECACHE.clear()


def test_clock_block_appended_when_on(monkeypatch) -> None:
    monkeypatch.setenv("FF_CLOCK_CONTEXT", "1")
    _reset_flags()
    from poc_pharma.shared.llm_cache import TURN_TAIL_MARK, _cache_control, turn_request
    blocks = cached_system("你是销售助理")
    assert blocks == [{"type": "text", "text": "你是销售助理",
                       "cache_control": _cache_control()}]   # 默认带 ttl 1h；时间块不在 system
    sys2, msgs = turn_request(blocks, [{"role": "user", "content": "下周三是几号"}])
    assert sys2 == blocks
    last = msgs[-1]["content"][-1]
    assert last["type"] == "text" and "cache_control" not in last and last["text"].startswith(TURN_TAIL_MARK)
    assert clock.today_str() in last["text"]
    assert "【当前时间】" in last["text"] and "不要猜日期" in last["text"]
    assert msgs[-1]["content"][0] == {"type": "text", "text": "下周三是几号"}


def test_clock_block_off_is_byte_identical(monkeypatch) -> None:
    monkeypatch.setenv("FF_CLOCK_CONTEXT", "0")
    _reset_flags()
    assert clock_context.context_block() == []
    assert len(cached_system("x")) == 1
    from poc_pharma.shared.llm_cache import turn_request
    msgs = [{"role": "user", "content": "x"}]
    assert turn_request(cached_system("x"), msgs) == (cached_system("x"), msgs)   # 关 = messages 原样


def test_clock_block_default_on_in_registry() -> None:
    assert "FF_CLOCK_CONTEXT" in runtime_flags.TOGGLEABLE
    assert "FF_CLOCK_CONTEXT" in runtime_flags._DEFAULT_ON


def test_clock_block_never_raises(monkeypatch) -> None:
    monkeypatch.setenv("FF_CLOCK_CONTEXT", "1")
    _reset_flags()
    monkeypatch.setattr(clock_context, "context_text", lambda: 1 / 0)
    assert clock_context.context_block() == []


def test_now_line_shape(monkeypatch) -> None:
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Kuala_Lumpur")
    line = clock.now_line()
    assert line[:10] == clock.today_str()
    assert "周" in line and "（" in line


def test_tz_fallback_on_bad_name(monkeypatch) -> None:
    monkeypatch.setenv("APP_TIMEZONE", "Mars/Olympus")
    assert clock.now_local().utcoffset() == timedelta(hours=8)


def test_days_ago_and_ago_cn() -> None:
    now = clock.now_local()
    assert clock.days_ago(None) is None and clock.ago_cn(None) == ""
    assert clock.days_ago(now + timedelta(days=3)) == 0          # 未来=0
    assert clock.ago_cn(now) == "今天"
    assert clock.ago_cn(now - timedelta(days=5)) == "5 天前"
    assert clock.ago_cn(now - timedelta(days=70)) == "2 个月前"
    assert clock.ago_cn(now - timedelta(days=800)) == "2 年前"
    naive = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=2)
    assert clock.days_ago(naive) in (1, 2, 3)                    # naive 按应用时区理解·不抛
