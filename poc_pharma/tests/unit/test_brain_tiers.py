"""#182 藏模型下半场契约锁：brain_tiers 码点化取值逐字节等价 + 明文零模型专名字面量。

出厂面（客户镜像明文 .py）自此 grep 不到任何模型编号/供应商专名字符串——
真实编号唯一出处 = shared/brain_tiers.py（随 secrecy_filter 一起编 .so）。
"""
from __future__ import annotations

import re
from pathlib import Path

from poc_pharma.shared import brain_tiers as bt


# ── 1. 码点化取值必须与原字面量逐字节一致（搬家零行为变化） ──
def test_档位取值_与原字面量逐字节一致() -> None:
    assert bt.MAX == "claude-opus-4-8"
    assert bt.STD == "claude-sonnet-4-6"
    assert bt.STD5 == "claude-sonnet-5"
    assert bt.LITE == "claude-haiku-4-5-20251001"
    assert bt.PREFIX_MAX == "claude-opus"
    assert bt.PREFIX_STD == "claude-sonnet"
    assert bt.PREFIX_LITE == "claude-haiku"
    assert bt.FAM == "claude"
    assert bt.PROVIDER_A == "anthropic"


def test_agent_model_env优先_空则旗舰(monkeypatch) -> None:
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    assert bt.agent_model() == bt.MAX55
    monkeypatch.setenv("AGENT_MODEL", "custom-x")
    assert bt.agent_model() == "custom-x"


def test_registry行为不变_档位常量接线() -> None:
    from poc_pharma.shared import model_registry as mr

    assert mr.provider_of(bt.MAX) == bt.PROVIDER_A
    assert mr.provider_of("claude-future-99") == bt.PROVIDER_A   # 前缀兜底仍认
    assert mr.is_openai_compatible(bt.STD) is False
    assert mr.is_openai_compatible("deepseek-chat") is True


def test_brain_tiers源文件_零明文专名() -> None:
    src = Path(bt.__file__).read_text(encoding="utf-8")
    assert not re.search(r"(?i)claude|anthropic|克劳德", src)


# ── 2. 出厂面回归锁：客户镜像会带走的明文 .py，字符串字面量零模型专名 ──
_BAN = re.compile(r"(?i)claude|克劳德")
_BAN_LOWER = re.compile(r"anthropic")   # 小写专名禁止；ANTHROPIC_* env 配置项名(全大写)豁免
