# ruff: noqa: N802
"""锁：单测绝不往宿主机真实留痕文件写（补录事件记录前查出 ~/lucia_autofix/audit.jsonl 被单测灌了 3400+ 行假记录）。"""
from __future__ import annotations

import importlib.util
import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]
REAL = (os.path.expanduser("~/lucia_autofix"), os.path.expanduser("~/.pharma_watchdog"))


def _load(name: str, rel: str) -> None:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)   # type: ignore[arg-type]
    spec.loader.exec_module(mod)                   # type: ignore[union-attr]


def test_镜像构建每步只挂自己要用的锁文件() -> None:
    """5 步挂整个 deps/ 目录，deps/ 里加个 eng.lock 就让 torch 重层全部重下。只许挂单个文件。"""
    import re
    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "source=deps,target" not in df
    for f in re.findall(r"source=deps/([A-Za-z0-9_.-]+),target=/tmp/deps/\1", df):
        assert (ROOT / "deps" / f).exists(), f
