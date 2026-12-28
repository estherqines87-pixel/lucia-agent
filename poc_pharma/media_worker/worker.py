"""媒体解码助手（独立进程）。

**全项目只有这个文件 import pillow_heif（读 HEIC/HEIF 照片）与 av（PyAV：音视频解码 / 取帧 / 重采样）**——
两者的二进制轮子自带 x265 / x264 等 GPL 库。我方服务进程（main / 各同事 / 识别容器）不再加载它们，
而是由 client.py 以 `python -I -B <本文件>` 拉起本程序，经管道（stdin / stdout）交换：
请求 = 参数 JSON + 文件字节或文件路径；回复 = 结果 JSON + 像素 / PCM 字节。协议见 wire.py。

读第一条请求之前先把自己关进笼子（sandbox.py），之后才 import 解码库、才碰任何输入：
资源上限（虚拟内存 / 不能写文件 / 不落 core / 描述符数）+ seccomp（不联网 / 不能执行别的程序 / 不能写删改文件 /
不能碰别的进程）；装不上 → 回报后退出，主服务视为不可用。stdin / stdout 先各复制一份私有描述符、再把 0 / 1
指向 /dev/null——解码库往标准输出乱打字也搅不乱协议。环境变量只有主服务给的几项（不含密钥），不继承主服务的任何连接。

本程序只按文件路径加载同目录的 wire.py / sandbox.py（不 import poc_pharma 包里的任何东西）。
在别的进程里 import 本文件会直接 ImportError——这是 GPL 隔离的硬边界（tests/unit/test_v1020_gpl_isolation*.py）。
"""
from __future__ import annotations

if __name__ != "__main__":  # pragma: no cover - 防误用：只能作为独立进程运行
    raise ImportError("poc_pharma.media_worker.worker 只能作为独立进程运行（GPL 隔离），请用 poc_pharma.media_worker.client")

import gc
import importlib.util
import io
import itertools
import os
import sys
import time
from pathlib import Path
from typing import Any

PROTO = 1
MAX_FRAMES = 4096                       # HEIF 顶层图像数上限（连拍也远小于它）
_HERE = Path(__file__).resolve().parent


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"_lucia_media_{name}", _HERE / f"{name}.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"{name}.py missing")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


W = _load("wire")
SB = _load("sandbox")


def _private_stdio() -> tuple[int, int]:
    """协议走私有描述符；0 / 1 指向 /dev/null。"""
    rfd, wfd = os.dup(0), os.dup(1)
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(null, 1)
    os.close(null)
    return rfd, wfd


# ═══════════════ HEIF（pillow_heif）═══════════════
_HEIF_READY = False


def _heif() -> tuple[Any, Any]:
    """PIL 的 Image / ImageFile，且已注册 pillow_heif 的读取插件（与原来主服务里 register_heif_opener() 同一默认参数）。"""
    global _HEIF_READY
    from PIL import Image, ImageFile
    if not _HEIF_READY:
        import pillow_heif
        pillow_heif.register_heif_opener()
        Image.MAX_IMAGE_PIXELS = None          # 像素上限由主服务在 Image.open 那一刻按它自己的设置查
        _HEIF_READY = True
    return Image, ImageFile


def _frame_desc(im: Any) -> dict[str, Any]:
    return {"size": [int(im.size[0]), int(im.size[1])], "mode": str(im.mode), "info": W.to_json(im.info)}


def op_heif_open(_req: dict[str, Any], data: bytearray) -> tuple[dict[str, Any], bytes]:
    image, _ = _heif()
    im = image.open(io.BytesIO(data), formats=["HEIF"])
    n = int(im.n_frames)
    if n < 1 or n > MAX_FRAMES:
        raise ValueError("too many images in container")
    primary = int(im.tell())
    frames: list[Any] = [None] * n
    frames[primary] = _frame_desc(im)
    for i in range(n):              # 其余各帧按序各访问一次 = 第一次访问时的 info（方向信息已按 pillow_heif 规则处理）
        if i != primary:
            im.seek(i)
            frames[i] = _frame_desc(im)
    return {"ok": True, "mimetype": getattr(im, "custom_mimetype", None), "primary": primary,
            "frames": frames}, b""


def _heif_at(req: dict[str, Any], data: bytearray) -> Any:
    image, _ = _heif()
    im = image.open(io.BytesIO(data), formats=["HEIF"])
    frame = int(req.get("frame") or 0)
    if frame != im.tell():
        im.seek(frame)
    return im


def op_heif_draft(req: dict[str, Any], data: bytearray) -> tuple[dict[str, Any], bytes]:
    im = _heif_at(req, data)
    size = req.get("size")
    res = im.draft(req.get("mode"), (int(size[0]), int(size[1]))) if size else None
    if res is None:
        return {"ok": True, "draft": None}, b""
    return {"ok": True, "draft": {"mode": str(im.mode), "size": [int(im.size[0]), int(im.size[1])]}}, b""


def op_heif_decode(req: dict[str, Any], data: bytearray) -> tuple[dict[str, Any], bytes]:
    _, image_file = _heif()
    image_file.LOAD_TRUNCATED_IMAGES = bool(req.get("truncated"))
    im = _heif_at(req, data)
    d = req.get("draft")
    if d:
        im.draft(d.get("mode"), (int(d["size"][0]), int(d["size"][1])))
    im.load()
    return {"ok": True, "mode": str(im.mode), "size": [int(im.size[0]), int(im.size[1])]}, im.tobytes()


# ═══════════════ 音视频（PyAV）═══════════════
def _decode_audio(av: Any, path: str, sampling_rate: int, split_stereo: bool) -> tuple[str | None, bytes]:
    """与 faster-whisper 1.1.0 `faster_whisper/audio.py: decode_audio`（MIT 许可）同一套步骤，只做到 s16 PCM 为止——
    转 float32（÷32768）与拆声道留给主服务做，结果与原来在主服务进程里直接调用逐字节相同。"""
    resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono" if not split_stereo else "stereo",
                                                  rate=sampling_rate)
    raw = io.BytesIO()
    dtype = None
    with av.open(path, mode="r", metadata_errors="ignore") as container:
        frames: Any = container.decode(audio=0)
        frames = _ignore_invalid_frames(av, frames)
        frames = _group_frames(av, frames, 500000)
        frames = _resample_frames(frames, resampler)
        for frame in frames:
            array = frame.to_ndarray()
            dtype = array.dtype
            raw.write(array)
    del resampler
    gc.collect()
    return (str(dtype) if dtype is not None else None), raw.getvalue()


def _ignore_invalid_frames(av: Any, frames: Any) -> Any:
    iterator = iter(frames)
    while True:
        try:
            yield next(iterator)
        except StopIteration:
            break
        except av.error.InvalidDataError:
            continue


def _group_frames(av: Any, frames: Any, num_samples: int | None = None) -> Any:
    fifo = av.audio.fifo.AudioFifo()
    for frame in frames:
        frame.pts = None
        fifo.write(frame)
        if num_samples is not None and fifo.samples >= num_samples:
            yield fifo.read()
    if fifo.samples > 0:
        yield fifo.read()


def _resample_frames(frames: Any, resampler: Any) -> Any:
    for frame in itertools.chain(frames, [None]):
        yield from resampler.resample(frame)


def op_decode_audio(req: dict[str, Any], _data: bytearray) -> tuple[dict[str, Any], bytes]:
    import av
    dtype, pcm = _decode_audio(av, str(req["path"]), int(req.get("sr") or 16000), bool(req.get("split_stereo")))
    return {"ok": True, "dtype": dtype}, pcm


def op_silk_decode(req: dict[str, Any], data: bytearray) -> tuple[dict[str, Any], bytes]:
    """微信语音 silk → 16 位 PCM（S-A-02：silk-python 是单人维护的小众 C 扩展·解的是外部联系人发来的语音——搬进笼子，主进程不
    再加载它）。全程内存里做：输入是管道送来的字节，输出是 PCM 字节；采样率由主服务指定。"""
    import io

    import pysilk
    src, pcm = io.BytesIO(bytes(data)), io.BytesIO()
    pysilk.decode(src, pcm, int(req.get("sr") or 24000))
    return {"ok": True}, pcm.getvalue()


def op_video_frames(req: dict[str, Any], data: bytearray, emit: Any) -> tuple[dict[str, Any], bytes]:
    """按固定帧率取前若干秒的画面（头像短视频）。取帧规则与原 avatar_media._video_frames_pyav 逐行相同；
    每帧回一条消息（RGB 像素 + 应转的角度），转角度 / 裁剪 / 缩放仍由主服务做。"""
    import av
    opener: Any = av.open
    max_sec, reject_sec = float(req["max_sec"]), float(req["reject_sec"])
    fps, max_frames, max_pixels = float(req["fps"]), int(req["max_frames"]), int(req["max_pixels"])
    count = 0
    container: Any
    frame: Any
    with opener(io.BytesIO(data)) as container:
        streams = [s for s in container.streams if s.type == "video"]
        if not streams:
            return {"ok": False, "code": "no_video"}, b""
        st = streams[0]
        dur = None
        if st.duration is not None and st.time_base is not None:
            dur = float(st.duration * st.time_base)
        elif container.duration:
            dur = container.duration / 1_000_000
        if dur is not None and dur > reject_sec:
            return {"ok": False, "code": "too_long"}, b""
        rot = 0
        try:
            rot = int(str(st.metadata.get("rotate", "0")) or 0)
        except Exception:  # noqa: BLE001
            rot = 0
        next_t = 0.0
        for frame in container.decode(st):
            t = float(frame.time or 0.0)
            if t > max_sec:
                break
            if t + 1e-6 < next_t:
                continue
            next_t += 1.0 / fps
            w, h = int(frame.width), int(frame.height)
            if w <= 0 or h <= 0 or w * h > max_pixels:
                return {"ok": False, "code": "frame_size", "size": [w, h]}, b""
            img = frame.to_image()
            r0 = getattr(frame, "rotation", None)
            angle = int(r0) if isinstance(r0, (int, float)) and r0 else rot
            emit({"ok": True, "more": True, "mode": str(img.mode), "size": [int(img.size[0]), int(img.size[1])],
                  "angle": angle}, img.tobytes())
            count += 1
            if count >= max_frames:
                break
    return {"ok": True, "more": False, "count": count}, b""


# ═══════════════ 自检 ═══════════════
def op_selftest(_req: dict[str, Any], _data: bytearray) -> tuple[dict[str, Any], bytes]:
    """试做几件被禁止的事，回报是否真被拦住（测试与运维核对用·不读任何输入）。"""
    import socket
    out: dict[str, Any] = {"ok": True, "status": SB.status_flags()}

    def _try(name: str, fn: Any) -> None:
        try:
            fn()
            out[name] = "allowed"
        except OSError as exc:
            out[name] = f"blocked:{exc.errno}"

    def _net() -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.close()

    def _write() -> None:
        fd = os.open(os.path.join("/tmp", f".lucia_mw_probe_{os.getpid()}"), os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)
        os.unlink(os.path.join("/tmp", f".lucia_mw_probe_{os.getpid()}"))

    def _exec() -> None:
        pid = os.posix_spawn("/bin/true", ["true"], {})
        os.waitpid(pid, 0)

    _try("net", _net)
    _try("write", _write)
    _try("exec", _exec)
    _try("signal_parent", lambda: os.kill(os.getppid(), 0))
    with open("/proc/self/status", encoding="ascii", errors="replace") as fh:
        out["read"] = "ok" if fh.read(1) else "empty"
    out["gpl_loaded"] = sorted(m for m in ("av", "pillow_heif") if m in sys.modules)
    out["env_keys"] = sorted(os.environ)                    # 只应有主服务给的那几项（不含任何密钥）
    try:
        out["fds"] = sorted(int(x) for x in os.listdir("/proc/self/fd"))   # 0/1/2 + 两个私有协议描述符（+ 列目录本身）
    except OSError:
        out["fds"] = []
    return out, b""


_OPS = {"heif_open": op_heif_open, "heif_draft": op_heif_draft, "heif_decode": op_heif_decode,
        "decode_audio": op_decode_audio, "silk_decode": op_silk_decode, "selftest": op_selftest}
_BUILTIN_ERRORS = ("MemoryError", "EOFError", "SyntaxError", "ValueError", "OSError", "RuntimeError",
                   "TypeError", "KeyError", "IndexError")


def _error_kind(exc: BaseException) -> str:
    """异常 → 最近的内置异常类名（解码库自己的异常类不出进程）。"""
    for cls in type(exc).__mro__:
        if cls.__module__ == "builtins" and cls.__name__ in _BUILTIN_ERRORS:
            return cls.__name__
    return "RuntimeError"


def _serve(rfd: int, wfd: int) -> None:
    def send(meta: dict[str, Any], payload: bytes = b"") -> None:
        W.write_all(wfd, W.pack(meta, payload))

    while True:
        head = W.read_exact(rfd, W.HEAD.size)
        if head is None:
            return                                   # 主服务关了管道（空闲回收 / 主服务退出）→ 退出
        jn, pn = W.parse_head(bytes(head))
        meta_raw = W.read_exact(rfd, jn)
        payload = W.read_exact(rfd, pn) if pn else bytearray()
        if meta_raw is None or payload is None:
            return
        req = W.parse_meta(bytes(meta_raw))
        op = str(req.get("op") or "")
        rid = req.get("id")
        t0 = time.monotonic()
        try:
            if op == "video_frames":
                def emit(m: dict[str, Any], p: bytes) -> None:
                    send({**m, "id": rid}, p)
                meta, out = op_video_frames(req, payload, emit)
            elif op in _OPS:
                meta, out = _OPS[op](req, payload)
            else:
                meta, out = {"ok": False, "error": {"type": "ValueError", "msg": f"unknown op {op}"}}, b""
        except ImportError as exc:
            meta, out = {"ok": False, "code": "lib_missing", "error": {"type": "ImportError", "msg": str(exc)[:300]}}, b""
        except Exception as exc:  # noqa: BLE001 - 解码失败如实回报类型与说明，主服务按原来的方式处理
            meta, out = {"ok": False, "error": {"type": _error_kind(exc), "msg": str(exc)[:500]}}, b""
        del payload
        meta.update(id=rid, secs=round(time.monotonic() - t0, 4))
        send(meta, out)
        del out
        gc.collect()


def main(argv: list[str]) -> int:
    mem_mb, want_seccomp = 2048, True
    it = iter(argv)
    for a in it:
        if a == "--mem-mb":
            mem_mb = max(256, int(next(it)))
        elif a == "--no-seccomp":
            want_seccomp = False
    rfd, wfd = _private_stdio()
    sandbox: dict[str, Any] = {"mem_mb": mem_mb, "seccomp": False}
    try:
        SB.set_limits(mem_mb)
        if want_seccomp and sys.platform.startswith("linux"):
            SB.install_seccomp()
            sandbox["seccomp"] = True
    except Exception as exc:  # noqa: BLE001 - 笼子没装上：回报后退出，绝不带病处理输入
        W.write_all(wfd, W.pack({"v": PROTO, "hello": False, "error": f"sandbox: {type(exc).__name__}: {exc}"[:300]}))
        return 3
    sandbox.update(SB.status_flags())
    W.write_all(wfd, W.pack({"v": PROTO, "hello": True, "pid": os.getpid(), "sandbox": sandbox}))
    try:
        _serve(rfd, wfd)
    except (BrokenPipeError, W.WireError):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
