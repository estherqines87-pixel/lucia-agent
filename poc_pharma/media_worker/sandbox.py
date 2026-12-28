"""媒体解码助手的「笼子」（只用标准库·不含任何解码库）：资源上限 + seccomp 过滤。

由 worker.py 在读第一条请求之前调用（按文件路径加载，不经 poc_pharma 包）；测试也可以直接 import 本模块，
在子进程里装上过滤再试做被禁止的事，核对真被拦住。

seccomp 过滤（Linux x86_64 / aarch64·一律「拒绝名单」，名单外照常放行）：
  · 建网络套接字 socket / socketpair → EPERM（= 不联网；助手只有父进程给的两根管道）；
  · 执行别的程序 execve / execveat → EPERM；
  · 以写方式打开（O_WRONLY / O_RDWR / O_CREAT / O_TRUNC / O_APPEND）→ EACCES；creat / openat2 / 删除 / 改名 /
    建目录 / 硬链接 / 符号链接 / truncate / chmod → EPERM；
  · ptrace / process_vm_readv / process_vm_writev / pidfd_getfd（读写或偷别的进程的内存与描述符）→ EPERM；
  · kill / tgkill 只许发给自己（第一个参数 = 本进程号），tkill / pidfd_send_signal / pidfd_open → EPERM；
  · io_uring（能绕过上面逐个系统调用的检查）→ EPERM；
  · 架构不对 → 杀进程；x86_64 上的 x32 调用号 → EPERM。
系统调用号取自内核头文件 asm/unistd_64.h（x86_64）与 asm-generic/unistd.h（aarch64）。
"""
from __future__ import annotations

import os
import threading
from typing import Any

AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
DENY: dict[str, dict[str, int]] = {
    "x86_64": {
        "socket": 41, "socketpair": 53, "execve": 59, "execveat": 322, "ptrace": 101,
        "process_vm_readv": 310, "process_vm_writev": 311, "creat": 85, "openat2": 437,
        "unlink": 87, "unlinkat": 263, "rename": 82, "renameat": 264, "renameat2": 316, "rmdir": 84,
        "truncate": 76, "link": 86, "linkat": 265, "symlink": 88, "symlinkat": 266, "mkdir": 83, "mkdirat": 258,
        "chmod": 90, "fchmodat": 268, "fchmodat2": 452, "tkill": 200, "pidfd_send_signal": 424,
        "pidfd_open": 434, "pidfd_getfd": 438, "io_uring_setup": 425, "io_uring_enter": 426,
        "io_uring_register": 427, "process_madvise": 440,
    },
    "aarch64": {
        "socket": 198, "socketpair": 199, "execve": 221, "execveat": 281, "ptrace": 117,
        "process_vm_readv": 270, "process_vm_writev": 271, "openat2": 437,
        "unlinkat": 35, "renameat": 38, "renameat2": 276, "truncate": 45, "linkat": 37, "symlinkat": 36,
        "mkdirat": 34, "fchmodat": 53, "fchmodat2": 452, "tkill": 130, "pidfd_send_signal": 424,
        "pidfd_open": 434, "pidfd_getfd": 438, "io_uring_setup": 425, "io_uring_enter": 426,
        "io_uring_register": 427, "process_madvise": 440,
    },
}
OPEN_CALLS = {"x86_64": ((2, 1), (257, 2)), "aarch64": ((56, 2),)}    # (调用号, flags 是第几个参数) open / openat
SIGNAL_CALLS = {"x86_64": (62, 234), "aarch64": (129, 131)}          # kill / tgkill
WRITE_FLAGS = 0o1 | 0o2 | 0o100 | 0o1000 | 0o2000                     # O_WRONLY|O_RDWR|O_CREAT|O_TRUNC|O_APPEND
_LD, _JEQ, _JGE, _JSET, _RET = 0x20, 0x15, 0x35, 0x45, 0x06           # BPF_LD|W|ABS, BPF_JMP|JEQ/JGE/JSET|K, BPF_RET|K
RET_ALLOW, RET_KILL, RET_ERRNO = 0x7FFF0000, 0x80000000, 0x00050000
EPERM, EACCES = 1, 13


def arch_of(machine: str) -> str:
    m = machine.lower()
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("aarch64", "arm64"):
        return "aarch64"
    return ""


def program(machine: str, pid: int) -> list[tuple[int, int, int, int]]:
    """BPF 过滤程序，每条 (code, jt, jf, k)。不认识的架构 → ValueError。"""
    m = arch_of(machine)
    if not m:
        raise ValueError(f"unsupported arch {machine}")
    p: list[tuple[int, int, int, int]] = [
        (_LD, 0, 0, 4), (_JEQ, 1, 0, AUDIT_ARCH[m]), (_RET, 0, 0, RET_KILL),   # seccomp_data.arch 不对 → 杀
        (_LD, 0, 0, 0)]                                                       # A = seccomp_data.nr
    if m == "x86_64":
        p += [(_JGE, 0, 1, 0x40000000), (_RET, 0, 0, RET_ERRNO | EPERM)]
    for nr in sorted(DENY[m].values()):
        p += [(_JEQ, 0, 1, nr), (_RET, 0, 0, RET_ERRNO | EPERM)]
    for nr, argi in OPEN_CALLS[m]:          # args[i] 低 32 位在 16+8i（两种架构都是小端）
        p += [(_JEQ, 0, 4, nr), (_LD, 0, 0, 16 + 8 * argi), (_JSET, 0, 1, WRITE_FLAGS),
              (_RET, 0, 0, RET_ERRNO | EACCES), (_RET, 0, 0, RET_ALLOW)]
    for nr in SIGNAL_CALLS[m]:              # args[0] 高 32 位须为 0、低 32 位须是本进程号
        p += [(_JEQ, 0, 6, nr), (_LD, 0, 0, 20), (_JEQ, 0, 2, 0), (_LD, 0, 0, 16), (_JEQ, 1, 0, pid),
              (_RET, 0, 0, RET_ERRNO | EPERM), (_RET, 0, 0, RET_ALLOW)]
    p.append((_RET, 0, 0, RET_ALLOW))
    return p


def install_seccomp() -> None:
    """给本进程装上过滤（不可撤销）。必须在起任何线程之前调用：prctl 只作用于调用线程及其以后的子线程 / 子进程。"""
    import ctypes
    import platform
    if threading.active_count() != 1 or len(os.listdir("/proc/self/task")) != 1:
        raise OSError("not single-threaded")
    prog = program(platform.machine(), os.getpid())

    class SockFilter(ctypes.Structure):
        _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte),
                    ("k", ctypes.c_uint)]

    class SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(SockFilter))]

    arr = (SockFilter * len(prog))(*[SockFilter(c, jt, jf, k) for (c, jt, jf, k) in prog])
    fprog = SockFprog(len(prog), arr)
    libc: Any = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    libc.prctl.restype = ctypes.c_int
    if libc.prctl(38, 1, 0, 0, 0) != 0:                                   # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS failed")
    if libc.prctl(22, 2, ctypes.addressof(fprog), 0, 0) != 0:             # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
        raise OSError(ctypes.get_errno(), "PR_SET_SECCOMP failed")


def set_limits(mem_mb: int) -> None:
    """虚拟内存上限 + 不能写文件 + 不落 core + 最多 64 个描述符（只会收紧，不会放宽父进程给的上限）。"""
    import resource
    for lim, val in ((resource.RLIMIT_AS, mem_mb * 1048576), (resource.RLIMIT_FSIZE, 0),
                     (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 64)):
        _soft, hard = resource.getrlimit(lim)
        v = val if hard == resource.RLIM_INFINITY else min(val, hard)
        resource.setrlimit(lim, (v, v))


def status_flags() -> dict[str, int]:
    """/proc/self/status 里的 Seccomp（2=过滤模式）与 NoNewPrivs。读不到 → {}。"""
    out: dict[str, int] = {}
    try:
        with open("/proc/self/status", encoding="ascii", errors="replace") as fh:
            for line in fh:
                k, _, v = line.partition(":")
                if k in ("Seccomp", "NoNewPrivs"):
                    out[k] = int(v.strip() or 0)
    except (OSError, ValueError):
        pass
    return out
