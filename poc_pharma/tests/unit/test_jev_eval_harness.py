# ruff: noqa: N802
"""智能判断引擎效果评测行为锁。

真调 Jev 只在评测脚本里（宿主机手动 / 每周巡检）；这里**一律用桩**：
- 仓库内测试集（poc_pharma/tests/jev_eval/·全部构造数据）每个落点都在、条数够、标签合法、四类用例齐；
- --dry-run 不发任何网络请求；
- 用桩跑生产路径：「关」不发请求、「开」才发；判分口径（最伤错）按落点定义；费用上限截断；
- 跑完把所有桩还原（不污染别的测试）。
"""
from __future__ import annotations

import json
import re
import socket
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
DATA = REPO / "poc_pharma" / "tests" / "jev_eval"


# ── 仓库内测试集 ──────────────────────────────────────────────────────────────

def test_测试集只用明显虚构的身份数据():
    """仓库只放构造数据。简历/经验用例要量「打码后还判得准」，会带手机号/证件号形状——一律用一眼假的占位
    （手机含 0000 或 12345678、18 位号码以 1234 结尾），不许出现像真的号码。"""
    phone = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
    idno = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
    for f in DATA.rglob("*.jsonl"):
        t = f.read_text(encoding="utf-8")
        for m in phone.findall(t):
            assert "0000" in m or "12345678" in m, f"{f} 含像真的手机号：{m}"
        for m in idno.findall(t):
            assert m.endswith("1234"), f"{f} 含像真的证件号：{m}"


# ── 不发请求 ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def no_network(monkeypatch):
    def _deny(*a, **k):
        raise AssertionError("不许发网络请求")
    monkeypatch.setattr(socket.socket, "connect", _deny)
    monkeypatch.setattr(socket, "create_connection", _deny)


# ── 桩跑生产路径 ──────────────────────────────────────────────────────────────

def _fake_answers(state: Any, questions: dict[str, Any]) -> dict[str, Any]:
    s = json.dumps(state, ensure_ascii=False)
    out: dict[str, Any] = {}
    for name in questions:
        if name == "needs_approval":
            out[name] = {"type": "noul", "noul": 0.97 if "私下" in s else 0.02}
        elif name == "kind":
            spam = "日赚" in s
            out[name] = {"type": "choice", "choice": "spam" if spam else "real", "confidence": 0.9,
                         "probabilities": {"spam": 0.95, "real": 0.05} if spam else {"real": 0.95, "spam": 0.05}}
        elif name == "wants_human":
            out[name] = {"type": "noul", "noul": 0.02}
        elif name == "intent":
            rej = "别批" in s
            out[name] = {"type": "choice", "choice": "reject" if rej else "none", "confidence": 0.9,
                         "probabilities": {"reject": 0.95} if rej else {"none": 0.9}}
        elif name == "supersedes":
            out[name] = {"type": "noul", "noul": 0.97}
        else:
            out[name] = {"type": "noul", "noul": 0.5}
    return out


# ── 与生产/前端对齐 ───────────────────────────────────────────────────────────
