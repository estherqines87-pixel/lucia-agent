"""媒体外部程序的唯一启动口（S-A-07）。

主服务原来用 Debian 的 FFmpeg（7.1.5·16 条 HIGH·Debian 标 fix_deferred 不修·换成渲染容器那份自编 9.0.2·
`--disable-network`·本模块不变）直接解析**外来**文件（候选人简历图片 / 视频、渠道媒体、内容中心素材、微信语音）；原来
各处 `subprocess.run(["ffmpeg", …])` 起的子进程**继承主进程全部环境变量**——实例令牌、SOUL_TOKEN、数据库口令、
CONVO_ENC_KEY、飞书密钥……一份精心构造的媒体文件打穿 ffmpeg = 整台实例的钥匙到手。

本模块把所有 ffmpeg / ffprobe / exiftool（以及经同一口起的其它外部程序）关进同一个笼子：
  ① 环境清洗：子进程只拿 PATH / HOME=/tmp / LANG / TZ 等显式白名单（_KEEP），绝不继承任何密钥键（`*_TOKEN / *_KEY /
     *_SECRET / *PASS* / *_DSN / DATABASE_URL / REDIS_URL / ANTHROPIC* / SOUL* / CF_ACCESS* / FEISHU* / LARK* / WECOM* /
     TYPESAFE* / CONVO_ENC*`……白名单之外一个都不传）；
  ② 子进程起来之前（preexec_fn·fork 之后、exec 之前）：资源上限（内存 RLIMIT_DATA·文件大小·描述符·进程数·按超时折算的
     CPU 时间·不落 core）+ seccomp 拒绝名单（socket / socketpair = 不能联网；ptrace / process_vm_* / pidfd_* / kcmp = 不能摸
     别的进程；io_uring = 不能绕过逐个系统调用的检查；kill / tgkill 只许发给自己）。seccomp 过 execve 仍然保留，所以
     preexec 装完再 exec，正好把 ffmpeg 本体关进去（与媒体解码助手 media_worker/sandbox.py 同一套调用号表）；
  ③ 参数硬化（只加不改·已有的不重复加）：ffmpeg 一律 `-nostdin` + 每个 `-i` 输入前 `-protocol_whitelist file,pipe,crypto`
     （伪装成视频的播放列表不能让 ffmpeg 去读别的文件 / 联网）；ffprobe 同样加 `-protocol_whitelist`（ffprobe 不认 -nostdin·
     实测）；exiftool 一律 `-config ""` 在第一个（配置文件里能写 Perl）。这些都是输入侧的「只许怎么读」，输出逐字节与原来相同；
  ④ stdin 默认关（/dev/null·要喂管道的调用方显式给 PIPE）、cwd=/（相对路径写不出去·与解码助手同款）、close_fds、独立会话；
     超时由调用方传入（run 直接交给 subprocess.run；popen / 异步由调用方自己收尸，这里只按它折算 CPU 上限）。
主进程自己：service_base / main 启动时 `protect_process()` 把 PR_SET_DUMPABLE 置 0——同 uid 的子进程读不到
/proc/<主进程>/environ 与 /proc/<主进程>/mem。

笼子装不上（内核 / 运行时不支持 seccomp·一次性探测）→ 只做环境清洗 + 资源上限并记一次日志；`MEDIA_SUBPROCESS_SECCOMP=required`
时改为拒起（fail-closed）。`MEDIA_SUBPROCESS_SECCOMP=0` 运维应急关掉 seccomp（环境清洗永不关）。
不是媒体工具的（nvidia-smi / vainfo 之类探测设备的）经本口起时只做环境清洗 + 资源上限，不装 seccomp（它们要摸驱动）。
与 media_worker（PyAV / pillow-heif 解码助手·自己在进程内装笼子·禁写文件禁 execve）不是一回事：那边一字不动。
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import platform
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from poc_pharma.media_worker import sandbox as _sb

log = logging.getLogger("lucia.media_subprocess")

MEDIA_TOOLS = frozenset({"ffmpeg", "ffprobe", "exiftool"})
PROTOCOLS = "file,pipe,crypto"
_NICE = ("nice", "ionice")

# 子进程能拿到的环境变量（显式白名单·没有一项是密钥）。HOME 固定 /tmp（不在这里·见 child_env）。
_KEEP: tuple[str, ...] = (
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "LD_LIBRARY_PATH",
    "FONTCONFIG_PATH", "FONTCONFIG_FILE", "XDG_CACHE_HOME",
    "LIBVA_DRIVER_NAME", "LIBVA_DRIVERS_PATH", "VDPAU_DRIVER",
    "NVIDIA_VISIBLE_DEVICES", "NVIDIA_DRIVER_CAPABILITIES", "CUDA_VISIBLE_DEVICES",
    "MALLOC_ARENA_MAX", "OMP_NUM_THREADS",
)
# 名字里带这些字样的键一律当密钥（白名单之外本来就不传；这是给 child_env(extra=…) 与测试用的第二道判定）
_SECRET_MARKERS = ("TOKEN", "KEY", "SECRET", "PASS", "DSN", "DATABASE_URL", "REDIS_URL", "ANTHROPIC", "SOUL",
                   "CF_ACCESS", "FEISHU", "LARK", "WECOM", "TYPESAFE", "CONVO_ENC", "CREDENTIAL", "AUTH", "COOKIE")

# seccomp 拒绝名单（调用号来自 media_worker/sandbox.DENY·两种架构）+ kcmp（比较别的进程的描述符 / 内存·sandbox 没列）
_DENY_NAMES = ("socket", "socketpair", "ptrace", "process_vm_readv", "process_vm_writev", "pidfd_getfd",
               "pidfd_open", "pidfd_send_signal", "tkill", "io_uring_setup", "io_uring_enter", "io_uring_register",
               "process_madvise")
_EXTRA_DENY: dict[str, dict[str, int]] = {"x86_64": {"kcmp": 312}, "aarch64": {"kcmp": 272}}

_PR_SET_DUMPABLE, _PR_GET_DUMPABLE, _PR_SET_SECCOMP, _PR_SET_NO_NEW_PRIVS = 4, 3, 22, 38
_SECCOMP_MODE_FILTER = 2


class _SockFilter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint)]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_SockFilter))]


def _libc() -> Any:
    """libc（只在 Linux 解析一次·prctl 原型钉死）。非 Linux → None。"""
    if not sys.platform.startswith("linux"):
        return None
    lib: Any = ctypes.CDLL(None, use_errno=True)
    lib.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    lib.prctl.restype = ctypes.c_int
    return lib


_LIBC: Any = _libc()


# ══════════ 参数硬化 ══════════
def tool_index(argv: Sequence[str]) -> int:
    """真正的程序在 argv 的第几位（跳过 nice / ionice 前缀及其数字选项）。空命令 → -1。"""
    i = 0
    n = len(argv)
    while i < n and os.path.basename(str(argv[i])) in _NICE:
        i += 1
        while i < n and (str(argv[i]).startswith("-") or str(argv[i]).lstrip("-").isdigit()):
            i += 1
    return i if i < n else -1


def tool_name(argv: Sequence[str]) -> str:
    i = tool_index(argv)
    return os.path.basename(str(argv[i])) if i >= 0 else ""


def harden(argv: Sequence[str]) -> list[str]:
    """只加不改：ffmpeg 补 -nostdin 与每个输入的 -protocol_whitelist；ffprobe 补 -protocol_whitelist；exiftool 补 -config ""。
    已经有的一个字不动（harden(harden(x)) == harden(x)）。不是这三个程序 → 原样返回。"""
    args = [str(a) for a in argv]
    i = tool_index(args)
    if i < 0:
        return args
    tool = os.path.basename(args[i])
    if tool == "ffmpeg":
        if "-nostdin" not in args[i + 1:]:
            args.insert(i + 1, "-nostdin")
        out = args[:i + 1]
        seg_has = False
        for tok in args[i + 1:]:
            if tok == "-i":
                if not seg_has:
                    out += ["-protocol_whitelist", PROTOCOLS]
                out.append(tok)
                seg_has = False
                continue
            if tok == "-protocol_whitelist":
                seg_has = True
            out.append(tok)
        return out
    if tool == "ffprobe":
        if "-protocol_whitelist" not in args[i + 1:]:
            args[i + 1:i + 1] = ["-protocol_whitelist", PROTOCOLS]
        return args
    if tool == "exiftool" and args[i + 1:i + 3] != ["-config", ""]:
        args[i + 1:i + 1] = ["-config", ""]
    return args


# ══════════ 环境清洗 ══════════
def is_secret_key(name: str) -> bool:
    up = name.upper()
    return any(m in up for m in _SECRET_MARKERS)


def child_env(extra: Mapping[str, Any] | None = None) -> dict[str, str]:
    """子进程环境：白名单里主进程有的 + 调用方显式给的非密钥键；HOME 固定 /tmp。"""
    env: dict[str, str] = {}
    for k in _KEEP:
        v = os.environ.get(k)
        if v is not None and not is_secret_key(k):
            env[k] = v
    for k, v in (extra or {}).items():
        ks = str(k)
        if ks and ks != "HOME" and not is_secret_key(ks):
            env[ks] = str(v)
    env["HOME"] = "/tmp"
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.setdefault("LANG", "C.UTF-8")
    return env


# ══════════ 资源上限 ══════════
def _int_env(name: str, default: int) -> int:
    try:
        return int((os.getenv(name) or "").strip() or default)
    except ValueError:
        return default


def _meminfo_mb() -> int:
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for ln in fh:
                if ln.startswith("MemTotal:"):
                    return int(ln.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _cgroup_limit_mb() -> int:
    for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            with open(p, encoding="ascii") as fh:
                raw = fh.read().strip()
        except OSError:
            continue
        if raw.isdigit() and int(raw) < (1 << 50):
            return int(raw) // (1 << 20)
    return 0


_MEM_LOCK = threading.Lock()
_MEM_MB: list[int] = []


def mem_limit_mb() -> int:
    """一个媒体子进程最多用多少内存（MB·RLIMIT_DATA）：MEDIA_SUBPROCESS_MEM_MB 显式指定（0 = 不限）；
    否则按容器上限 / 宿主内存的 85%，不低于 1024。算不出 → 0（不限）。"""
    with _MEM_LOCK:
        if _MEM_MB:
            return _MEM_MB[0]
        v = _int_env("MEDIA_SUBPROCESS_MEM_MB", -1)
        if v < 0:
            cands = [x for x in (_meminfo_mb(), _cgroup_limit_mb()) if x > 0]
            v = max(1024, int(min(cands) * 0.85)) if cands else 0
        _MEM_MB.append(v)
        return v


def limits(timeout: float | None) -> list[tuple[int, int]]:
    """在父进程里算好的 (RLIMIT_*, 值)：子进程 preexec 里只做 setrlimit。"""
    import resource
    out: list[tuple[int, int]] = [(resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, _int_env("MEDIA_SUBPROCESS_NOFILE", 1024))]
    mem = mem_limit_mb()
    if mem > 0:
        out.append((resource.RLIMIT_DATA, mem << 20))
    fs = _int_env("MEDIA_SUBPROCESS_FSIZE_MB", 32768)
    if fs > 0:
        out.append((resource.RLIMIT_FSIZE, fs << 20))
    nproc = _int_env("MEDIA_SUBPROCESS_NPROC", 4096)
    if nproc > 0:
        out.append((resource.RLIMIT_NPROC, nproc))
    if timeout is not None and timeout > 0:
        out.append((resource.RLIMIT_CPU, int(float(timeout) * max(1, os.cpu_count() or 1)) + 60))
    return out


def _apply_limits(lim: list[tuple[int, int]]) -> None:   # pragma: no cover - 在子进程里执行
    import resource
    for kind, val in lim:
        try:
            _soft, hard = resource.getrlimit(kind)
            v = val if hard == resource.RLIM_INFINITY else min(val, hard)
            resource.setrlimit(kind, (v, v))
        except (ValueError, OSError):
            pass


# ══════════ seccomp ══════════
def program(machine: str, pid: int) -> list[tuple[int, int, int, int]]:
    """BPF 过滤程序（同 sandbox.program 的骨架：架构不对 → 杀；x32 → EPERM；拒绝名单 → EPERM；kill/tgkill 只许发给自己）。
    不像解码助手那样禁写文件 / 禁 execve：ffmpeg 要写输出、要被 exec 进来。不认识的架构 → ValueError。"""
    m = _sb.arch_of(machine)
    if not m:
        raise ValueError(f"unsupported arch {machine}")
    nrs = sorted({_sb.DENY[m][n] for n in _DENY_NAMES} | set(_EXTRA_DENY[m].values()))
    p: list[tuple[int, int, int, int]] = [
        (_sb._LD, 0, 0, 4), (_sb._JEQ, 1, 0, _sb.AUDIT_ARCH[m]), (_sb._RET, 0, 0, _sb.RET_KILL),
        (_sb._LD, 0, 0, 0)]
    if m == "x86_64":
        p += [(_sb._JGE, 0, 1, 0x40000000), (_sb._RET, 0, 0, _sb.RET_ERRNO | _sb.EPERM)]
    for nr in nrs:
        p += [(_sb._JEQ, 0, 1, nr), (_sb._RET, 0, 0, _sb.RET_ERRNO | _sb.EPERM)]
    for nr in _sb.SIGNAL_CALLS[m]:
        p += [(_sb._JEQ, 0, 6, nr), (_sb._LD, 0, 0, 20), (_sb._JEQ, 0, 2, 0), (_sb._LD, 0, 0, 16),
              (_sb._JEQ, 1, 0, pid), (_sb._RET, 0, 0, _sb.RET_ERRNO | _sb.EPERM), (_sb._RET, 0, 0, _sb.RET_ALLOW)]
    p.append((_sb._RET, 0, 0, _sb.RET_ALLOW))
    return p


def _install_seccomp(machine: str) -> None:   # pragma: no cover - 在子进程里执行
    prog = program(machine, os.getpid())
    arr = (_SockFilter * len(prog))(*[_SockFilter(c, jt, jf, k) for (c, jt, jf, k) in prog])
    fprog = _SockFprog(len(prog), arr)
    if _LIBC.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS failed")
    if _LIBC.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.addressof(fprog), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_SECCOMP failed")


def seccomp_mode() -> str:
    """MEDIA_SUBPROCESS_SECCOMP：1（默认·装得上就装）/ 0（关）/ required（装不上拒起）。"""
    v = (os.getenv("MEDIA_SUBPROCESS_SECCOMP", "1") or "1").strip().lower()
    if v in ("0", "off", "false", "no"):
        return "off"
    return "required" if v == "required" else "auto"


_SC_LOCK = threading.Lock()
_SC: dict[str, Any] = {}


def seccomp_available() -> bool:
    """本机能不能给子进程装 seccomp（一次性探测：真起一个 /bin/true 装笼子看活不活）。关了 / 非 Linux / 架构不认 → False。"""
    with _SC_LOCK:
        if "ok" in _SC:
            return bool(_SC["ok"])
        ok = False
        why = ""
        if seccomp_mode() == "off":
            why = "MEDIA_SUBPROCESS_SECCOMP=0"
        elif _LIBC is None:
            why = "not linux"
        elif not _sb.arch_of(platform.machine()):
            why = f"arch {platform.machine()}"
        else:
            machine = platform.machine()
            probe = ["/bin/true"] if os.path.isfile("/bin/true") else [sys.executable, "-I", "-S", "-c", "pass"]
            try:
                r = subprocess.run(probe, preexec_fn=lambda: _install_seccomp(machine), env=child_env(),  # nosec B603 - 固定程序·参数数组·不经 shell
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=30, close_fds=True, cwd="/", check=False)
                ok = r.returncode == 0
                why = "" if ok else f"probe exit {r.returncode}"
            except (OSError, subprocess.SubprocessError) as exc:
                why = f"{type(exc).__name__}: {exc}"[:200]
        _SC["ok"], _SC["why"] = ok, why
        if not ok:
            log.warning("media sandbox: seccomp unavailable (%s); subprocesses get env scrub + rlimits only", why)
        return ok


def reset_for_tests() -> None:
    with _SC_LOCK:
        _SC.clear()
    with _MEM_LOCK:
        _MEM_MB.clear()


# ══════════ 启动 ══════════
def _preexec(cage: bool, timeout: float | None) -> Callable[[], None]:
    lim = limits(timeout)
    machine = platform.machine()

    def _child() -> None:   # pragma: no cover - 在子进程里执行
        _apply_limits(lim)
        if cage:
            _install_seccomp(machine)
    return _child


def _chain(a: Callable[[], None], b: Callable[[], None]) -> Callable[[], None]:
    def _both() -> None:   # pragma: no cover - 在子进程里执行
        a()
        b()
    return _both


def prepare(cmd: Sequence[str], kw: dict[str, Any], timeout: float | None, cage: bool | None) -> tuple[list[str], dict[str, Any]]:
    """参数硬化 + 子进程参数（env / cwd / stdin / preexec…）。cage=None → 是媒体工具才装 seccomp。"""
    if kw.get("shell"):
        raise ValueError("shell=True is not allowed for media subprocesses")
    argv = harden(cmd)
    if not argv:
        raise ValueError("empty command")
    caged = (tool_name(argv) in MEDIA_TOOLS) if cage is None else bool(cage)
    if caged and not seccomp_available():
        if seccomp_mode() == "required":
            raise RuntimeError("media sandbox unavailable (MEDIA_SUBPROCESS_SECCOMP=required)")
        caged = False
    out = dict(kw)
    out["env"] = child_env(out.get("env"))
    out.setdefault("close_fds", True)
    out.setdefault("start_new_session", True)
    out.setdefault("cwd", "/")
    if "input" not in out:
        out.setdefault("stdin", subprocess.DEVNULL)
    pre = _preexec(caged, timeout)
    user = out.get("preexec_fn")
    out["preexec_fn"] = pre if user is None else _chain(pre, user)
    return argv, out


def run(cmd: Sequence[str], *, timeout: float | None = None, cage: bool | None = None,
        **kw: Any) -> subprocess.CompletedProcess[Any]:
    """同 subprocess.run（capture_output / input / check / text… 原样透传），只是进了笼子。
    程序不存在照样抛 FileNotFoundError；超时照样抛 subprocess.TimeoutExpired（子进程被杀）。"""
    argv, kw2 = prepare(cmd, kw, timeout, cage)
    return subprocess.run(argv, timeout=timeout, **kw2)  # nosec B603 - 参数数组·不经 shell·环境已清洗


def popen(cmd: Sequence[str], *, timeout: float | None = None, cage: bool | None = None, **kw: Any) -> subprocess.Popen[Any]:
    """同 subprocess.Popen。timeout 只用来折算 CPU 时间上限（墙钟超时由调用方自己管）。"""
    argv, kw2 = prepare(cmd, kw, timeout, cage)
    return subprocess.Popen(argv, **kw2)  # nosec B603 - 参数数组·不经 shell·环境已清洗


async def create_subprocess_exec(*cmd: str, timeout: float | None = None, cage: bool | None = None,
                                 **kw: Any) -> asyncio.subprocess.Process:
    """同 asyncio.create_subprocess_exec。"""
    argv, kw2 = prepare(cmd, kw, timeout, cage)
    return await asyncio.create_subprocess_exec(*argv, **kw2)


# ══════════ 主进程自保 ══════════
def dumpable() -> int:
    """PR_GET_DUMPABLE（0 = 同 uid 的别的进程读不到本进程 /proc 下的 environ / mem）。非 Linux / 读不到 → -1。"""
    if _LIBC is None:
        return -1
    try:
        return int(_LIBC.prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0))
    except Exception:  # noqa: BLE001
        return -1


def protect_process() -> bool:
    """主进程启动时调：PR_SET_DUMPABLE=0。失败只记日志（纯标准库 ctypes·非 Linux 直接 False）。"""
    if _LIBC is None:
        return False
    try:
        if _LIBC.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
            log.warning("PR_SET_DUMPABLE failed: errno %s", ctypes.get_errno())
            return False
        return True
    except Exception as exc:  # noqa: BLE001 设不上不影响启动
        log.warning("PR_SET_DUMPABLE failed: %s", type(exc).__name__)
        return False


def status() -> dict[str, Any]:
    """诊断用：笼子装不装得上、内存上限、主进程 dumpable。"""
    return {"seccomp": seccomp_available(), "seccomp_mode": seccomp_mode(), "why": _SC.get("why", ""),
            "mem_mb": mem_limit_mb(), "dumpable": dumpable(), "protocols": PROTOCOLS}


__all__ = ["MEDIA_TOOLS", "PROTOCOLS", "child_env", "create_subprocess_exec", "dumpable", "harden", "is_secret_key",
           "limits", "mem_limit_mb", "popen", "prepare", "program", "protect_process", "run", "seccomp_available",
           "seccomp_mode", "status", "tool_index", "tool_name"]
