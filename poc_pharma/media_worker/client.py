"""主服务这一端：拉起 / 复用媒体解码助手进程（worker.py），发请求、收结果。

本模块与它 import 的东西都**不含** pillow_heif / av——只用标准库（numpy 只在音频结果转数组时用）。

进程怎么管（实测定的）：
- **常驻复用**：一个助手进程起来后接着处理下一个请求（起一个新进程 + 加载解码库约 0.1~0.3 秒，HEIC 照片批量入库、
  长音频逐段转写时每次都起会多出可观的等待）；
- 同时最多 MEDIA_WORKER_POOL 个（默认 2~4 个·按 CPU 核数），每个只处理一个请求；空闲 MEDIA_WORKER_IDLE_S 秒
  （默认 120）自动退出；处理满 MEDIA_WORKER_MAX_USES 次（默认 200·设 1 = 每个请求一个新进程）换新的；
- 任何超时 / 协议不对 / 进程意外退出 → 立刻杀掉整个进程组（不复用状态不明的进程）；
- 进程的笼子见 sandbox.py；拉起时只给几项环境变量（不含密钥）、不继承主服务打开的任何连接、工作目录 /。
  握手时核对笼子真装上了（Linux 上 seccomp 过滤 = 2），没装上视为不可用（运维应急 MEDIA_WORKER_SECCOMP=0 才放行）。

失败分两类：
- MediaWorkerError（WorkerUnavailableError / WorkerTimeoutError / WorkerCrashedError）：助手本身出问题（拉不起来、超时、崩了）；
- RemoteError：助手说「这个文件解不了」——保留原来的异常类别（ValueError / OSError / EOFError…），
  调用方按原来在进程内解码时的方式处理。
"""
from __future__ import annotations

import atexit
import contextlib
import importlib.util
import itertools
import os
import select
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poc_pharma.media_worker import wire

WORKER = Path(__file__).resolve().with_name("worker.py")
_CHILD_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
              "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MALLOC_ARENA_MAX": "2"}
_SPAWN_TIMEOUT = 30.0
_CHUNK = 1 << 20


# ═══════════════ 异常 ═══════════════
class MediaWorkerError(RuntimeError):
    """助手本身出问题。code：spawn_failed / sandbox_unavailable / lib_missing / timeout / busy / crashed / bad_reply。"""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"media worker {code}" + (f": {detail}" if detail else ""))
        self.code = code


class WorkerUnavailableError(MediaWorkerError):
    """拉不起来 / 笼子没装上 / 镜像里没装对应的解码库。"""


class WorkerTimeoutError(MediaWorkerError):
    """超时（进程已被杀）。"""


class WorkerCrashedError(MediaWorkerError):
    """进程中途退出或回了不合规的消息（进程已被杀）。"""


_REMOTE_KINDS: dict[str, type[BaseException]] = {
    "ValueError": ValueError, "OSError": OSError, "EOFError": EOFError, "SyntaxError": SyntaxError,
    "RuntimeError": RuntimeError, "MemoryError": MemoryError, "TypeError": TypeError, "KeyError": KeyError,
    "IndexError": IndexError}


class RemoteError(Exception):
    """助手报告的解码失败（文件本身的问题）。kind = 原异常最近的内置类名。"""

    def __init__(self, kind: str, msg: str, code: str = "", extra: dict[str, Any] | None = None) -> None:
        super().__init__(f"{kind}: {msg}")
        self.kind, self.msg, self.code, self.extra = kind, msg, code, extra or {}

    def as_exception(self) -> BaseException:
        cls = _REMOTE_KINDS.get(self.kind, RuntimeError)
        return cls(self.msg)


class VideoRejectedError(Exception):
    """视频取帧被规则拒绝：no_video / too_long / frame_size（size=那一帧的宽高）。"""

    def __init__(self, code: str, size: tuple[int, int] | None = None) -> None:
        super().__init__(code)
        self.code, self.size = code, size


def available(lib: str) -> bool:
    """镜像里装没装这个解码库（只查找、不导入：find_spec 对顶层包不执行它的代码）。"""
    try:
        return importlib.util.find_spec(lib) is not None
    except (ImportError, ValueError):
        return False


# ═══════════════ 配置 ═══════════════
@dataclass(frozen=True)
class _Cfg:
    pool: int
    idle_s: float
    max_uses: int
    mem_mb: int
    seccomp: bool


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def _cfg() -> _Cfg:
    cpus = os.cpu_count() or 2
    return _Cfg(pool=_int_env("MEDIA_WORKER_POOL", min(4, max(2, cpus // 2)), 1, 16),
                idle_s=float(_int_env("MEDIA_WORKER_IDLE_S", 120, 1, 86400)),
                max_uses=_int_env("MEDIA_WORKER_MAX_USES", 200, 1, 100000),
                mem_mb=_int_env("MEDIA_WORKER_MEM_MB", 2048, 256, 65536),
                seccomp=(os.getenv("MEDIA_WORKER_SECCOMP", "1") or "1").strip().lower() not in ("0", "off", "false", "no"))


# ═══════════════ 一个助手进程 ═══════════════
def _poll(fd: int, events: int, deadline: float) -> None:
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise WorkerTimeoutError("timeout")
    p = select.poll()
    p.register(fd, events | select.POLLERR | select.POLLHUP)
    if not p.poll(max(1, int(rem * 1000))):
        raise WorkerTimeoutError("timeout")


class _Proc:
    def __init__(self, cfg: _Cfg) -> None:
        cmd = [sys.executable or "python3", "-I", "-B", str(WORKER), "--mem-mb", str(cfg.mem_mb)]
        if not cfg.seccomp:
            cmd.append("--no-seccomp")
        try:
            self.p = subprocess.Popen(  # nosec B603 - 固定解释器 + 固定脚本 + 参数数组·不经 shell
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=dict(_CHILD_ENV), cwd="/", close_fds=True, start_new_session=True)
        except OSError as exc:
            raise WorkerUnavailableError("spawn_failed", type(exc).__name__) from None
        assert self.p.stdin is not None and self.p.stdout is not None
        self.wfd, self.rfd = self.p.stdin.fileno(), self.p.stdout.fileno()
        os.set_blocking(self.wfd, False)
        os.set_blocking(self.rfd, False)
        for fd in (self.wfd, self.rfd):          # 管道缓冲 64KB → 1MB：大图像素 / 长音频少来回切换（不支持就算了）
            with contextlib.suppress(OSError, ValueError, AttributeError):
                import fcntl
                fcntl.fcntl(fd, getattr(fcntl, "F_SETPIPE_SZ", 1031), _CHUNK)
        self.uses = 0
        self.born = self.last = time.monotonic()
        self.hello: dict[str, Any] = {}

    def alive(self) -> bool:
        return self.p.poll() is None

    def handshake(self, cfg: _Cfg, deadline: float) -> None:
        try:
            meta, _ = self.recv(min(deadline, time.monotonic() + _SPAWN_TIMEOUT), 0)
        except MediaWorkerError as exc:
            raise WorkerUnavailableError("start_failed", exc.code) from None
        if meta.get("hello") is not True:
            raise WorkerUnavailableError("sandbox_unavailable", str(meta.get("error") or "")[:200])
        raw_sb = meta.get("sandbox")
        sb: dict[str, Any] = raw_sb if isinstance(raw_sb, dict) else {}
        if cfg.seccomp and sys.platform.startswith("linux") and not (sb.get("seccomp") is True and sb.get("Seccomp") == 2):
            raise WorkerUnavailableError("sandbox_unavailable", "seccomp not active")
        self.hello = meta

    def send(self, parts: list[bytes | memoryview], deadline: float) -> None:
        for part in parts:
            mv = memoryview(part).cast("B")
            off = 0
            while off < len(mv):
                try:
                    off += os.write(self.wfd, mv[off:off + _CHUNK])
                except BlockingIOError:
                    _poll(self.wfd, select.POLLOUT, deadline)
                except (BrokenPipeError, ConnectionResetError):
                    raise WorkerCrashedError("crashed", "pipe closed") from None

    def _read_exact(self, n: int, deadline: float) -> bytearray:
        buf = bytearray(n)
        mv = memoryview(buf)
        got = 0
        while got < n:
            try:
                k = os.readv(self.rfd, [mv[got:]])
            except BlockingIOError:
                _poll(self.rfd, select.POLLIN, deadline)
                continue
            if k == 0:
                raise WorkerCrashedError("crashed", "worker exited")
            got += k
        return buf

    def recv(self, deadline: float, max_payload: int) -> tuple[dict[str, Any], bytearray]:
        try:
            jn, pn = wire.parse_head(bytes(self._read_exact(wire.HEAD.size, deadline)))
            if pn > max_payload:
                raise WorkerCrashedError("bad_reply", "payload too large")
            meta = wire.parse_meta(bytes(self._read_exact(jn, deadline)))
        except wire.WireError as exc:
            raise WorkerCrashedError("bad_reply", str(exc)) from None
        return meta, (self._read_exact(pn, deadline) if pn else bytearray())

    def close(self, graceful: bool = True) -> None:
        if graceful and self.alive():
            with contextlib.suppress(OSError):
                assert self.p.stdin is not None
                self.p.stdin.close()               # 助手读到管道关闭 → 自己退出
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.p.wait(timeout=1.0)
        if self.alive():
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(self.p.pid, signal.SIGKILL)
            with contextlib.suppress(ProcessLookupError, OSError):
                self.p.kill()
        with contextlib.suppress(Exception):
            self.p.wait(timeout=3)
        for f in (self.p.stdin, self.p.stdout):
            with contextlib.suppress(Exception):
                if f is not None:
                    f.close()


# ═══════════════ 进程池 ═══════════════
class _Pool:
    def __init__(self) -> None:
        self.cfg = _cfg()
        self.lock = threading.Lock()
        self.sem = threading.BoundedSemaphore(self.cfg.pool)
        self.idle: list[_Proc] = []
        self.reaper: threading.Thread | None = None
        self.stats = {"spawned": 0, "calls": 0, "killed": 0, "spawn_s": 0.0}

    def acquire(self, deadline: float) -> _Proc:
        if not self.sem.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise WorkerTimeoutError("busy")
        try:
            proc = None
            stale: list[_Proc] = []
            with self.lock:
                while self.idle:
                    cand = self.idle.pop()
                    if cand.alive():
                        proc = cand
                        break
                    stale.append(cand)
            for s in stale:
                s.close(graceful=False)
            if proc is None:
                t0 = time.monotonic()
                proc = _Proc(self.cfg)
                try:
                    proc.handshake(self.cfg, deadline)
                except BaseException:
                    proc.close(graceful=False)
                    raise
                with self.lock:
                    self.stats["spawned"] += 1
                    self.stats["spawn_s"] += time.monotonic() - t0
            proc.uses += 1
            return proc
        except BaseException:
            self.sem.release()
            raise

    def release(self, proc: _Proc, healthy: bool) -> None:
        try:
            proc.last = time.monotonic()
            if healthy and proc.alive() and proc.uses < self.cfg.max_uses:
                with self.lock:
                    self.idle.append(proc)
                    self._ensure_reaper()
            else:
                if not healthy:
                    with self.lock:
                        self.stats["killed"] += 1
                proc.close(graceful=healthy)
        finally:
            self.sem.release()

    def _ensure_reaper(self) -> None:
        if self.reaper is None or not self.reaper.is_alive():
            self.reaper = threading.Thread(target=self._reap_loop, name="media-worker-reaper", daemon=True)
            self.reaper.start()

    def _reap_loop(self) -> None:
        while True:
            time.sleep(min(10.0, max(0.5, self.cfg.idle_s / 4)))
            now = time.monotonic()
            with self.lock:
                old = [p for p in self.idle if now - p.last >= self.cfg.idle_s or not p.alive()]
                self.idle = [p for p in self.idle if p not in old]
                empty = not self.idle
            for p in old:
                p.close()
            if empty:
                with self.lock:
                    if not self.idle:
                        self.reaper = None
                        return

    def shutdown(self) -> None:
        with self.lock:
            procs, self.idle = self.idle, []
        for p in procs:
            p.close()


_POOL: _Pool | None = None
_POOL_LOCK = threading.Lock()
_IDS = itertools.count(1)


def _pool() -> _Pool:
    global _POOL
    if _POOL is None:
        with _POOL_LOCK:
            if _POOL is None:
                _POOL = _Pool()
                atexit.register(_POOL.shutdown)
    return _POOL


def shutdown() -> None:
    """关掉所有空闲助手进程（测试 / 退出用）。"""
    if _POOL is not None:
        _POOL.shutdown()


def reset_for_tests() -> None:
    """按当前环境变量重建进程池（测试改了 MEDIA_WORKER_* 之后用）。"""
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            _POOL.shutdown()
        _POOL = None


def stats() -> dict[str, Any]:
    p = _pool()
    with p.lock:
        return {**p.stats, "idle": len(p.idle), "pool": p.cfg.pool, "max_uses": p.cfg.max_uses}


def call(op: str, params: dict[str, Any], payload: bytes | bytearray | memoryview = b"", *, timeout: float,
         max_payload: int, multi: bool = False, max_msgs: int = 1) -> list[tuple[dict[str, Any], bytearray]]:
    """发一个请求，收回复（multi=True 时收到 more=false 为止，最多 max_msgs 条）。"""
    pool = _pool()
    deadline = time.monotonic() + timeout
    proc = pool.acquire(deadline)
    healthy = False
    try:
        rid = next(_IDS)
        proc.send(wire.pack({"v": 1, "op": op, "id": rid, **params}, payload), deadline)
        out: list[tuple[dict[str, Any], bytearray]] = []
        while True:
            meta, data = proc.recv(deadline, max_payload)
            if meta.get("id") != rid:
                raise WorkerCrashedError("bad_reply", "id mismatch")
            out.append((meta, data))
            if not (multi and meta.get("more") is True):
                break
            if len(out) >= max_msgs:
                raise WorkerCrashedError("bad_reply", "too many messages")
        healthy = True
        with pool.lock:
            pool.stats["calls"] += 1
        return out
    finally:
        pool.release(proc, healthy)


def _check(meta: dict[str, Any]) -> dict[str, Any]:
    if meta.get("ok") is True:
        return meta
    if meta.get("code") == "lib_missing":
        raise WorkerUnavailableError("lib_missing")
    raw_err = meta.get("error")
    err: dict[str, Any] = raw_err if isinstance(raw_err, dict) else {}
    raise RemoteError(str(err.get("type") or "RuntimeError"), str(err.get("msg") or "")[:500],
                      str(meta.get("code") or ""), meta)


def _size(v: Any) -> tuple[int, int]:
    if not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, int) and 0 <= x <= 1 << 20 for x in v)):
        raise WorkerCrashedError("bad_reply", "bad size")
    return int(v[0]), int(v[1])


_MODES = frozenset({"1", "L", "LA", "La", "P", "PA", "RGB", "RGBA", "RGBa", "RGBX", "CMYK", "YCbCr", "LAB", "HSV",
                    "I", "F", "I;16", "I;16L", "I;16B", "I;16N", "BGR;15", "BGR;16", "BGR;24"})


def _mode(v: Any) -> str:
    if not isinstance(v, str) or v not in _MODES:
        raise WorkerCrashedError("bad_reply", "bad mode")
    return v


def _timeout(name: str, default: int) -> float:
    return float(_int_env(name, default, 1, 86400))


# ═══════════════ 各项操作 ═══════════════
def heif_open(data: bytes | bytearray) -> dict[str, Any]:
    """HEIF 容器头：{mimetype, primary, frames: [{size, mode, info}]}（info 已还原成 Python 值）。"""
    ((meta, _),) = call("heif_open", {}, data, timeout=_timeout("MEDIA_WORKER_HEIF_OPEN_S", 60), max_payload=0)
    _check(meta)
    frames = meta.get("frames")
    primary = meta.get("primary")
    if not (isinstance(frames, list) and frames and isinstance(primary, int) and 0 <= primary < len(frames)):
        raise WorkerCrashedError("bad_reply", "bad frames")
    out = []
    for f in frames:
        if not isinstance(f, dict) or not isinstance(f.get("info"), dict):
            raise WorkerCrashedError("bad_reply", "bad frame")
        out.append({"size": _size(f.get("size")), "mode": _mode(f.get("mode")), "info": wire.from_json(f["info"])})
    mt = meta.get("mimetype")
    return {"mimetype": mt if isinstance(mt, str) else None, "primary": primary, "frames": out}


def heif_draft(data: bytes | bytearray, *, frame: int, mode: str | None,
               size: tuple[int, int]) -> tuple[str, tuple[int, int]] | None:
    """pillow_heif 的 draft()：有合适的内嵌缩略图 → (mode, 缩略图尺寸)；没有 → None。"""
    ((meta, _),) = call("heif_draft", {"frame": int(frame), "mode": mode, "size": [int(size[0]), int(size[1])]},
                        data, timeout=_timeout("MEDIA_WORKER_HEIF_OPEN_S", 60), max_payload=0)
    _check(meta)
    d = meta.get("draft")
    if d is None:
        return None
    if not isinstance(d, dict):
        raise WorkerCrashedError("bad_reply", "bad draft")
    return _mode(d.get("mode")), _size(d.get("size"))


def heif_decode(data: bytes | bytearray, *, frame: int, draft: tuple[str | None, tuple[int, int]] | None,
                truncated: bool) -> tuple[str, tuple[int, int], bytearray]:
    """解码一帧 → (mode, (宽, 高), 像素字节·Pillow 原始排列·无行填充)。"""
    params: dict[str, Any] = {"frame": int(frame), "truncated": bool(truncated), "draft": None}
    if draft is not None:
        params["draft"] = {"mode": draft[0], "size": [int(draft[1][0]), int(draft[1][1])]}
    cap = _int_env("MEDIA_WORKER_MAX_OUT_MB", 1536, 16, 65536) * 1048576
    ((meta, px),) = call("heif_decode", params, data, timeout=_timeout("MEDIA_WORKER_HEIF_DECODE_S", 180),
                         max_payload=cap)
    _check(meta)
    return _mode(meta.get("mode")), _size(meta.get("size")), px


def decode_audio(path: str, *, sampling_rate: int = 16000, split_stereo: bool = False,
                 timeout: float | None = None) -> Any:
    """与 faster_whisper.decode_audio 同样的结果（float32 numpy 数组；split_stereo → (左, 右)），
    只是 PyAV 解码在助手进程里做。读的是文件路径（同一台机器同一个容器·不经管道传大文件）。"""
    import numpy as np
    to = float(timeout) if timeout else _timeout("ASR_FFMPEG_TIMEOUT", 3600)
    cap = _int_env("MEDIA_WORKER_MAX_OUT_MB", 1536, 16, 65536) * 1048576
    # 助手进程的工作目录是 /：相对路径一律先按本进程的当前目录转成绝对路径
    ((meta, pcm),) = call("decode_audio", {"path": os.path.abspath(os.fspath(path)), "sr": int(sampling_rate),
                                           "split_stereo": bool(split_stereo)}, b"", timeout=to, max_payload=cap)
    _check(meta)
    dt = meta.get("dtype")
    if dt not in (None, "int16"):
        raise WorkerCrashedError("bad_reply", "bad dtype")
    audio = np.frombuffer(pcm, dtype=dt)        # dtype=None 与原实现一样按 float64 读（只会是空数组）
    audio = audio.astype(np.float32) / 32768.0
    if split_stereo:
        return audio[0::2], audio[1::2]
    return audio


def silk_decode(data: bytes | bytearray, *, sample_rate: int = 24000, timeout: float | None = None) -> bytes:
    """微信语音 silk 字节 → 16 位单声道 PCM 字节（与原来主进程里 pysilk.decode(src, pcm, sample_rate) 的输出相同），只是解码
    在助手进程里做（S-A-02）。语音最多几分钟：字节经管道来回。"""
    to = float(timeout) if timeout else _timeout("MEDIA_WORKER_SILK_TIMEOUT_S", 120)
    cap = _int_env("MEDIA_WORKER_MAX_OUT_MB", 1536, 16, 65536) * 1048576
    ((meta, pcm),) = call("silk_decode", {"sr": int(sample_rate)}, data, timeout=to, max_payload=cap)
    _check(meta)
    return bytes(pcm)


@dataclass
class VideoFrame:
    mode: str
    size: tuple[int, int]
    angle: int
    data: bytearray


def video_frames(data: bytes | bytearray, *, max_sec: float, reject_sec: float, fps: float, max_frames: int,
                 max_pixels: int, timeout: float) -> list[VideoFrame]:
    """按固定帧率取视频前 max_sec 秒的画面（RGB 像素 + 应转角度）。被规则拒绝 → VideoRejectedError。"""
    msgs = call("video_frames", {"max_sec": float(max_sec), "reject_sec": float(reject_sec), "fps": float(fps),
                                 "max_frames": int(max_frames), "max_pixels": int(max_pixels)}, data,
                timeout=timeout, max_payload=int(max_pixels) * 4 + 64, multi=True, max_msgs=int(max_frames) + 1)
    frames: list[VideoFrame] = []
    for meta, px in msgs:
        if meta.get("ok") is not True and meta.get("code") in ("no_video", "too_long", "frame_size"):
            sz = meta.get("size")
            raise VideoRejectedError(str(meta["code"]), _size(sz) if sz is not None else None)
        _check(meta)
        if meta.get("more") is True:
            ang = meta.get("angle")
            if not isinstance(ang, int):
                raise WorkerCrashedError("bad_reply", "bad angle")
            frames.append(VideoFrame(_mode(meta.get("mode")), _size(meta.get("size")), ang, px))
    return frames


def selftest() -> dict[str, Any]:
    """让一个助手进程试做被禁止的事并回报（测试 / 运维核对用）。"""
    ((meta, _),) = call("selftest", {}, b"", timeout=30, max_payload=0)
    return {**_check(meta), "hello": _pool_hello()}


def _pool_hello() -> dict[str, Any]:
    p = _pool()
    with p.lock:
        return dict(p.idle[-1].hello) if p.idle else {}
