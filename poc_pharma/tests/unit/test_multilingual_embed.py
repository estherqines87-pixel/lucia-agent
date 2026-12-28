"""多语种批行为锁。

锁四件事：
1. 模型家族前缀分支——e5 系 query/passage 前缀、bge 系中文指令（用错前缀=召回打折且静默）；
2. EMBED_DIM 按模型自动推断（e5-large=1024·bge-small=512·显式 env 优先）；
3. rank_by_cosine 维度混存不崩、跳过旧维度、返回的是**原下标**（换模型过渡期的保命行为）；
4. OCR 语言按已装包过滤（默认加 msa 后，老镜像没装语言包绝不能把存量 OCR 弄坏）。
"""
from __future__ import annotations

import importlib

import pytest

from poc_pharma.shared import embeddings


def _reload_with(monkeypatch, model: str, dim: str = ""):
    monkeypatch.setenv("EMBED_MODEL", model)
    if dim:
        monkeypatch.setenv("EMBED_DIM", dim)
    else:
        monkeypatch.delenv("EMBED_DIM", raising=False)
    return importlib.reload(embeddings)


@pytest.fixture(autouse=True)
def _restore_module():
    """每条测试后把模块恢复成默认 env 的形态，绝不让 reload 污染别的测试。"""
    yield
    import os
    os.environ.pop("EMBED_MODEL", None)
    os.environ.pop("EMBED_DIM", None)
    importlib.reload(embeddings)


class _FakeModel:
    def __init__(self):
        self.seen: list[str] = []

    def embed(self, texts):
        self.seen.extend(texts)
        return [[0.1, 0.2] for _ in texts]


def test_e5_维度自动推断为1024(monkeypatch):
    m = _reload_with(monkeypatch, "intfloat/multilingual-e5-large")
    assert m.EMBED_DIM == 1024


def test_bge_默认维度512(monkeypatch):
    m = _reload_with(monkeypatch, "BAAI/bge-small-zh-v1.5")
    assert m.EMBED_DIM == 512


def test_显式EMBED_DIM优先于推断(monkeypatch):
    m = _reload_with(monkeypatch, "intfloat/multilingual-e5-large", dim="768")
    assert m.EMBED_DIM == 768


def test_e5_前缀_query侧query_文档侧passage(monkeypatch):
    m = _reload_with(monkeypatch, "intfloat/multilingual-e5-large")
    fake = _FakeModel()
    monkeypatch.setattr(m, "_get_model", lambda: fake)
    m.embed_query("harga produk")
    m.embed_texts(["dokumen a", "dokumen b"])
    assert fake.seen[0] == "query: harga produk"
    assert fake.seen[1] == "passage: dokumen a" and fake.seen[2] == "passage: dokumen b"


def test_bge_前缀_query侧中文指令_文档侧无前缀(monkeypatch):
    m = _reload_with(monkeypatch, "BAAI/bge-small-zh-v1.5")
    fake = _FakeModel()
    monkeypatch.setattr(m, "_get_model", lambda: fake)
    m.embed_query("产品价格")
    m.embed_texts(["文档甲"])
    assert fake.seen[0].startswith("为这个句子生成表示") and fake.seen[0].endswith("产品价格")
    assert fake.seen[1] == "文档甲"


def test_rank_by_cosine_维度混存跳过旧向量且返回原下标():
    q = [1.0, 0.0, 0.0]
    cands = [
        [0.5, 0.5],           # 0: 旧模型 2 维 → 必须跳过
        [1.0, 0.0, 0.0],      # 1: 完全同向 → 第一名
        [0.0, 1.0, 0.0],      # 2: 正交
        [0.9, 0.1],           # 3: 旧模型 2 维 → 必须跳过
    ]
    ranked = embeddings.rank_by_cosine(q, cands)
    idxs = [i for i, _ in ranked]
    assert idxs[0] == 1, "同向候选应排第一且下标是原列表下标"
    assert 0 not in idxs and 3 not in idxs, "维度不符的旧向量不许参与排名"
    assert set(idxs) == {1, 2}


def test_rank_by_cosine_全是旧维度返回空不崩():
    assert embeddings.rank_by_cosine([1.0, 0.0, 0.0], [[0.1, 0.2], [0.3, 0.4]]) == []


def test_ocr_语言按已装包过滤(monkeypatch):
    from poc_pharma.shared import ocr as ocr_mod
    ocr = importlib.reload(ocr_mod)
    assert "msa" in ocr._OCR_LANG, "默认语言串应含马来语 msa"

    class _FakePt:
        @staticmethod
        def get_languages(config=""):
            return ["chi_sim", "eng"]          # 模拟老镜像：没装 msa/chi_tra

    import sys
    monkeypatch.setitem(sys.modules, "pytesseract", _FakePt)
    ocr._OCR_LANG_CHECKED = None
    assert ocr._ocr_lang() == "chi_sim+eng", "没装的语言包必须被过滤掉（防 tesseract 整次报错）"


def test_ocr_探测失败按原配置不过滤(monkeypatch):
    from poc_pharma.shared import ocr as ocr_mod
    ocr = importlib.reload(ocr_mod)

    class _BoomPt:
        @staticmethod
        def get_languages(config=""):
            raise RuntimeError("boom")

    import sys
    monkeypatch.setitem(sys.modules, "pytesseract", _BoomPt)
    ocr._OCR_LANG_CHECKED = None
    assert ocr._ocr_lang() == ocr._OCR_LANG


def test_reembed_开关关闭不启动(monkeypatch):
    from poc_pharma.shared import knowledge_base as kb
    monkeypatch.setenv("KB_REEMBED", "0")
    monkeypatch.setattr(kb, "_REEMBED_STARTED", False)
    kb._spawn_reembed_check()
    assert kb._REEMBED_STARTED is False, "KB_REEMBED=0 时绝不起后台重嵌"


async def test_reembed_维度配错果断中止不死循环(monkeypatch, capsys):
    """EMBED_DIM 与模型实际输出对不上时必须停——继续跑=同一批行永远命中 WHERE 的死循环。"""
    from poc_pharma.shared import knowledge_base as kb

    class _Conn:
        async def fetch(self, *_a):
            return [{"chunk_id": 1, "source_name": "s", "text": "t"}]

        async def fetchval(self, *_a):
            return 0

        async def execute(self, *_a):
            raise AssertionError("维度配错时不该执行 UPDATE")

    class _Ctx:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(kb, "get_connection", lambda: _Ctx())
    monkeypatch.setattr(kb, "embed_texts", lambda texts: [[0.1, 0.2]])  # 2 维 ≠ EMBED_DIM
    monkeypatch.setattr(kb, "KB_BACKEND", "array")
    await kb._reembed_stale()
    assert "重嵌中止" in capsys.readouterr().out


async def test_reembed_正常路径分批更新到清零(monkeypatch):
    from poc_pharma.shared import knowledge_base as kb
    updated: list[int] = []
    state = {"round": 0}

    class _Conn:
        async def fetch(self, *_a):
            state["round"] += 1
            if state["round"] == 1:
                return [{"chunk_id": 7, "source_name": "手册", "text": "harga"},
                        {"chunk_id": 8, "source_name": "手册", "text": "senarai"}]
            return []                     # 第二轮：已清零 → 退出循环

        async def execute(self, _sql, vec, cid):
            assert len(vec) == kb.EMBED_DIM
            updated.append(cid)

    class _Ctx:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(kb, "get_connection", lambda: _Ctx())
    monkeypatch.setattr(kb, "embed_texts",
                        lambda texts: [[0.0] * kb.EMBED_DIM for _ in texts])
    monkeypatch.setattr(kb, "KB_BACKEND", "array")

    async def _no_sleep(_s):
        return None

    monkeypatch.setattr(kb.asyncio, "sleep", _no_sleep)
    await kb._reembed_stale()
    assert updated == [7, 8], "旧维度片必须逐片重嵌落库"
