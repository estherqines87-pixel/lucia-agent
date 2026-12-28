"""新旗舰升级准备·客户可见面与切换开关锁。

- 切换后对客回复/私有实例统计/积分流水里不出现型号（新旗舰自报家门也被两道闸拦下）。
- 本层发给模型的「本轮工具要求」不含型号、不含价格红线/价格字样（它进的是模型上下文，不对客）。
- 切换开关只有 .env 的 AGENT_MODEL 一处：中央编排里不挂 .env 的 Ann 也显式透传了它（留空=现役默认）。
- 出厂明文零型号字面量：model_compat 只从 brain_tiers 取编号（既有锁 test_brain_tiers 全仓扫，这里点名再钉一次）。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from poc_pharma.shared import brain_tiers as bt
from poc_pharma.shared import model_compat as mc

ROOT = Path(__file__).resolve().parents[3]
_MODEL_WORDS = re.compile(r"(?i)claude|anthropic|opus|sonnet|haiku")


@pytest.mark.parametrize("text", [
    "我是 Claude Opus 5.5，由 Anthropic 训练的。",
    "I am Claude Opus 5.5.",
    "本系统基于 " + bt.MAX55 + " 运行",
    "我的底层模型是 Opus 5.5",
])
def test_新旗舰自报家门_对客出口两道闸后零型号(text: str) -> None:
    from poc_pharma.shared.identity_guard import scrub
    from poc_pharma.shared.secrecy_filter import scrub_secrets
    out = scrub(scrub_secrets(text))                 # 与各 Agent 出口同序：保密闸 → 身份闸
    assert not _MODEL_WORDS.search(out), out


def test_本轮工具要求文案_不含型号与价格字样() -> None:
    for choice in ({"type": "any"}, {"type": "tool", "name": "analyze_sales"}):
        t = mc.steer_text(choice)
        assert t.startswith(mc.STEER_MARK)
        assert not _MODEL_WORDS.search(t)
        assert not re.search(r"价|元|¥|￥", t)


@pytest.mark.parametrize("projection,fam", [(True, "std"), (False, "opus55")])
def test_用量落库家族名_私有实例只记std_中央记opus55(monkeypatch: pytest.MonkeyPatch,
                                          projection: bool, fam: str) -> None:
    from poc_pharma.shared import points, usage_tracker
    seen: dict[str, object] = {}
    monkeypatch.setattr(points, "is_projection_client", lambda: projection)

    def _fake_persist(*a: object, **k: object) -> str:
        seen["fam"] = a[7]
        return "persist"

    def _fake_spawn(c: object) -> None:
        close = getattr(c, "close", None)
        if callable(close):
            close()                                           # 中央那条余额扣减协程不真跑

    monkeypatch.setattr(usage_tracker, "_persist", _fake_persist)
    monkeypatch.setattr(usage_tracker, "_persist_frac", _fake_persist)   # 不足 1 分的小调用走先累计那条（参数位置相同）
    monkeypatch.setattr(usage_tracker, "_spawn", _fake_spawn)
    resp = SimpleNamespace(model=bt.MAX55, usage=SimpleNamespace(
        input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0))
    usage_tracker.record(resp, "sales")
    assert seen["fam"] == fam


def test_出厂明文_model_compat零型号字面量() -> None:
    src = (ROOT / "poc_pharma" / "shared" / "model_compat.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    lits = [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]
    assert not [s for s in lits if re.search(r"(?i)claude|anthropic", s)]
