"""main 调渲染容器（专业视频·第一步）：把成片里的 ffmpeg / ffprobe 进程放到渲染容器里跑。

渲染容器 = 自编 FFmpeg 9.0.2（NVENC/NVDEC 带 4:2:2 与 H.264 10bit·ocio 滤镜·ProRes RAW / APV 解码）+ 作业代理
（shared/render_agent.py·只用标准库）。两边只经共享卷里的一个 Unix 套接字说话：容器 network_mode: none、只读根、零密钥，
只挂素材目录（与 main 同一路径）。

做法：main 照旧自己建管道 / 打开日志文件，起进程时把子进程该用的那一端文件描述符经套接字（SCM_RIGHTS）交给代理，
代理用它们直接起 ffmpeg——帧数据由容器里的 ffmpeg 直接读写 main 的管道，不经任何一方复制；进程退出码、叫停（kill）
走同一个连接，连接断了代理就杀进程。对调用方来说 `popen()` 返回的东西和 subprocess.Popen 用法一样
（stdin.write / stdout.readinto / poll / wait / kill / communicate），成片代码只换一个起进程的入口。

**不在 = 回落**：没配 LUCIA_RENDER_SOCK（默认）→ `available()` 立刻 False、不碰文件系统，成片逐字节照旧走本机 ffmpeg；
配了但套接字不在 / 代理不应答 → 同样 False（30 秒缓存）；成片中途连接断了 → 记「断开」（60 秒内一律按不在），
之后的进程本机起，已经在跑的那一段由成片模块整段改本机重做。

env：LUCIA_RENDER_SOCK = 套接字路径（编排里设 /var/spool/qk/content/_render/agent.sock·不设或 off = 不用渲染容器）。
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import threading
import time
from typing import IO, Any

PROTO = 1
PIPE = subprocess.PIPE
DEVNULL = subprocess.DEVNULL
INFO_TTL = 30.0           # 在不在 / 能力摘要缓存多久
DOWN_TTL = 60.0           # 中途断开后多久内一律按不在
LOST_RC = -9              # 连接断了、拿不到退出码 → 按被杀处理
ACK_TIMEOUT = 45.0        # 等代理回「已起进程」最多多久（代理那边排队等名额最多 30 秒）
_MAX_LINE = 1024 * 1024

_LOCK = threading.Lock()
_INFO: dict[str, Any] = {"at": 0.0, "path": "", "val": None}
_STATE: dict[str, float] = {"down_until": 0.0, "lost_at": 0.0}


class RemoteError(RuntimeError):
    """渲染容器连不上 / 拒了这个作业（message 不含主机细节）。"""


def sock_path() -> str | None:
    v = (os.getenv("LUCIA_RENDER_SOCK") or "").strip()
    return None if not v or v.lower() in ("off", "0", "none") else v


def configured() -> bool:
    return sock_path() is not None


def down() -> bool:
    return time.monotonic() < _STATE["down_until"]


def mark_lost(reason: str = "") -> None:
    """连接中途断了：DOWN_TTL 内一律按不在，并记下断开时刻（成片模块据此判断要不要整段改本机重做）。"""
    now = time.monotonic()
    with _LOCK:
        _STATE["down_until"] = now + DOWN_TTL
        _STATE["lost_at"] = now
        _INFO.update(at=0.0, val=None)


def lost_since(t: float) -> bool:
    """t（time.monotonic()）之后连接断过没有。"""
    lost = _STATE["lost_at"]
    return lost > 0 and lost >= t


def check_lost(t: float) -> bool:
    """成片出错后判断「是不是渲染容器没了」：t 之后已记过断开 → 是；否则当场再问一次代理（不走缓存），不应答 → 记断开、是。
    （编码进程被杀时，本端写管道先报 BrokenPipe，退出码那条线程可能还没来得及记断开——不能只看记录。）"""
    if lost_since(t):
        return True
    if not configured():
        return False
    if info(force=True, timeout=2.0) is None:
        mark_lost("agent not answering")
        return True
    return False


def _readline(sock: socket.socket, buf: bytearray, limit: int = _MAX_LINE) -> bytes:
    while b"\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            raise ConnectionError("render agent closed the connection")
        buf += chunk
        if len(buf) > limit:
            raise ValueError("response line too long")
    line, _, rest = bytes(buf).partition(b"\n")
    buf[:] = rest
    return line


def _query_info(path: str, timeout: float) -> dict[str, Any] | None:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall(json.dumps({"v": PROTO, "op": "info"}).encode() + b"\n")
            d = json.loads(_readline(s, bytearray()))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("ok") is not True:
        return None
    ff = d.get("ffmpeg")
    if not isinstance(ff, dict) or not isinstance(ff.get("version"), str) or not isinstance(ff.get("major"), int):
        return None
    return d


def info(force: bool = False, timeout: float = 3.0) -> dict[str, Any] | None:
    """代理的能力摘要（版本 / buildconf 指纹 / 许可档 / 设备 / 显卡）；连不上 = None。30 秒缓存（连不上也缓存）。"""
    path = sock_path()
    if path is None:
        return None
    now = time.monotonic()
    with _LOCK:
        if not force and _INFO["path"] == path and now - float(_INFO["at"]) < INFO_TTL:
            return _INFO["val"]  # type: ignore[no-any-return]
    val = _query_info(path, timeout) if os.path.exists(path) else None
    with _LOCK:
        _INFO.update(at=time.monotonic(), path=path, val=val)
    return val


def available() -> bool:
    """这次成片能不能用渲染容器。没配 = 立刻 False（不碰文件系统）；配了但不应答 / 刚断过 = False。"""
    if not configured() or down():
        return False
    d = info()
    return bool(d and (d.get("ffmpeg") or {}).get("major"))


class RemoteProc:
    """在渲染容器里跑的一个 ffmpeg / ffprobe 进程；接口与 subprocess.Popen 里成片用到的那部分相同。

    stdin / stdout / stderr：PIPE（本端建管道，另一端交给容器里的进程）/ DEVNULL 或 None（容器里接 /dev/null）/
    已打开的文件对象或文件描述符（原样交过去，比如成片的 ffmpeg 日志文件）。"""

    def __init__(self, args: list[str], *, stdin: Any = None, stdout: Any = None, stderr: Any = None,
                 timeout: float | None = None, path: str | None = None) -> None:
        self.args = list(args)
        self.returncode: int | None = None
        self.pid: int | None = None
        self.stdin: IO[bytes] | None = None
        self.stdout: IO[bytes] | None = None
        self.stderr: IO[bytes] | None = None
        self.lost = False
        self._done = threading.Event()
        self._buf = bytearray()
        self._comm: dict[str, Any] | None = None
        self._sock: socket.socket | None = None
        p = path or sock_path()
        if not p:
            raise RemoteError("render container not configured")
        names: list[str] = []
        child: list[int] = []
        mine: list[int] = []         # 本端建的管道里交给子进程的那一端：发出去之后本端要关
        try:
            for name, spec in (("stdin", stdin), ("stdout", stdout), ("stderr", stderr)):
                if spec is None or spec == DEVNULL:
                    continue
                if spec == PIPE:
                    r, w = os.pipe()
                    if name == "stdin":
                        self.stdin = os.fdopen(w, "wb")
                        child.append(r)
                        mine.append(r)
                    else:
                        setattr(self, name, os.fdopen(r, "rb"))
                        child.append(w)
                        mine.append(w)
                elif isinstance(spec, int):
                    child.append(spec)
                else:
                    child.append(spec.fileno())
                names.append(name)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._sock = sock
            sock.settimeout(10)
            sock.connect(p)
            hdr: dict[str, Any] = {"v": PROTO, "op": "run", "argv": self.args, "fds": names}
            if timeout:
                hdr["timeout"] = float(timeout)
            socket.send_fds(sock, [json.dumps(hdr, ensure_ascii=False).encode() + b"\n"], child)
            for fd in mine:          # 已随消息交给内核（对端收到的是副本）：本端立刻关，子进程退出时对端才读得到 EOF
                os.close(fd)
            mine = []
            sock.settimeout(ACK_TIMEOUT)
            resp = json.loads(_readline(sock, self._buf))
            if not isinstance(resp, dict) or resp.get("ok") is not True:
                err = str((resp or {}).get("error") if isinstance(resp, dict) else "bad response")[:300]
                raise RemoteError(f"render agent refused: {err}")
            pid = resp.get("pid")
            self.pid = pid if isinstance(pid, int) else None
            sock.settimeout(None)
        except BaseException as e:
            for fd in mine:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self._close_files()
            if self._sock is not None:
                self._sock.close()
            if isinstance(e, RemoteError):
                raise
            if isinstance(e, (OSError, ValueError)):
                raise RemoteError(f"render agent unavailable: {type(e).__name__}") from e
            raise
        threading.Thread(target=self._wait_rc, name="render-rc", daemon=True).start()

    # ── 生命周期 ──
    def _wait_rc(self) -> None:
        rc: int | None = None
        sock = self._sock
        try:
            if sock is not None:
                d = json.loads(_readline(sock, self._buf))
                if isinstance(d, dict) and isinstance(d.get("rc"), int) and not d.get("aborted"):
                    rc = int(d["rc"])          # 「aborted」= 代理在关（容器停 / 升级）：按断开处理，不当作业失败
        except (OSError, ValueError):
            rc = None
        if rc is None:
            self.lost = True
            mark_lost("connection lost")
            rc = LOST_RC
        self.returncode = rc
        self._done.set()
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def poll(self) -> int | None:
        return self.returncode if self._done.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired(self.args, timeout or 0)
        assert self.returncode is not None
        return self.returncode

    def kill(self) -> None:
        if self._done.is_set() or self._sock is None:
            return
        try:
            self._sock.sendall(b"kill\n")
        except OSError:
            pass

    def terminate(self) -> None:
        self.kill()

    def send_signal(self, _sig: int) -> None:
        self.kill()

    def _close_files(self) -> None:
        for f in (self.stdin, self.stdout, self.stderr):
            if f is not None:
                try:
                    f.close()
                except OSError:
                    pass

    # ── communicate：与 Popen 同语义（超时可再调；进程结束后取全部输出）──
    def communicate(self, input: bytes | None = None, timeout: float | None = None) -> tuple[Any, Any]:
        if self._comm is None:
            st: dict[str, Any] = {"out": [], "err": [], "threads": []}
            self._comm = st

            def _feed() -> None:
                assert self.stdin is not None
                try:
                    if input:
                        self.stdin.write(input)
                except (BrokenPipeError, ValueError, OSError):
                    pass
                finally:
                    try:
                        self.stdin.close()
                    except OSError:
                        pass

            def _drain(f: IO[bytes], into: list[bytes]) -> None:
                try:
                    while True:
                        chunk = f.read(65536)
                        if not chunk:
                            break
                        into.append(chunk)
                except (OSError, ValueError):
                    pass
                finally:
                    try:
                        f.close()
                    except OSError:
                        pass

            jobs: list[threading.Thread] = []
            if self.stdin is not None:
                jobs.append(threading.Thread(target=_feed, daemon=True))
            if self.stdout is not None:
                jobs.append(threading.Thread(target=_drain, args=(self.stdout, st["out"]), daemon=True))
            if self.stderr is not None:
                jobs.append(threading.Thread(target=_drain, args=(self.stderr, st["err"]), daemon=True))
            for t in jobs:
                t.start()
            st["threads"] = jobs
        self.wait(timeout)
        for t in self._comm["threads"]:
            t.join(timeout=10)       # 进程已结束：写端都关了，读线程马上读到 EOF
        out = b"".join(self._comm["out"]) if self.stdout is not None else None
        err = b"".join(self._comm["err"]) if self.stderr is not None else None
        return out, err

    def __enter__(self) -> RemoteProc:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._close_files()
        try:
            self.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.kill()


def popen(args: list[str], **kw: Any) -> RemoteProc:
    """与 subprocess.Popen(args, stdin=…, stdout=…, stderr=…) 同用法；连不上 / 被拒抛 RemoteError。"""
    allowed = {"stdin", "stdout", "stderr", "timeout"}
    extra = set(kw) - allowed
    if extra:
        raise TypeError(f"unsupported arguments for remote process: {sorted(extra)}")
    return RemoteProc(args, **kw)


def run(args: list[str], *, timeout: float, input: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    """跑完拿输出（同 subprocess.run(capture_output=True)）；超时杀掉后抛 subprocess.TimeoutExpired。"""
    p = RemoteProc(args, stdin=PIPE if input is not None else None, stdout=PIPE, stderr=PIPE, timeout=timeout)
    try:
        out, err = p.communicate(input=input, timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        raise
    rc = p.returncode if p.returncode is not None else LOST_RC
    return subprocess.CompletedProcess(args, rc, out or b"", err or b"")


# ── 后半：渲染容器能解哪些编码 / 有哪些滤镜 + 给系统页的摘要 ─────────────────────────────
_CAPS: dict[str, Any] = {"key": "", "val": None}


_DEC_LINE = re.compile(r"^\s*[VAS][.F][.S][.X][.B][.D]\s+(\w[\w.-]*)\s")
_FLT_LINE = re.compile(r"^\s*[T.][S.][C.]?\s+(\w[\w.-]*)\s+\S*->\S*")     # 9.0 起两位标记（7.x 三位·都认）


def _names(out: bytes, rx: re.Pattern[str]) -> frozenset[str]:
    names: set[str] = set()
    for line in out.decode("utf-8", "replace").splitlines():
        m = rx.match(line)
        if m:
            names.add(m.group(1))
    return frozenset(names)


def caps(force: bool = False) -> dict[str, frozenset[str]] | None:
    """渲染容器里 ffmpeg 的解码器 / 滤镜名（按「套接字 + 构建指纹」缓存：容器换了构建才重问）。不在 = None。"""
    if not available():
        return None
    inf = info() or {}
    raw_ff = inf.get("ffmpeg")
    ff: dict[str, Any] = raw_ff if isinstance(raw_ff, dict) else {}
    key = f"{sock_path()}|{ff.get('buildconf_sha256') or ff.get('version')}"
    with _LOCK:
        if not force and _CAPS["key"] == key and _CAPS["val"] is not None:
            return _CAPS["val"]  # type: ignore[no-any-return]
    try:
        d = run(["ffmpeg", "-hide_banner", "-decoders"], timeout=20)
        f = run(["ffmpeg", "-hide_banner", "-filters"], timeout=20)
    except (RemoteError, subprocess.TimeoutExpired, OSError):
        return None
    if d.returncode != 0 or f.returncode != 0:
        return None
    val = {"decoders": _names(d.stdout, _DEC_LINE), "filters": _names(f.stdout, _FLT_LINE)}
    if not val["decoders"]:
        return None
    with _LOCK:
        _CAPS.update(key=key, val=val)
    return val


def can_decode(codec: str) -> bool:
    """渲染容器在、而且它的 ffmpeg 有这个解码器（ProRes RAW 另看 prores_raw_allowed）。"""
    c = caps()
    return bool(c and codec in c["decoders"])


def has_filter(name: str) -> bool:
    c = caps()
    return bool(c and name in c["filters"])


# 商标归属说明（ProRes RAW 开放、前提是法律条文要弄好）：系统页「视频引擎」与将来的「开源许可」页各放一处完整说明；英 /
# 马译文在前端词典（frontend/src/VideoEngine.tsx 同一句·锁 test_v1020_render_probe）。法务定稿后替换这一句。
PRORES_TRADEMARK_NOTICE = "Apple ProRes 和 ProRes RAW 是 Apple Inc. 的商标；本产品与 Apple 无关联、未获 Apple 认可。"
_OFF = frozenset({"0", "off", "false", "no"})


def prores_raw_allowed() -> bool:
    """ProRes RAW 解码开不开。晚改口「要开放」→ 默认开；PRORES_RAW_DECODE=0（或 off / false / no）= 关：关着时 ProRes RAW 照
    旧「需要转码」+ 原做法、开着时传上来的老素材成片也按「需要转码」跳过。注意：开放不消除授权风险（Apple 称 FFmpeg 的
    ProRes RAW 实现未获授权·调研 I-11）——最终要律师判断。"""
    return (os.getenv("PRORES_RAW_DECODE") or "1").strip().lower() not in _OFF


def status() -> dict[str, Any]:
    """系统页 / 内容中心用的视频引擎摘要（不含路径与主机细节）：engine=render（增强版·渲染容器在）| local（标准版·main 自带
    ffmpeg）；hw=有试编通过的显卡编码；accel=谁在加速（nvidia / intel / amd / gpu / cpu·全设备适配）；tech=编码的专业
    名词（NVENC / VA-API / libx264…）；pro=能处理的专业素材（Log 自动还原 / APV / ProRes RAW 是否开放 / 4:2:2 显卡解码
    等·只在真实探测通过后为真）。"""
    out: dict[str, Any] = {"engine": "local", "configured": configured(), "available": False, "hw": False,
                           "family": "cpu", "label": "", "gpu": "", "accel": "", "tech": "", "hw_caps": {}, "pro": {}}
    if not available():
        return out
    c = caps() or {"decoders": frozenset(), "filters": frozenset()}
    hw: dict[str, Any] = {}
    try:
        from poc_pharma.shared import video_encoders as venc
        with venc.using("remote"):
            hw = venc.status()
    except Exception:  # noqa: BLE001 探测出错：按没有显卡显示
        hw = {}
    hc = {k: bool(v) for k, v in (hw.get("hw_caps") or {}).items()}
    out.update(engine="render", available=True, hw=bool(hw.get("hw")), family=str(hw.get("family") or "cpu"),
               label=str(hw.get("label") or ""), gpu=str(hw.get("gpu") or ""), hw_caps=hc,
               accel=str(hw.get("accel") or ("gpu" if hw.get("hw") else "cpu")), tech=str(hw.get("tech") or ""))
    out["pro"] = {
        "log_restore": "ocio" in c["filters"],
        "apv": "apv" in c["decoders"],
        "prores_raw": "prores_raw" in c["decoders"] and prores_raw_allowed(),
        "prores_raw_closed": "prores_raw" in c["decoders"] and not prores_raw_allowed(),
        "hevc_422_hw_dec": bool(hc.get("hevc_422_10_dec")),
        "h264_422_hw_dec": bool(hc.get("h264_422_10_dec")),
        "h264_10_hw_enc": bool(hc.get("h264_10_enc")),
        "hevc_422_hw_enc": bool(hc.get("hevc_422_10_enc")),
    }
    return out


__all__ = ["DEVNULL", "LOST_RC", "PIPE", "RemoteError", "RemoteProc", "available", "can_decode", "caps", "check_lost",
           "configured", "down", "has_filter", "info", "lost_since", "mark_lost", "popen", "prores_raw_allowed", "run",
           "sock_path", "status", "PRORES_TRADEMARK_NOTICE"]
