"""shared/llm_cache.py 测试

验证 Prompt Caching 工具：
- cached_system() 把字符串包成带 ephemeral 缓存断点的内容块
- log_cache_usage() 在 usage 缺失时安全降级、不抛异常
"""

from __future__ import annotations

from types import SimpleNamespace

from poc_pharma.shared.llm_cache import cached_system, log_cache_usage


def test_cached_system_structure() -> None:
    """cached_system 返回单元素 list，含 text 内容块 + ephemeral 断点"""
    blocks = cached_system("你是医药销售助理")
    assert isinstance(blocks, list)
    assert len(blocks) == 1
    block = blocks[0]
    assert block["type"] == "text"
    assert block["text"] == "你是医药销售助理"
    assert block["cache_control"]["type"] == "ephemeral"


def test_cached_system_preserves_text() -> None:
    """原文必须原样保留（不截断/不改写），否则会改动 prompt 内容"""
    prompt = "第一行\n\n---\n\n第二行 with English & 数字123"
    assert cached_system(prompt)[0]["text"] == prompt


def test_log_cache_usage_with_usage() -> None:
    """有 usage 时正常记录、不抛异常"""
    resp = SimpleNamespace(
        usage=SimpleNamespace(
            cache_creation_input_tokens=1200,
            cache_read_input_tokens=0,
            input_tokens=50,
            output_tokens=80,
        )
    )
    log_cache_usage(resp, "sales")  # 不抛异常即通过


def test_log_cache_usage_missing_usage_safe() -> None:
    """response 无 usage 字段时安全降级（不抛异常）"""
    log_cache_usage(SimpleNamespace(), "sales")
    log_cache_usage(SimpleNamespace(usage=None), "sales")


def test_cache_ttl_default_1h_and_env_back_to_5m(monkeypatch):
    """人设大段缓存默认保留 1 小时（同事 5 分钟没人找就整段重写缓存·约读价 25 倍）；PROMPT_CACHE_TTL=5m 或写坏 → 与改前逐字节一致。"""
    monkeypatch.delenv("PROMPT_CACHE_TTL", raising=False)
    assert cached_system("P")[0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    monkeypatch.setenv("PROMPT_CACHE_TTL", "5m")
    assert cached_system("P")[0]["cache_control"] == {"type": "ephemeral"}
    monkeypatch.setenv("PROMPT_CACHE_TTL", "坏值")
    assert cached_system("P")[0]["cache_control"] == {"type": "ephemeral"}

