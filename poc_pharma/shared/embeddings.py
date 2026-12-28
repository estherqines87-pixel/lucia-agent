"""本地向量嵌入：fastembed(onnxruntime) + bge 中文小模型。数据不出境（价格红线）。

懒加载单例（同 asr.py 套路）：Docker 运行时才装 fastembed；CI/测试 monkeypatch
`embed_texts`/`embed_query`，不下模型、不进 CI 依赖。
- 文档块：直接嵌入。
- 查询：bge-zh 官方建议加检索指令前缀，提升召回。
- 余弦：numpy 批量算（语料是单企业内部文档，规模小，暴力余弦足够；pgvector 索引留作 Phase 2b）。

env：
  EMBED_MODEL 默认 BAAI/bge-small-zh-v1.5（512 维、CPU 也快）；多语种客户切 intfloat/multilingual-e5-large（1024 维·中
                /英/马来等 100 语种，——fastembed 生态里检索最强的多语种模型）。切换后 knowledge_base 启动自检会发现旧
                维度向量并后台自动重嵌，无需人工重灌。EMBED_DIM 默认按模型自动推断（bge-small→512 / e5-large→1024），
                显式设置优先。
"""

from __future__ import annotations

import os

EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
# 已知模型 → 维度（未列出的模型必须显式配 EMBED_DIM）
_KNOWN_DIMS = {
    "BAAI/bge-small-zh-v1.5": 512,
    "intfloat/multilingual-e5-large": 1024,
    "sentence-transformers/paraphrase-multilingual-mpnet-base-v2": 768,
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2": 384,
}
EMBED_DIM = int(os.getenv("EMBED_DIM", "0") or 0) or _KNOWN_DIMS.get(EMBED_MODEL, 512)
# 检索指令前缀按模型家族分支（用错前缀=白白丢召回）：
# - bge 中文系列：官方要求 query 侧加中文指令，文档侧不加；
# - e5 系列：官方要求 query 侧 "query: "、文档侧 "passage: "（两侧都要，漏了效果显著下降）。
_IS_E5 = "/e5" in EMBED_MODEL.lower() or "e5-" in EMBED_MODEL.lower()
_BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
_QUERY_PREFIX = "query: " if _IS_E5 else ("" if "bge" not in EMBED_MODEL.lower() else _BGE_QUERY_PREFIX)
_DOC_PREFIX = "passage: " if _IS_E5 else ""

_model = None  # 进程级单例


def _get_model():  # type: ignore[no-untyped-def]
    """懒加载 fastembed 模型（首用下载，之后秒起）。

    cache_dir 走 env EMBED_CACHE_DIR（compose 挂持久卷 → 重建不重下 bge；不设则 fastembed
    默认 /tmp/fastembed_cache，是临时目录、重启就没了）。
    """
    global _model
    if _model is None:
        from fastembed import TextEmbedding  # 懒加载（重依赖）
        cache = os.getenv("EMBED_CACHE_DIR") or None
        _model = _load_fastembed(TextEmbedding, EMBED_MODEL, cache, "embeddings")
    return _model


def gpu_preferred() -> bool:
    """默认自动用 GPU（有就用）；EMBED_USE_GPU=0/cpu/false/no/off 才强制 CPU。"""
    return os.getenv("EMBED_USE_GPU", "auto").strip().lower() not in ("0", "cpu", "false", "no", "off")


def _load_fastembed(cls, model_name, cache, tag):  # type: ignore[no-untyped-def]
    """统一的"默认自动 GPU、回落 CPU"加载器（embeddings 与 reranker 共用同口径）。

    （bge 必须支持 GPU）：默认就尝试 GPU——装了 onnxruntime-gpu 且有卡 → 直接用 GPU；没卡/没装/驱动不全 → 自动回落 CPU。
    所以有 GPU 的企业开箱即用 GPU，CPU-only 的企业照常稳跑。
    """
    if gpu_preferred():
        try:
            m = cls(model_name=model_name, cache_dir=cache, cuda=True)
            print(f"[{tag}] 使用 GPU 加速")
            return m
        except Exception as e:  # noqa: BLE001 无 GPU/驱动/onnxruntime-gpu → 回落 CPU
            print(f"[{tag}] GPU 不可用({type(e).__name__})，回落 CPU")
    return cls(model_name=model_name, cache_dir=cache)


def embed_texts(texts: list[str]) -> list[list[float]]:
    """批量嵌入文档块；返回与输入等长的向量列表（同步、CPU 计算，调用方用 to_thread 包）。

    文档侧前缀按模型家族（e5 要 "passage: "，bge 不要）——见顶部 _DOC_PREFIX。
    """
    if not texts:
        return []
    model = _get_model()
    return [[float(x) for x in v] for v in model.embed([_DOC_PREFIX + t for t in texts])]


def embed_query(text: str) -> list[float]:
    """嵌入一条查询（检索指令前缀按模型家族：bge 中文指令 / e5 "query: "）。"""
    model = _get_model()
    vec = next(iter(model.embed([_QUERY_PREFIX + (text or "")])))
    return [float(x) for x in vec]


def to_vector_literal(vec: list[float]) -> str:
    """向量 → pgvector 字面量 '[0.1,0.2,...]'（KB_BACKEND=pgvector 时入库/检索用）。"""
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def rank_by_cosine(
    query_vec: list[float], candidates: list[list[float]]
) -> list[tuple[int, float]]:
    """对候选向量按与 query 的余弦相似度降序排序，返回 [(原下标, 分数), ...]。

    纯计算、可单测。空候选返回 []。用 numpy 批量；向量已归一化与否都正确处理。
    维度与 query 不符的候选直接跳过（换嵌入模型后的过渡期，库里新旧维度混存——
    参差列表进 np.asarray 会崩；跳过=旧向量暂不参与语义召回，等后台重嵌完自然归队，
    期间关键词检索路照常兜底）。
    """
    if not candidates:
        return []
    import numpy as np

    dim = len(query_vec)
    keep = [i for i, v in enumerate(candidates) if len(v) == dim]
    if not keep:
        return []
    if len(keep) != len(candidates):
        candidates = [candidates[i] for i in keep]
    q = np.asarray(query_vec, dtype=np.float32)
    m = np.asarray(candidates, dtype=np.float32)
    qn = float(np.linalg.norm(q)) or 1.0
    mn = np.linalg.norm(m, axis=1)
    mn[mn == 0] = 1.0
    scores = (m @ q) / (mn * qn)
    order = np.argsort(-scores)
    # keep 映射回调用方传入的原下标（过滤过维度不符的候选后，内部下标≠原下标）
    return [(keep[int(i)], float(scores[i])) for i in order]
