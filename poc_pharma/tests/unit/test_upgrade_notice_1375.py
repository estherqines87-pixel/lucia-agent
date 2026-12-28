# ruff: noqa: N802
"""升级提醒「本版新开的自动功能」要列全。

其它几路新出厂开的（业务全景与信息不一致提醒 / 来源可信度建议 /经营提醒 / 数据质量体检 / 字段映射建议）存量客户升级后
会默默开着、没人告诉老板。锁：比 多出来的出厂开开关，要么在提醒表里（写了做什么、花不花积分、去哪关），要么在豁免表里
写明原因。基线写死在这里（CI 拿不到 git tag）。
"""
from __future__ import annotations

import re

from poc_pharma.shared import runtime_flags, upgrade_notices


def test_提醒里每一条都写了做什么_积分_去哪关_而且真是出厂开() -> None:
    for key, name, what, where in upgrade_notices.NEW_DEFAULTS_1375:
        assert key in runtime_flags._DEFAULT_ON, key                 # 不是出厂开的写进来也不会发
        assert name and len(what) > 20 and ("积分" in what), key      # 花不花积分要写明
        assert "可关" in where, key
    txt = upgrade_notices.new_defaults_text_1375(list(upgrade_notices.NEW_DEFAULTS_1375))
    assert not re.search(r"(?i)token|claude|anthropic|openai|gpt|模型|美元|\$", txt)   # 客户可见面只许积分口径
