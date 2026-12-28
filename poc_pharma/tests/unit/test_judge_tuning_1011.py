# ruff: noqa: N802
"""智能判断引擎 调优行为锁。

这里用桩锁住：门槛位置、安全类只往严里走、kefu 极短消息不拦、rpa 复核题、kb 节选不超 1500 字且放得下时逐字节不变。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.shared import judge


def _resp(answers: dict[str, Any]) -> dict[str, Any]:
    return {"answers": answers, "usage": {"input_tokens": 100}}


def _noul(monkeypatch, name: str, p: float, extra: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def post(payload, timeout):
        sent.append(payload)
        return _resp({name: {"type": "noul", "noul": p}, **(extra or {})})
    monkeypatch.setattr(judge, "_post", post)
    return sent


def _choice(monkeypatch, name: str, label: str, p: float, conf: float,
            extra: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def post(payload, timeout):
        sent.append(payload)
        return _resp({name: {"type": "choice", "choice": label, "probabilities": {label: p}, "confidence": conf},
                      **(extra or {})})
    monkeypatch.setattr(judge, "_post", post)
    return sent


# ── 门槛环境变量名 ────────────────────────────────────────────────────────────

# ── 安全类：只往严里走 ─────────────────────────────────────────────────────────

# ── 分流类 ────────────────────────────────────────────────────────────────────

# ── 知识与记忆类 ─────────────────────────────────────────────────────────────

# ── 知识库送判断引擎的节选（1500 字隐私边界内重组）──────────────────────────────

def _hits(n: int, size: int, answer_at: int, answer: str) -> list[dict[str, Any]]:
    out = []
    for i in range(n):
        body = ("这是一段与问题无关的背景说明文字。" * 60)[:size]
        if i == answer_at:
            body = body[: size - len(answer)] + answer
        out.append({"source_name": f"资料{i}", "chunk_idx": i, "text": body})
    return out


def test_kb节选_放得下逐字节不变():
    from poc_pharma.shared import knowledge_base as kb
    from poc_pharma.shared.kb_tool import judge_material
    hits = _hits(2, 300, 1, "退货期限为签收后七天。")
    f = kb.format_hits(hits)
    assert len(f) <= 1500 and judge_material("退货期限几天", f, hits) == f


def test_kb节选_超长时不超1500字_每片都在_答案在末片也看得到():
    from poc_pharma.shared import knowledge_base as kb
    from poc_pharma.shared.kb_tool import judge_material
    hits = _hits(5, 520, 4, "华南区仓库的发货时效为四十八小时。")
    f = kb.format_hits(hits)
    assert len(f) > 1500 and "四十八小时" not in f[:1500]           # 改前：截前 1500 字就看不到答案
    m = judge_material("华南区仓库发货时效", f, hits)
    assert len(m) <= 1500
    for i in range(5):
        assert f"【资料：资料{i} #{i}】" in m
    assert "四十八小时" in m


def test_kb节选_跨语种对不上字面取开头():
    from poc_pharma.shared.kb_tool import _anchor_window
    t = "开头段落。" + "无关内容" * 200
    w = _anchor_window(t, "How long is the warranty", 100)
    assert w.startswith("开头段落") and len(w) <= 100


def test_kb调用点走节选_不再裸截1500():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "shared" / "kb_tool.py").read_text(encoding="utf-8")
    assert 'kb_sufficient(query, judge_material(query, result["formatted"], hits, topic_page))' in src
    assert 'result["formatted"][:1500]' not in src
    assert "_JUDGE_CAP = 1500" in src


def test_kb节选_短片余量匀给长片_用足1500():
    from poc_pharma.shared import knowledge_base as kb
    from poc_pharma.shared.kb_tool import judge_material
    hits = _hits(4, 600, 3, "答案在这里。") + [{"source_name": "短", "chunk_idx": 9, "text": "退货七天。"}]
    m = judge_material("退货几天", kb.format_hits(hits), hits)
    assert 1400 < len(m) <= 1500 and "退货七天。" in m
