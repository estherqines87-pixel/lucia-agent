"""本地语音转文字——数据不出境（换代）。

引擎（`ASR_ENGINE=auto` 默认）：本机识别容器 kbvision 里的语音路由——
  Qwen3-ASR-1.7B（判语种 + 粤语/英语/其它）→ 中文段交 FireRedASR2-AED（有显卡时全部中文；
  没显卡时只给知识库/简历后台录音，聊天短语音仍用 Qwen3-ASR 保延迟）→ 马来语/印尼语段交
  Whisper large-v3-turbo。kbvision 不在（旧编排/内存不够/没烤模型）→ 回落本进程 faster-whisper
  （默认 large-v3-turbo·镜像内烤好·内存紧自动降档并如实提示）。`ASR_ENGINE=whisper` 强制只用回落档。
接口按「段」组织（`transcribe_segment`）——以后实时语音对话可直接按段喂。

仅 main 摄取层调用。重依赖（faster_whisper / ffmpeg）懒加载，保证 worker 镜像不受影响、
进程启动不付模型代价。模型首次使用时下载到本地缓存。

设计：
- ffmpeg 把任意音频（飞书语音多为 opus/ogg）转成 16k 单声道 wav，再喂 whisper。
- 阻塞活（ffmpeg + 模型推理）放 asyncio.to_thread，不卡事件循环；死线由调用方 asyncio.wait_for 控。
- 任何失败抛异常，由上层 handler 优雅兜底（绝不让 webhook 崩）。
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess  # noqa: F401 - 测试钩子：test_launch_gates_r5 打桩 asr.subprocess.run（笼子里的 run 同样经它）
import tempfile
import threading

_MODEL = None       # WhisperModel 懒加载单例
_DEVICE = ""        # 实际用上的设备（"cuda" / "cpu"）——给耗时预估和运维看板用
_ACTIVE_MODEL = ""  # 实际加载的模型档位——降级了要能如实告诉老板
_LOCK = threading.Lock()   # 建模型互斥：转写跑在线程池里，并发首次调用会建出多份模型=双倍显存
_FORCE_CPU = False  # 运行期 GPU 炸过一次 → 本进程后续走 CPU（**不写全局 env，别污染别的组件**）


def _msp():  # type: ignore[no-untyped-def]
    """ffmpeg / ffprobe 一律经 media_subprocess 的笼子起（环境清洗 / seccomp / 资源上限 / 协议白名单·S-A-07）。"""
    from poc_pharma.shared import media_subprocess
    return media_subprocess


def active_model() -> str:
    """实际加载的转写模型档位（还没加载过 → ""）。给上层做诚实提示用。"""
    return _ACTIVE_MODEL


_LAST_ENGINE = ""   # 最近一次真正出字的引擎（local=本机识别容器 / whisper=本进程回落）


def degraded_note() -> str:
    """当前是不是在用降级模型跑。是 → 返回一句给老板看的话；否则空串。

    模型被内存判定悄悄降到最小档、而且**进程内永久钉死**，台账/回执/上线自检里一个字都没提——老板拿到低精度稿子却以为一
    切正常，直接顶在铁律②上（含价格/剂量/编号的资料转错代价最大）。
    """
    if _LAST_ENGINE == "local":
        return ""                      # 用的是本机识别容器里的主力模型，不是降级
    if (os.getenv("WHISPER_MODEL_SIZE", "") or "").strip():
        return ""                      # 运维显式指定的档位不算"降级"，别拿它吓老板
    if _ACTIVE_MODEL and (_ACTIVE_MODEL.startswith("tiny") or _ACTIVE_MODEL.startswith("base")):
        return "本机内存偏紧，这份是用轻量方式转写的，数字和专有名词建议抽查一下"
    return ""


def active_device() -> str:
    """当前实际在用的设备（还没加载过 → ""）。**不进客户可见文案**，只给耗时预估/运维用。"""
    return _DEVICE


def _cuda_ok() -> bool:
    """有没有真能用的 GPU。**任何异常一律当没有**——探测本身绝不能把转写搞崩。"""
    try:
        import ctranslate2
        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:  # noqa: BLE001
        pass
    try:                                   # 退一步问 torch（有些镜像只装了 torch）
        import torch
        return bool(torch.cuda.is_available())
    except Exception:  # noqa: BLE001
        return False


def _resolve(device_env: str) -> tuple[str, str]:
    """解析出 (device, compute_type)。

    - `WHISPER_DEVICE=auto`（compose 默认）→ 有 GPU 用 GPU，没有就 CPU；
    - **compute 必须跟设备匹配**：`float16` 在 CPU 上 ctranslate2 不支持，
      compose 里为 GPU 配的 float16 一旦回落到 CPU 会直接报错 → 这里自动换成 int8。
    """
    want = (device_env or "auto").strip().lower()
    compute = (os.getenv("WHISPER_COMPUTE", "") or "").strip().lower()
    if want in ("auto", ""):
        device = "cuda" if _cuda_ok() else "cpu"
    elif want.startswith("cuda") or want == "gpu":
        device = "cuda" if _cuda_ok() else "cpu"      # 显式要 GPU 但机器没有 → 照样兜底
    else:
        device = "cpu"
    if device == "cuda":
        compute = compute or "float16"
    else:
        # CPU 不支持 float16/bfloat16；int8 最省最稳（没 GPU 要有 CPU 兜底）
        compute = compute if compute in ("int8", "int8_float32", "float32") else "int8"
    return device, compute


def _build(size: str, device: str, compute: str):  # type: ignore[no-untyped-def]
    # 懒 import：worker 镜像不加载。GPL 隔离：经 fw_import 加载（PyAV 不进本进程）
    from poc_pharma.media_worker import fw_import
    return fw_import.whisper_model_class()(size, device=device, compute_type=compute)


def _decode_16k(wav_path: str):  # type: ignore[no-untyped-def]
    """音频文件 → 16k 单声道 float32 波形（与 faster_whisper.decode_audio 逐字节相同）。GPL 隔离：PyAV 解码在独立的媒体解码助
    手进程里做，本进程只拿回 PCM 字节。"""
    from poc_pharma.media_worker import client as mw
    try:
        return mw.decode_audio(wav_path, sampling_rate=16000)
    except mw.RemoteError as exc:           # 文件解不了：仍按原来的异常类别往上抛
        raise exc.as_exception() from None


def _get_model():  # type: ignore[no-untyped-def]
    """懒加载 faster-whisper 模型（单例）。

    **GPU 优先 + CPU 兜底**：有 GPU 就用（快 5~10 倍），没有 / 驱动不全 /显存不够 / cuDNN 缺失 → **自动退回 CPU**，不
    让整条转写链路挂掉。env：WHISPER_MODEL_SIZE(base) / WHISPER_DEVICE(auto) / WHISPER_COMPUTE(随设备自适应)。
    """
    global _MODEL, _DEVICE, _ACTIVE_MODEL
    if _MODEL is not None:
        return _MODEL
    with _LOCK:                       # 无锁时 MEDIA_CONCURRENCY=6 会建出多份模型
        if _MODEL is not None:
            return _MODEL
        size = model_size()
        device, compute = _resolve("cpu" if _FORCE_CPU else os.getenv("WHISPER_DEVICE", "auto"))
        if device == "cuda":
            try:
                _MODEL, _DEVICE, _ACTIVE_MODEL = _build(size, "cuda", compute), "cuda", size
                return _MODEL
            except Exception as e:  # noqa: BLE001 显存不够/cuDNN 缺/驱动不匹配 → 退 CPU
                print(f"[asr] GPU 不可用({type(e).__name__})，改用 CPU 转写（会慢一些）")
        _cpu_compute = _resolve("cpu")[1]
        _MODEL, _DEVICE, _ACTIVE_MODEL = _build(size, "cpu", _cpu_compute), "cpu", size
        return _MODEL


def _drop_model() -> None:
    """丢掉当前模型（GPU 运行期炸了 → 下次重建时会重新判定设备）。"""
    global _MODEL, _DEVICE, _ACTIVE_MODEL
    _MODEL, _DEVICE, _ACTIVE_MODEL = None, "", ""


def _ffmpeg_to_wav16k(raw: bytes, suffix: str) -> str:
    """把音频字节转成 16k 单声道 wav 临时文件，返回 wav 路径。调用方负责删。"""
    src_fd, src_path = tempfile.mkstemp(suffix=suffix or ".bin", prefix="asr_src_")
    wav_fd, wav_path = tempfile.mkstemp(suffix=".wav", prefix="asr_wav_")
    os.close(wav_fd)
    try:
        with os.fdopen(src_fd, "wb") as fh:
            fh.write(raw)
        proc = _msp().run(
            ["ffmpeg", "-y", "-i", src_path, "-ar", "16000", "-ac", "1", "-f", "wav", wav_path],
            capture_output=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg 转码失败: {proc.stderr.decode('utf-8', 'replace')[-300:]}")
        return wav_path
    finally:
        try:
            os.remove(src_path)
        except OSError:
            pass


def _ffmpeg_to_wav16k_path(src_path: str) -> str:
    """同上，但**直接吃磁盘上的文件**——大文件不进内存（视频多大都能传）。"""
    wav_fd, wav_path = tempfile.mkstemp(suffix=".wav", prefix="asr_wav_")
    os.close(wav_fd)
    ok = False
    try:
        try:
            proc = _msp().run(
                ["ffmpeg", "-y", "-i", src_path, "-vn", "-ar", "16000", "-ac", "1", "-f", "wav", wav_path],
                capture_output=True, timeout=int(os.getenv("ASR_FFMPEG_TIMEOUT", "3600")))
        except FileNotFoundError as exc:   # 机器上没装 ffmpeg：按转码失败处理（调用方都认 RuntimeError），不裸抛
            raise RuntimeError("ffmpeg 不可用") from exc
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg 转码失败: {proc.stderr.decode('utf-8', 'replace')[-300:]}")
        ok = True
        return wav_path
    finally:
        if not ok:                         # 失败时这里漏删，每个无音轨视频留一个 0 字节 wav
            try:
                os.remove(wav_path)
            except OSError:
                pass


def _run_whisper(wav_path: str) -> str:
    """跑一遍转写。**GPU 运行期炸了（显存不足/驱动抖）→ 丢掉模型、改用 CPU 重试一次**，绝不因为 GPU 出问题就让这份资料转写失
    败（没 GPU 要有 CPU 兜底）。"""
    lang = os.getenv("WHISPER_LANG") or None
    # 不开 VAD 时，whisper 会在纯静音/噪声段上**编出不存在的文字**（实测：120 秒静音 → " You You You You"；粉噪 → " nd nd
    #nd…"）。分段之后静音段变多，这些幻觉串非空、会原样进知识库成为可检索的切片——比"616 造数"更直接的造数来源。
    kw = {"language": lang}
    if (os.getenv("ASR_VAD", "1") or "1").strip() not in ("0", "false", "no"):
        kw["vad_filter"] = True
    audio = _decode_16k(wav_path)          # 先解成波形（助手进程），faster-whisper 只拿数组、不再自己碰 PyAV
    try:
        try:
            segments, _info = _get_model().transcribe(audio, **kw)
        except TypeError:                  # 老版本 faster-whisper 不认 vad_filter
            segments, _info = _get_model().transcribe(audio, language=lang)
        return "".join(seg.text for seg in segments).strip()
    except Exception as e:  # noqa: BLE001
        if active_device() != "cuda":
            raise                                   # 本来就在 CPU 上 → 真失败，交给上层
        print(f"[asr] GPU 转写中断({type(e).__name__})，改用 CPU 重试一次")
        global _FORCE_CPU
        _drop_model()
        # 原来改的是 os.environ（全局）——一次抖动就把整个 main 进程里**别的组件**也永久钉死在 CPU，而且外部看不出来。改成模块内
        # 标志，作用域只有 asr 自己。
        _FORCE_CPU = True
        segments, _info = _get_model().transcribe(audio, language=lang)
        return "".join(seg.text for seg in segments).strip()


def _engine() -> str:
    return (os.getenv("ASR_ENGINE", "auto") or "auto").strip().lower()


def _force_lang() -> str:
    """企业语言设了马来语（`ASR_LANG=ms` 或旧的 `WHISPER_LANG=ms`）→ 直接走马来语模型。"""
    v = (os.getenv("ASR_LANG", "") or os.getenv("WHISPER_LANG", "") or "").strip().lower()
    return "ms" if v in ("ms", "malay", "ms-my") else ""


def _wav_bytes_of(path: str) -> bytes | None:
    """确保是 16k 单声道 wav 字节（分段产物本来就是；不是就现转一次）。"""
    try:
        import wave
        with wave.open(path, "rb") as w:
            ok = w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2
        if ok:
            with open(path, "rb") as fh:
                return fh.read()
    except Exception:  # noqa: BLE001 不是 wav → 现转
        pass
    tmp = ""
    try:
        tmp = _ffmpeg_to_wav16k_path(path)
        with open(tmp, "rb") as fh:
            return fh.read()
    except Exception:  # noqa: BLE001
        return None
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


def transcribe_segment(wav_path: str, purpose: str = "chat") -> str:
    """转写**一段**音频（阻塞）。本机识别容器优先，不在/失败 → 本进程 whisper 回落。

    这是按段的最小接口：文件转写在外面切段循环调它；以后实时语音对话可把麦克风分段直接喂进来。
    purpose：chat=聊天短语音（低延迟）/ background=知识库·简历后台录音（准确率优先）。"""
    global _LAST_ENGINE
    if _engine() in ("auto", "local", "local_llm"):
        from poc_pharma.shared import kb_vision
        if kb_vision.local_asr_ready_blocking():
            wav = _wav_bytes_of(wav_path)
            if wav is not None:
                r = kb_vision.local_asr_blocking(wav, purpose=purpose, lang=_force_lang())
                if r is not None:
                    _LAST_ENGINE = "local"
                    return str(r.get("text") or "").strip()
            print("[asr] 本机识别容器没接住，这段改用回落模型")
    _LAST_ENGINE = "whisper"
    return _run_whisper(wav_path)


def segment_seconds() -> int:
    """分段转写的每段秒数（0=不分段）。默认 10 分钟。

    whisper 的 `decode_audio` 会把**整条波形物化进内存**（s16 PCM + float32 数组 ≈ 音频时长 × 3 倍字节）。客户机 main
    的 `mem_limit` 是 900m（开发机是 8g，所以这个功能一直只在 8g 上验过）——实测 2 小时音频峰值 933MB 险过、**3 小时直
    接 OOM-Kill（退出码 137）**，而 main 是飞书 bot + 客服 + 后台的同一个进程，一起断。既然对 是"多大的都能传"，就必须
    让内存与时长**解耦**：ffmpeg 先切成固定长度的小段，逐段喂 whisper 再拼接 → 峰值只取决于段长，不取决于总时长。分段
    之后**整机峰值仍然是 869MB**（不是单段解码的那 169MB）——模型权重 + 推理工作集 + 已驻留的知识库嵌入模型（同一个
    main 进程里就占 223MB）叠起来，存量客户的 900m 上限照样被打穿：老板"先传 150 份资料再传视频"这个正常顺序必然命中。
    而 `mem_limit: 1600m` 只随**新装包**出厂，存量客户 OTA 拿不到 → 承重的那层必须在代码里。所以段长**按本容器真实可用
    内存自适应**，env 显式指定时以 env 为准。
    """
    env = (os.getenv("ASR_SEGMENT_SEC", "") or "").strip()
    if env:
        return int(env)
    free = _mem_headroom_mb()
    if free < 0:
        return 600                       # **不知道**限额（非容器/读不到）→ 用宽松默认
    if free < 500:                       # 含 free==0（真的没余量）→ 走最保守档
        return 120                       # 每段解码约 8MB
    if free < 1200:
        return 180                       # 每段解码约 12MB
    if free < 2200:
        return 300
    return 600


def _read_int(path: str) -> int:
    try:
        with open(path, encoding="utf-8") as fh:
            v = fh.read().strip()
        return -1 if v in ("max", "") else int(v)
    except Exception:  # noqa: BLE001
        return -1


def _stat_bytes(path: str, keys: tuple[str, ...]) -> int:
    """从 cgroup 的 memory.stat 里累加几项。读不出返回 -1。"""
    try:
        total, seen = 0, False
        with open(path, encoding="utf-8") as fh:
            for ln in fh:
                k, _, v = ln.partition(" ")
                if k in keys:
                    total += int(v.strip())
                    seen = True
        return total if seen else -1
    except Exception:  # noqa: BLE001
        return -1


def _mem_headroom_mb() -> int:
    """本容器**还剩多少内存可用**（MB）。**读不出来返回 -1**，真的没余量返回 0。

    （第7轮·上一轮这段自己引入的）：原来两种语义完全相反的状态共用返回值 0，而调用方把 0 当成"读不出限额 → 用宽松默认"。
    实测：真实剩余 1.75MB → 判 1MB → 120秒/tiny；再少 1MB → 判 0MB → **跳回 600秒/base**。**容器最缺内存的那一刻，自适
    应翻向最激进。**它守的恰恰是"存量客户 900m 别被打死"这条红。现在两者彻底分开：-1=不知道，0=真没了。

    口径也改了——`memory.current` **把页缓存算进去**，而页缓存是内核随时可回收的。上传端点边收边写盘，写 200MB 就把
    200MB 记进 current，紧接着转写就据此判档→ 传过一个中等视频就把模型降成 tiny（实测门槛低到 200MB）。改成只数**不可
    回收**的部分（anon + 内核 + shmem），页缓存不再冤枉计入。
    """
    lim = _read_int("/sys/fs/cgroup/memory.max")
    # v2 的 `kernel` **本身就包含** slab/kernel_stack/sock/pagetables，原来六项直接相加是重复计数（实测多算 18MB，而且会随
    # 知识库 I/O 增长）；而 slab 里绝大部分是 `slab_reclaimable`（dentry/inode 缓存），跟页缓存一样可回收——本轮修复的理由恰
    # 恰是"不该把可回收的算成占用"。所以：anon + kernel + shmem，再把可回收的 slab 减掉；老内核没有 `kernel` 这一项时退回逐
    # 项相加。（第9轮·**上一轮这段自己写错了**）：`_stat_bytes` 的语义是「**任一** key 命中就返回已命中项之和」，而 `anon`
    # 在任何 memory.stat 里都存在 → 上一版那句`if used < 0: 退回逐项相加` **永远不会执行**（死代码）；而 `kernel` 这一项是
    # Linux 5.19 才加的，Ubuntu 22.04（5.15）就没有。于是在**最主流的客户机内核上**实际算的是 `anon + shmem −
    # slab_reclaimable`——内核内存一项没数，还从一个从没加过 slab 的和里把 slab_reclaimable 减掉，**方向从保守翻成了激进**（
    # 余量算大 → 段长/模型往宽松档跳），恰恰是第 5~7 轮一直在防的那个方向。现在按项**分别取**、自己判断有没有 `kernel`，不
    # 再依赖那个"全都没有才 -1"的语义。
    anon = _stat_bytes("/sys/fs/cgroup/memory.stat", ("anon",))
    shmem = _stat_bytes("/sys/fs/cgroup/memory.stat", ("shmem",))
    kern = _stat_bytes("/sys/fs/cgroup/memory.stat", ("kernel",))
    if kern < 0:                                    # < 5.19：没有汇总项 → 自己把各项加起来
        kern = _stat_bytes("/sys/fs/cgroup/memory.stat",
                           ("kernel_stack", "slab", "sock", "pagetables", "percpu"))
        rec = _stat_bytes("/sys/fs/cgroup/memory.stat", ("slab_reclaimable",))
        if kern >= 0 and rec > 0:
            kern = max(0, kern - rec)               # 可回收的 slab 不算占用
    else:
        rec = _stat_bytes("/sys/fs/cgroup/memory.stat", ("slab_reclaimable",))
        if rec > 0:
            kern = max(0, kern - rec)
    used = -1 if anon < 0 else (anon + max(0, shmem) + max(0, kern))
    if lim <= 0:                                    # cgroup v1
        lim = _read_int("/sys/fs/cgroup/memory/memory.limit_in_bytes")
        if used < 0:
            v1 = _read_int("/sys/fs/cgroup/memory/memory.usage_in_bytes")
            cache = _stat_bytes("/sys/fs/cgroup/memory/memory.stat", ("cache",))
            used = (v1 - cache) if (v1 >= 0 and cache >= 0) else v1
    if used < 0:                                    # v2 但 memory.stat 读不到 → 退回 current
        used = _read_int("/sys/fs/cgroup/memory.current")
    if lim <= 0 or lim > (1 << 42) or used < 0:     # 无限额/读不出 → **不知道**
        return -1
    return max(0, int((lim - used) * 0.8) // (1024 * 1024))


def model_size() -> str:
    """用哪个转写模型。内存紧的机器自动降一档——**宁可小模型转出来，也不要把整机打死**
    （main 同时是消息接入 + 对外客服 + 后台任务，一起断的代价远大于转写精度）。"""
    env = (os.getenv("WHISPER_MODEL_SIZE", "") or "").strip()
    if env:
        return env
    free = _mem_headroom_mb()
    if 0 <= free < 600:                  # free==0 也算"内存紧"，不能反过来选大模型
        return "tiny"
    if 0 <= free < int(os.getenv("WHISPER_TURBO_MIN_MB", "2300")):
        return "base"                    # turbo 峰值约 2GB：放不下就降一档（degraded_note 会如实说）
    return _turbo_dir() or "large-v3-turbo"


def _turbo_dir() -> str:
    """回落用的 turbo 权重：识别模型数据卷（下载器下好的·交付方案 B）或镜像内烤的；都没有 → ""（现下）。"""
    env = os.getenv("WHISPER_TURBO_DIR", "")
    if env:
        return env if os.path.isfile(os.path.join(env, "model.bin")) else ""
    from poc_pharma.shared import model_store
    return model_store.dir_of("asr/whisper-large-v3-turbo", ["model.bin", "config.json", "tokenizer.json"])


_SIL_RE = re.compile(r"silence_(start|end):\s*(-?[\d.]+)")


def _silence_midpoints(src_path: str) -> list[float]:
    """找出音频里的静音段，返回每段静音的中点（秒）。失败/没找到 → 空列表。

    只解码不输出（`-f null -`），比一次真转码便宜得多。用来把切点挪到**没人说话的地方**。
    """
    try:
        proc = _msp().run(
            # `-vn` 必带：视频那条路喂进来的就是原始 mp4，不丢视频流会把整条画面也解码一遍
            #（实测 user CPU 差 17 倍），白烧的还是 main 进程里和消息接入抢的那份 CPU。
            ["ffmpeg", "-i", src_path, "-vn", "-af",
             f"silencedetect=n={os.getenv('ASR_SILENCE_DB', '-32')}dB:"
             f"d={os.getenv('ASR_SILENCE_MIN', '0.35')}", "-f", "null", "-"],
            capture_output=True, timeout=int(os.getenv("ASR_FFMPEG_TIMEOUT", "3600")))
    except Exception:  # noqa: BLE001 探测失败不影响转写，回落固定切点
        return []
    txt = proc.stderr.decode("utf-8", "replace")
    starts: list[float] = []
    mids: list[float] = []
    for kind, val in _SIL_RE.findall(txt):
        try:
            v = float(val)
        except ValueError:
            continue
        if kind == "start":
            starts.append(v)
        elif starts:
            mids.append((starts.pop() + v) / 2.0)
    return sorted(mids)


def _max_span_sec() -> int:
    """切点表要排到多远。**绝不能只排到 ffprobe 报的时长**——见下面的审计说明。"""
    return int(os.getenv("ASR_CUTS_MAX_SEC", str(24 * 3600)))


def _cut_points(dur: float, seg_sec: int, sils: list[float]) -> list[float]:
    """算出切点：每隔 seg_sec 一个目标点，**吸附到附近的静音中点**（容差 ±25%）。

    固定时间硬切会把词从中间切断——实测出现「粘连」（`lazy dogThe quick`）、「重复」（`near the riverriverbank`）、甚至
    「造数」（6 与 16 被粘成 616）。对含价格/剂量/编号的资料，造数是最危险的一种。挪到静音处切，接缝就落在没人说话的地
    方。

    （第7轮·上一轮这条改动自己引入的）：切点表原来只排到 **ffprobe 报的时长**，而 ffmpeg 的 segment 复用器**把最后一个
    切点之后的全部内容塞进一个段**。于是只要ffprobe 少报（拼接 mp3 / VBR 无 Xing 头 / 裸 AAC / MPEG-TS 都会），尾段就
    是几十倍段长—— 实测「120 秒的段」切出 9780 秒，900m 容器解码时**退出码 137 被杀**，「内存与总时长解耦」当场失效，
    回到第 5 轮那个 OOM。
    （顺带记一笔：审计建议的「两个参数一起给」经实测**不成立**——ffmpeg 明确报
     `segment_time, segment_times … are mutually exclusive`。）
    修法：切点一路排到一个很大的上界（默认 24 小时），超出真实长度的切点 ffmpeg 直接忽略。
    实测：报 150 秒、实为 960 秒的素材，切点排到 3600 秒后每段都是 120 秒（原来尾段 720 秒）。
    """
    if seg_sec <= 0:
        return []
    span = max(float(dur or 0), float(_max_span_sec()))
    if dur and dur <= seg_sec and span <= seg_sec:
        return []
    tol = seg_sec * 0.25
    out: list[float] = []
    t = float(seg_sec)
    while t < span:
        best = None
        for m in sils:
            if abs(m - t) <= tol and (not out or m - out[-1] > seg_sec * 0.3):
                if best is None or abs(m - t) < abs(best - t):
                    best = m
        out.append(best if best is not None else t)
        t = out[-1] + seg_sec
    return out


def _ffmpeg_segment(src_path: str, seg_sec: int) -> tuple[str, list[str]]:
    """把任意音视频切成 16k 单声道 wav 段，返回 (临时目录, 段文件列表·按时间排序)。

    一次 ffmpeg 调用完成解码+重采样+切段（不落中间大文件）。失败/切不出来 → 返回空列表，
    调用方回退整段路径（宁可慢一点，也不能因为切段失败就让这份资料转写不了）。

    `mkdtemp` 原来建在 try 之外——ffmpeg 超时/缺失时目录没人收，实测一次泄漏 262MB，而且 `asr_seg_*` 前缀不在任何清扫器
    的白名单里、暂存盘又是**持久卷**（以前落 tmpfs，重启自动清零）→ 永久累积。现在异常路径自己收，前缀也进了白名单。
    """
    d = tempfile.mkdtemp(prefix="asr_seg_")
    try:
        cuts = _cut_points(_probe_duration(src_path), seg_sec, _silence_midpoints(src_path))
        cmd = ["ffmpeg", "-y", "-i", src_path, "-vn", "-ar", "16000", "-ac", "1", "-f", "segment"]
        if cuts:
            cmd += ["-segment_times", ",".join(f"{c:.3f}" for c in cuts)]
        else:
            cmd += ["-segment_time", str(int(seg_sec))]
        cmd += ["-reset_timestamps", "1", os.path.join(d, "p_%05d.wav")]
        proc = _msp().run(cmd, capture_output=True,
                          timeout=int(os.getenv("ASR_FFMPEG_TIMEOUT", "3600")))
        if proc.returncode != 0:
            return d, []
        names = sorted(f for f in os.listdir(d) if f.startswith("p_") and f.endswith(".wav"))
        paths = [os.path.join(d, f) for f in names]
        return d, _enforce_max_len(d, paths, seg_sec)
    except Exception:                      # noqa: BLE001 超时/ffmpeg 缺失/权限——自己收摊
        _rmtree(d)
        raise


_WAV16K_BPS = 32000          # 16kHz 单声道 s16 = 每秒 32000 字节（wav 长度可由文件大小精确换算）


def _wav_seconds(path: str) -> float:
    """按文件大小算 wav 时长——**不依赖 ffprobe**（RED① 的根因就是探测报少了）。"""
    try:
        return max(0.0, (os.path.getsize(path) - 44) / _WAV16K_BPS)
    except OSError:
        return 0.0


def _split_wav_by_bytes(path: str, seg_sec: int) -> list[str]:
    """把一个超长 wav 就地按固定秒数拆开。**纯 Python，不调 ffmpeg**——

    这是段长硬顶的最后一道，绝不能再依赖任何可能失败/报错的外部探测或进程：
    16k 单声道 s16 的 wav 就是定长采样，按帧切一刀不会错。每次只读一段进内存（约 4MB）。
    """
    import wave
    out: list[str] = []
    base = path[:-4] if path.endswith(".wav") else path
    try:
        with wave.open(path, "rb") as w:
            ch, sw, fr = w.getnchannels(), w.getsampwidth(), w.getframerate()
            per = max(1, int(seg_sec * fr))
            i = 0
            while True:
                frames = w.readframes(per)
                if not frames:
                    break
                sub = f"{base}_s{i:05d}.wav"
                with wave.open(sub, "wb") as o:
                    o.setnchannels(ch)
                    o.setsampwidth(sw)
                    o.setframerate(fr)
                    o.writeframes(frames)
                out.append(sub)
                i += 1
    except Exception:  # noqa: BLE001 连 wav 都读不动 → 交回原文件，由上层照旧处理
        for p0 in out:
            try:
                os.remove(p0)
            except OSError:
                pass
        return []
    return out


def _enforce_max_len(d: str, paths: list[str], seg_sec: int) -> list[str]:
    """段长兜底：丢掉空段；任何一段真实时长超过 seg*1.5 → **就地按帧再切一次**。

    内存安全这条不能只靠"切点算对了"。任何让 ffmpeg 切出超长段的情况（探测报少、切点算法出 bug、ffmpeg 版本差异）都会
    直接把容器打死，而且 2329 条测试里**没有一条验证过切出来的段到底多长**。所以这里按**文件大小**（精确、不依赖任何探
    测）复核一遍，超了就地再切——即使上游全错，段长仍然有硬顶。
    """
    out: list[str] = []
    cap = seg_sec * 1.5
    for p0 in paths:
        n = _wav_seconds(p0)
        if n < 0.05:                       # 空尾段（切点排过了头会产生一个 0 秒段）
            try:
                os.remove(p0)
            except OSError:
                pass
            continue
        if n <= cap:
            out.append(p0)
            continue
        subs = _split_wav_by_bytes(p0, seg_sec)
        if subs:
            out.extend(subs)
            try:
                os.remove(p0)              # 原超长段已被拆开，别再转一遍
            except OSError:
                pass
        else:
            out.append(p0)                 # 连 wav 都读不动 → 宁可慢/险，也不丢这份资料
    return out


def _probe_duration(src_path: str) -> float:
    """音频时长（秒）。探不出来返回 0——切点算法会因此退回固定间隔，不影响转写。"""
    try:
        proc = _msp().run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", src_path], capture_output=True, timeout=120)
        return float(proc.stdout.decode().strip() or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def _rmtree(d: str) -> None:
    import shutil
    try:
        shutil.rmtree(d, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass


def _transcribe_path_blocking(src_path: str, purpose: str = "chat") -> str:
    """分段转写：切段 → 逐段转 → 拼接。内存只取决于段长，与总时长无关。

    切段本身失败（ffmpeg 太老/超时/缺 segment muxer）→ 回退整段路径，
    绝不因为切段失败就让这份资料转写不了。
    """
    seg = segment_seconds()
    if seg > 0:
        d, parts = "", []
        try:
            d, parts = _ffmpeg_segment(src_path, seg)
        except Exception:  # noqa: BLE001 目录已由 _ffmpeg_segment 自己收掉
            d, parts = "", []
        try:
            if parts:
                texts = []
                for p in parts:
                    try:
                        texts.append(transcribe_segment(p, purpose))
                    finally:
                        try:
                            os.remove(p)      # 每段转完立刻删：磁盘也不会翻倍占用
                        except OSError:
                            pass
                # 原来是 `"".join(...)`——两侧都 strip 过，接缝处一个空格都没有，实测把上一段末词和下一段首词粘成不存在的词（`lazy
                # dogThe quick`），甚至把 6 和 16 粘成 616。用换行分隔：段落边界本来就该断开，切片嵌入也按段落走，检索反而更准。
                return "\n".join(t for t in texts if t).strip()
        finally:
            if d:
                _rmtree(d)
        # 切不出段 → 回退整段，功能不因此失效
    wav_path = _ffmpeg_to_wav16k_path(src_path)
    try:
        return transcribe_segment(wav_path, purpose)
    finally:
        try:
            os.remove(wav_path)
        except OSError:
            pass


async def transcribe_audio_path(src_path: str, purpose: str = "background") -> str:
    """异步入口（路径版）：内存占用与文件大小无关（分段转写，峰值只取决于段长）。
    路径版都是知识库/简历这类后台录音 → 默认 background（准确率优先）。"""
    if not src_path or not os.path.exists(src_path):
        return ""
    return await asyncio.to_thread(_transcribe_path_blocking, src_path, purpose)


def _transcribe_blocking(raw: bytes, suffix: str, purpose: str = "chat") -> str:
    """阻塞版：字节先落盘 → 走**同一条**路径版链路（分段转写）→ 拼成整段文字。

    走同一条链路是为了让"内存与时长解耦"这条纪律对**所有**入口都成立——飞书语音、
    视频抽音轨（video_ingest 的 bytes 分支）都在这里，不能只有 Dashboard 上传那条修了。
    """
    src_fd, src_path = tempfile.mkstemp(suffix=suffix or ".bin", prefix="asr_src_")
    try:
        with os.fdopen(src_fd, "wb") as fh:
            fh.write(raw)
        return _transcribe_path_blocking(src_path, purpose)
    finally:
        try:
            os.remove(src_path)
        except OSError:
            pass


async def transcribe_audio_bytes(raw: bytes, suffix: str = ".ogg", purpose: str = "chat") -> str:
    """异步入口：把音频字节转写成文字。阻塞活丢线程池。失败抛异常由上层兜底。
    字节版多是聊天语音/视频消息 → 默认 chat（低延迟）。"""
    if not raw:
        return ""
    return await asyncio.to_thread(_transcribe_blocking, raw, suffix, purpose)
