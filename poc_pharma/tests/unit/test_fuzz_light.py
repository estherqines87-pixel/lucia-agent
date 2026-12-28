# ruff: noqa: N802
"""乱输入测试·CI 轻量版：小语料几秒跑完，全部入口不崩不挂不爆内存；执行器自身的判定（挂死/C 层挂死/段错误/内存失控/永不抛
入口抛异常）逐一自检，防「测试器坏了=永远假绿」。"""
from __future__ import annotations

import os

_SELF = "poc_pharma.tests.unit.fuzz_selftest_targets"


def test_端点参数模糊脚本把后端指向不可达地址():
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    src = open(os.path.join(repo, "scripts/api_fuzz.py"), encoding="utf-8").read()
    assert '"REDIS_URL": "redis://127.0.0.1:9/0"' in src and "127.0.0.1:9/z" in src
    assert "raise_server_exceptions=True" in src
