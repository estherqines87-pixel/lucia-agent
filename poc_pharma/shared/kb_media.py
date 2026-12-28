"""音视频入知识库(多模态建库)——视频/音频 → 文字 → 走 ingest_document 统一咽喉。

仅 main 摄取层调用(faster-whisper / ffmpeg 只在 main 镜像,懒加载)。转写是分钟级重活:
上传端点即收即回「后台转写中」,真正转写在后台任务串行跑(信号量默认 1,防 CPU 挤兑把
飞书 bot 拖死),完成/失败结果落 Redis 回执(kb:media:results:{scope},7 天),前端轮询
报喜/报忧——绝不静默丢。价格红线正交:产出的纯文本走 knowledge_base.ingest_document,
注入防护/密级/幂等/切片嵌入全部继承,本模块不碰任何价格与合规逻辑。

诚实边界:①CPU 转写慢(base 模型约 0.2~0.5×实时),长视频要几十分钟——回执如实说;
②画面默认只做本地 OCR；调用方可传 `frame_reader`（多模态批）把关键帧交给看图识别读出画面文字与展示内容（知识库=本机多
模态模型优先·云端须老板开且非机密；简历=AI 看图），读不出再回落本地 OCR;无字幕无屏字的画面段落=只有语音
③原件不留存(视频太大,库里只留转写文本),回执里写明。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from typing import Any

# ── 格式白名单 ──
# 格式表统一在 media_reader（含微信 silk、相机 MTS/M2TS/MXF/insv 等）
from poc_pharma.shared.media_reader import AUDIO_EXTS as MEDIA_AUDIO_EXTS  # noqa: E402
from poc_pharma.shared.media_reader import UNDECODABLE_VIDEO  # noqa: E402
from poc_pharma.shared.media_reader import VIDEO_EXTS as MEDIA_VIDEO_EXTS  # noqa: E402

MEDIA_EXTS = MEDIA_AUDIO_EXTS + MEDIA_VIDEO_EXTS + tuple(UNDECODABLE_VIDEO)
_SILK_EXTS = (".silk", ".slk")

_SEM: asyncio.Semaphore | None = None
_TASKS: set = set()          # 强引用后台任务,防 GC 掐掉(同 dashboard_api._SEED_TASKS 模式)


def media_kind(name: str) -> str:
    """"audio" / "video" / ""(非媒体)。"""
    low = (name or "").lower()
    if low.endswith(MEDIA_AUDIO_EXTS):
        return "audio"
    if low.endswith(MEDIA_VIDEO_EXTS) or low.endswith(tuple(UNDECODABLE_VIDEO)):
        return "video"
    return ""


def silk_to_wav(path: str) -> str:
    """微信语音 silk（.silk 带 0x02 头 / .slk）→ 16k 单声道 wav 临时文件；不是 silk → ""。"""
    import tempfile
    import wave
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return ""
    if data[:1] == b"\x02" and data[1:10] == b"#!SILK_V3":
        data = data[1:]
    if not data.startswith(b"#!SILK"):
        return ""
    try:
        # S-A-02：silk 解码搬进媒体解码助手（独立进程·seccomp 笼子），主进程不再加载 silk-python；助手不可用 / 解不了 → 与原来
        # 解码失败同款：如实记一行、返回 ""（这条语音不转写，不影响别的）
        from poc_pharma.media_worker import client as mw
        raw = mw.silk_decode(data, sample_rate=24000)
    except Exception as exc:  # noqa: BLE001
        print(f"[kb-media] silk 解码失败: {type(exc).__name__}")
        return ""
    fd, wav = tempfile.mkstemp(suffix=".wav", prefix="asr_silk_", dir=_spill_dir())
    os.close(fd)
    with wave.open(wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(raw)
    return wav


def is_media(name: str) -> bool:
    return bool(media_kind(name))


def max_bytes() -> int:
    """单个音视频文件体积上限。默认 5GB；`KB_MEDIA_MAX_MB=0` = 由可用空间说了算。

    **诚实口径（纠正）**：能放开的前提是暂存目录落在**真磁盘**上。若暂存目录是内存盘（没配 `KB_MEDIA_SPILL_DIR` 的老部
    署，/tmp 是 tmpfs），写进去的字节直接吃容器内存 → 这里自动收紧到一个内存扛得住的小额度（默认 512MB），**绝不假装"
    多大都能传"然后把容器 OOM 打死**。
    """
    mb = int(os.getenv("KB_MEDIA_MAX_MB", "5120"))
    cap = (mb * 1024 * 1024) if mb > 0 else (1 << 62)
    if spill_is_ram_disk():
        ram_cap = int(os.getenv("KB_MEDIA_RAMDISK_MAX_MB", "512")) * 1024 * 1024
        return min(cap, ram_cap)
    return cap


def max_minutes() -> int:
    """时长上限。**默认不限**(多大的都能传)；`KB_MEDIA_MAX_MINUTES=90` 之类可自行设回。

    诚实边界：CPU 转写约 0.2~0.5×实时，3 小时的视频可能要跑 1~2 小时。回执里如实说，
    并且**排队与进度都能看见**——不因为慢就拒收。"""
    m = int(os.getenv("KB_MEDIA_MAX_MINUTES", "0"))
    return m if m > 0 else 10 ** 9


def _sem() -> asyncio.Semaphore:
    global _SEM
    if _SEM is None:
        _SEM = asyncio.Semaphore(int(os.getenv("KB_MEDIA_CONCURRENCY", "1")))
    return _SEM


def _fmt_dur(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}分{s % 60:02d}秒" if s >= 60 else f"{s}秒"


def _eta_minutes(seconds: float) -> int:
    """转写耗时预估。**按实际用上的设备算**——有 GPU 快 5~10 倍，不能一律按 CPU 报吓人数字。

    还没加载过模型时按 CPU 报（保守：宁可说慢了让老板惊喜，不要说快了让他等到怀疑人生）。
    """
    rate = 0.35                                   # CPU：约 0.35× 实时
    try:
        from poc_pharma.shared import asr
        if asr.active_device() == "cuda":
            rate = 0.05                           # GPU：约 0.05× 实时
    except Exception:  # noqa: BLE001
        pass
    return max(1, int(seconds / 60 * rate))


async def media_to_text(filename: str, raw: bytes, *, frame_reader: Any = None,
                        purpose: str = "background") -> tuple[str, list[str]]:
    """音/视频字节 → 结构化纯文本。**字节先落盘，再走与路径版同一条链路。**

    这条 bytes 版是七轮都没碰过的兄弟入口——红线多模态录入、经验录入、音视频简历三个端点走的都是它，而它把整份文件揣在
    内存里、还要再写两次临时文件。实测（900m 存量客户形态）：511MB 素材勉强过，**818MB 直接退出码 137 被 OOM 杀**，而
    红线那个端点连体积上限都没查、请求体上限却放到 6GB。第 5 轮起做的「分段转写=内存与时长解耦」全落在路径版上，这边一
    点都没享受到。

    所以这里不再自己实现一遍：**落盘 → 转交 `media_to_text_path`**。分段转写、内存自适应、
    降档提示、静音切点、段长硬顶，四条链路从此共用同一份实现，不会再出现「修了一半」。
    """
    kind = media_kind(filename)
    if not kind or not raw:
        return "", ["不是支持的音视频格式" if not kind else "空文件"]
    path = ""
    try:
        path = await asyncio.to_thread(_spill, raw)
    except Exception as e:  # noqa: BLE001 落盘失败（磁盘满？）→ 如实说，绝不静默
        print(f"[kb-media] 暂存失败: {type(e).__name__}")
        return "", ["暂存失败，请稍后重试"]
    try:
        if frame_reader is not None:
            return await media_to_text_path(filename, path, frame_reader=frame_reader, purpose=purpose)
        return await media_to_text_path(filename, path, purpose=purpose)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


async def media_to_text_path(filename: str, path: str, *, frame_reader: Any = None,
                             purpose: str = "background") -> tuple[str, list[str]]:
    """同 media_to_text，但**吃磁盘上的文件**——内存占用与文件大小无关（视频多大都能传）。

    `frame_reader`：async (frames) -> str，看图读关键帧；返回空串/抛错 → 回落本地 OCR。"""
    notes: list[str] = []
    kind = media_kind(filename)
    if not kind or not path or not os.path.exists(path):
        return "", ["不是支持的音视频格式" if not kind else "文件不存在"]


    low = (filename or "").lower()
    for _ext, _hint in UNDECODABLE_VIDEO.items():
        if low.endswith(_ext):
            return "", [_hint]
    silk_wav = ""
    if low.endswith(_SILK_EXTS):
        silk_wav = await asyncio.to_thread(silk_to_wav, path)
        if not silk_wav:
            return "", ["这段微信语音解不开，可能已损坏——请在微信里转文字后再传"]
        path = silk_wav
    try:
        return await _media_to_text_inner(filename, path, frame_reader, purpose, notes, kind)
    finally:
        if silk_wav:
            try:
                os.remove(silk_wav)
            except OSError:
                pass


async def _media_to_text_inner(filename: str, path: str, frame_reader: Any, purpose: str,
                               notes: list[str], kind: str) -> tuple[str, list[str]]:
    from poc_pharma.shared import video_ingest

    dur = await asyncio.to_thread(video_ingest._probe_duration, path)
    cap_min = max_minutes()
    if dur > cap_min * 60:
        return "", [f"时长 {_fmt_dur(dur)} 超过 {cap_min} 分钟上限,请剪辑后分段上传"]
    if dur > 3600:
        notes.append(f"时长 {_fmt_dur(dur)}，转写预计需要 {_eta_minutes(dur)} 分钟左右，可以先去忙别的")

    transcript, frame_texts = "", []
    seen = ""
    if kind == "audio":
        try:
            from poc_pharma.shared import asr
            transcript = await asr.transcribe_audio_path(path, purpose=purpose)
        except Exception as e:  # noqa: BLE001
            print(f"[kb-media] 语音转写失败: {type(e).__name__}")
            notes.append("语音转写失败——音频可能损坏或格式不支持")
    else:
        frames: list[bytes] = []
        try:
            frames, transcript, vnotes = await video_ingest.extract_video_path(
                path, max_frames=int(os.getenv("KB_MEDIA_MAX_FRAMES", "24")), purpose=purpose)
            notes.extend(vnotes or [])
        except Exception as e:  # noqa: BLE001
            print(f"[kb-media] 画面解析失败: {type(e).__name__}")
            notes.append("画面解析失败，已只转写音轨")
            try:
                from poc_pharma.shared import asr
                transcript = await asr.transcribe_audio_path(path, purpose=purpose)
            except Exception as e2:  # noqa: BLE001
                print(f"[kb-media] 音轨转写失败: {type(e2).__name__}")
                notes.append("音轨转写也失败——文件可能损坏，请转存后重试")
        if frames and frame_reader is not None:
            try:
                seen = str(await frame_reader(frames) or "").strip()
            except Exception as e:  # noqa: BLE001 看图失败 → 回落本地 OCR
                print(f"[kb-media] 关键帧看图失败: {type(e).__name__}")
                seen = ""
            if seen:
                frame_texts.append(seen)
        if frames and not seen:
            try:
                from poc_pharma.shared.ocr import ocr_image_bytes
                for i, fb in enumerate(frames, 1):
                    txt = (await asyncio.to_thread(ocr_image_bytes, fb) or "").strip()
                    if txt:
                        frame_texts.append(f"[场景{i}] {txt}")
            except Exception as e:  # noqa: BLE001
                print(f"[kb-media] 画面文字识别失败: {type(e).__name__}")
                notes.append("画面文字识别失败")

    transcript = (transcript or "").strip()
    if not transcript and not frame_texts:
        notes.append("没有可识别的语音或画面文字(纯音乐/无字幕画面无法入库)")
        return "", notes
    # 内存紧时转写模型会自动降档——这件事必须跟着回执走到老板眼前，否则他拿到低精度稿子却以为一切正常。只有**真转出了语音**
    # 才贴这句——原来放在上面，一个没有语音、只靠画面文字入库的视频也会被说成"用轻量语音模型转的"，与事实不符。
    if transcript:
        try:
            from poc_pharma.shared import asr as _asr
            _dn = _asr.degraded_note()
            if _dn:
                notes.append(_dn)
        except Exception:  # noqa: BLE001
            pass
    parts = [f"【音视频转写资料】{filename}" + (f"(时长 {_fmt_dur(dur)})" if dur else "")]
    parts.append("== 语音内容 ==")
    parts.append(transcript or "(无语音或未识别到语音)")
    if frame_texts:
        parts.append("== 画面内容(看图识别) ==" if seen else "== 画面文字(按场景) ==")
        parts.extend(frame_texts)
    return "\n".join(parts), notes


# ── 结果回执(Redis·前端轮询报喜/报忧) ──

def _rkey(scope: str) -> str:
    return f"kb:media:results:{scope}"


async def record_result(scope: str, name: str, ok: bool, note: str, chunks: int = 0) -> None:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        key = _rkey(scope)
        await r.lpush(key, json.dumps(
            {"name": name, "ok": ok, "note": note, "chunks": chunks, "ts": int(time.time())},
            ensure_ascii=False))
        await r.ltrim(key, 0, 49)
        await r.expire(key, 7 * 86400)
    except Exception:  # noqa: BLE001 回执尽力而为,绝不反噬转写主链路
        pass
    # 文件级零遗漏台账同步收尾:上传时这一份记的是 queued=拦着上线闸,转写完/失败必须翻成 ok/failed,否则"后台转写中"会永远把
    # 老板挡在上线外面。
    try:
        from poc_pharma.shared import kb_intake_status
        await kb_intake_status.mark(name, "ok" if ok else "failed",
                                    scope=scope, note=note, chunks=chunks)
    except Exception:  # noqa: BLE001
        pass


async def recent_results(scope: str, limit: int = 20) -> list[dict]:
    try:
        await sweep_orphans()   # 前端轮询即触发孤儿清点:重启后用户立刻看到诚实失败而非永远"转写中"
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        rows = await r.lrange(_rkey(scope), 0, max(0, limit - 1))
        out = []
        for row in rows or []:
            try:
                out.append(json.loads(row))
            except Exception:  # noqa: BLE001
                continue
        return out
    except Exception:  # noqa: BLE001
        return []


# ── 后台转写任务 ──
#
# 内存纪律(正向审计 根治):排队任务绝不在闭包里压整段 raw bytes(2×150MB 排队即 300MB堆内存,900m 容器极易 OOM-kill)。任务
# 一起跑先把 raw 落盘临时文件并释放引用,拿到信号量(串行)才读回内存——任意排队深度下 RAM 峰值 ≈ 1 个文件。
# 回执纪律:入队即在 Redis 记 pending 标记(带进程 boot id);进程被杀重启后,孤儿标记由
# sweep 补一条「服务中断请重传」失败回执——「绝不静默丢」在 OOM 路径上也成立。

_BOOT = f"{os.getpid()}-{int(time.time())}"     # 进程代次:重启后不同→识别孤儿任务
_PENDING_KEY = "kb:media:pending"


def _task_deadline() -> int:
    """单任务硬上限(秒)。whisper 推理本体没有超时,挂死会永久占住串行信号量+回执永不落。

    原来是 `max_minutes()*60*4`，而放开时长上限后 max_minutes 变成 10^9 分钟 →硬超时变成 **7610 年** = 等于没有超时，
    一个挂死任务会永久堵死队列、上线闸① 永久红。改成**绝对值**（默认 6 小时），与时长上限彻底解耦。"""
    return int(os.getenv("KB_MEDIA_TASK_TIMEOUT_SEC", str(6 * 3600)))


def _spill_dir() -> str:
    """大文件暂存目录。**必须是真磁盘**（env `KB_MEDIA_SPILL_DIR`，compose 挂命名卷）。

    内部栈的 `/tmp` 是 tmpfs（内存盘），写进去的字节 1:1 计入容器 mem_limit（实测：写 300MB → memory.current 涨 300MB）。
    此前"流式落盘"落的就是 /tmp = 落进内存，一个几 GB 的视频会把 main 容器 OOM 打死（飞书 bot / 客服 / 后台全断）。没
    配 env 时回退 /tmp，但 `free_bytes()` 会据此拦住大文件——绝不假装能跑。
    """
    import tempfile
    d = os.getenv("KB_MEDIA_SPILL_DIR", "").strip()
    if d and _writable(d):
        return d
    # **不能只认 env**。OTA 更新只换镜像、从不下发 compose（实测auto_update.sh 全程没有一步获取新的 compose）→ 存量客户升级
    # 后拿到新代码却没有`KB_MEDIA_SPILL_DIR`，于是这批修复对他们一个字都不生效。镜像里 `/var/spool/qk`是**预建 + chown 给运
    # 行用户**的真磁盘目录（Dockerfile），所以直接把它当默认落点：配了卷就落卷、没配就落容器可写层，两种都是真磁盘 → 修复随
    # 镜像走，零客户操作。
    for cand in ("/var/spool/qk",):
        if _writable(cand):
            return cand
    # 配了目录不代表**写得进去**。新挂的命名卷若是 root 属主而容器以 uid 10001 跑，每次音视频上传都会 PermissionError → 整
    # 个上传端点 500、同批文档一份都进不了库、文件台账零行（直接违反「一份都不许静默消失」）。所以这里必须**真试一把能不能
    # 写**，写不进就退回临时目录——退回后 `spill_is_ram_disk()` 会判出是内存盘并自动收紧上限，功能降级但**绝不 500、绝不丢文
    # 件**。
    fb = os.path.join(tempfile.gettempdir(), "kb_media_queue")
    try:
        os.makedirs(fb, exist_ok=True)
    except Exception:  # noqa: BLE001
        pass
    return fb


_WRITABLE_CACHE: dict[str, tuple[float, bool]] = {}
_WRITABLE_TTL = 60.0        # 秒：属主/挂载不会一分钟变一次，但改完属主一分钟内会自动认到


def _writable(d: str) -> bool:
    """目录存在且**真的能写**（不看权限位，直接建个探针文件再删——绑定挂载/只读卷都能测出来）。

    原来每次调用都真写一次盘（一次上传要触发三四次 + 后台每 60 秒一次），而且探针文件 `.w_*` 不在 sweep 的前缀白名单里、
    `os.remove` 失败还会让"其实写成功了"误判成不可写。改成**按目录缓存 60 秒**，并且删不掉探针不影响判定（写成功就是可
    写）。
    """
    now = time.time()
    hit = _WRITABLE_CACHE.get(d)
    if hit and now - hit[0] < _WRITABLE_TTL:
        return hit[1]
    ok = False
    try:
        os.makedirs(d, exist_ok=True)
        import tempfile as _t
        fd, p = _t.mkstemp(prefix="kbm_w_", dir=d)   # 前缀进 sweep 白名单，残留也会被回收
        os.close(fd)
        ok = True                                    # 建出来就是可写；删不掉不改变结论
        try:
            os.remove(p)
        except OSError:
            pass
    except Exception:  # noqa: BLE001
        ok = False
    _WRITABLE_CACHE[d] = (now, ok)
    return ok


def install_tempdir() -> str:
    """把进程的**默认临时目录**钉到真磁盘上（启动时调一次）。返回实际用上的目录。

    上传框架在**我们的端点第一行代码跑起来之前**就已经把整个请求体落盘了—— multipart 解析用
    `SpooledTemporaryFile(max_size=1MB)`，超过 1MB 就 rollover 到`tempfile.gettempdir()`。所以 `max_bytes()` 那个"内存
    盘就自动收紧到 512MB"是马后炮：真要落进内存盘，容器在收到 512MB 之前就被 OOM 杀了。唯一有效的做法是**开机就把
    gettempdir() 指到真磁盘**。compose 的 TMPDIR 只对配了的部署生效（OTA 送不到存量客户），这里用代码兜底：解析出真磁
    盘暂存目录就设过去。
    """
    import tempfile
    d = _spill_dir()
    try:
        if _writable(d) and not spill_is_ram_disk():
            tempfile.tempdir = d      # 影响 gettempdir()/mkstemp 的默认值（含框架的 multipart 缓冲）
    except Exception:  # noqa: BLE001 设不上不影响主链路（max_bytes 仍会按内存盘收紧）
        pass
    return tempfile.gettempdir()


def spill_health() -> dict[str, object]:
    """暂存盘体检（给运维/上线自检看）：目录、能不能写、是不是内存盘、剩多少。"""
    d = _spill_dir()
    return {"dir": d, "writable": _writable(d), "ram_disk": spill_is_ram_disk(),
            "free_gb": free_bytes() // (1 << 30),
            "configured": os.getenv("KB_MEDIA_SPILL_DIR", "")}


def spill_is_ram_disk() -> bool:
    """暂存目录是不是内存盘（tmpfs/ramfs）。是 → 可用空间即内存，必须严格限额。"""
    try:
        with open("/proc/mounts", encoding="utf-8") as fh:
            mounts = [ln.split() for ln in fh if len(ln.split()) >= 3]
        d = os.path.realpath(_spill_dir())
        best, fstype = "", ""
        for m in mounts:
            mp = m[1]
            if (d == mp or d.startswith(mp.rstrip("/") + "/")) and len(mp) > len(best):
                best, fstype = mp, m[2]
        return fstype in ("tmpfs", "ramfs")
    except Exception:  # noqa: BLE001 判不出来 → 当成内存盘（保守，宁可少收也不 OOM）
        return True


def free_bytes() -> int:
    """暂存目录还剩多少可用空间。取不到 → 0（保守拒收，绝不假装能跑）。"""
    try:
        st = os.statvfs(_spill_dir())
        return int(st.f_bavail) * int(st.f_frsize)
    except Exception:  # noqa: BLE001
        return 0


_INFLIGHT: set[str] = set()      # 本进程正在处理/排队的暂存路径（Redis 标记失败时的兜底）


async def pending_paths() -> set[str] | None:
    """还挂在队列里（含正在转写）的暂存文件路径。清扫必须绕开它们。

    这里原来把**任何读取失败都吞成空集**，与「队列本来就是空的」完全无法区分；而调用方另做一次 `ping()` 判活——只要「这
    条命令失败、下一条重连成功」（半途断链 / 服务端语义错 / 加载中回 -LOADING 而 PING 正常），就会拿着空名单去盲删，正
    好删掉这次修复要保护的那批（排队超过回收线的）文件。真 Redis 端到端实测复现过。这正是上一轮 RED② 那个「两种相反语
    义共用一个返回值」的错误，原样搬到了这里。改：**读不出就返回 None**（不知道），由**这一次**交互直接决定清不清，不
    再靠另一次 ping。
    """
    out: set[str] = set(_INFLIGHT)     # 入队瞬间 Redis 抖了一下也不会漏保护（标记是尽力而为的）
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        for val in (await r.hgetall(_PENDING_KEY) or {}).values():
            try:
                p0 = (json.loads(val) or {}).get("path") or ""
            except Exception:  # noqa: BLE001
                continue
            if p0:
                out.add(os.path.realpath(p0))
        # 资料精读队列（kb_vision）的暂存原件与旁路文字也落在同一目录（同一前缀），一并保护
        for val in (await r.hgetall("kb:vision:pending") or {}).values():
            try:
                m0 = json.loads(val) or {}
            except Exception:  # noqa: BLE001
                continue
            for p0 in (m0.get("path"), m0.get("lt_path")):
                if p0:
                    out.add(os.path.realpath(str(p0)))
    except Exception:  # noqa: BLE001 读不到 = **不知道**，绝不当成"队列是空的"
        return None
    return out


async def sweep_spill_safe(max_age_sec: int = 0) -> int:
    """带保护名单的清扫：先问清楚哪些文件还在队列里，再动手。

    `sweep_orphans` 那半已经改成「排队的永不判死」，但 `sweep_spill`还是纯按年龄删文件，跟队列深度毫无关系——串行队列 +
    一次可传 100 份，排在后面的等超过 24 小时就被自己删掉，轮到它时只拿到「文件不存在」。**被接收的文件又没了。**真正
    的约束不是"单任务超时"，是"队列深度 × 单任务时长"，那是没有上界的；所以唯一可靠的判据是：**没有任何 pending 标记指
    向它**。
    """
    keep = await pending_paths()
    if keep is None:
        return 0                     # 问不出保护名单 → 这一轮不清，绝不误删老板排队中的文件
    return await asyncio.to_thread(sweep_spill, max_age_sec, keep)


def sweep_spill(max_age_sec: int = 0, keep: set[str] | None = None) -> int:
    """清掉暂存目录里的孤儿文件（上传中断/进程被杀留下的）。返回清掉几个。

    没有这个的话，2 倍磁盘占用会随着每次失败上传永久累积。
    """
    # 回收线**必须明显长于单任务硬超时**，否则串行队列里排队超时的文件会被自己扫掉，老板上传成功的视频最后报「文件不存在」。
    # 默认取 单任务超时 × 3 且不低于 24 小时。
    if max_age_sec <= 0:
        max_age_sec = max(_task_deadline() * 3, 24 * 3600)
    n = 0
    now = time.time()
    d = _spill_dir()
    # 白名单原来只认 kbm_*，而转写链路还会在同一个目录下留`asr_seg_*`(整个目录，一次 262MB) / `asr_src_` / `asr_wav_` /
    # `vid_*`——一个都扫不到。以前这些落 tmpfs、重启自动清零；改成钉到**持久卷**之后就是永久累积。另：旧版暂存落在
    # `<spill>/kb_media_queue/` 子目录，升级后没人管，一并扫。
    for root in (d, os.path.join(d, "kb_media_queue")):
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for fn in entries:
            if not fn.startswith(("kbm_q_", "kbm_up_", "kbm_w_", "kbm_",
                                  "asr_seg_", "asr_src_", "asr_wav_", "vid_")):
                continue
            fp = os.path.join(root, fn)
            try:
                if keep and os.path.realpath(fp) in keep:
                    continue          # 还挂在队列里 → 绝不删（哪怕它已经等了三天）
                if now - os.path.getmtime(fp) <= max_age_sec:
                    continue
                if os.path.isdir(fp):
                    import shutil
                    shutil.rmtree(fp, ignore_errors=True)
                else:
                    os.remove(fp)
                n += 1
            except OSError:
                continue
    return n


def _spill(raw: bytes) -> str:
    """字节落盘。**写失败要把已经建出来的空文件收掉**——磁盘满的时候正是最不该再留垃圾的时刻，而每次重试都会再留一个。"""
    import tempfile
    fd, path = tempfile.mkstemp(prefix="kbm_q_", dir=_spill_dir())
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    return path


async def _mark_pending(scope: str, name: str, path: str, *, retries: int = 0,
                        uploaded_by: str = "", spec: dict | None = None) -> None:
    if path:
        _INFLIGHT.add(os.path.realpath(path))   # Redis 写失败也不会让这份文件失去保护
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        # retries/by/spec：运维自愈重排要用（换代孤儿重跑一次·只一次——OOM 型大文件不能无限重排）
        meta: dict = {"boot": _BOOT, "ts": int(time.time()), "path": path}
        if retries:
            meta["retries"] = int(retries)
        if uploaded_by:
            meta["by"] = uploaded_by
        if spec:
            meta["spec"] = spec
        await r.hset(_PENDING_KEY, f"{scope}|{name}", json.dumps(meta, ensure_ascii=False))
    except Exception:  # noqa: BLE001 标记尽力而为,绝不反噬主链路
        pass


async def _mark_started(scope: str, name: str) -> None:
    """标记这份**真的开始转写了**（拿到串行信号量的那一刻）。

    孤儿清点判"跑太久"只能从这个时刻算——从入队时刻算的话，排在队尾的文件光排队就会被判死并删掉。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        k = f"{scope}|{name}"
        cur = await r.hget(_PENDING_KEY, k)
        try:
            meta = json.loads(cur) if cur else {}
        except Exception:  # noqa: BLE001
            meta = {}
        if not meta:
            return                    # 标记已被清掉（例如老板点了忽略）→ 不要凭空造一条
        meta["start"] = int(time.time())
        await r.hset(_PENDING_KEY, k, json.dumps(meta))
    except Exception:  # noqa: BLE001 标记尽力而为,绝不反噬主链路
        pass


async def _unmark_pending(scope: str, name: str, path: str = "") -> None:
    if path:
        _INFLIGHT.discard(os.path.realpath(path))
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.hdel(_PENDING_KEY, f"{scope}|{name}")
    except Exception:  # noqa: BLE001
        pass


def _is_spill_file(p: str) -> bool:
    """这个路径是不是我们自己的暂存文件（可以安全删）。

    原判据是 `basename(dirname(p)) == "kb_media_queue"`——配了`KB_MEDIA_SPILL_DIR=/var/spool/qk` 之后目录名是 `qk`，**
    永不匹配 = 死代码**，几 GB 的孤儿视频要等 24 小时的 sweep_spill 才清。改成认我们自己的文件名前缀（`_spill()` 与上
    传端点用的就是这两个），并且必须落在当前暂存目录里。
    """
    if not p:
        return False
    base = os.path.basename(p)
    if not base.startswith(("kbm_q_", "kbm_up_")):
        return False
    try:
        return os.path.realpath(os.path.dirname(p)) == os.path.realpath(_spill_dir())
    except Exception:  # noqa: BLE001
        return False


async def sweep_orphans() -> int:
    """清点遗留的 pending 任务→补失败回执+清 spill 文件。返回清理数。

    两类孤儿（第5轮补齐第二类）：
    1. **上一代进程**留下的（OOM/重启/OTA 升级）——boot id 不同；
    2. **本代进程里已经死掉但没落回执的**——`CancelledError` 不是 `Exception` 的子类，
       优雅停机（`rebuild_agents.sh` / `docker restart` / OTA 每次都走）会取消后台任务，
       原来的 `except Exception` 一概接不住 → 台账那行永远停在 queued、上线闸① 永久红。
       判据：**开跑之后**活得比单任务硬超时还久——真在跑的任务受 `_task_deadline()` 约束。

    （第6轮·上一轮这条判据自己引入的）：原来用的是 `ts`=**入队时刻**（`_mark_pending` 在拿信号量之前就写了），而队列是
    串行的、单任务硬超时 6 小时。于是一批长视频排队时，排在后面的**一秒都还没开始跑**就被判「转写超过预期时长仍未完成」，
    pending 标记被删、**暂存文件被 os.remove 掉**——老板上传成功的视频被系统自己删了，等真轮到它时只拿到「文件不存在」。
    这正是同文件 `sweep_spill` 早就写明的纪律（回收线必须明显长于单任务硬超时）被自己违反。三处一起改：
      ① 只从 `start`（拿到信号量的时刻）算，没开跑的任务**永不判超时**；
      ② 窗口抬到与 `sweep_spill` 同一条安全线 `max(deadline*3, 24h)`；
      ③ 「本代超时」这一支**绝不删暂存文件**（万一判错了，文件还在、还能重来）。

    在 spawn / recent_results / 资料列表 / main 的 60s 循环里都会触发（不再只靠懒触发：
    老板重启后如果不再传新的音视频，孤儿就永远没人清点）。"""
    n = 0
    dead_after = max(_task_deadline() * 3, 24 * 3600)
    now = int(time.time())
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        rows = await r.hgetall(_PENDING_KEY)
        for field, val in (rows or {}).items():
            fkey = field.decode() if isinstance(field, bytes) else str(field)
            try:
                meta = json.loads(val)
            except Exception:  # noqa: BLE001
                meta = {}
            same_boot = meta.get("boot") == _BOOT
            started = int(meta.get("start") or 0)
            # **只有已经开跑的**任务才谈得上"跑太久"。还在排队的一律不动——串行队列里
            # 排几个小时是正常的，把它判死就等于删掉老板上传成功的文件。
            overdue = bool(started) and (now - started) > dead_after
            if same_boot and not (overdue or meta.get("dead")):
                continue          # 本代进程还在正常跑/还在排队的任务,不动
            scope, _, name = fkey.partition("|")
            # 回执按**成因**说实话：换代=服务重启/被中断；本代但早该结束=跑太久判失败。
            same_boot_overdue = same_boot and overdue
            # 运维自愈：被重启/取消打断的那份，暂存文件还在、还没重排过 → **先重跑一次**，不让老板重传。放在这里（而不是只放在 10
            # 分钟一趟的自愈端点）是因为本函数在 60s 循环、资料列表页、新上传三处都会被触发——哪个先到都应该做同一件对的事，否则页面
            # 一刷新就先把它判死、删掉文件，自愈端点永远轮不到（竞争）。跑太久判死的不重排（可能就是它把机器拖垮）。
            if not same_boot_overdue and await _requeue_orphan(r, fkey, scope, name, meta):
                n += 1
                continue
            await record_result(
                scope, name, False,
                "转写超过预期时长仍未完成，已判失败，请剪辑后分段重传"
                if same_boot_overdue
                else "转写被服务重启中断(可能因文件过大),请重新上传")
            await r.hdel(_PENDING_KEY, fkey)
            p = meta.get("path") or ""
            if p:
                _INFLIGHT.discard(os.path.realpath(p))   # 已落终态 → 本进程的保护也撤掉
            # 换代孤儿的文件确实没人要了，删；**本代判超时的绝不删**——判据万一错了，
            # 文件还在就还有救，删了就是"被接收的文件没了"（铁律① 最不能碰的那一侧）。
            if p and not same_boot_overdue and _is_spill_file(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
            n += 1
    except Exception:  # noqa: BLE001
        pass
    return n


_REQUEUE_MAX = int(os.getenv("KB_REQUEUE_MAX", "1"))
REQUEUED_TOTAL = 0          # 本进程累计重排份数（自愈端点据此汇报本趟做了什么）


async def _requeue_orphan(r: Any, fkey: str, scope: str, name: str, meta: dict) -> bool:
    """换代孤儿/被取消的任务：文件还在且重排次数没到上限 → 原子认领后重新丢进后台队列。

    认领用 SET NX（60s 循环、页面、自愈端点可能同时清点，同一份只能重排一次）。
    重排后的任务用**本代** boot 重写标记，并带上 retries——再被打断就不再重排、走诚实失败。"""
    p = str(meta.get("path") or "")
    retries = int(meta.get("retries") or 0)
    if not p or retries >= _REQUEUE_MAX or not _is_spill_file(p) or not os.path.exists(p):
        return False
    try:
        if not await r.set(f"kb:media:requeue:{fkey}", _BOOT, nx=True, ex=3600):
            return False
    except Exception:  # noqa: BLE001 认领不到=不重排（宁可诚实失败也不双跑）
        return False
    spec = meta.get("spec") if isinstance(meta.get("spec"), dict) else None
    fr = None
    fr_spec = (spec or {}).get("fr")
    # 重排也按上传时选的密级入库（标记里的 sens；老标记没有时，画面识别那份「机密」也算数）
    sens = spec_sensitivity(spec)
    if isinstance(fr_spec, dict):
        try:
            from poc_pharma.shared import kb_vision as _kv
            _fe, _fc = fr_spec.get("eid"), bool(fr_spec.get("conf"))

            async def fr(frames: list[bytes], _e: Any = _fe, _c: bool = _fc) -> str:
                return await _kv.frame_reader(frames, eid=_e, confidential=_c)
        except Exception:  # noqa: BLE001 画面识别重建不了 → 回落本机认字，不影响重排
            fr = None
    global REQUEUED_TOTAL
    REQUEUED_TOTAL += 1
    _INFLIGHT.add(os.path.realpath(p))
    loop = asyncio.get_running_loop()
    _e = (spec or {}).get("eid")
    # 清点孤儿的可能是 A 企业的上传 / 资料页请求——任务若继承它的计费上下文，B 企业那份的云端看关键帧与取代链判定的模型调用
    # 会记到 A 名下（企业级开关也按 A 的看）。现在任务在一份新上下文里跑：按这份资料自己的企业重新钉（标记里的 eid，没有再
    # 取库名末尾的企业号），认不出企业 → 清空成系统口径（单租户按本实例企业·托管下不扣任何一家）；都标成后台调用（「成本与
    # 用量」里算后台）。
    t = loop.create_task(transcribe_and_ingest(
        scope, name, path=p, uploaded_by=str(meta.get("by") or ""), frame_reader=fr,
        retries=retries + 1, requeue_spec=spec, eid=int(_e) if isinstance(_e, int) and _e > 0 else None,
        sensitivity=sens), context=_orphan_context(_orphan_eid(spec, scope)))
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    try:
        from poc_pharma.shared import selfheal
        await selfheal.note("kb_media_requeue", f"音视频「{name}」转写被服务重启打断，已自动重新排队转写")
    except Exception:  # noqa: BLE001
        pass
    return True


def _orphan_eid(spec: dict | None, scope: str) -> int:
    """孤儿那份资料属于哪家企业：标记里的 eid 优先（上传时记下的），没有再取库名末尾的 `:{企业号}`（多租户库名形状）；
    都没有 → 0（认不出）。"""
    try:
        e = (spec or {}).get("eid")
        if isinstance(e, int) and not isinstance(e, bool) and e > 0:
            return e
    except Exception:  # noqa: BLE001
        pass
    tail = str(scope or "").rpartition(":")[2]
    return int(tail) if tail.isdigit() and int(tail) > 0 else 0


def _pin_orphan_billing(eid: int) -> None:
    """在孤儿重排任务自己的上下文里钉计费与开关视角：发起人清空（不是任何人发起的）、会话按这家企业、企业级开关按这家企业、
    标成后台调用。eid=0 → 会话 / 企业视角一并清空（系统口径）。只在 _orphan_context 新建的上下文里调。"""
    from poc_pharma.shared import operator_context, runtime_flags, usage_tracker
    from poc_pharma.shared.kb_tool import current_chat_id
    operator_context.current_operator.set("")
    with contextlib.suppress(Exception):
        operator_context.current_web_uid.set("")
    current_chat_id.set(f"dash:{int(eid)}:sys" if eid else "")
    runtime_flags.set_request_eid(int(eid) if eid else None)
    usage_tracker.mark_background()


def _orphan_context(eid: int) -> Any:
    """孤儿重排任务用的新上下文（不继承清点它的那个请求的发起人 / 企业）。按这家企业钉不上 → 退回系统口径（清空）再钉一次。"""
    import contextvars
    ctx = contextvars.copy_context()
    try:
        ctx.run(_pin_orphan_billing, int(eid or 0))
    except Exception:  # noqa: BLE001
        with contextlib.suppress(Exception):
            ctx.run(_pin_orphan_billing, 0)
    return ctx


async def _flag_dead(scope: str, name: str) -> None:
    """把 pending 标记打成 dead（**不删**），让 sweep_orphans 补一条诚实的失败回执。

    用在任务被取消/被 BaseException 打断的路径上：这时候再 await 一个 record_result 大概率
    也会被立刻取消，所以只做一次尽力而为的标记，真正的收尾交给 sweep（下次触发或下代进程）。
    """
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        k = f"{scope}|{name}"
        cur = await r.hget(_PENDING_KEY, k)
        meta = {}
        try:
            meta = json.loads(cur) if cur else {}
        except Exception:  # noqa: BLE001
            meta = {}
        meta["dead"] = True
        await r.hset(_PENDING_KEY, k, json.dumps(meta))
    except Exception:  # noqa: BLE001
        pass


def _norm_sens(sensitivity: Any) -> str:
    s = str(sensitivity or "").strip().lower()
    return s if s in ("public", "internal", "confidential") else "internal"


def spec_sensitivity(spec: dict | None) -> str:
    """重排标记里的密级：新标记带 `sens`；老标记（修复前写的）没有时，画面识别那份 `fr.conf=True` 也按机密——
    宁可多标机密（AI 检索不到·不送云端），绝不把老板选的机密按内部入库。"""
    sp = spec if isinstance(spec, dict) else {}
    if "sens" in sp:
        return _norm_sens(sp.get("sens"))
    fr = sp.get("fr")
    if isinstance(fr, dict) and fr.get("conf"):
        return "confidential"
    return "internal"


async def transcribe_and_ingest(scope: str, name: str, raw: bytes | None = None, *,
                                uploaded_by: str = "", path: str = "",
                                frame_reader: Any = None, retries: int = 0,
                                requeue_spec: dict | None = None, eid: int | None = None,
                                sensitivity: str = "internal") -> dict:
    """后台任务本体:落盘释放内存 → 排队(串行) → 转写(带硬超时) → 统一咽喉入库 → 回执。

    `path`：上传端点已经**边收边写盘**（大视频不进内存）→ 直接用那个文件，不再复制一遍。`eid`：服务端在我们这里（
    hosted）时，本机识别服务转写 / 看关键帧的用量按企业扣积分（积分不够不转写）；私有化传不传都一样（不收也不拦·不碰库）。
    hosted 时写进重排标记，被重启打断后重排照样按这家计。`sensitivity`：老板上传时选的密级——原来这里不收、入库一律按「
    内部」，选了机密的音视频AI 照样检索得到、段落背景还会把整份转写稿送云端。现在一路透传到入库；不是「内部」时写进重
    排标记（`sens`），被重启打断后重排照样按这个密级入库。选「内部」时重排标记与以前逐字节相同。
    """
    from poc_pharma.shared import compute_billing, hosting
    sensitivity = _norm_sens(sensitivity)
    if sensitivity != "internal":
        requeue_spec = {**(requeue_spec or {}), "sens": sensitivity}
    if eid and hosting.is_hosted():
        requeue_spec = {**(requeue_spec or {}), "eid": int(eid)}
    if not path:
        try:
            path = await asyncio.to_thread(_spill, raw or b"")
        except Exception as e:  # noqa: BLE001 磁盘都写不动(满了?)——如实回执,别占着队列
            print(f"[kb-media] 暂存失败: {type(e).__name__}")
            note = "暂存失败，请稍后重传"
            await record_result(scope, name, False, note)
            return {"ok": False, "note": note}
    raw = b""                      # 释放 bytes 引用:排队期间不压内存
    await _mark_pending(scope, name, path, retries=retries, uploaded_by=uploaded_by, spec=requeue_spec)
    done = False                   # 有没有落下终态回执（ok/failed）——决定收尾时怎么处理标记
    # 被取消（重启/升级的优雅停机）时**保留暂存文件**：标记打 dead、文件留着，下一代进程的孤儿清点
    # 能直接重排这一份（运维自愈），不必让老板重传。转写本身结束（成功/失败）后照旧删。
    keep_file = False
    handed = False                 # 暂存文件已交给时间索引的补建任务（它用完再删）
    try:
        async with _sem():
            await _mark_started(scope, name)   # 排队结束、真的开跑了——超时只从这一刻算
            # hosted：转写要扣积分——排队期间积分用完了 → 不转写、如实回执（私有化 allowed 恒真·不碰库）
            if eid and not await compute_billing.allowed(eid):
                with contextlib.suppress(OSError):
                    os.remove(path)
                note = compute_billing.MSG["kb_no_points_media"]
                await record_result(scope, name, False, note)
                done = True
                return {"ok": False, "note": note, "no_points": True}
            from poc_pharma.shared import kb_vision
            used_n: dict[str, float] = {"images": 0, "audio_s": 0.0}
            # 时间索引（讲话分段 + 画面文字·本机算）。不在这条串行队列里建了——入库落表、回执写完后交给 media_time_index.spawn_later
            # 单独低优先级补建（暂存文件先留着给它）
            keep_for_index = False
            try:
                # 🔑 路径版：**不再 _read_and_remove 把整个文件读进内存**——5GB 视频照样跑得动
                with kb_vision.meter() as used_n:
                    text, notes = await asyncio.wait_for(
                        (media_to_text_path(name, path, frame_reader=frame_reader) if frame_reader is not None
                         else media_to_text_path(name, path)), timeout=_task_deadline())
                if text:
                    from poc_pharma.shared import media_time_index
                    keep_for_index = media_time_index.wants(name, eid)
            except TimeoutError:
                # 注:超时后转写线程可能仍在烧 CPU(线程不可杀),但信号量已释放、回执已落——
                # 队列不再被一个挂死任务永久堵死。
                text, notes = "", ["转写超时(文件太长或机器太慢),请剪辑后分段重传"]
            except Exception as e:  # noqa: BLE001
                print(f"[kb-media] 转写异常: {type(e).__name__}")
                text, notes = "", ["转写没成功——文件可能损坏或格式不支持，请转存后重传"]
            except BaseException:
                keep_file = True       # 被取消：留着文件给重排
                raise
            finally:
                if not keep_file and not keep_for_index:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            # 本机识别服务真转写 / 看帧了多少就收多少（hosted·入不入库都已用了服务器）；私有化恒 0、不碰库
            await compute_billing.charge_kb_ai(eid, images=int(used_n["images"]),
                                               audio_minutes=float(used_n["audio_s"]) / 60.0)
            if not text:
                note = ";".join(notes) or "转写失败"
                await record_result(scope, name, False, note)
                done = True
                return {"ok": False, "note": note}
            try:
                from poc_pharma.shared import knowledge_base as kb
                # ①走 ingest_document_whole 才有超长自动分卷（原来长转写稿会撞切片上限静默丢后半段）；②必须看返回的 skipped——拒收(对客
                # 库安全闸)/丢字/空都不是成功，原来一律回执「转写完成已入库」并把台账翻成 ok=假绿。
                r = await kb.ingest_document_whole(scope, name, text, kind="media",
                                                   uploaded_by=uploaded_by, sensitivity=sensitivity)
                chunks = int(r.get("chunks") or 0)
                if r.get("skipped") or not chunks:
                    issues = "；".join(str(x) for x in (r.get("issues") or []))
                    note = issues or "转写成功但未入库(内容为空或未通过资料检查)，请重传"
                    await record_result(scope, name, False, note)
                    done = True
                    return {"ok": False, "note": note}
                note = "转写完成已入库(原件不留存,库里是转写文本)"
                extra = ";".join(n for n in notes if n)
                if r.get("note"):
                    extra = (extra + ";" if extra else "") + str(r["note"])
                await record_result(scope, name, True,
                                    note + (f"({extra})" if extra else ""), chunks)
                if keep_for_index:
                    from poc_pharma.shared import media_time_index
                    handed = media_time_index.spawn_later(scope, name, path, eid=eid)
                done = True
                return {"ok": True, "chunks": chunks}
            except Exception as e:  # noqa: BLE001
                print(f"[kb-media] 入库失败: {type(e).__name__}")
                note = "转写成功但入库失败，请重传"
                await record_result(scope, name, False, note)
                done = True
                return {"ok": False, "note": note}
    except BaseException:
        # `CancelledError` **不是 `Exception` 的子类**——优雅停机（rebuild / docker restart / OTA 升级每次都走
        #`_cancel_all_tasks()`）会取消这个任务，上面所有 `except Exception` 一概接不住，于是台账那行永远停在 queued、上线闸① 永
        #久红「N 份还在后台转写」（实际一份都没在转），界面上还没有出口。这里**不落回执**（取消态下再 await 大概率又被取消），
        #只把标记打成 dead 交给 sweep。
        keep_file = not done
        try:
            await _flag_dead(scope, name)
        except BaseException:  # noqa: BLE001 收尾失败绝不掩盖原始异常（bare raise 仍抛原始的）
            pass
        raise
    finally:
        if done:
            await _unmark_pending(scope, name, path)   # 已有终态 → 标记可以撤
        # 没有终态就**留着标记**：sweep_orphans 会先尝试重排一次，重排不了再补诚实的失败回执。
        if not keep_file and not handed:
            try:
                os.remove(path)        # 正常路径转写完已删,这里兜底幂等（交给时间索引补建的由它删）
            except OSError:
                pass


def spawn(scope: str, name: str, raw: bytes | None = None, *, uploaded_by: str = "",
          path: str = "", frame_reader: Any = None, requeue_spec: dict | None = None,
          eid: int | None = None, sensitivity: str = "internal") -> None:
    """上传端点用:丢后台+强引用防 GC。顺手清一次上代孤儿(懒触发)。

    传 `path`（上传时已流式落盘）比传 raw 好：大文件全程不进内存。
    `eid`：hosted 按这家企业计本机识别用量（私有化不收·见 transcribe_and_ingest）。
    `sensitivity`：上传时选的密级，原样带到入库（选了机密 = 入库机密·AI 检索不到·不送云端）。"""
    loop = asyncio.get_running_loop()
    t = loop.create_task(transcribe_and_ingest(scope, name, raw, uploaded_by=uploaded_by, path=path,
                                              frame_reader=frame_reader, requeue_spec=requeue_spec, eid=eid,
                                              sensitivity=sensitivity))
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    s = loop.create_task(sweep_orphans())
    _TASKS.add(s)
    s.add_done_callback(_TASKS.discard)
