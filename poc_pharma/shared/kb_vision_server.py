"""本机多模态识别服务。

独立容器 `kbvision`（同一个镜像，换启动命令）里跑，主服务通过内网 HTTP 调它：
- 文档识别 = GLM-OCR 0.9B（真实文档评测最准·扫描件/斜拍/表格/图表上的字）；
- 看懂图意 = Qwen3-VL-8B（宿主内存 ≥20GB）或 Qwen3.5-4B（其余机器）——启动时按内存自动选；
- 语音转文字 = Qwen3-ASR-1.7B（判语种·粤语/英语）+ FireRedASR2-AED（中文最准）+
  Whisper large-v3-turbo（马来语最准）——按段分流；
- 老格式文档转换 = LibreOffice（doc/wps/rtf/ppt/xls/et/Keynote/Pages/Numbers → docx/pptx/xlsx），
  新版 Numbers 由 numbers-parser 兜底——不可信文档的解析放在这个不能出网的隔离容器里；
- 工程文件读取（类型 → 解析器·/v1/eng/summarize）：第一个是 CAD 图纸 DWG / DXF = GNU LibreDWG 转 DXF + ezdxf精确计数（
  一次性子进程·限时限内存·见 eng_files / eng_runner / cad_reader）。所有模型都已烤进镜像，**一个字节都不出客户机**。

为什么单独一个容器：模型常驻要 2~6.5GB 内存，放进主服务会把它的内存上限撑爆（飞书接入/
客服一起被杀）。这里按需加载、**同一时刻只装一个模型**（看图/认字/语音/马来语共用这条规矩）、
空闲 10 分钟自动卸载；所有请求排队串行（并发默认 1，可配），绝不把客户机吃满。

推理后端 = llama.cpp 的 llama-server（CPU 版 x86/arm64；x86 另带显卡版，有 NVIDIA 卡自动用）+
faster-whisper（马来语）+ FireRedASR2-AED（中文·torch），本进程只做「起停 + 转发 + 排队 + 状态」。
有显卡：中文语音一律 FireRed、看图/认字/语音模型全上显卡；没显卡（含 Mac mini）：聊天短语音 Qwen3-ASR、
知识库/简历后台中文录音 FireRed（CPU 约 3 倍实时·准确率优先）。首次加载要十几秒，/status 如实报。
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import gc
import io
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import wave
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from poc_pharma.shared import (
    model_store,  # noqa: E402 模型在数据卷 /models（交付方案 B）·镜像内烤的兜底
)
from poc_pharma.shared.content_pack import text as content_text

LLAMA_BIN = os.getenv("KB_VISION_LLAMA_BIN", "/opt/kbvision/llama/llama-server")
LLAMA_CUDA_BIN = os.getenv("KB_VISION_LLAMA_CUDA_BIN", "/opt/kbvision/llama-cuda/llama-server")
_WHISPER_FILES = ["config.json", "model.bin", "preprocessor_config.json", "tokenizer.json", "vocabulary.json"]


def whisper_dir() -> str:
    return os.getenv("KB_ASR_WHISPER_DIR", "") or model_store.dir_of("asr/whisper-large-v3-turbo", _WHISPER_FILES)


def _mp(f: str) -> str:
    """识别模型文件 → 绝对路径（数据卷优先）；没有 → ""。"""
    return model_store.find(f"kbvision/{f}")
SOFFICE_BIN = os.getenv("KB_CONVERT_SOFFICE", "soffice")
_PORT = int(os.getenv("KB_VISION_LLAMA_PORT", "8199"))
_IDLE_SEC = int(os.getenv("KB_VISION_IDLE_SEC", "600"))
_LOAD_TIMEOUT = float(os.getenv("KB_VISION_LOAD_TIMEOUT", "300"))
_REQ_TIMEOUT = float(os.getenv("KB_VISION_REQ_TIMEOUT", "600"))
_CONCURRENCY = max(1, int(os.getenv("KB_VISION_CONCURRENCY", "1")))
_ASR_CHUNK_SEC = float(os.getenv("KB_ASR_CHUNK_SEC", "55"))      # 每次喂给语音模型的最长一段（FireRed ≤60s 最稳）
_ASR_MIN_SPEECH = float(os.getenv("KB_ASR_MIN_SPEECH_SEC", "0.3"))
_CONVERT_TIMEOUT = int(os.getenv("KB_CONVERT_TIMEOUT", "180"))

# ── 看懂图意用哪个模型：按宿主内存自动选（env 可覆盖）──
VL_8B = ("Qwen3VL-8B-Instruct-Q4_K_M.gguf", "mmproj-Qwen3VL-8B-Instruct-Q8_0.gguf")
VL_4B = ("Qwen3.5-4B-Q4_K_M.gguf", "mmproj-Qwen3.5-4B-F16.gguf")
_VL_8B_HOST_MB = int(os.getenv("KB_VISION_VL_8B_HOST_MB", "19456"))   # 20GB 机器的 MemTotal 约 19.5GB
_VL_8B_LIMIT_MB = int(os.getenv("KB_VISION_VL_8B_LIMIT_MB", "7680"))  # 8B 峰值约 6.5GB，容器上限至少 7.5GB


def _meminfo_total_mb() -> int:
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for ln in fh:
                if ln.startswith("MemTotal:"):
                    return int(ln.split()[1]) // 1024
    except Exception:  # noqa: BLE001
        pass
    return -1


def _cgroup_limit_mb() -> int:
    """本容器内存上限（MB）。没上限/读不出 → -1。"""
    for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            with open(p, encoding="utf-8") as fh:
                v = fh.read().strip()
            if v and v != "max":
                n = int(v)
                if 0 < n < (1 << 42):
                    return n // (1024 * 1024)
        except Exception:  # noqa: BLE001
            continue
    return -1


def pick_vl(host_mb: int | None = None, limit_mb: int | None = None) -> tuple[str, str]:
    """看懂图意的模型：`KB_VISION_VL=8b|4b` 强制；默认 auto=宿主 ≥20GB 且容器上限放得下 → 8B，否则 4B。"""
    want = (os.getenv("KB_VISION_VL", "auto") or "auto").strip().lower()
    if want in ("8b", "qwen3-vl-8b"):
        return VL_8B
    if want in ("4b", "qwen3.5-4b"):
        return VL_4B
    host = _meminfo_total_mb() if host_mb is None else host_mb
    lim = _cgroup_limit_mb() if limit_mb is None else limit_mb
    if host >= _VL_8B_HOST_MB and (lim < 0 or lim >= _VL_8B_LIMIT_MB):
        return VL_8B
    return VL_4B


_VL = pick_vl()

# 模型表：键 → (主权重, 投影)。文件名与 Dockerfile 烤模型那一步一致（回归锁核对）。
MODELS: dict[str, tuple[str, str]] = {
    "doc": (os.getenv("KB_VISION_DOC_MODEL", "GLM-OCR-Q8_0.gguf"),
            os.getenv("KB_VISION_DOC_MMPROJ", "mmproj-GLM-OCR-Q8_0.gguf")),
    "vl": (os.getenv("KB_VISION_VL_MODEL", _VL[0]), os.getenv("KB_VISION_VL_MMPROJ", _VL[1])),
    "asr": (os.getenv("KB_ASR_MODEL", "Qwen3-ASR-1.7B-Q8_0.gguf"),
            os.getenv("KB_ASR_MMPROJ", "mmproj-Qwen3-ASR-1.7B-bf16.gguf")),
}
# 识别服务可能用到的全部 llama 模型文件（与 model_store.CATALOG 对拍的回归锁用）
ALL_BAKED: tuple[str, ...] = (*MODELS["doc"], *VL_8B, *VL_4B, *MODELS["asr"])

# 每个模型的上下文长度：GLM-OCR 1600px 整页约 3.3k 图像 token + 输出 3k；语音 90 秒约 1.2k token。
_CTX: dict[str, int] = {
    "doc": int(os.getenv("KB_VISION_DOC_CTX", os.getenv("KB_VISION_CTX", "10240"))),
    "vl": int(os.getenv("KB_VISION_VL_CTX", os.getenv("KB_VISION_CTX", "8192"))),
    "asr": int(os.getenv("KB_ASR_CTX", "4096")),
}

_DESCRIBE = content_text("recognition.describe_prompt")
_CHART = content_text("recognition.chart_prompt")

# 任务 → (模型, 提示词)。GLM-OCR 只认它自己的指令词。
# tags（素材库 P2）：按固定标签表给一帧画面打标签 + 一句描述——提示词与取值只由 media_tags 那张表生成（行业中性·不含任何
# 实例数据）；输出用 JSON 约束解码限死标签取值（模型「编」不出表外的标签）。
from poc_pharma.shared import media_tags as _mtags  # noqa: E402 纯数据模块（无重依赖）

TASKS: dict[str, tuple[str, str]] = {
    "ocr": ("doc", "Text Recognition:"),
    "table": ("doc", "Table Recognition:"),
    "chart": ("vl", _CHART),
    "describe": ("vl", _DESCRIBE),
    "tags": ("vl", _mtags.tags_prompt()),
}
# 需要约束输出结构的任务 → JSON Schema（llama-server 的 response_format=json_schema）
TASK_SCHEMA: dict[str, dict[str, Any]] = {"tags": dict(_mtags.tags_schema())}


def _threads() -> int:
    env = os.getenv("KB_VISION_THREADS", "").strip()
    if env.isdigit() and int(env) > 0:
        return int(env)
    try:
        n = len(os.sched_getaffinity(0))
    except Exception:  # noqa: BLE001
        n = os.cpu_count() or 4
    # 留一半给数据库/主服务：识别慢一点没关系，别让客户机卡
    return max(2, min(8, n // 2 if n >= 4 else n))


_GPU: dict[str, Any] = {}


def gpu_available() -> bool:
    """有没有能用的 NVIDIA 显卡（`KB_GPU=0` 强制不用、`=1` 强制用）。探测失败一律当没有。"""
    want = (os.getenv("KB_GPU", "auto") or "auto").strip().lower()
    if want in ("0", "off", "no", "false"):
        return False
    if "ok" not in _GPU:
        ok = False
        try:
            if shutil.which("nvidia-smi"):
                r = subprocess.run(["nvidia-smi", "-L"], capture_output=True, timeout=10, check=False)
                ok = r.returncode == 0 and b"GPU" in r.stdout
            elif os.path.isdir("/proc/driver/nvidia/gpus"):
                ok = bool(os.listdir("/proc/driver/nvidia/gpus"))
        except Exception:  # noqa: BLE001
            ok = False
        _GPU["ok"] = ok or want in ("1", "on", "yes", "true")
    return bool(_GPU["ok"])


def _nvidia_lib_dirs() -> list[str]:
    """pip 装的 CUDA 运行库（cuBLAS/cudart/cuDNN）目录——llama.cpp 显卡版与 whisper 显卡档都靠它。"""
    import glob
    import site
    out: list[str] = []
    for sp in site.getsitepackages():
        out.extend(sorted(glob.glob(os.path.join(sp, "nvidia", "*", "lib"))))
    return out


def whisper_present() -> bool:
    return bool(whisper_dir())


def models_present() -> dict[str, bool]:
    return {k: all(_mp(f) for f in v) for k, v in MODELS.items()}


def tier() -> str:
    """本机档位（下载器据此只下用得上的模型）。"""
    return model_store.tier_for(_meminfo_total_mb(), _cgroup_limit_mb())


def soffice_present() -> bool:
    return bool(shutil.which(SOFFICE_BIN)) or os.path.isfile(SOFFICE_BIN)


# ── 输出清洗：整页识别偶发「同一句重复几十次」的死循环（实测 PaddleOCR 一页重复 42 次）──
_LOOP = re.compile(r"(.{4,80}?)(?:\s*\1){3,}", re.S)


def collapse_repeats(text: str, keep: int = 2) -> str:
    """同一行出现超过 keep 次的后续重复删掉；行内同一片段连续重复 ≥4 次压成 1 次。"""
    s = _LOOP.sub(lambda m: m.group(1), text or "")
    seen: dict[str, int] = {}
    out: list[str] = []
    for ln in s.splitlines():
        k = ln.strip()
        if len(k) >= 6:
            seen[k] = seen.get(k, 0) + 1
            if seen[k] > keep:
                continue
        out.append(ln)
    return "\n".join(out).strip()


class _State:
    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None
        self.inproc: dict[str, Any] = {}  # 进程内模型（whisper / FireRed）
        self.llama = ""                   # 当前 llama-server 里的模型
        self.on_gpu = False
        self.loaded: str = ""
        self.phase: str = "idle"          # idle / loading / ready / busy
        self.phase_since = time.time()
        self.last_used = 0.0
        self.queue = 0
        self.done = 0
        self.task = ""
        self.lock = asyncio.Lock()        # 起停互斥
        self.sem: asyncio.Semaphore | None = None
        self.conv_sem: asyncio.Semaphore | None = None
        self.eng_sem: asyncio.Semaphore | None = None

    def set(self, phase: str) -> None:
        self.phase, self.phase_since = phase, time.time()


S = _State()


def _sem() -> asyncio.Semaphore:
    if S.sem is None:
        S.sem = asyncio.Semaphore(_CONCURRENCY)
    return S.sem


def _conv_sem() -> asyncio.Semaphore:
    if S.conv_sem is None:
        S.conv_sem = asyncio.Semaphore(1)
    return S.conv_sem


def _drop_inproc(name: str | None = None) -> None:
    """卸掉进程内模型（name=None → 全部）。"""
    for k in [name] if name else list(S.inproc):
        obj = S.inproc.pop(k, None)
        if obj is None:
            continue
        with contextlib.suppress(Exception):
            close = getattr(obj, "close", None)
            if callable(close):
                close()
        del obj
    gc.collect()
    if gpu_available():
        with contextlib.suppress(Exception):
            import torch
            torch.cuda.empty_cache()


def _stop_llama() -> None:
    p = S.proc
    S.proc, S.llama, S.on_gpu = None, "", False
    if p is None:
        return
    with contextlib.suppress(Exception):
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=10)
    with contextlib.suppress(Exception):
        if p.poll() is None:
            p.kill()


def _stop() -> None:
    _stop_llama()
    _drop_inproc()


def _vram_free_mb() -> int:
    """显卡剩余显存（MB）；查不到 → -1。"""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                           capture_output=True, timeout=10, check=False)
        return int(r.stdout.decode().split()[0])
    except Exception:  # noqa: BLE001
        return -1


def colocate() -> bool:
    """显卡够大时，语音的进程内模型（FireRed/whisper）常驻显存、不随看图模型换来换去——
    聊天语音不再每条重载 5GB。`KB_GPU_COLOCATE=0` 关；显存总量门槛 KB_GPU_COLOCATE_MIN_MB（默认 11000）。"""
    if not gpu_available() or (os.getenv("KB_GPU_COLOCATE", "1") or "1").strip() == "0":
        return False
    if "vram_total" not in _GPU:
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                               capture_output=True, timeout=10, check=False)
            _GPU["vram_total"] = int(r.stdout.decode().split()[0])
        except Exception:  # noqa: BLE001
            _GPU["vram_total"] = -1
    return int(_GPU["vram_total"]) >= int(os.getenv("KB_GPU_COLOCATE_MIN_MB", "11000"))


# 显存估算（MB·含工作区余量）：进程内模型按实测，llama 按权重+投影文件大小×1.25+1GB 上下文
_INPROC_VRAM = {"firered": 5600, "whisper": 2200}


def _llama_need_mb(model: str) -> int:
    try:
        size = sum(os.path.getsize(_mp(f)) for f in MODELS[model])
        return int(size / 2**20 * 1.25) + 1024
    except OSError:
        return 6000


async def _healthy() -> bool:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as c:
            r = await c.get(f"http://127.0.0.1:{_PORT}/health")
            return r.status_code == 200
    except Exception:  # noqa: BLE001
        return False


def _build_whisper() -> Any:
    # GPL 隔离：经 fw_import 加载 faster-whisper（不加载 PyAV）
    from poc_pharma.media_worker import fw_import
    whisper_model = fw_import.whisper_model_class()
    if gpu_available():
        try:
            return whisper_model(whisper_dir(), device="cuda", compute_type="float16")
        except Exception as exc:  # noqa: BLE001 驱动/显存不对 → 退 CPU
            print(f"[kbvision] 马来语模型上不了显卡({type(exc).__name__})，改用 CPU")
    return whisper_model(whisper_dir(), device="cpu", compute_type="int8", cpu_threads=_threads())


def _build_firered() -> Any:
    from poc_pharma.shared import firered_engine
    if gpu_available():
        try:
            return firered_engine.FireRed("cuda")
        except Exception as exc:  # noqa: BLE001
            print(f"[kbvision] 中文语音模型上不了显卡({type(exc).__name__})，改用 CPU")
    return firered_engine.FireRed("cpu", threads=_threads())


def firered_present() -> bool:
    try:
        from poc_pharma.shared import firered_engine
        return firered_engine.present()
    except Exception:  # noqa: BLE001
        return False


_INPROC = {"whisper": (_build_whisper, whisper_present, "本机马来语模型未安装"),
           "firered": (_build_firered, firered_present, "本机中文语音模型未安装")}


def _spawn_llama(model: str, cuda: bool) -> subprocess.Popen[bytes]:
    m, mm = MODELS[model]
    binary = LLAMA_CUDA_BIN if cuda else LLAMA_BIN
    libs = [os.path.dirname(binary)] + (_nvidia_lib_dirs() if cuda else [])
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp",
           "LD_LIBRARY_PATH": ":".join(libs)}
    cmd = [binary, "-m", _mp(m), "--mmproj", _mp(mm),
           "--host", "127.0.0.1", "--port", str(_PORT), "--temp", "0", "-t", str(_threads()),
           "-c", str(_CTX[model]), "-np", "1", "--no-webui"]
    cmd += ["-ngl", "999"] if cuda else ["-ngl", "0"]
    return subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def _ensure(model: str) -> None:
    """保证 `model` 已加载。没显卡/显存小：换模型=先卸旧的，内存里永远只有一个。
    显卡够大（colocate）：语音进程内模型可与一个 llama 模型同驻显存，显存不够时先腾地方。"""
    async with S.lock:
        co = colocate()
        if model in _INPROC:
            build, present, missing = _INPROC[model]
            if model in S.inproc:
                S.loaded = model
                return
            if co:
                need = _INPROC_VRAM.get(model, 4000)
                if 0 <= _vram_free_mb() < need:
                    _stop_llama()
                if 0 <= _vram_free_mb() < need:
                    _drop_inproc()
            else:
                _stop()
            if not present():
                raise HTTPException(status_code=503, detail=missing)
            S.set("loading")
            try:
                S.inproc[model] = await asyncio.to_thread(build)
            except Exception as exc:  # noqa: BLE001
                S.inproc.pop(model, None)
                S.set("idle")
                print(f"[kbvision] {model} 加载失败: {type(exc).__name__}")
                raise HTTPException(status_code=503, detail="本机语音模型启动失败（可能内存不足）") from exc
            S.loaded = model
            S.set("ready")
            return
        if S.llama == model and S.proc is not None and S.proc.poll() is None:
            S.loaded = model
            return
        _stop_llama()
        if not co:
            _drop_inproc()
        m, mm = MODELS[model]
        if not (_mp(m) and _mp(mm) and os.path.isfile(LLAMA_BIN)):
            raise HTTPException(status_code=503, detail="本机识别模型未安装")
        S.set("loading")
        use_gpu = gpu_available() and os.path.isfile(LLAMA_CUDA_BIN)
        if use_gpu and co and 0 <= _vram_free_mb() < _llama_need_mb(model):
            _drop_inproc()                     # 显存腾不出来 → 先卸语音模型，看图/认字优先上显卡
        tries = [True, False] if use_gpu else [False]
        for cuda in tries:
            S.proc = _spawn_llama(model, cuda)
            S.llama, S.loaded, S.on_gpu = model, model, cuda
            t0 = time.time()
            while time.time() - t0 < _LOAD_TIMEOUT:
                if S.proc.poll() is not None:
                    break
                if await _healthy():
                    S.set("ready")
                    return
                await asyncio.sleep(0.5)
            _stop_llama()
            if cuda:
                print("[kbvision] 显卡版识别引擎没起来，改用 CPU 版")
        S.set("idle")
        raise HTTPException(status_code=503, detail="本机识别模型启动失败（可能内存不足）")


async def _idle_reaper() -> None:
    while True:
        await asyncio.sleep(30)
        busy = S.proc is not None or bool(S.inproc)
        if busy and S.phase == "ready" and S.queue == 0 and time.time() - S.last_used > _IDLE_SEC:
            async with S.lock:
                _stop()
                S.loaded = ""
                S.set("idle")


@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    t = asyncio.get_running_loop().create_task(_idle_reaper())
    with contextlib.suppress(Exception):
        from poc_pharma.media_worker import guard
        guard.report("kbvision")
    try:
        yield
    finally:
        t.cancel()
        _stop()


app = FastAPI(title="kbvision", docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)


async def _chat(model: str, content: list[dict[str, Any]], max_tokens: int,
                schema: dict[str, Any] | None = None) -> str:
    """把一条多模态消息交给已加载的 llama-server。调用方已持有并发闸并 _ensure 过。
    schema = 约束输出的 JSON 结构（只有固定取值的任务用·如素材标签）。"""
    import httpx
    payload: dict[str, Any] = {"messages": [{"role": "user", "content": content}],
                               "temperature": 0, "max_tokens": max_tokens}
    if schema:
        payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}}
    if "Qwen3.5" in MODELS.get(model, ("", ""))[0]:
        payload["chat_template_kwargs"] = {"enable_thinking": False}   # 只要答案，不要思考过程
    async with httpx.AsyncClient(timeout=_REQ_TIMEOUT, trust_env=False) as c:
        r = await c.post(f"http://127.0.0.1:{_PORT}/v1/chat/completions", json=payload)
    d = r.json()
    return str(d["choices"][0]["message"]["content"] or "")


class ReadBody(BaseModel):
    task: str = "ocr"
    image_b64: str
    media_type: str = "image/png"
    max_tokens: int = 2048


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "models": models_present(), "whisper": whisper_present(), "tier": tier(),
            "firered": firered_present(), "convert": soffice_present(), "eng": eng_present(), "phase": S.phase}


@app.get("/status")
async def status() -> dict[str, Any]:
    return {"phase": S.phase, "loaded": S.loaded, "resident": sorted([*S.inproc, *([S.llama] if S.llama else [])]),
            "colocate": colocate(), "task": S.task, "since": int(S.phase_since),
            "queue": S.queue, "done": S.done, "threads": _threads(), "models": models_present(),
            "whisper": whisper_present(), "firered": firered_present(), "convert": soffice_present(),
            "eng": eng_present(), "gpu": gpu_available(), "on_gpu": S.on_gpu, "vl_model": MODELS["vl"][0], "tier": tier(),
            "concurrency": _CONCURRENCY}


@app.post("/v1/read")
async def read(body: ReadBody) -> dict[str, Any]:
    if body.task not in TASKS:
        raise HTTPException(status_code=400, detail="unknown task")
    if len(body.image_b64) > 30 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="图片过大")
    model, prompt = TASKS[body.task]
    S.queue += 1
    try:
        async with _sem():
            await _ensure(model)
            S.set("busy")
            S.task = body.task
            t0 = time.time()
            try:
                text = await _chat(model, [
                    {"type": "image_url", "image_url": {"url": f"data:{body.media_type};base64,{body.image_b64}"}},
                    {"type": "text", "text": prompt}], max(64, min(int(body.max_tokens), 4096)),
                    TASK_SCHEMA.get(body.task))
            except Exception as exc:  # noqa: BLE001
                print(f"[kbvision] 推理失败: {type(exc).__name__}")
                raise HTTPException(status_code=502, detail="识别失败") from exc
            finally:
                S.last_used = time.time()
                S.set("ready")
                S.task = ""
            S.done += 1
            return {"text": collapse_repeats(text), "model": model, "ms": int((time.time() - t0) * 1000)}
    finally:
        S.queue -= 1


# ══════════ 语音转文字 ══════════
class AsrBody(BaseModel):
    wav_b64: str
    lang: str = ""        # 强制语种（企业设了马来语 → "ms" 直接走马来语模型）
    purpose: str = "chat"  # chat=聊天短语音（要快）/ background=知识库·简历后台录音（要准）
    hint: str = ""        # 兼容旧调用（已不用）


_ASR_TAG = re.compile(r"^\s*language\s+([A-Za-z]+)\s*<asr_text>", re.S)
_MALAY = {"malay", "indonesian"}
_CJK = re.compile(r"[\u3400-\u9fff]")


def parse_asr(raw: str) -> tuple[str, str]:
    """Qwen3-ASR 输出「language Chinese<asr_text>正文」→ (正文, 语种)。没有标签 → (原文, "")。"""
    s = raw or ""
    m = _ASR_TAG.match(s)
    if m:
        return s[m.end():].strip(), m.group(1)
    if "<asr_text>" in s:
        return s.split("<asr_text>", 1)[1].strip(), ""
    return s.strip(), ""


def _wav_to_i16(raw: bytes) -> Any:
    import numpy as np
    with wave.open(io.BytesIO(raw), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("need 16k mono s16 wav")
        pcm = w.readframes(w.getnframes())
    return np.frombuffer(pcm, dtype=np.int16)


def _i16_to_wav(a: Any) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(a.tobytes())
    return buf.getvalue()


def speech_chunks(raw: bytes, chunk_sec: float = _ASR_CHUNK_SEC) -> list[Any]:
    """静音/噪声检测（Silero VAD·faster-whisper 自带）→ 有人说话才交模型；按停顿切成 ≤chunk_sec 的**原样连续片段**。

    为什么必须先过 VAD：语音大模型在纯静音/噪声上会**编出整句话**（实测 5 秒静音 →「他被任命为驻华大使。」，粉噪 → 一
    句西班牙语）——这种造句原样进知识库就是造数。只用 VAD 判「有没有人说话」和「在哪儿切」，交给模型的仍是**原始连续音
    频**（不把语音拼接起来）：复测实测拼接会改变短句的输入，会议/粤语错误率比原样输入高 0.4~0.9 个点。整段不超过
    chunk_sec → 原样整段；更长 → 在 ≥2 秒的停顿处切开，片段首尾留 0.4 秒余量。"""
    import numpy as np

    from poc_pharma.media_worker import fw_import  # GPL 隔离：只要 VAD，不加载 PyAV
    vad = fw_import.load("faster_whisper.vad")
    pcm = _wav_to_i16(raw)
    if pcm.size < 1600:
        return []
    ts = vad.get_speech_timestamps(pcm.astype(np.float32) / 32768.0, vad.VadOptions(max_speech_duration_s=chunk_sec))
    speech = sum(t["end"] - t["start"] for t in ts) / 16000.0
    if not ts or speech < _ASR_MIN_SPEECH:
        return []
    lim = int(chunk_sec * 16000)
    if pcm.size <= lim:
        return [pcm]
    out: list[Any] = []
    g0, g1 = ts[0]["start"], ts[0]["end"]
    for t in ts[1:]:
        if t["end"] - g0 > lim:
            out.append(pcm[g0:g1])
            g0 = t["start"]
        g1 = t["end"]
    out.append(pcm[g0:g1])
    return [c for c in out if c.size >= 1600]


def zh_engine(purpose: str) -> str:
    """中文段用哪个模型：有显卡 → FireRed（最准·快）；没显卡 → 后台录音 FireRed（慢但最准）、
    聊天短语音 Qwen3-ASR（快）。`KB_ASR_ZH_ENGINE=firered|qwen` 强制。"""
    want = (os.getenv("KB_ASR_ZH_ENGINE", "auto") or "auto").strip().lower()
    if want in ("qwen", "qwen3-asr"):
        return "qwen"
    if not firered_present():
        return "qwen"
    if want == "firered" or gpu_available() or purpose == "background":
        return "firered"
    return "qwen"


def _malay_lang(qwen_lang: str) -> str | None:
    """Qwen 判出的马来系语种 → 交给 whisper 的语种参数（马来语钉 ms；印尼语交它自己判）。"""
    forced = (os.getenv("KB_ASR_MALAY_LANG", "") or "").strip().lower()
    if forced:
        return None if forced == "auto" else forced
    return None     # 与评测同参：whisper 自己判语种（马来语 8.99 就是自动判语种跑出来的）


async def _run_inproc(model: str, fn: Any, *args: Any) -> Any:
    await _ensure(model)
    S.set("busy")
    S.task = f"asr:{model}"
    try:
        return await asyncio.to_thread(fn, *args)
    finally:
        S.last_used = time.time()
        S.set("ready")
        S.task = ""


def _whisper_run(pcm: Any, language: str | None) -> str:
    import numpy as np
    # vad_filter=True：与评测同参（马来语 8.99 就是这组参数）；关掉时整段静音头尾会让它多编/漏字
    segs, _info = S.inproc["whisper"].transcribe(pcm.astype(np.float32) / 32768.0, language=language or None,
                                                 vad_filter=True, beam_size=5)
    return "".join(x.text for x in segs).strip()


def _firered_run(pcm: Any) -> str:
    return str(S.inproc["firered"].transcribe(pcm))


def _firered_conf_run(pcm: Any) -> tuple[str, float]:
    return S.inproc["firered"].transcribe_conf(pcm)


_FILLERS = re.compile(r"[嗯呃啊哦唉诶哎呀嘛]")
_CS_MIN_CONF = float(os.getenv("KB_ASR_CS_MIN_CONF", "0.83"))


async def _asr_qwen(pcm: Any) -> tuple[str, str]:
    await _ensure("asr")
    S.set("busy")
    S.task = "asr:qwen"
    try:
        raw = await _chat("asr", [{"type": "input_audio", "input_audio": {
            "data": base64.b64encode(_i16_to_wav(pcm)).decode("ascii"), "format": "wav"}}], 2048)
    finally:
        S.last_used = time.time()
        S.set("ready")
        S.task = ""
    text, lang = parse_asr(raw)
    return collapse_repeats(text), lang


async def transcribe_wav(raw: bytes, lang: str = "", purpose: str = "chat") -> dict[str, Any]:
    """一段 16k 单声道 wav → {text, language, engines}。**分三轮**（一个请求里每种模型最多加载一次，
    不在段与段之间来回换模型）：
    ① 所有有声段先过 Qwen3-ASR（拿语种 + 粤语/英语/其它语种的正文）；
    ② 判为中文的段交 FireRed（有显卡/后台录音时）；
    ③ 判为马来语/印尼语的段交 whisper large-v3-turbo。"""
    chunks = await asyncio.to_thread(speech_chunks, raw)
    if not chunks:
        return {"text": "", "language": "", "engines": []}
    forced = (lang or "").strip().lower()
    texts: list[str] = [""] * len(chunks)
    langs: list[str] = [""] * len(chunks)
    used: list[str] = [""] * len(chunks)
    wh_ok = whisper_present()
    if forced == "ms" and wh_ok:
        for i, c in enumerate(chunks):
            texts[i] = await _run_inproc("whisper", _whisper_run, c, "ms")
            langs[i], used[i] = "Malay", "whisper"
    else:
        for i, c in enumerate(chunks):
            texts[i], langs[i] = await _asr_qwen(c)
            used[i] = "qwen3-asr"
        if zh_engine(purpose) == "firered":
            for i, c in enumerate(chunks):
                lg = langs[i].lower()
                if lg == "chinese":
                    t = await _run_inproc("firered", _firered_run, c)
                    if t:
                        texts[i], used[i] = t, "firered"
                elif lg == "english":
                    # 中英夹杂常被判成 English，Qwen 还会把中文部分直接**译成英文**（ASCEND：「太expensive」→「Too expensive.」）。English
                    # 段也过一遍 FireRed：它听出了汉字才换用它，纯英文仍用 Qwen（远场英文会议 Qwen 18.6 vs FireRed 29.2）。但 FireRed 也会
                    # 把嘈杂远场英文「听成中文」（实测置信度 0.04~0.78）；真夹杂 0.85~0.99 →只在它够有把握、且汉字不只是语气词时才换（
                    # KB_ASR_CS_MIN_CONF 默认 0.83）
                    t, conf = await _run_inproc("firered", _firered_conf_run, c)
                    if t and conf >= _CS_MIN_CONF and _CJK.search(_FILLERS.sub("", t)):
                        texts[i], used[i] = t, "firered"
        if wh_ok:
            for i, c in enumerate(chunks):
                if langs[i].lower() in _MALAY:
                    texts[i] = await _run_inproc("whisper", _whisper_run, c, _malay_lang(langs[i]))
                    used[i] = "whisper"
    S.done += 1
    main_lang = max(set(x for x in langs if x) or {""}, key=lambda x: langs.count(x))
    return {"text": "\n".join(t for t in texts if t).strip(), "language": main_lang,
            "engines": sorted(set(u for u in used if u))}


@app.post("/v1/asr")
async def asr(body: AsrBody) -> dict[str, Any]:
    if len(body.wav_b64) > 96 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="音频过大")
    try:
        raw = base64.b64decode(body.wav_b64)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad audio") from exc
    S.queue += 1
    try:
        async with _sem():
            try:
                return await transcribe_wav(raw, body.lang, body.purpose)
            except HTTPException:
                raise
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="需要 16k 单声道 wav") from exc
            except Exception as exc:  # noqa: BLE001
                print(f"[kbvision] 语音识别失败: {type(exc).__name__}")
                raise HTTPException(status_code=502, detail="语音识别失败") from exc
    finally:
        S.queue -= 1


# ══════════ 老格式文档转换（LibreOffice·隔离容器里跑）══════════
from poc_pharma.shared.media_reader import CONVERT_TARGET  # noqa: E402 格式表只有一份

# WPS 三件套与微软老格式二进制兼容：按微软扩展名交给 LibreOffice，免得被当成别的软件的同名格式
_LO_INPUT_EXT = {".wps": ".doc", ".et": ".xls", ".dps": ".ppt"}


class ConvertBody(BaseModel):
    name: str
    data_b64: str


def _xlsx_has_cells(path: str) -> bool:
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    if any(c not in (None, "") for c in row):
                        return True
        finally:
            wb.close()
    except Exception:  # noqa: BLE001
        return False
    return False


def _numbers_to_xlsx(src: str, dst: str) -> bool:
    """新版 Numbers（LibreOffice 读成空表）→ numbers-parser 直读 → xlsx。"""
    try:
        import openpyxl
        from numbers_parser import Document
        doc = Document(src)
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        n = 0
        for sheet in doc.sheets:
            for table in sheet.tables:
                title = re.sub(r"[\[\]:*?/\\]", "_", f"{sheet.name}-{table.name}")[:31] or f"Sheet{n + 1}"
                ws = wb.create_sheet(title=title if title not in wb.sheetnames else f"{title[:28]}{n}")
                for row in table.rows(values_only=True):
                    ws.append(["" if v is None else (v if isinstance(v, (int, float)) else str(v)) for v in row])
                n += 1
        if not n:
            return False
        wb.save(dst)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[kbvision] Numbers 直读失败: {type(exc).__name__}")
        return False


def convert_blocking(name: str, raw: bytes) -> tuple[str, bytes]:
    """老格式 → docx/pptx/xlsx。失败 → ("", b"")。每次一个全新的临时目录与 LibreOffice 配置。"""
    ext = os.path.splitext(name or "")[1].lower()
    target = CONVERT_TARGET.get(ext)
    if not target:
        return "", b""
    d = tempfile.mkdtemp(prefix="conv_", dir=os.getenv("TMPDIR") or "/tmp")
    try:
        src = os.path.join(d, "in" + _LO_INPUT_EXT.get(ext, ext))
        with open(src, "wb") as fh:
            fh.write(raw)
        out_dir = os.path.join(d, "out")
        os.makedirs(out_dir)
        dst = os.path.join(out_dir, "in." + target)
        if soffice_present():
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": d,
                   "TMPDIR": d, "LANG": "C.UTF-8"}
            cmd = [SOFFICE_BIN, f"-env:UserInstallation=file://{d}/profile", "--headless", "--invisible",
                   "--norestore", "--nolockcheck", "--nodefault", "--nologo",
                   "--convert-to", target, "--outdir", out_dir, src]
            try:
                subprocess.run(cmd, env=env, capture_output=True, timeout=_CONVERT_TIMEOUT, check=False)
            except subprocess.TimeoutExpired:
                print("[kbvision] 文档转换超时")
        ok = os.path.isfile(dst) and os.path.getsize(dst) > 0
        if ext == ".numbers" and (not ok or not _xlsx_has_cells(dst)):
            ok = _numbers_to_xlsx(src, dst)
        if not ok:
            return "", b""
        with open(dst, "rb") as fh:
            data = fh.read()
        stem = os.path.splitext(os.path.basename(name))[0] or "doc"
        return f"{stem}.{target}", data
    finally:
        shutil.rmtree(d, ignore_errors=True)


@app.post("/v1/convert")
async def convert(body: ConvertBody) -> dict[str, Any]:
    ext = os.path.splitext(body.name or "")[1].lower()
    if ext not in CONVERT_TARGET:
        raise HTTPException(status_code=400, detail="unsupported")
    if len(body.data_b64) > 90 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="too large")
    try:
        raw = base64.b64decode(body.data_b64)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad data") from exc
    async with _conv_sem():
        name, data = await asyncio.to_thread(convert_blocking, body.name, raw)
    if not data:
        return {"ok": False}
    return {"ok": True, "name": name, "data_b64": base64.b64encode(data).decode("ascii")}


# ══════════ 工程文件读取（类型 → 解析器·第一个是 CAD 图纸：LibreDWG 转换 + ezdxf 统计）══════════
# 每份文件都在 eng_runner 起的一次性子进程里解析（限时限内存·超时整组杀）；本进程只做排队、腾内存、转发外壳。
class EngBody(BaseModel):
    type: str = ""
    name: str
    data_b64: str


def _eng_sem() -> asyncio.Semaphore:
    if S.eng_sem is None:
        S.eng_sem = asyncio.Semaphore(1)
    return S.eng_sem


def _cgroup_used_mb() -> int:
    for p in ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
        try:
            with open(p, encoding="utf-8") as fh:
                return int(fh.read().strip()) // (1024 * 1024)
        except Exception:  # noqa: BLE001
            continue
    return -1


async def _eng_make_room(need_mb: int) -> None:
    """容器内存余量不够解析子进程的上限时，先把空闲着的识别模型卸掉（等正在跑的识别做完·不打断它）——
    否则子进程吃内存时整个容器可能被内核按内存上限杀掉一个进程（多半是常驻的模型）。"""
    lim, used = _cgroup_limit_mb(), _cgroup_used_mb()
    if lim < 0 or used < 0 or lim - used >= need_mb + 256:
        return
    if not (S.proc or S.inproc):
        return
    async with _sem():
        async with S.lock:
            _stop()
            S.set("idle")
            S.loaded = ""


def eng_present() -> dict[str, bool]:
    """各类工程文件在本容器里读不读得了（/health·/status 报）。"""
    try:
        from poc_pharma.shared import eng_files, eng_runner
        return {k: eng_runner.available(t) for k, t in eng_files.REGISTRY.items() if t.worker}
    except Exception:  # noqa: BLE001
        return {}


@app.post("/v1/eng/summarize")
async def eng_summarize(body: EngBody) -> dict[str, Any]:
    from poc_pharma.shared import eng_files, eng_runner
    t = eng_files.REGISTRY.get(body.type) if body.type else eng_files.match(body.name)
    if t is None or not t.worker:
        raise HTTPException(status_code=400, detail="unsupported")
    if len(body.data_b64) > (t.max_bytes * 4) // 3 + 16:
        raise HTTPException(status_code=413, detail="too large")
    try:
        raw = base64.b64decode(body.data_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad data") from exc
    async with _eng_sem():
        await _eng_make_room(t.mem_mb)
        return await asyncio.to_thread(eng_runner.run_isolated, t, body.name, raw)


# ── 网页简历渲染（跑候选人脚本的浏览器只在本容器里起）──
class RenderBody(BaseModel):
    entry: str
    files: dict[str, str]


class RenderUrlBody(BaseModel):
    url: str
    callback: str
    token: str


def _shots_out(shots: list[bytes]) -> dict[str, Any]:
    return {"shots": [base64.b64encode(s).decode("ascii") for s in shots]}


@app.post("/v1/render")
async def render(body: RenderBody) -> dict[str, Any]:
    from poc_pharma.shared import web_render
    if sum(len(v) for v in body.files.values()) > 100 * 1024 * 1024 or len(body.files) > 2000:
        raise HTTPException(status_code=413, detail="too large")
    try:
        files = {k: base64.b64decode(v) for k, v in body.files.items()}
        return _shots_out(await web_render.render_files(files, body.entry))
    except web_render.SandboxRequiredError as exc:
        raise HTTPException(status_code=503, detail="sandbox") from exc
    except Exception as exc:  # noqa: BLE001
        print(f"[kbvision] 渲染失败: {type(exc).__name__}")
        return {"shots": []}


@app.post("/v1/render-url")
async def render_url(body: RenderUrlBody) -> dict[str, Any]:
    from urllib.parse import urlsplit

    from poc_pharma.shared import web_render
    if urlsplit(body.callback).scheme != "http" or not body.token:
        raise HTTPException(status_code=400, detail="bad callback")
    try:
        return _shots_out(await web_render.render_url(body.url, body.callback, body.token))
    except web_render.SandboxRequiredError as exc:
        raise HTTPException(status_code=503, detail="sandbox") from exc
    except Exception as exc:  # noqa: BLE001
        print(f"[kbvision] 链接渲染失败: {type(exc).__name__}")
        return {"shots": []}


# ── 扩展端点（票据拆字段 / 图表还原 / 印章签字 / 手写 / 录音分人 / 语音合成·shared/kbv_extra）──
# 放最后一行：kbv_extra 的处理函数里才 import 本模块（本模块此时已完整加载·不循环导入）。
from poc_pharma.shared import kbv_extra as _kbv_extra  # noqa: E402

app.router.routes.extend(_kbv_extra.router.routes)
