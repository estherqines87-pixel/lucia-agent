"""静态提示词投射（剥彻底）：本地优先(中央/开发零变化) + 剥离后从中央拉 + fail-closed + 验签。"""
from __future__ import annotations

from pathlib import Path

import pytest

from poc_pharma.jinnang import jinnang_loader as jl


def test_本地有_直接读_零变化(tmp_path) -> None:
    f = tmp_path / "x.txt"
    f.write_text("本地人设内容", encoding="utf-8")
    assert jl.load_static_prompt(f, "any/key") == "本地人设内容"


def test_本地无_无远程源_failclosed(monkeypatch) -> None:
    for k in ("SOUL_REMOTE_URL", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError):
        jl.load_static_prompt(Path("/nope/x.txt"), "k")


def test_中央拒发_failclosed(monkeypatch) -> None:
    monkeypatch.setenv("SOUL_REMOTE_URL", "http://central")
    monkeypatch.setenv("SOUL_TOKEN", "qkit_x")
    jl._PROMPT_CACHE.clear()

    class _Resp:
        status_code = 402   # 停用/欠费

        def json(self):
            return {}

    import httpx
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp())
    with pytest.raises(RuntimeError):
        jl.load_static_prompt(Path("/nope.txt"), "k")
    jl._PROMPT_CACHE.clear()


def test_强制验签_无签名拒收(monkeypatch) -> None:
    monkeypatch.setenv("SOUL_REMOTE_URL", "http://central")
    monkeypatch.setenv("SOUL_TOKEN", "qkit_x")
    monkeypatch.setenv("FF_SOUL_VERIFY", "1")   # 强制验签
    jl._PROMPT_CACHE.clear()

    class _Resp:
        status_code = 200

        def json(self):
            return {"prompt": "无签名的假人设"}   # 没 sig

    import httpx
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp())
    with pytest.raises(RuntimeError):
        jl.load_static_prompt(Path("/nope.txt"), "k")
    jl._PROMPT_CACHE.clear()
