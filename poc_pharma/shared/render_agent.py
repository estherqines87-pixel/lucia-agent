"""渲染容器里的作业代理（只用 Python 标准库·随渲染镜像单独分发，也可在开发机上直接跑）。

在一个 Unix 套接字上接收 main 发来的 ffmpeg / ffprobe 作业，用本容器里的自编 FFmpeg 执行。
容器本身不联网（network_mode: none）、只读根、零密钥，只挂素材目录（与 main 同一路径）和放套接字的小卷。

协议（一个连接 = 一个作业；所有消息都是一行 JSON，以 \\n 结尾）：
  main → 代理（第一行，同一次 sendmsg 用 SCM_RIGHTS 附 0~3 个文件描述符，顺序与 "fds" 一致）：
      {"v": 1, "op": "run", "argv": ["ffmpeg", ...], "fds": ["stdin", "stdout", "stderr"], "timeout": 秒}
      {"v": 1, "op": "info"}
  代理 → main：
      run：先回 {"ok": true, "pid": 123}（或 {"ok": false, "error": "..."} 后断开）；进程结束再回 {"rc": 0, "secs": 1.23}
      info：回一行能力摘要（版本 / buildconf 指纹 / 许可档 / 设备 / 显卡）后断开
  main 中途发一行 "kill"，或者直接断开连接 → 代理立刻杀掉这个进程（进程生命周期绑在连接上，不会留孤儿进程）。

为什么传文件描述符而不是转发数据：子进程直接读写 main 那边的管道 / 日志文件，帧数据不经过本代理复制
（1080p 每帧 6MB、4K 16 位每帧 50MB），也就没有额外的缓冲与背压问题；进程的退出码与停止仍由本代理负责。

参数检查（纵深防御；真正的边界是容器本身）：只认 ffmpeg / ffprobe；参数里出现的绝对路径必须在 RENDER_AGENT_ROOTS
之内（另放行 /dev/null 与 /dev/dri/*）；除 pipe:/file: 以外的协议一律拒；拒 concat / hls / dash / tee 这类会去读别的
文件的格式；子进程的工作目录是一个空的临时目录、环境变量只给最少几项。

env：RENDER_AGENT_SOCK（默认 /var/spool/qk/content/_render/agent.sock·放在两边都挂着的素材目录里）·RENDER_AGENT_ROOTS（冒号分隔·默认 /var/spool/qk/content）
     RENDER_FFMPEG / RENDER_FFPROBE（默认 PATH 里的 ffmpeg / ffprobe）·RENDER_AGENT_MAX_JOBS（同时最多几个进程·默认 24）
     RENDER_AGENT_MAX_JOB_S（单个作业最长秒数·默认 6 小时）·RENDER_BUILDINFO（构建信息文件）
命令行：无参数 = 开始服务；--health = 连自己的套接字问一次 info（容器健康检查）；--selftest = 只检查环境不服务。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import socket
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

PROTO = 1
MAX_HEADER = 256 * 1024
MAX_ARGS = 512
MAX_ARG_LEN = 64 * 1024
FD_NAMES = ("stdin", "stdout", "stderr")
TOOLS = ("ffmpeg", "ffprobe")
ALLOWED_DEV = re.compile(r"^/dev/(null|dri/renderD\d+|dri/card\d+)$")
DENY_FORMATS = frozenset({"concat", "hls", "dash", "tee", "fifo", "rtp", "rtsp", "sdp", "smoothstreaming"})
ALLOWED_SCHEMES = frozenset({"pipe", "file"})
_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
# 绝对路径候选：在开头，或紧跟在 = : , ; 引号 空白 [ 之后的「/…」（滤镜参数里的 file=/x、movie=/x 也查得到）
_ABS = re.compile(r"""(?:^|(?<=[=:,;'"\s\[]))(/[^\s:,;'"\]\\]*)""")
# OpenColorIO 的内置配置写法（ocio://studio-config-latest），不是路径
_OCIO_URI = re.compile(r"ocio\\?://[A-Za-z0-9_.-]+")
BUILDINFO_DEFAULT = "/opt/lucia-ffmpeg/share/lucia-render/BUILDINFO.json"


class JobRejectedError(ValueError):
    """作业不合规（给 main 看的原因，不含主机细节）。"""


# ── 配置 ────────────────────────────────────────────────────────────────
def sock_path() -> str:
    return (os.getenv("RENDER_AGENT_SOCK") or "/var/spool/qk/content/_render/agent.sock").strip()


def roots() -> list[str]:
    raw = os.getenv("RENDER_AGENT_ROOTS") or "/var/spool/qk/content"
    out = []
    for r in raw.split(":"):
        r = r.strip()
        if r and os.path.isabs(r):
            out.append(os.path.realpath(r))
    return out


def tool_path(name: str) -> str:
    env = os.getenv("RENDER_FFMPEG" if name == "ffmpeg" else "RENDER_FFPROBE")
    if env and env.strip():
        return env.strip()
    for d in (os.getenv("PATH") or "").split(os.pathsep):
        p = os.path.join(d, name)
        if d and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return name


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


# ── 参数检查 ─────────────────────────────────────────────────────────────
def _under(path: str, allowed: list[str]) -> bool:
    if ALLOWED_DEV.match(path):
        return True
    real = os.path.realpath(path)
    for r in allowed:
        try:
            if os.path.commonpath([real, r]) == r:
                return True
        except ValueError:
            continue
    return False


def validate(argv: Any, allowed: list[str] | None = None) -> list[str]:
    """检查一条作业命令；不合规抛 JobRejectedError。返回把 argv[0] 换成本容器程序绝对路径后的命令。"""
    if not isinstance(argv, list) or not argv or len(argv) > MAX_ARGS:
        raise JobRejectedError("argv must be a non-empty list")
    if not all(isinstance(a, str) for a in argv):
        raise JobRejectedError("argv items must be strings")
    if argv[0] not in TOOLS:
        raise JobRejectedError("only ffmpeg / ffprobe")
    allowed = roots() if allowed is None else allowed
    total = 0
    for i, a in enumerate(argv):
        total += len(a)
        if "\x00" in a or len(a) > MAX_ARG_LEN or total > MAX_HEADER:
            raise JobRejectedError("argument too long or contains NUL")
        if i == 0:
            continue
        m = _SCHEME.match(a)
        if m and m.group(1).lower() not in ALLOWED_SCHEMES and len(m.group(1)) > 1:
            raise JobRejectedError(f"protocol not allowed: {m.group(1)}")
        if a.startswith("file:"):
            a = a[5:]
        if argv[i - 1] == "-f" and a.lower() in DENY_FORMATS:
            raise JobRejectedError(f"format not allowed: {a}")
        for p in _ABS.findall(_OCIO_URI.sub("", a)):
            if not _under(p, allowed):
                raise JobRejectedError("path outside allowed roots")
    return [tool_path(argv[0]), *argv[1:]]


# ── 能力摘要（info）─────────────────────────────────────────────────────
_STATIC: dict[str, Any] = {}
_GPU_CACHE: dict[str, Any] = {"at": 0.0, "val": {}}


def _run_quiet(cmd: list[str], timeout: float = 15) -> str:
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else ""


def _static_info() -> dict[str, Any]:
    if _STATIC:
        return _STATIC
    ff = tool_path("ffmpeg")
    ver = (_run_quiet([ff, "-hide_banner", "-version"]).splitlines() or [""])[0]
    bc = _run_quiet([ff, "-hide_banner", "-buildconf"])
    m = re.search(r"ffmpeg version n?(\d+)\.(\d+)", ver)
    bi: dict[str, Any] = {}
    try:
        with open(os.getenv("RENDER_BUILDINFO") or BUILDINFO_DEFAULT, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            bi = {k: loaded.get(k) for k in ("tier", "arch", "ffmpeg", "nv_codec_headers", "opencolorio",
                                             "buildconf_sha256")}
    except (OSError, ValueError):
        bi = {}
    _STATIC.update({"version": ver, "major": int(m.group(1)) if m else 0, "minor": int(m.group(2)) if m else 0,
                    "buildconf_sha256": hashlib.sha256(bc.encode()).hexdigest() if bc else "",
                    "license": "gpl" if "--enable-gpl" in bc else ("lgpl" if bc else ""), "build": bi})
    return _STATIC


def _nvidia_smi() -> str | None:
    for d in [*(os.getenv("PATH") or "").split(os.pathsep), "/usr/lib/wsl/lib", "/usr/bin"]:
        p = os.path.join(d, "nvidia-smi") if d else ""
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def devices() -> dict[str, Any]:
    import glob
    dri = sorted(glob.glob("/dev/dri/renderD*"))
    nv = os.path.exists("/dev/nvidiactl") or os.path.exists("/dev/nvidia0")
    dxg = os.path.exists("/dev/dxg") and _nvidia_smi() is not None
    return {"nvidia": bool(nv or dxg), "wsl_dxg": bool(dxg), "dri": dri, "darwin": False}


def _gpu() -> dict[str, Any]:
    now = time.monotonic()
    if now - float(_GPU_CACHE["at"]) < 60 and _GPU_CACHE["at"]:
        return dict(_GPU_CACHE["val"])
    val: dict[str, Any] = {}
    smi = _nvidia_smi()
    if smi:
        out = _run_quiet([smi, "--query-gpu=name,driver_version,compute_cap", "--format=csv,noheader"], 10)
        parts = [x.strip() for x in (out.strip().splitlines() or [""])[0].split(",")]
        if parts and parts[0]:
            cc: float | None = None
            try:
                cc = float(parts[2]) if len(parts) > 2 else None
            except ValueError:
                cc = None
            val = {"vendor": "nvidia", "name": parts[0], "driver": parts[1] if len(parts) > 1 else "", "cc": cc}
    _GPU_CACHE.update(at=now, val=val)
    return dict(val)


def info(server: Any = None) -> dict[str, Any]:
    return {"ok": True, "agent": PROTO, "ffmpeg": _static_info(), "devices": devices(), "gpu": _gpu(),
            "roots": roots(), "busy": getattr(server, "busy", 0), "max_jobs": getattr(server, "max_jobs", 0)}


# ── 服务 ────────────────────────────────────────────────────────────────
def _send(sock: socket.socket, obj: dict[str, Any]) -> None:
    sock.sendall((json.dumps(obj, ensure_ascii=False) + "\n").encode())


def _child_env() -> dict[str, str]:
    keep = ("PATH", "LANG", "LC_ALL", "TZ", "LD_LIBRARY_PATH")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    return env


def _close_all(fds: list[int]) -> None:
    for fd in fds:
        try:
            os.close(fd)
        except OSError:
            pass


class _Handler(socketserver.BaseRequestHandler):
    server: _Server

    def handle(self) -> None:
        sock: socket.socket = self.request
        fds: list[int] = []
        try:
            sock.settimeout(10)
            data, fds, _flags, _addr = socket.recv_fds(sock, MAX_HEADER + 1, len(FD_NAMES))
            while b"\n" not in data and data and len(data) <= MAX_HEADER:
                more = sock.recv(MAX_HEADER + 1 - len(data))
                if not more:
                    break
                data += more
            line = data.split(b"\n", 1)[0]
            if len(line) > MAX_HEADER:
                raise JobRejectedError("header too large")
            req = json.loads(line.decode("utf-8"))
            if not isinstance(req, dict) or req.get("v") != PROTO:
                raise JobRejectedError("bad protocol version")
            if req.get("op") == "info":
                _close_all(fds)
                fds = []
                _send(sock, info(self.server))
                return
            if req.get("op") != "run":
                raise JobRejectedError("unknown op")
            self._run(sock, req, fds)
        except (JobRejectedError, ValueError, UnicodeDecodeError) as e:
            _close_all(fds)
            try:
                _send(sock, {"ok": False, "error": str(e)[:300]})
            except OSError:
                pass
        except OSError:
            _close_all(fds)

    def _run(self, sock: socket.socket, req: dict[str, Any], fds: list[int]) -> None:
        names = req.get("fds") or []
        if not isinstance(names, list) or len(names) != len(fds) or len(set(names)) != len(names) \
                or any(n not in FD_NAMES for n in names):
            raise JobRejectedError("fds do not match header")
        cmd = validate(req.get("argv"), self.server.roots)
        tmo = req.get("timeout")
        limit = float(self.server.max_job_s)
        timeout = min(limit, float(tmo)) if isinstance(tmo, (int, float)) and tmo > 0 else limit
        by_name = dict(zip(names, fds, strict=True))
        if not self.server.slots.acquire(timeout=30):
            raise JobRejectedError("render agent busy")
        proc: subprocess.Popen[bytes] | None = None
        try:
            try:
                proc = subprocess.Popen(
                    cmd, cwd=self.server.workdir, env=_child_env(), close_fds=True, start_new_session=True,
                    stdin=by_name.get("stdin", subprocess.DEVNULL), stdout=by_name.get("stdout", subprocess.DEVNULL),
                    stderr=by_name.get("stderr", subprocess.DEVNULL))
            except OSError as e:
                raise JobRejectedError(f"spawn failed: {type(e).__name__}") from e
            finally:
                _close_all(fds)          # 子进程已经拿到了；本代理不留副本（否则对端读不到 EOF）
                fds.clear()              # 调用方的同一个列表：清空，免得出错路径再关一次（编号可能已被别的线程复用）
            with self.server.lock:
                self.server.busy += 1
                self.server.procs.add(proc)
            t0 = time.monotonic()
            _send(sock, {"ok": True, "pid": proc.pid})
            watch = threading.Thread(target=self._watch, args=(sock, proc), daemon=True)
            watch.start()
            try:
                rc = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait()
            done: dict[str, Any] = {"rc": rc, "secs": round(time.monotonic() - t0, 3)}
            if self.server.closing:
                done["aborted"] = "agent_shutdown"     # 不是作业自己失败：main 据此把这一段改本机重做
            try:
                _send(sock, done)
            except OSError:
                pass
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        finally:
            if proc is not None:
                with self.server.lock:
                    self.server.busy -= 1
                    self.server.procs.discard(proc)
            self.server.slots.release()

    @staticmethod
    def _watch(sock: socket.socket, proc: subprocess.Popen[bytes]) -> None:
        """等对端的「kill」或断开：两者都立刻杀进程。进程自己结束后这里随连接关闭退出。"""
        try:
            sock.settimeout(None)
            buf = b""
            while proc.poll() is None:
                chunk = sock.recv(64)
                if not chunk:
                    break
                buf = (buf + chunk)[-64:]
                if b"kill" in buf:
                    break
        except OSError:
            pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, path: str) -> None:
        self.lock = threading.Lock()
        self.closing = False
        self.busy = 0
        self.procs: set[subprocess.Popen[bytes]] = set()
        self.max_jobs = _int_env("RENDER_AGENT_MAX_JOBS", 24, 1, 256)
        self.max_job_s = _int_env("RENDER_AGENT_MAX_JOB_S", 6 * 3600, 10, 7 * 24 * 3600)
        self.slots = threading.BoundedSemaphore(self.max_jobs)
        self.roots = roots()
        self.workdir = tempfile.mkdtemp(prefix="render-agent-")
        if os.path.exists(path) and stat.S_ISSOCK(os.lstat(path).st_mode):
            os.unlink(path)          # 上次没正常退出留下的套接字文件
        old = os.umask(0o177)
        try:
            super().__init__(path, _Handler)
        finally:
            os.umask(old)
        os.chmod(path, 0o600)

    def kill_all(self) -> None:
        with self.lock:
            self.closing = True
            procs = list(self.procs)
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass


def make_server(path: str | None = None) -> _Server:
    """建好并监听（还没开始接作业）。测试里：srv = make_server(p)；线程里跑 srv.serve_forever()；用完 stop(srv)。"""
    path = path or sock_path()
    os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
    srv = _Server(path)
    _static_info()
    return srv


def stop(srv: _Server) -> None:
    path = srv.server_address
    srv.shutdown()
    srv.kill_all()
    srv.server_close()
    try:
        if isinstance(path, str):
            os.unlink(path)
    except OSError:
        pass


def serve(path: str | None = None) -> None:
    """起服务（阻塞到收到 SIGTERM / SIGINT）。退出时杀掉全部在跑的进程、删掉套接字文件。"""
    path = path or sock_path()
    srv = make_server(path)
    try:
        srv.serve_forever(poll_interval=0.5)
    finally:
        srv.kill_all()
        srv.server_close()
        try:
            os.unlink(path)
        except OSError:
            pass


def health(path: str | None = None, timeout: float = 5.0) -> bool:
    path = path or sock_path()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall(json.dumps({"v": PROTO, "op": "info"}).encode() + b"\n")
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
        d = json.loads(buf.split(b"\n", 1)[0] or b"{}")
        return bool(isinstance(d, dict) and d.get("ok") and (d.get("ffmpeg") or {}).get("major"))
    except (OSError, ValueError):
        return False


def selftest() -> bool:
    st = _static_info()
    ok = bool(st.get("major")) and bool(roots())
    print(json.dumps({"selftest": ok, "ffmpeg": st.get("version"), "license": st.get("license")}, ensure_ascii=False))
    return ok


def main(argv: list[str]) -> int:
    if "--health" in argv:
        return 0 if health() else 1
    if "--selftest" in argv:
        return 0 if selftest() else 1
    def _term(_sig: int, _frm: Any) -> None:
        raise SystemExit(0)        # serve() 的 finally 负责杀子进程、删套接字

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    print(f"render agent: {sock_path()} roots={roots()} ffmpeg={_static_info().get('version')}", flush=True)
    serve()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
