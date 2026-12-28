"""KB 双路召回 + 分层加权测试。

背景（实测复现）：60 篇同类干扰下,编号类查询三种问法全灭——向量对数字串无区分力,
"批准文号"这种普通词又给所有干扰片同样加分。钉死修后契约：
  1. `_exact_tokens`：编号/文号/型号从**连写中文**里也抠得出；纯数字<5位（年份）不算。
  2. 分层加权：精确命中强加权(0.5) 把目标顶进池；普通词仍只轻推(0.08)。
  3. 关键词召回腿：按精确 token ILIKE 直捞,**机密(confidential)不进**（密级铁律与向量路一致）。
  4. 合并去重：向量路优先保留 vector_score。
"""
from __future__ import annotations

from poc_pharma.shared import knowledge_base as kb

# ---------------- 1. 精确 token 提取 ----------------

def test_exact_tokens_连写中文里抠得出():
    assert kb._exact_tokens("批准文号H20056881是什么") == ["H20056881"]
    assert kb._exact_tokens("查下NX-7200G的参数") == ["NX-7200G"]
    assert kb._exact_tokens("编码BLG-2024-10g对应什么") == ["BLG-2024-10g"]


def test_exact_tokens_纯数字短串不算():
    assert kb._exact_tokens("2024年的报销制度") == []          # 年份≠编号
    assert kb._exact_tokens("给我拿100盒") == []
    assert kb._exact_tokens("单号1234567") == ["1234567"]      # ≥5位纯数字算


def test_exact_tokens_去重保序():
    assert kb._exact_tokens("H20056881 和 h20056881 与 H20056881") == ["H20056881", "h20056881"]


# ---------------- 2. 分层加权 ----------------

def _c(cid: int, text: str, vscore: float) -> dict:
    return {"chunk_id": cid, "source_name": f"s{cid}", "chunk_idx": 0,
            "text": text, "vector_score": vscore}


def test_分层加权_精确命中顶进池():
    # 目标片向量分垫底(0.30),20 片干扰都含"批准文号"(0.50+人人有份的轻推)——
    # 修前目标进不了 top_k;修后精确 token 强加权把它顶到第一。
    cands = [_c(i, f"某某片 批准文号 国药准字H2{i:07d}", 0.50 + i * 0.001) for i in range(20)]
    cands.append(_c(99, "维生素C片 批准文号 国药准字H20056881,示例药业E", 0.30))
    top = kb._finish_hits(cands, "批准文号H20056881是什么", top_k=3)
    assert top[0]["chunk_id"] == 99                 # 精确命中排第一
    assert top[0]["exact_hit"] is True


def test_分层加权_大小写不敏感():
    cands = [_c(1, "无关内容", 0.9), _c(2, "批准文号 国药准字H20056881", 0.2)]
    top = kb._finish_hits(cands, "h20056881", top_k=2)
    assert top[0]["chunk_id"] == 2


def test_分层加权_无精确token_行为与原版一致():
    # 语义问法(无编号)：只有普通词轻推,向量排序主导——不能因为本次改动伤语义检索
    cands = [_c(1, "员工解除劳动合同前应完成交接", 0.80),
             _c(2, "差旅费用报销标准", 0.40)]
    top = kb._finish_hits(cands, "离职前要办哪些手续", top_k=2)
    assert top[0]["chunk_id"] == 1
    assert all(not c["exact_hit"] for c in top)


# ---------------- 3. 关键词召回腿(密级铁律) ----------------

async def test_关键词腿_机密不进(monkeypatch):
    captured: dict = {}

    class _Conn:
        async def fetch(self, sql, *args):
            captured["sql"] = sql
            captured["args"] = args
            return []

    class _Ctx:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(kb, "get_connection", lambda: _Ctx())
    out = await kb._recall_by_exact_tokens("scope1", "查H20056881")
    assert out == []
    assert "sensitivity <> 'confidential'" in captured["sql"]   # 密级铁律与向量路一致
    assert captured["args"][1] == "%H20056881%"


async def test_关键词腿_无精确token_零开销(monkeypatch):
    def _boom():
        raise AssertionError("无精确 token 不该查库")
    monkeypatch.setattr(kb, "get_connection", _boom)
    assert await kb._recall_by_exact_tokens("scope1", "离职流程怎么走") == []


async def test_关键词腿_库挂了不炸(monkeypatch):
    def _boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(kb, "get_connection", _boom)
    assert await kb._recall_by_exact_tokens("scope1", "查H20056881") == []   # 少一路,不炸检索


# ---------------- 4. 合并去重 ----------------

def test_合并去重_向量路优先():
    vec = [_c(1, "a", 0.9), _c(2, "b", 0.8)]
    kw = [{"chunk_id": 2, "source_name": "s2", "chunk_idx": 0, "text": "b", "vector_score": 0.0},
          {"chunk_id": 3, "source_name": "s3", "chunk_idx": 0, "text": "c", "vector_score": 0.0}]
    merged = kb._merge_candidates(vec, kw)
    assert [c["chunk_id"] for c in merged] == [1, 2, 3]
    assert merged[1]["vector_score"] == 0.8          # 重复片保向量路的分
