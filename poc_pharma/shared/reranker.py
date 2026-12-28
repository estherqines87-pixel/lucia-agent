"""检索二审复核员：对向量召回的候选做精排，找得更准。

工作方式：向量检索先粗召回一批候选，本工具用更精的【交叉编码器】(query+doc 一起算相关度)
重排，挑出最对的前 k 条。对模糊/长尾问法提升最大。

稳健：本地跑(数据不出境)。`RERANK_ENABLED` 默认开，但模型加载失败/没装 → `rerank` 返回 None，
调用方回落到原混合检索——绝不因二审不可用而让检索瘫掉(测试/CI 无 fastembed 也照常)。
GPU：`RERANK_USE_GPU=1` 且有 onnxruntime-gpu → 用 GPU；失败回落 CPU。价格红线正交：只调顺序、不碰价格。

**运行时绝不联网下载**——原来模型没烤进镜像、首次查询会去 huggingface.co 拉 1GB（客户不知情的第三方外联·断外网的客户机
每次进程启动后首查都多等一次超时）。现在：
  ① 数据卷 /models/rerank/bge-reranker-base（交付方案 B·main 从中央签名清单下载 / U 盘导入·七个容器只读挂）→ 直接按目录加载；
  ② 没有 → 看 fastembed 的本地缓存（EMBED_CACHE_DIR·镜像烤的或以前下过的）→ 只认缓存（local_files_only）；
  ③ 都没有 → 跳过二审（只记一次日志·检索照常），每 RERANK_RECHECK_S（默认 600 秒）再看一眼，下载完自动启用、不用重启。
镜像 / 编排另有 HF_HUB_OFFLINE=1 兜底（fastembed 见到它会自己转 local_files_only）。
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any

RERANK_MODEL = os.getenv("RERANK_MODEL", "BAAI/bge-reranker-base")  # 中文友好(Xenova 系是英文 ms-marco)
_MIN_LEN = int(os.getenv("RERANK_MIN_QUERY_LEN", "6"))  # 短于此=简单查询，跳过二审省延迟(混合检索已够)
_RECHECK_S = float(os.getenv("RERANK_RECHECK_S", "600") or 600)
_model: Any = None
_resolved = False
_next_check = 0.0
_warned = False


def _hf_cached(cache: str | None, name: str) -> bool:
    """fastembed 的 HF 缓存里有没有这个模型（镜像烤的 / 以前联网时下过的）：models--<org>--<model>/snapshots/*/onnx/model.onnx。"""
    if not cache or "/" not in name:
        return False
    d = os.path.join(cache, "models--" + name.replace("/", "--"), "snapshots")
    try:
        snaps = os.listdir(d)
    except OSError:
        return False
    return any(os.path.isfile(os.path.join(d, s, "onnx", "model.onnx")) for s in snaps)


def weights_path() -> str:
    """二审权重在本机数据卷里的目录（方案 B 下载 / U 盘导入）；换了别的模型或文件不齐 → ""。"""
    if RERANK_MODEL != "BAAI/bge-reranker-base":
        return ""
    try:
        from poc_pharma.shared import model_store
        return model_store.reranker_dir()
    except Exception:  # noqa: BLE001
        return ""


def available_offline() -> bool:
    """不联网就能加载吗（数据卷有 / 本地缓存有）。给系统页 / 诊断看。"""
    return bool(weights_path()) or _hf_cached(os.getenv("EMBED_CACHE_DIR") or None, RERANK_MODEL)


def enabled() -> bool:
    return os.getenv("RERANK_ENABLED", "1").strip().lower() in ("1", "true", "yes")


def _agent_allowed() -> bool:
    """按 Agent 限载（省内存可选）：RERANK_AGENTS 空=全部走二审(默认·不限)；设了(如 "concierge")则只有这些 Agent 走二审、其余
    只用混合检索——RAM 紧的企业用。"""
    allow = os.getenv("RERANK_AGENTS", "").strip()
    if not allow:
        return True
    try:
        from poc_pharma.shared.operator_context import get_agent
        return get_agent() in {a.strip() for a in allow.split(",") if a.strip()}
    except Exception:  # noqa: BLE001
        return True


def should_rerank(query: str) -> bool:
    """要不要走二审：开启 且 查询够长(短问法混合检索已够) 且 当前 Agent 在允许名单。"""
    return enabled() and len((query or "").strip()) >= _MIN_LEN and _agent_allowed()


def _get_model() -> Any:
    """懒加载交叉编码器（只认本机权重·绝不联网）；权重没到 / 没装 fastembed.rerank / 加载失败 → None(调用方回落)。
    权重没到时每 _RECHECK_S 秒再看一次（下载器下完就自动启用）；加载过一次（成败）就定型。"""
    global _model, _resolved, _next_check, _warned
    if _resolved:
        return _model
    now = time.monotonic()
    if now < _next_check:
        return None
    cache = os.getenv("EMBED_CACHE_DIR") or None
    local = weights_path()
    if not local and not _hf_cached(cache, RERANK_MODEL):
        _next_check = now + _RECHECK_S
        if not _warned:
            _warned = True
            print("[reranker] 二审模型还没到本机（等模型下载 / U 盘导入到 /models），先跳过二审、用原混合检索；到了自动启用")
        return None
    _resolved = True
    try:
        import functools

        from fastembed.rerank.cross_encoder import TextCrossEncoder

        from poc_pharma.shared.embeddings import _load_fastembed
        extra: dict[str, Any] = {"local_files_only": True}
        if local:
            extra["specific_model_path"] = local
        # 默认自动 GPU、回落 CPU（与 embeddings 同口径·必须支持 GPU）；只认本机文件，缓存不齐也不去下。
        _model = _load_fastembed(functools.partial(TextCrossEncoder, **extra), RERANK_MODEL, cache, "reranker")
    except Exception as e:  # noqa: BLE001 没装/加载失败 → None，检索回落原混合排序
        print(f"[reranker] 不可用({type(e).__name__})，二审跳过、用原混合检索")
        _model = None
    return _model


def _score(query: str, docs: list[str]) -> list[float] | None:
    model = _get_model()
    if model is None:
        return None
    try:
        return [float(s) for s in model.rerank(query, docs)]
    except Exception:  # noqa: BLE001
        return None


async def rerank(
    query: str, items: list[dict[str, Any]], top_k: int, *, text_key: str = "text",
) -> list[dict[str, Any]] | None:
    """对候选 items 用交叉编码器精排，返回前 top_k。不可用/为空 → None(调用方回落)。"""
    if not enabled() or not items or not (query or "").strip():
        return None
    import time
    docs = [str(it.get(text_key, "")) for it in items]
    t0 = time.perf_counter()
    scores = await asyncio.to_thread(_score, query, docs)
    dt = time.perf_counter() - t0
    if scores is None or len(scores) != len(items):
        _observe(dt, "fallback")        # 模型不可用/异常 → 回落，记一次
        return None
    _observe(dt, "ok")
    if dt > 1.0:                          # 慢于 1s 打日志，便于发现延迟问题
        print(f"[reranker] 二审 {len(items)} 候选耗时 {dt * 1000:.0f}ms")
    ranked = sorted(zip(items, scores), key=lambda x: x[1], reverse=True)
    out = []
    for it, sc in ranked[:top_k]:
        it = {**it, "rerank_score": round(sc, 4)}
        out.append(it)
    return out


def _observe(seconds: float, outcome: str) -> None:
    """记二审延迟指标(Prometheus)，失败不影响检索。"""
    try:
        from poc_pharma.shared.metrics import observe_rerank
        observe_rerank(seconds, outcome)
    except Exception:  # noqa: BLE001
        pass


def _reset_for_test() -> None:
    global _model, _resolved, _next_check, _warned
    _model, _resolved, _next_check, _warned = None, False, 0.0, False
