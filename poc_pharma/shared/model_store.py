"""本机识别模型的「目录与找文件」（交付方案 B·安装包只带程序，模型首次启动从我们的服务器下载·断点续传·网络不好用 U 盘导入）。

- 模型放数据卷 `kbv_models`（main 读写·下载器写；kbvision 只读），挂在 /models；
- 开发机/特殊出包仍可把权重烤进镜像（/opt/...·BAKE_* 开关）——找文件时数据卷优先、镜像内兜底；
- 档位（只下本机用得上的）：large=宿主内存 ≥20GB（看图用 Qwen3-VL-8B）/ standard=其余（Qwen3.5-4B）；
  显卡只决定跑得快慢，不改模型组合（没显卡时中文后台录音同样用 FireRed·只是慢）。
目录 CATALOG 是唯一来源：中央上架脚本、下载器、U 盘导入导出、Dockerfile 回归锁都从这里取。
"""
from __future__ import annotations

import os

ROOT = os.getenv("KBV_MODELS_ROOT", "/models")

# 镜像内烤的老位置（BAKE_*=1 时）：数据卷里没有就用它
_BAKED = {
    "kbvision/": os.getenv("KB_VISION_MODEL_DIR", "/opt/kbvision/models").rstrip("/") + "/",
    "asr/": "/opt/asr/",
    "firered/": "/opt/firered/models/",
}

TIERS = ("standard", "large", "off")   # off=本机内存放不下：不下模型、识别用普通方式

# id / 版本（上游固定提交）/ 适用档位 / 文件（数据卷内相对路径）
CATALOG: list[dict] = [
    {"id": "glm-ocr", "version": "65a42de1148d", "tiers": ["standard", "large"], "role": "文档识别",
     "files": ["kbvision/GLM-OCR-Q8_0.gguf", "kbvision/mmproj-GLM-OCR-Q8_0.gguf"]},
    {"id": "qwen3.5-4b", "version": "e87f176479d0", "tiers": ["standard"], "role": "看懂图意（标准档）",
     "files": ["kbvision/Qwen3.5-4B-Q4_K_M.gguf", "kbvision/mmproj-Qwen3.5-4B-F16.gguf"]},
    {"id": "qwen3-vl-8b", "version": "f982a07559d4", "tiers": ["large"], "role": "看懂图意（大内存档）",
     "files": ["kbvision/Qwen3VL-8B-Instruct-Q4_K_M.gguf", "kbvision/mmproj-Qwen3VL-8B-Instruct-Q8_0.gguf"]},
    {"id": "qwen3-asr-1.7b", "version": "36a678687ba7", "tiers": ["standard", "large"], "role": "语音（判语种·粤英）",
     "files": ["kbvision/Qwen3-ASR-1.7B-Q8_0.gguf", "kbvision/mmproj-Qwen3-ASR-1.7B-bf16.gguf"]},
    # 权重由上游 pickle（model.pth.tar·反序列化即可执行代码）一次性转成 safetensors（纯张量·不可执行）+model_args.json（超
    # 参·纯 JSON），由 scripts/convert_firered_safetensors.py 在中央发版机转、再上架；版本尾缀 st1 = 同一上游提交
    # 2304afed56ea 的 safetensors 第 1 版。旧 model.pth.tar 不再列入清单：已下载的客户机由下载器在新文件齐了之后按「清单里
    # 没有的、自己记过账的」清掉（model_fetch._prune_stale）。
    {"id": "firered-aed", "version": "2304afed56ea-st1", "tiers": ["standard", "large"], "role": "中文语音",
     "files": ["firered/FireRedASR2-AED/cmvn.ark", "firered/FireRedASR2-AED/dict.txt",
               "firered/FireRedASR2-AED/model.safetensors", "firered/FireRedASR2-AED/model_args.json",
               "firered/FireRedASR2-AED/train_bpe1000.model"]},
    {"id": "whisper-large-v3-turbo", "version": "0a363e9161cb", "tiers": ["standard", "large"], "role": "马来语语音",
     "files": ["asr/whisper-large-v3-turbo/config.json", "asr/whisper-large-v3-turbo/model.bin",
               "asr/whisper-large-v3-turbo/preprocessor_config.json", "asr/whisper-large-v3-turbo/tokenizer.json",
               "asr/whisper-large-v3-turbo/vocabulary.json"]},
    # S-B-02：知识库二审复核模型（约 1.1GB）原来没烤进镜像、运行时首次查询会去 huggingface.co 拉——改走同一条签名清单（main
    # 下载进数据卷 → 七个容器只读挂 /models）；运行时 HF_HUB_OFFLINE=1 绝不联网，权重不在就跳过二审（检索照常）
    {"id": "bge-reranker-base", "version": "2cfc18c9415c", "tiers": ["standard", "large"], "role": "知识库二审（检索精排）",
     "files": ["rerank/bge-reranker-base/config.json", "rerank/bge-reranker-base/onnx/model.onnx",
               "rerank/bge-reranker-base/special_tokens_map.json", "rerank/bge-reranker-base/tokenizer.json",
               "rerank/bge-reranker-base/tokenizer_config.json"]},
]
RERANKER_ID = "bge-reranker-base"
RERANKER_DIR = "rerank/bge-reranker-base"
# 下载顺序：先让「认字 + 二审 + 语音」能用，再补看图意与马来语（二审只有 1.1GB·七个容器的知识库检索都用它）
PRIORITY = ("glm-ocr", "bge-reranker-base", "qwen3-asr-1.7b", "qwen3.5-4b", "qwen3-vl-8b", "firered-aed",
            "whisper-large-v3-turbo")


def find(rel: str) -> str:
    """数据卷里的模型文件 → 绝对路径；没有就找镜像内烤的；都没有 → ""。下载中的 .part 不算。"""
    p = os.path.join(ROOT, rel)
    if os.path.isfile(p):
        return p
    for prefix, base in _BAKED.items():
        if rel.startswith(prefix):
            q = base + rel[len(prefix):]
            if os.path.isfile(q):
                return q
    return ""


def dir_of(rel_dir: str, files: list[str]) -> str:
    """目录型模型（whisper/FireRed）：所有文件都齐的那个目录（数据卷优先）。不齐 → ""。"""
    cand = [os.path.join(ROOT, rel_dir)]
    for prefix, base in _BAKED.items():
        if rel_dir.startswith(prefix):
            cand.append(base + rel_dir[len(prefix):])
    for d in cand:
        if all(os.path.isfile(os.path.join(d, f)) for f in files):
            return d
    return ""


# ── 可执行权重格式一律不进清单（S-A-05）──
# pickle 系权重（torch.save 默认格式）反序列化即可执行任意代码：签名清单 + sha256 + 隔离容器三道防线之外，
# 根上就不让这种文件进交付链——中央 build_manifest 拒签、客户机 files_for / import_pack 不下不收、
# kbvision 的加载器只认 safetensors。后缀判定按「文件名以此结尾」（model.pth.tar 也算）。
PICKLE_WEIGHT_SUFFIXES: tuple[str, ...] = (".pt", ".pth", ".pth.tar", ".pkl", ".pickle", ".ckpt", ".bin")
# `.bin` 里唯一的例外：faster-whisper 的 CTranslate2 权重（自有二进制布局·由 ctranslate2 的 C++ 读取器解析·
# 不经 pickle）。按完整相对路径白名单，别按后缀放行。
NON_PICKLE_BIN_ALLOWLIST: frozenset[str] = frozenset({"asr/whisper-large-v3-turbo/model.bin"})


def is_pickle_weight(rel: str) -> bool:
    """这个清单路径是不是「反序列化即可执行」的权重格式？白名单里的 CTranslate2 model.bin 不算。"""
    r = str(rel or "").strip().lower()
    if r in NON_PICKLE_BIN_ALLOWLIST:
        return False
    return any(r.endswith(suf) for suf in PICKLE_WEIGHT_SUFFIXES)


OFF_HOST_MB = 12 * 1024    # 宿主总内存低于此 → 不下模型、识别用普通方式
OFF_LIMIT_MB = 6 * 1024    # 识别容器内存上限低于此 → 同上


def tier_for(host_mb: int, limit_mb: int = -1) -> str:
    """档位：宿主（Mac 上指 Docker 虚拟机）内存 ≥20GB 且识别容器上限放得下 8B → large；否则 standard。"""
    from poc_pharma.shared import kb_vision_server as _s  # 门槛只在一处定义
    # 没有下限时 8GB 机器也会下 14GB 模型并装载 4.7GB → 宿主级 OOM 杀谁不可控 → off 档
    if (host_mb and host_mb < OFF_HOST_MB) or (0 <= limit_mb < OFF_LIMIT_MB):
        return "off"
    return "large" if (host_mb >= _s._VL_8B_HOST_MB and (limit_mb < 0 or limit_mb >= _s._VL_8B_LIMIT_MB)) \
        else "standard"


def models_for(tier: str) -> list[dict]:
    order = {m: i for i, m in enumerate(PRIORITY)}
    return sorted((m for m in CATALOG if tier in m["tiers"]), key=lambda m: order.get(m["id"], 99))


def reranker_dir() -> str:
    """二审复核模型（方案 B 下载 / U 盘导入）在数据卷里的目录；文件不齐 → ""。"""
    files = [f[len(RERANKER_DIR) + 1:] for m in CATALOG if m["id"] == RERANKER_ID for f in m["files"]]
    return dir_of(RERANKER_DIR, files) if files else ""


__all__ = ["CATALOG", "NON_PICKLE_BIN_ALLOWLIST", "PICKLE_WEIGHT_SUFFIXES", "PRIORITY", "RERANKER_DIR", "RERANKER_ID",
           "ROOT", "TIERS", "dir_of", "find", "is_pickle_weight", "models_for", "reranker_dir", "tier_for"]
