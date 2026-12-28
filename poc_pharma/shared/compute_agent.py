"""计算容器里的作业代理（只用 Python 标准库·随计算镜像单独分发，也可在开发机上直接跑来做测试）。

计算沙箱：AI 同事写的 Python 只在这个容器里跑。容器本身：network_mode none（连内部网都没有）、只读根、能力只给 SETUID
/ SETGID、不读 .env（零密钥），只挂一个放套接字的小卷（只有 main 也挂它）。容器以 root 起，本代理一启动就降成 uid
20001（只留那两项能力·不可转储）；用户程序在另一个 uid 20002 里跑（发不了信号给代理、看不到它的 /proc、删不掉它的套接
字）。本代理再给每段代码套一层：一次性子进程 + setsid + 降到 20002 + rlimit（地址空间 / CPU / 写文件 / 描述符 / 进程数
/ core）+ seccomp 拒绝名单（socket / socketpair / ptrace / 跨进程读写内存 / pidfd / io_uring / mount / unshare / setns
/ bpf / keyctl /perf / userfaultfd / personality / SysV 与 POSIX 进程间通信…）+ 环境变量白名单 + 超时整组杀 + 收尾清孤
儿进程（本代理设成「子孙收养人」，双重 fork 逃出进程组的孤儿也会挂回来；身份分离时由 20002 身份的一次性小进程 kill(-1)
杀光）。每个作业还挂一道硬时限（作业上限 + 收发余量）：到点代理自己还没收尾 = 代理出了问题 → 退出、由编排拉起新容器。

协议 v1（一个连接 = 一个作业）：帧 = 4 字节大端长度 + JSON 头；二进制块 = 8 字节大端长度 + 字节。
  main → 代理：{"v":1,"op":"run","job":"…","limits":{…},"code_len":N,"inputs":[{"name","size"}],"extract":true,
               "trusted":null|"chart"|"plan"} + 代码块（trusted 时长度 0）+ 各输入块
  代理 → main：{"ok":true,"phase":"accepted"} → 结束时结果头（rc / timed_out / wall_s / cpu_s / maxrss_mb / stdout /
               extracted_text / files / rejected / leftover_killed）+ 各文件块 → 断开
  {"op":"info"} → 版本 / 架构 / 库版本 / 上限（给 main 的 available() 与系统页）
  main 中途断开连接 → 立刻杀掉这个作业（作业的生命周期绑在连接上）。
回收：COMPUTE_RECYCLE=job（默认）= 跑完一个作业就退出，由 Docker 拉起新容器（每次都是空环境）；
     batch:N:IDLE 秒 = 双保险模式（同一容器最多 N 个作业 / 空闲 IDLE 秒退出·每个作业收尾都杀光残留进程、删光工作目录）。

env：COMPUTE_AGENT_SOCK（默认 /run/qk/compute/agent.sock）· COMPUTE_WORK（/work）· COMPUTE_SBX_DIR（/opt/lucia-compute/sbx）
     COMPUTE_MPL_SEED（/opt/lucia-compute/mplcache）· COMPUTE_RECYCLE · COMPUTE_CONTAINER=1（容器里：收尾再扫一遍全部进程）
     硬上限 COMPUTE_MAX_TIMEOUT_S / COMPUTE_MAX_MEM_MB / COMPUTE_MAX_CPU_S / COMPUTE_MAX_FSIZE_MB / COMPUTE_MAX_NPROC
     身份 COMPUTE_AGENT_UID/GID（20001）· COMPUTE_SANDBOX_UID/GID（20002）· COMPUTE_PRIVSEP（容器里默认 1 = 做不到就不服务）
命令行：无参数 = 开始服务；--health = 正在跑作业且没过硬时限即健康、否则连自己的套接字问一次 info；
       --selftest = 只检查环境不服务（以 root 跑时连身份分离一起真走一遍）；
       --selftest --emulated = 跨架构模拟构建 / 出厂核对专用（x86 机器经用户态模拟跑 arm64 镜像·模拟器拒绝装 seccomp）：
         只容忍「装 seccomp 那一步被拒」这一种结果（并跳过要装 seccomp 的身份分离探测），装上了却拦不住套接字照样判失败；
         运行时不读它——每个作业照样先装 seccomp、装不上直接退出（宁可不跑也不裸跑）；
       --build-mplcache <目录> = 构建镜像时预建 matplotlib 字体缓存与 matplotlibrc；
       --sandbox-sweep <沙箱uid> <代理uid> [目录…] = 内部用（代理以沙箱 uid 起它杀光进程 / 删残留）。
"""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
import platform
import re
import resource
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from typing import Any

PROTO = 1
# 1.1：用户程序换独立 uid（身份分离）+ 硬时限自退 + 健康检查认「正在跑」（scripts/compute_tag.sh 按整行取版本·这一行别加尾注释）
VERSION = "1.2"
MAX_HEADER = 256 * 1024
MAX_CODE = 64 * 1024
MAX_INPUTS = 16
MAX_INPUT_TOTAL = 64 * 1024 * 1024
MAX_OUT_FILES = 8
MAX_OUT_FILE = 16 * 1024 * 1024
MAX_OUT_TOTAL = 32 * 1024 * 1024
MAX_STDOUT = 64 * 1024
MAX_EXTRACT = 2 * 1024 * 1024
EXTRACT_ONE = 200_000          # 每段提取文字的上限（与 trusted/extract.py 的 CAP_ONE 一致）
IO_TIMEOUT = 30.0
EXTRACT_TIMEOUT = 30.0
TRUSTED = ("chart", "plan")
# 输出只认这几种（后缀 → 类型）；其余一律拒收（沙箱自己写的 xlsx / zip / 伪装成 json 的二进制都进不了 main）
OUT_KINDS: tuple[tuple[str, str], ...] = ((".table.json", "table"), (".chart.json", "chart"),
                                          (".plan.json", "plan"), (".png", "png"),
                                          (".report.json", "report"), (".alerts.json", "alerts"),
                                          (".insight.json", "insight"))
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_NAME_RE = re.compile(r"^[A-Za-z0-9_\-一-鿿][A-Za-z0-9_\-一-鿿.]{0,79}$")

# ── seccomp 拒绝名单（调用号：x86_64 asm/unistd_64.h · aarch64 asm-generic/unistd.h）──────────────────────
# 不拒 execve（lucia.dwg_to_dxf 要起 dwg2dxf）、不拒写文件（要写 /work/out）——那两样由只读根 + tmpfs 上限管。
DENY: dict[str, dict[str, int]] = {
    "x86_64": {
        "socket": 41, "socketpair": 53, "ptrace": 101, "process_vm_readv": 310, "process_vm_writev": 311,
        "pidfd_open": 434, "pidfd_getfd": 438, "pidfd_send_signal": 424, "io_uring_setup": 425,
        "io_uring_enter": 426, "io_uring_register": 427, "process_madvise": 440, "kcmp": 312,
        "mount": 165, "umount2": 166, "unshare": 272, "setns": 308, "bpf": 321, "keyctl": 250,
        "add_key": 248, "request_key": 249, "perf_event_open": 298, "userfaultfd": 323, "personality": 135,
        "name_to_handle_at": 303, "open_by_handle_at": 304,
        # SysV / POSIX 进程间通信（双保险模式下跨作业留东西的通道）
        "shmget": 29, "shmat": 30, "shmctl": 31, "shmdt": 67, "semget": 64, "semop": 65, "semctl": 66,
        "msgget": 68, "msgsnd": 69, "msgrcv": 70, "msgctl": 71, "semtimedop": 220, "mq_open": 240,
        "mq_unlink": 241, "mq_timedsend": 242, "mq_timedreceive": 243, "mq_notify": 244, "mq_getsetattr": 245,
    },
    "aarch64": {
        "socket": 198, "socketpair": 199, "ptrace": 117, "process_vm_readv": 270, "process_vm_writev": 271,
        "pidfd_open": 434, "pidfd_getfd": 438, "pidfd_send_signal": 424, "io_uring_setup": 425,
        "io_uring_enter": 426, "io_uring_register": 427, "process_madvise": 440, "kcmp": 272,
        "mount": 40, "umount2": 39, "unshare": 97, "setns": 268, "bpf": 280, "keyctl": 219,
        "add_key": 217, "request_key": 218, "perf_event_open": 241, "userfaultfd": 282, "personality": 92,
        "name_to_handle_at": 264, "open_by_handle_at": 265,
        "mq_open": 180, "mq_unlink": 181, "mq_timedsend": 182, "mq_timedreceive": 183, "mq_notify": 184,
        "mq_getsetattr": 185, "msgget": 186, "msgctl": 187, "msgrcv": 188, "msgsnd": 189, "semget": 190,
        "semctl": 191, "semtimedop": 192, "semop": 193, "shmget": 194, "shmctl": 195, "shmat": 196, "shmdt": 197,
    },
}
AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
_LD, _JEQ, _JGE, _RET = 0x20, 0x15, 0x35, 0x06
RET_ALLOW, RET_KILL, RET_EPERM = 0x7FFF0000, 0x80000000, 0x00050001

# ── 身份分离：用户程序与本代理不是同一个 uid ─────────────────────────────────────────
# 原来两者都是 20001：用户程序能 kill(本代理, SIGSTOP)——代理停住后超时 / 收尾全部失效，而监听在作业开始时就关了、
# 容器不退出 = 这台机器的计算功能一直不可用。现在：容器以 root 起，本代理一启动就降成 20001、只留 SETUID / SETGID
# 两项能力（边界集里其余能丢就丢）、设成不可转储；用户程序（含受信提取 / 受信渲染）在子进程里降成独立 uid 20002
# 再装 seccomp——内核按 uid 判定能不能发信号 / 读 /proc，用户程序碰不到本代理。本代理没有 KILL 能力，
# 杀用户程序靠一个以 20002 身份起的一次性小进程 kill(-1)（只杀得到 20002 的进程）。
CAP_SETGID, CAP_SETUID = 6, 7
_CAP_V3 = 0x20080522
PR_GET_DUMPABLE, PR_SET_DUMPABLE, PR_SET_KEEPCAPS, PR_CAPBSET_DROP = 3, 4, 8, 24
_PRIV: dict[str, bool] = {"sep": False}
_DIRTY: dict[str, bool] = {"v": False}


class JobRejectedError(ValueError):
    """作业不合规（给 main 看的原因·不含主机细节）。"""


# ── 配置 ────────────────────────────────────────────────────────────────
def _env(name: str, default: str) -> str:
    return (os.getenv(name) or default).strip()


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def sock_path() -> str:
    return _env("COMPUTE_AGENT_SOCK", "/run/qk/compute/agent.sock")


def work_dir() -> str:
    return _env("COMPUTE_WORK", "/work")


def sbx_dir() -> str:
    return _env("COMPUTE_SBX_DIR", "/opt/lucia-compute/sbx")


def mpl_seed() -> str:
    return _env("COMPUTE_MPL_SEED", "/opt/lucia-compute/mplcache")


def dwg2dxf_path() -> str:
    return _env("COMPUTE_DWG2DXF", "/opt/libredwg/bin/dwg2dxf")


def ceilings() -> dict[str, int]:
    """硬上限：main 给的数只能更小，不能更大。"""
    return {"timeout_s": _int_env("COMPUTE_MAX_TIMEOUT_S", 600, 1, 600),     # 默认 2 分钟·大活最长 10 分钟（main 给的只能更小）
            "mem_mb": _int_env("COMPUTE_MAX_MEM_MB", 1536, 64, 8192),
            "cpu_s": _int_env("COMPUTE_MAX_CPU_S", 1200, 1, 2400),
            "fsize_mb": _int_env("COMPUTE_MAX_FSIZE_MB", 64, 1, 512),
            "nproc": _int_env("COMPUTE_MAX_NPROC", 32, 4, 4096)}


DEFAULT_LIMITS = {"timeout_s": 120, "mem_mb": 1536, "cpu_s": 240, "fsize_mb": 64, "nproc": 32}


def recycle_policy() -> tuple[int, float]:
    """(每个容器最多几个作业, 空闲多少秒退出)。job（默认）= (1, 0=不因空闲退出)。"""
    raw = _env("COMPUTE_RECYCLE", "job").lower()
    if raw.startswith("batch"):
        parts = raw.split(":")
        try:
            n = max(1, min(200, int(parts[1]))) if len(parts) > 1 else 20
            idle = max(30.0, float(parts[2])) if len(parts) > 2 else 600.0
        except ValueError:
            n, idle = 20, 600.0
        return n, idle
    return 1, 0.0


def arch() -> str:
    m = platform.machine().lower()
    return "x86_64" if m in ("x86_64", "amd64") else ("aarch64" if m in ("aarch64", "arm64") else "")


def agent_ids() -> tuple[int, int]:
    return (_int_env("COMPUTE_AGENT_UID", 20001, 1, 2_000_000_000), _int_env("COMPUTE_AGENT_GID", 20001, 1, 2_000_000_000))


def sandbox_ids() -> tuple[int, int]:
    return (_int_env("COMPUTE_SANDBOX_UID", 20002, 1, 2_000_000_000),
            _int_env("COMPUTE_SANDBOX_GID", 20002, 1, 2_000_000_000))


def privsep_required() -> bool:
    """身份分离是不是硬要求：容器里（COMPUTE_CONTAINER=1）默认是——做不到就不服务（宁可不跑也不让用户程序和代理同 uid）；
    开发机上跑测试默认不是（普通账号没有改 uid 的能力）。COMPUTE_PRIVSEP=0/1 可显式指定（编排里不写）。"""
    v = _env("COMPUTE_PRIVSEP", "")
    if v in ("0", "1"):
        return v == "1"
    return _env("COMPUTE_CONTAINER", "0") == "1"


def privsep_on() -> bool:
    return _PRIV["sep"]


# ── 能力 / prctl（ctypes·只用标准库）────────────────────────────────────────────
def _libc() -> Any:
    libc: Any = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    libc.prctl.restype = ctypes.c_int
    return libc


def _prctl(option: int, arg2: int = 0) -> int:
    return int(_libc().prctl(option, arg2, 0, 0, 0))


class _CapHdr(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]


class _CapData(ctypes.Structure):
    _fields_ = [("effective", ctypes.c_uint32), ("permitted", ctypes.c_uint32), ("inheritable", ctypes.c_uint32)]


def caps_now() -> tuple[int, int]:
    """(有效集, 许可集) 低 32 位（SETUID / SETGID 都在这里）。读不到 = (0, 0)。"""
    hdr, data = _CapHdr(_CAP_V3, 0), (_CapData * 2)()
    if int(_libc().capget(ctypes.byref(hdr), data)) != 0:
        return 0, 0
    return int(data[0].effective), int(data[0].permitted)


def _capset(effective: int, permitted: int) -> None:
    hdr, data = _CapHdr(_CAP_V3, 0), (_CapData * 2)()
    data[0].effective, data[0].permitted, data[0].inheritable = effective, permitted, 0
    if int(_libc().capset(ctypes.byref(hdr), data)) != 0:
        raise OSError(ctypes.get_errno(), "capset")


_KEEP = (1 << CAP_SETUID) | (1 << CAP_SETGID)


def drop_agent_privileges() -> bool:
    """本代理启动时调一次。以 root 起（容器里）：边界集除 SETUID / SETGID 外能丢就丢 → 降成 20001（保留能力）→
    有效集 = 许可集 = 只有这两项；不论以谁起都设成不可转储（/proc 里的内存 / 环境 / 描述符别的 uid 一律看不到）。
    返回：之后能不能把用户程序降到独立 uid（有效能力里有这两项、且两个 uid 不同、自己不是 root）。"""
    if os.geteuid() == 0:
        au, ag = agent_ids()
        if _prctl(PR_SET_KEEPCAPS, 1) != 0:
            raise OSError(ctypes.get_errno(), "keepcaps")
        for cap in range(64):        # 没有 SETPCAP 时丢不掉（= Docker 已经按 cap_drop ALL + cap_add 收窄过）·超出内核上限返回 EINVAL
            if cap not in (CAP_SETUID, CAP_SETGID):
                _prctl(PR_CAPBSET_DROP, cap)
        os.setgroups([])
        os.setresgid(ag, ag, ag)
        os.setresuid(au, au, au)
        if os.getresuid() != (au, au, au) or os.getresgid() != (ag, ag, ag):
            raise OSError("uid drop failed")
        _prctl(PR_SET_KEEPCAPS, 0)
        _eff, perm = caps_now()
        _capset(_KEEP & perm, _KEEP & perm)
    _prctl(PR_SET_DUMPABLE, 0)               # 换 uid 会把它重置，所以放在换完之后
    eff, _perm = caps_now()
    su, _sg = sandbox_ids()
    return (eff & _KEEP) == _KEEP and os.getuid() not in (0, su)


def _drop_to(uid: int, gid: int) -> None:
    """（子进程里）降到指定 uid / gid、清空附加组与全部能力；核对不过就抛错（调用方直接退出）。"""
    os.setgroups([])
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    if os.getresuid() != (uid, uid, uid) or os.getresgid() != (gid, gid, gid) or os.getgroups():
        raise OSError("uid drop failed")
    _capset(0, 0)
    eff, perm = caps_now()
    if eff or perm:
        raise OSError("caps not cleared")


# ── seccomp / 子进程上锁 ─────────────────────────────────────────────────
def seccomp_program(machine: str) -> list[tuple[int, int, int, int]]:
    m = machine if machine in DENY else ""
    if not m:
        raise OSError("unsupported arch")
    p: list[tuple[int, int, int, int]] = [(_LD, 0, 0, 4), (_JEQ, 1, 0, AUDIT_ARCH[m]), (_RET, 0, 0, RET_KILL),
                                          (_LD, 0, 0, 0)]
    if m == "x86_64":
        p += [(_JGE, 0, 1, 0x40000000), (_RET, 0, 0, RET_EPERM)]          # x32 调用号一律拒
    for nr in sorted(set(DENY[m].values())):
        p += [(_JEQ, 0, 1, nr), (_RET, 0, 0, RET_EPERM)]
    p.append((_RET, 0, 0, RET_ALLOW))
    return p


def install_seccomp() -> None:
    prog = seccomp_program(arch())

    class _F(ctypes.Structure):
        _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint)]

    class _P(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_F))]

    arr = (_F * len(prog))(*[_F(*x) for x in prog])
    fprog = _P(len(prog), arr)
    libc = _libc()
    if libc.prctl(38, 1, 0, 0, 0) != 0:                                     # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "no_new_privs")
    if libc.prctl(22, 2, ctypes.addressof(fprog), 0, 0) != 0:               # PR_SET_SECCOMP / FILTER
        raise OSError(ctypes.get_errno(), "seccomp")


def _set_subreaper() -> bool:
    """本代理设成子孙收养人：作业里双重 fork 出去的孤儿挂回本进程（而不是 1 号），收尾能找到并杀掉。"""
    try:
        libc: Any = ctypes.CDLL(None, use_errno=True)
        return int(libc.prctl(36, 1, 0, 0, 0)) == 0                          # PR_SET_CHILD_SUBREAPER
    except Exception:  # noqa: BLE001
        return False


def _child_setup(lim: dict[str, int], drop: tuple[int, int] | None = None) -> None:
    """fork 之后、exec 之前（在子进程里）：新会话 + 降到独立 uid（身份分离开着时）+ 上限（只收紧不放宽）+ seccomp。
    顺序：先降权、后装 seccomp（seccomp 之后就没有改 uid 的机会了）。任何一步失败 → 直接退出（宁可不跑也不裸跑）。"""
    try:
        os.setsid()
        if drop is not None:
            _drop_to(*drop)
        os.umask(0o022)                       # 产出文件默认 0644：代理（另一个 uid）收得到
        mb = 1024 * 1024
        for r, v in ((resource.RLIMIT_AS, lim["mem_mb"] * mb), (resource.RLIMIT_CPU, lim["cpu_s"]),
                     (resource.RLIMIT_FSIZE, lim["fsize_mb"] * mb), (resource.RLIMIT_NOFILE, 256),
                     (resource.RLIMIT_NPROC, lim["nproc"]), (resource.RLIMIT_CORE, 0)):
            _soft, hard = resource.getrlimit(r)
            val = v if hard == resource.RLIM_INFINITY else min(v, hard)
            resource.setrlimit(r, (val, val))
        install_seccomp()
    except BaseException:  # noqa: BLE001
        os._exit(97)


def child_env(work: str) -> dict[str, str]:
    """子进程环境变量白名单（只有这些·绝不继承本进程的环境）。"""
    # HOME 指到 tmp：身份分离后 /work 本身是代理的目录（0755），用户程序写不进去——库往 ~/.cache 写缓存时（ezdxf 等）会往输
    # 出里打一行「建不了缓存目录」的警告，受信提取的 JSON 就被搅坏、整次判「提取失败」。
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.path.join(work, "tmp"), "TMPDIR": os.path.join(work, "tmp"),
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "MPLBACKEND": "Agg", "MPLCONFIGDIR": os.path.join(work, "mpl"),
            "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
            "NUMEXPR_MAX_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0",
            "LUCIA_WORK": work, "LUCIA_SBX": sbx_dir(), "LUCIA_DWG2DXF": dwg2dxf_path()}


# ── 进程收尾 ──────────────────────────────────────────────────────────────
def _ppid_of(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as fh:
            data = fh.read()
        return int(data[data.rindex(")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        return -1


def _descendants(root: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for d in os.listdir("/proc"):
        if d.isdigit():
            kids.setdefault(_ppid_of(int(d)), []).append(int(d))
    out: list[int] = []
    todo = list(kids.get(root, []))
    while todo:
        p = todo.pop()
        out.append(p)
        todo.extend(kids.get(p, []))
    return out


def _reap() -> None:
    while True:
        try:
            pid, _st = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def _uid_state(pid: int) -> tuple[int, str]:
    """/proc/<pid>/status 里的 (真实 uid, 状态字母)；读不到 = (-1, "")。"""
    uid, st = -1, ""
    try:
        with open(f"/proc/{pid}/status", encoding="ascii", errors="replace") as fh:
            for line in fh:
                if line.startswith("Uid:"):
                    uid = int(line.split()[1])
                elif line.startswith("State:"):
                    st = (line.split() + ["", ""])[1]
    except (OSError, ValueError, IndexError):
        return -1, ""
    return uid, st


def _live_of_uid(uid: int, exclude: int) -> list[int]:
    out: list[int] = []
    for d in os.listdir("/proc"):
        if d.isdigit() and int(d) != exclude:
            u, st = _uid_state(int(d))
            if u == uid and st not in ("Z", "X"):
                out.append(int(d))
    return out


def _sweep_tree(root: str, me: int, cap: int = 200_000) -> bool:
    """删掉 root 底下属于 me 这个 uid 的全部东西（自己的目录先改成 0700 再进·别人的目录只进去找自己的文件），root 本身不删。
    不递归调用（防目录嵌套很深把栈打爆）；条目数超过 cap / 读不了 / 删不掉 → 返回 False（调用方按「不干净」处理）。"""
    stack: list[tuple[str, bool]] = [(root, False)]
    seen, clean = 0, True
    while stack:
        path, post = stack.pop()
        if post:
            try:
                os.rmdir(path)
            except OSError:
                clean = False
            continue
        try:
            names = os.listdir(path)
        except OSError:
            # 进不去的目录：本 uid 写不进去（没有写 + 进入权限）= 不可能在里面留东西，不算残留；不在了也不算
            if os.path.exists(path) and os.access(path, os.W_OK | os.X_OK):
                clean = False
            continue
        for name in names:
            seen += 1
            if seen > cap:
                return False
            p = os.path.join(path, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode):
                if st.st_uid == me:
                    with contextlib.suppress(OSError):
                        os.chmod(p, 0o700)
                    stack.append((p, True))
                stack.append((p, False))
            elif st.st_uid == me:
                try:
                    os.unlink(p)
                except OSError:
                    clean = False
    return clean


def sweep_main(argv: list[str]) -> int:
    """`--sandbox-sweep <沙箱 uid> <代理 uid> [目录…]`：以沙箱 uid 身份跑（代理用 user= 起它）。
    kill(-1, SIGKILL) 杀光这个 uid 的全部进程（内核只让它杀得到同 uid 的·杀不到代理 / 1 号）→ 直到一个活的都不剩；
    给了目录就再删掉这个 uid 在里面留下的东西。stdout 打印杀了几个；退出码 0 = 干净、1 = 有残留、2 = 身份不对（拒绝动手）。"""
    try:
        su, au = int(argv[2]), int(argv[3])
    except (IndexError, ValueError):
        return 2
    me = os.getuid()
    if me == 0 or me != su or me == au or os.geteuid() != me:       # 防呆：绝不以 root / 代理 / 开发者账号身份 kill(-1)
        return 2
    killed: set[int] = set()
    clean = False
    for _ in range(200):
        alive = _live_of_uid(me, os.getpid())
        if not alive:
            clean = True
            break
        killed.update(alive)
        with contextlib.suppress(OSError):
            os.kill(-1, signal.SIGKILL)
        time.sleep(0.01)
    for root in argv[4:]:
        clean = _sweep_tree(root, me) and clean
    sys.stdout.write(str(len(killed)))
    return 0 if clean else 1


def _sandbox_sweep(dirs: list[str] | None = None) -> tuple[int, bool]:
    """以沙箱 uid 起一次 sweep_main（杀光 + 可选删文件）。返回 (杀了几个, 干净没有)。只在身份分离开着时调。"""
    su, sg = sandbox_ids()
    argv = [sys.executable, "-I", "-S", "-B", os.path.abspath(__file__), "--sandbox-sweep", str(su), str(os.getuid()),
            *(dirs or [])]
    try:
        p = subprocess.run(argv, user=su, group=sg, extra_groups=[], cwd="/", env={"PATH": "/usr/bin:/bin"},
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False, close_fds=True)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0, False
    try:
        n = int((p.stdout or b"0").decode("ascii", "replace").strip() or "0")
    except ValueError:
        n = 0
    return n, p.returncode == 0


def _kill_job(proc: subprocess.Popen[bytes]) -> None:
    """超时 / main 断开：整组杀。身份分离开着时本代理杀不到别的 uid → 交给 sweep 小进程（杀光这个 uid 的全部进程）。"""
    if privsep_on():
        _sandbox_sweep()
        return
    with contextlib.suppress(Exception):
        os.killpg(proc.pid, signal.SIGKILL)


def kill_leftovers() -> int:
    """收尾：本代理的全部子孙进程一律杀掉（收养来的孤儿也在内）；容器里再扫一遍除 1 号与自己以外的全部进程。返回杀了几个。
    身份分离开着时先由 sweep 小进程杀光沙箱 uid 的全部进程（不论挂在谁名下），再按原样扫本 uid 的。"""
    me, n = os.getpid(), 0
    if privsep_on():
        k, ok = _sandbox_sweep()
        n += k
        if not ok:
            _DIRTY["v"] = True
    in_container = _env("COMPUTE_CONTAINER", "0") == "1"
    for _ in range(5):
        targets = set(_descendants(me))
        if in_container:   # 再扫一遍：除 1 号、自己、从容器外进来的（父进程号 0：健康检查 / 运维 exec）以外一律杀
            targets |= {int(d) for d in os.listdir("/proc")
                        if d.isdigit() and int(d) not in (me, 1) and _ppid_of(int(d)) != 0}
        found = 0
        for pid in targets:
            with contextlib.suppress(Exception):
                os.kill(pid, signal.SIGKILL)
                found += 1
        _reap()
        n += found
        if not found:
            break
        time.sleep(0.05)
    _reap()
    return n


def wipe_dirs(work: str) -> None:
    """删光工作目录（/work 下全部）与 /tmp、/dev/shm 里本 uid 能删的东西（容器里才动 /tmp 与 /dev/shm）。
    身份分离开着时：先由沙箱 uid 的 sweep 小进程杀光进程、删掉它自己留下的东西（它建的目录本代理进不去），再删本代理的。
    还有删不掉的 → 记「不干净」，双保险模式下这个作业完就退出换新容器（一作业即退出模式本来就换）。"""
    roots = [work] + (["/tmp", "/dev/shm"] if _env("COMPUTE_CONTAINER", "0") == "1" else [])
    if privsep_on():
        _k, ok = _sandbox_sweep([r for r in roots if os.path.isdir(r)])
        if not ok:
            _DIRTY["v"] = True
    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            p = os.path.join(root, name)
            with contextlib.suppress(OSError):
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.unlink(p)
    if privsep_on():
        with contextlib.suppress(OSError):
            if os.listdir(work):
                _DIRTY["v"] = True


# ── 帧 ────────────────────────────────────────────────────────────────────
def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(1 << 20, n - len(buf)))
        if not chunk:
            raise ConnectionError("peer closed")
        buf += chunk
    return bytes(buf)


def send_frame(sock: socket.socket, obj: dict[str, Any]) -> None:
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    sock.sendall(struct.pack(">I", len(data)) + data)


def recv_frame(sock: socket.socket, limit: int = MAX_HEADER) -> dict[str, Any]:
    (n,) = struct.unpack(">I", _recv_exact(sock, 4))
    if n > limit:
        raise JobRejectedError("header too large")
    try:
        obj = json.loads(_recv_exact(sock, n).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise JobRejectedError("bad header") from exc
    if not isinstance(obj, dict):
        raise JobRejectedError("bad header")
    return obj


def recv_blob_to(sock: socket.socket, path: str, expect: int) -> None:
    (n,) = struct.unpack(">Q", _recv_exact(sock, 8))
    if n != expect:
        raise JobRejectedError("blob size mismatch")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        left = n
        while left:
            chunk = sock.recv(min(1 << 20, left))
            if not chunk:
                raise ConnectionError("peer closed")
            fh.write(chunk)
            left -= len(chunk)


def send_blob_file(sock: socket.socket, path: str, size: int) -> None:
    sock.sendall(struct.pack(">Q", size))
    with open(path, "rb") as fh:
        left = size
        while left:
            chunk = fh.read(min(1 << 20, left))
            if not chunk:
                break
            sock.sendall(chunk)
            left -= len(chunk)


# ── 作业 ──────────────────────────────────────────────────────────────────
def safe_name(name: Any, used: set[str]) -> str:
    """输入文件名：只留文件名本身、去掉控制字符与路径分隔，重名加序号。"""
    base = os.path.basename(str(name or "").replace("\\", "/")).strip()
    base = re.sub(r"[\x00-\x1f\x7f/:*?\"<>|]", "_", base)[:120].lstrip(".") or "input"
    out, i = base, 1
    while out in used:
        stem, dot, ext = base.rpartition(".")
        out = f"{stem}_{i}.{ext}" if dot else f"{base}_{i}"
        i += 1
    used.add(out)
    return out


def validate(hdr: dict[str, Any]) -> dict[str, Any]:
    if hdr.get("v") != PROTO:
        raise JobRejectedError("protocol version")
    trusted = hdr.get("trusted")
    if trusted is not None and trusted not in TRUSTED:
        raise JobRejectedError("unknown trusted renderer")
    code_len = hdr.get("code_len")
    if not isinstance(code_len, int) or code_len < 0 or code_len > MAX_CODE:
        raise JobRejectedError("code too large")
    if trusted is None and code_len == 0:
        raise JobRejectedError("empty code")
    if trusted is not None and code_len != 0:
        raise JobRejectedError("trusted job carries no code")
    inputs = hdr.get("inputs") or []
    if not isinstance(inputs, list) or len(inputs) > MAX_INPUTS:
        raise JobRejectedError("too many inputs")
    total = 0
    used: set[str] = set()
    clean: list[dict[str, Any]] = []
    for it in inputs:
        if not isinstance(it, dict) or not isinstance(it.get("size"), int) or it["size"] < 0:
            raise JobRejectedError("bad input entry")
        total += it["size"]
        clean.append({"name": safe_name(it.get("name"), used), "size": it["size"]})
    if total > MAX_INPUT_TOTAL:
        raise JobRejectedError("inputs too large")
    ceil = ceilings()
    raw_lim = hdr.get("limits")
    lim_in: dict[str, Any] = raw_lim if isinstance(raw_lim, dict) else {}
    lim: dict[str, int] = {}
    for k, dv in DEFAULT_LIMITS.items():
        v = lim_in.get(k, dv)
        lim[k] = max(1, min(int(v) if isinstance(v, int) else dv, ceil[k]))
    job = str(hdr.get("job") or "")[:64]
    return {"job": job, "trusted": trusted, "code_len": code_len, "inputs": clean, "limits": lim,
            "extract": bool(hdr.get("extract"))}


# 身份分离时各目录的权限：用户程序（另一个 uid）读得到 main.py 与输入、写得进 out / tmp / mpl；输入目录它改不了
_SEP_MODES = {"": 0o755, "in": 0o755, "out": 0o777, "tmp": 0o777, "mpl": 0o777}


def _prepare(work: str) -> None:
    os.makedirs(work, exist_ok=True)
    wipe_dirs(work)
    for sub in ("in", "out", "tmp", "mpl"):
        os.makedirs(os.path.join(work, sub), mode=0o700, exist_ok=True)
    seed = mpl_seed()
    if os.path.isdir(seed):                     # 预建的字体缓存 + matplotlibrc（只读）→ 拷进本次可写目录
        with contextlib.suppress(OSError):
            shutil.copytree(seed, os.path.join(work, "mpl"), dirs_exist_ok=True)
    if privsep_on():
        for sub, mode in _SEP_MODES.items():
            os.chmod(os.path.join(work, sub) if sub else work, mode)


def _share_file(path: str) -> None:
    """身份分离时：代理写下的 main.py / 输入文件改成 0644（用户程序只读）。"""
    if privsep_on():
        os.chmod(path, 0o644)


def _spawn(argv: list[str], work: str, lim: dict[str, int]) -> subprocess.Popen[bytes]:
    if privsep_required() and not privsep_on():
        raise OSError("privilege separation unavailable")      # 绝不让用户程序与代理同 uid 跑（serve 起不来时这里是第二道）
    drop = sandbox_ids() if privsep_on() else None
    return subprocess.Popen(argv, cwd=work, env=child_env(work), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            preexec_fn=lambda: _child_setup(lim, drop), close_fds=True)


def _drain(proc: subprocess.Popen[bytes], cap: int, buf: bytearray, total: list[int]) -> threading.Thread:
    def _reader() -> None:
        assert proc.stdout is not None
        while True:
            try:
                chunk = proc.stdout.read1(65536)  # type: ignore[attr-defined]  # BufferedReader
            except (OSError, ValueError):
                return
            if not chunk:
                return
            total[0] += len(chunk)
            if len(buf) < cap:
                buf.extend(chunk[: cap - len(buf)])
    th = threading.Thread(target=_reader, daemon=True)
    th.start()
    return th


def _watch_conn(conn: socket.socket | None, proc: subprocess.Popen[bytes], stop: threading.Event) -> threading.Thread:
    """main 断开连接 → 立刻整组杀（作业生命周期绑在连接上）。"""
    def _w() -> None:
        while conn is not None and not stop.is_set() and proc.poll() is None:
            try:
                r, _w2, _x = select.select([conn], [], [], 0.3)
            except (OSError, ValueError):
                r = [conn]
            if r:
                try:
                    peek = conn.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
                except BlockingIOError:
                    continue
                except OSError:
                    peek = b""
                if not peek:
                    with contextlib.suppress(Exception):
                        _kill_job(proc)
                    return
                time.sleep(0.3)
    th = threading.Thread(target=_w, daemon=True)
    th.start()
    return th


def run_locked(argv: list[str], work: str, lim: dict[str, int], timeout: float, cap: int,
               conn: socket.socket | None = None) -> dict[str, Any]:
    """在上锁的一次性子进程里跑一条命令：只等主进程退出（不等管道读到头）→ 整组杀 → 收尾杀光子孙 → 管道自然关闭。"""
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.monotonic()
    proc = _spawn(argv, work, lim)
    buf, total = bytearray(), [0]
    th = _drain(proc, cap, buf, total)
    stop = threading.Event()
    _watch_conn(conn, proc, stop)
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    with contextlib.suppress(Exception):
        if not privsep_on() or proc.poll() is None:     # 身份分离时主进程已退出就不必单独起一趟（下面收尾那趟会杀光）
            _kill_job(proc)
    with contextlib.suppress(Exception):
        proc.wait(timeout=5)
    stop.set()
    wall = time.monotonic() - t0
    leftovers = kill_leftovers()
    th.join(timeout=5)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {"rc": proc.returncode, "timed_out": timed_out, "wall_s": round(wall, 3),
            "cpu_s": round((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime), 3),
            "maxrss_mb": round(after.ru_maxrss / 1024, 1), "out": bytes(buf), "out_bytes": total[0],
            "leftover_killed": leftovers}


def run_extract(work: str, lim: dict[str, int], conn: socket.socket | None) -> tuple[list[str], bool, bool]:
    """受信提取子进程（固定代码·同样上锁）：把输入里的文字抽出来给 main 扫受管制名——不依赖用户代码有没有把它打印出来。
    返回 (文字, 完整没有, 被截断没有)。读失败 / 超时 / 输出超上限 / 有文件只读了一部分 → 「不完整」：main 按失败即拦处理
    （原样图不放行、按涉及受管制品对待）——没读全就不能断定「里面没有受管制名」。"""
    script = os.path.join(sbx_dir(), "trusted", "extract.py")
    elim = dict(lim, mem_mb=min(lim["mem_mb"], 1024))
    r = run_locked([sys.executable, "-I", "-B", script, os.path.join(work, "in")], work, elim,
                   min(EXTRACT_TIMEOUT, float(lim["timeout_s"])), MAX_EXTRACT, conn)
    if r["rc"] != 0 or r["timed_out"]:
        return [], False, False
    if r["out_bytes"] > MAX_EXTRACT:
        return [], False, True
    try:
        txt = r["out"].decode("utf-8", "replace")
        i = txt.rfind('{"texts"')                      # 库打到输出里的警告行在前面（stderr 与 stdout 合流）：只取最后那段 JSON
        d = json.loads(txt[i:] if i >= 0 else txt)
        raw = [x for x in (d.get("texts") or []) if isinstance(x, str)]
        truncated = bool(d.get("truncated")) or any(len(x) > EXTRACT_ONE for x in raw)
        return [x[:EXTRACT_ONE] for x in raw], not d.get("failed") and not truncated, truncated
    except (ValueError, AttributeError):
        return [], False, False


def collect_outputs(work: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按后缀白名单 + 文件头认 /work/out 里的产出（先已杀光全部进程，再收）。只认普通文件（不跟链接、不开 FIFO）。"""
    outd = os.path.join(work, "out")
    files: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    total = 0
    try:
        names = sorted(os.listdir(outd))[: MAX_OUT_FILES * 8]
    except OSError:
        return [], []
    for fn in names:
        p = os.path.join(outd, fn)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        kind = next((k for suf, k in OUT_KINDS if fn.lower().endswith(suf)), "")
        if not stat.S_ISREG(st.st_mode):
            rejected.append({"name": fn[:80], "why": "not_regular_file"})
            continue
        if not kind or not _NAME_RE.match(fn):
            rejected.append({"name": fn[:80], "why": "type_not_allowed"})
            continue
        if st.st_size > MAX_OUT_FILE or total + st.st_size > MAX_OUT_TOTAL:
            rejected.append({"name": fn[:80], "why": "too_large", "size": st.st_size})
            continue
        if len(files) >= MAX_OUT_FILES:
            rejected.append({"name": fn[:80], "why": "too_many_files"})
            continue
        try:
            fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as fh:
                head = fh.read(8)
        except OSError:
            rejected.append({"name": fn[:80], "why": "unreadable"})
            continue
        if kind == "png" and head != _PNG_MAGIC:
            rejected.append({"name": fn[:80], "why": "bad_png"})
            continue
        if kind != "png" and (b"\x00" in head or head.startswith(b"PK") or head.lstrip()[:1] not in (b"{", b"[")):
            rejected.append({"name": fn[:80], "why": "bad_json"})
            continue
        files.append({"name": fn, "kind": kind, "size": st.st_size, "path": p})
        total += st.st_size
    return files, rejected


def run_job(conn: socket.socket | None, job: dict[str, Any], work: str) -> dict[str, Any]:
    lim = job["limits"]
    extracted: list[str] = []
    extract_ok, extract_truncated = True, False
    if job["extract"] and job["inputs"]:
        extracted, extract_ok, extract_truncated = run_extract(work, lim, conn)
    boot = os.path.join(sbx_dir(), "boot.py")
    target = (os.path.join(sbx_dir(), "trusted", f"render_{job['trusted']}.py") if job["trusted"]
              else os.path.join(work, "main.py"))
    r = run_locked([sys.executable, "-I", "-B", boot, target], work, lim, float(lim["timeout_s"]), MAX_STDOUT, conn)
    files, rejected = collect_outputs(work)
    return {"ok": True, "phase": "done", "rc": r["rc"], "timed_out": r["timed_out"], "wall_s": r["wall_s"],
            "cpu_s": r["cpu_s"], "maxrss_mb": r["maxrss_mb"], "stdout": r["out"].decode("utf-8", "replace"),
            "stdout_bytes": r["out_bytes"], "stdout_truncated": r["out_bytes"] > MAX_STDOUT,
            "extracted_text": extracted, "extract_ok": extract_ok, "extract_truncated": extract_truncated,
            "leftover_killed": r["leftover_killed"],
            "limits": lim, "files": files, "rejected": rejected}


def handle(conn: socket.socket, on_run: Any = None, on_job: Any = None) -> str:
    """处理一个连接。返回 info / run / bad（run 才计入「一作业即退出」）。
    on_run：认出是作业的那一刻调（一作业即退出模式下立刻关掉监听、删掉套接字——别让下一个作业排进一个马上要退出的代理）。
    on_job(limits, extract)：作业头核对通过后调（serve 用它挂「硬时限」与「正在跑」标记）。"""
    conn.settimeout(IO_TIMEOUT)
    try:
        hdr = recv_frame(conn)
    except (JobRejectedError, ConnectionError, OSError, struct.error):
        return "bad"
    op = hdr.get("op")
    if op == "info":
        with contextlib.suppress(OSError):
            send_frame(conn, info())
        return "info"
    if op != "run":
        with contextlib.suppress(OSError):
            send_frame(conn, {"ok": False, "error": "unknown op"})
        return "bad"
    if on_run is not None:
        with contextlib.suppress(Exception):
            on_run()
    work = work_dir()
    try:
        job = validate(hdr)
        if on_job is not None:
            on_job(job["limits"], bool(job["extract"] and job["inputs"]))
        _prepare(work)
        if job["code_len"]:
            recv_blob_to(conn, os.path.join(work, "main.py"), job["code_len"])
            _share_file(os.path.join(work, "main.py"))
        for it in job["inputs"]:
            recv_blob_to(conn, os.path.join(work, "in", it["name"]), it["size"])
            _share_file(os.path.join(work, "in", it["name"]))
    except JobRejectedError as exc:
        with contextlib.suppress(OSError):
            send_frame(conn, {"ok": False, "error": str(exc)[:200]})
        wipe_dirs(work)
        return "run"
    except (ConnectionError, OSError, struct.error):
        wipe_dirs(work)
        return "run"
    try:
        send_frame(conn, {"ok": True, "phase": "accepted", "job": job["job"]})
        conn.settimeout(None)
        res = run_job(conn, job, work)
        files = res.pop("files")
        res["files"] = [{k: f[k] for k in ("name", "kind", "size")} for f in files]
        conn.settimeout(IO_TIMEOUT)
        send_frame(conn, res)
        for f in files:
            send_blob_file(conn, f["path"], f["size"])
    except (ConnectionError, OSError, struct.error):
        pass
    finally:
        kill_leftovers()
        wipe_dirs(work)
    return "run"


def _lib_versions() -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        from importlib import metadata
        for name in ("pandas", "numpy", "matplotlib", "ezdxf", "openpyxl", "pillow", "pypdf", "scipy", "statsmodels",
                     "scikit-learn", "duckdb", "xlrd", "python-calamine", "pdfplumber", "python-docx", "chinesecalendar",
                     "holidays", "rjieba", "networkx", "rapidfuzz", "pypinyin"):
            with contextlib.suppress(Exception):
                out[name] = metadata.version(name)
    except Exception:  # noqa: BLE001
        pass
    return out


_INFO_CACHE: dict[str, Any] = {}


def info() -> dict[str, Any]:
    if not _INFO_CACHE:
        dwg = ""
        with contextlib.suppress(Exception):
            p = subprocess.run([dwg2dxf_path(), "--version"], capture_output=True, timeout=10, check=False)
            dwg = (p.stdout or p.stderr or b"").decode("utf-8", "replace").splitlines()[0][:80]
        _INFO_CACHE.update({"ok": True, "v": PROTO, "agent": VERSION, "arch": arch(), "libs": _lib_versions(),
                            "dwg2dxf": dwg, "limits": ceilings(), "recycle": _env("COMPUTE_RECYCLE", "job"),
                            "privsep": privsep_on()})
    return dict(_INFO_CACHE)


# ── 服务 ──────────────────────────────────────────────────────────────────
def busy_path(path: str | None = None) -> str:
    """「正在跑作业·到某时为止」标记（放在套接字目录里：只有本代理能写·用户程序是另一个 uid 写不了）。"""
    return os.path.join(os.path.dirname(path or sock_path()) or ".", ".busy")


def job_budget(lim: dict[str, int], extract: bool) -> float:
    """一个作业从核对通过到结果发完的硬时限（秒）：作业上限 + 提取上限 + 收发余量。超过 = 代理自己出了问题 → 退出换新容器。"""
    return float(lim["timeout_s"]) + (EXTRACT_TIMEOUT if extract else 0.0) + 3 * IO_TIMEOUT + 30.0


def _mark_busy(path: str, until: float) -> None:
    tmp = path + ".tmp"
    with contextlib.suppress(OSError):
        with open(tmp, "w", encoding="ascii") as fh:
            fh.write(json.dumps({"until": round(until, 1), "pid": os.getpid()}))
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)


def busy_until(path: str | None = None) -> float:
    """标记里写的截止时间（epoch 秒）；没有 / 读不了 = 0。"""
    try:
        with open(busy_path(path), encoding="ascii") as fh:
            return float(json.loads(fh.read(256)).get("until") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return 0.0


def _hard_exit() -> None:
    """硬时限到了作业还没收尾（代理本身卡住）：尽力杀光沙箱进程后立即退出 → 编排 restart: always 拉起新容器。"""
    with contextlib.suppress(Exception):
        sys.stderr.write("compute agent: job exceeded hard deadline, exiting\n")
        sys.stderr.flush()
    with contextlib.suppress(Exception):
        kill_leftovers()
    os._exit(3)


def serve(path: str | None = None) -> int:
    path = path or sock_path()
    # 只在容器口径（要求身份分离）下动 uid：开发机 / 测试里哪怕以 root 跑也照旧（别把测试的临时目录弄得进不去）
    if privsep_required():
        try:
            _PRIV["sep"] = drop_agent_privileges()
        except Exception as exc:  # noqa: BLE001
            _PRIV["sep"] = False
            sys.stderr.write(f"compute agent: privilege drop failed: {type(exc).__name__}\n")
    if privsep_required() and not _PRIV["sep"]:
        # 容器里做不到身份分离（编排没给 SETUID / SETGID、或不是以 root 起）→ 不服务：宁可「计算暂不可用」也不让用户程序与代理同 uid
        sys.stderr.write("compute agent: privilege separation unavailable, refusing to serve\n")
        return 2
    _set_subreaper()
    max_jobs, idle = recycle_policy()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    bpath = busy_path(path)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(bpath)                          # 上一个容器留下的旧标记（套接字卷在容器之间是同一块）
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    # 只有 main（uid 10001）与本容器挂这个卷；main 连 unix 套接字需要写权限而两边 uid 不同 → 必须放开；
    # 本容器里的用户代码建不了任何套接字（seccomp 拒 socket·原型实测 EPERM），连不上这个门；
    # 套接字目录属主是本代理（20001·0755），用户程序（20002）删不掉也换不了这个文件。
    os.chmod(path, 0o666)  # nosec B103 - 卷只挂在 main 与计算容器；用户代码被 seccomp 禁止 socket，宽权限不扩大攻击面
    srv.listen(4)
    info()
    jobs, last = 0, time.monotonic()
    closed = {"v": False}
    timer: dict[str, threading.Timer | None] = {"t": None}

    def _close_listener() -> None:
        """最后一个作业一认出来就关监听、删套接字：之后来的连接直接连不上（main 等新容器起来再连），不会排进将死的代理。"""
        if closed["v"]:
            return
        closed["v"] = True
        srv.close()
        with contextlib.suppress(OSError):
            os.unlink(path)

    def _on_job(lim: dict[str, int], extract: bool) -> None:
        """作业核对通过：挂硬时限（到点还没收尾就退出换新容器）+ 写「正在跑·到某时为止」（健康检查据此不误判长作业）。"""
        budget = job_budget(lim, extract)
        _mark_busy(bpath, time.time() + budget)
        t = threading.Timer(budget, _hard_exit)
        t.daemon = True
        t.start()
        timer["t"] = t

    try:
        while True:
            timeout = None if idle <= 0 else max(1.0, idle - (time.monotonic() - last))
            srv.settimeout(timeout)
            try:
                conn, _addr = srv.accept()
            except TimeoutError:
                break                           # 双保险模式空闲到点：退出 → Docker 拉起新容器
            last_one = jobs + 1 >= max_jobs
            try:
                with conn:
                    kind = handle(conn, on_run=_close_listener if last_one else None, on_job=_on_job)
            finally:
                if timer["t"] is not None:
                    timer["t"].cancel()
                    timer["t"] = None
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(bpath)
            last = time.monotonic()
            if kind == "run":
                jobs += 1
                if jobs >= max_jobs or _DIRTY["v"]:  # 收尾没删干净（身份分离下）→ 这个作业完就换新容器
                    break
    finally:
        _close_listener()
    return 0


def health(path: str | None = None, timeout: float = 5.0) -> bool:
    """容器健康检查：正在跑作业且没过硬时限 = 健康（一作业即退出模式下跑作业时监听已关、问不到 info 是常态·大活最长 10 分钟，
    不能据此判不健康——否则哨兵会把正常的长作业重启掉）；否则连套接字问一次 info。过了硬时限还标着「正在跑」= 不健康。"""
    if busy_until(path) > time.time():
        return True
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path or sock_path())
            send_frame(s, {"v": PROTO, "op": "info"})
            return recv_frame(s).get("ok") is True
    except (OSError, ValueError, struct.error, JobRejectedError):
        return False


_SECCOMP_REJECTED = 6          # 探测子进程退出码：内核 / 模拟器拒绝装过滤（prctl 那一步就失败）


def _seccomp_probe_rc() -> int:
    """在子进程里装上过滤再建套接字：必须 EPERM（返回 0）。其它：3 装上了却建得出套接字 / 4 别的错 /
    5 装之前就失败 / 6 装过滤那一步被拒（_SECCOMP_REJECTED）/ -1 子进程被信号打死。"""
    pid = os.fork()
    if pid == 0:
        try:
            install_seccomp()
            try:
                socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                os._exit(3)
            except PermissionError:
                os._exit(0)
            except OSError:
                os._exit(4)
        except OSError as exc:
            os._exit(_SECCOMP_REJECTED if exc.strerror == "seccomp" else 5)
        except BaseException:  # noqa: BLE001
            os._exit(5)
    _p, st = os.waitpid(pid, 0)
    return os.WEXITSTATUS(st) if os.WIFEXITED(st) else -1


def _seccomp_probe() -> bool:
    return _seccomp_probe_rc() == 0


def _privsep_probe() -> bool:
    """（以 root 跑 selftest 时·在 fork 出来的子进程里）真走一遍身份分离：降成代理身份 → 起一个沙箱 uid 的上锁子进程去
    kill(代理, SIGSTOP)，必须 PermissionError；再起一个沙箱 uid 的常驻进程，sweep 小进程必须把它杀掉。"""
    pid = os.fork()
    if pid == 0:
        try:
            if not drop_agent_privileges():
                os._exit(10)
            _PRIV["sep"] = True
            lim = dict(DEFAULT_LIMITS, timeout_s=20)
            drop = sandbox_ids()
            env = {"PATH": "/usr/local/bin:/usr/bin:/bin"}
            code = ("import os, signal, sys\ntry:\n    os.kill(os.getppid(), signal.SIGSTOP)\n"
                    "except PermissionError:\n    sys.exit(0)\nsys.exit(3)\n")
            p = subprocess.Popen([sys.executable, "-I", "-S", "-B", "-c", code], cwd="/", env=env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 preexec_fn=lambda: _child_setup(lim, drop), close_fds=True)
            if p.wait(timeout=60) != 0:
                os._exit(11)
            sl = subprocess.Popen([sys.executable, "-I", "-S", "-B", "-c", "import time\ntime.sleep(120)\n"], cwd="/",
                                  env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  preexec_fn=lambda: _child_setup(lim, drop), close_fds=True)
            time.sleep(0.5)
            _n, clean = _sandbox_sweep()
            rc = sl.wait(timeout=20)
            os._exit(0 if clean and rc == -signal.SIGKILL else 12)
        except BaseException:  # noqa: BLE001
            os._exit(13)
    _p, st = os.waitpid(pid, 0)
    if not (os.WIFEXITED(st) and os.WEXITSTATUS(st) == 0):
        print("selftest: privsep probe failed:", os.WEXITSTATUS(st) if os.WIFEXITED(st) else st)
        return False
    return True


def _selftest_as_agent() -> None:
    """（自检导库子进程里·以 root 跑时）降成代理身份 20001：只读根下 root 去掉能力后哪儿都写不了，真作业也从不以它导库。
    root 把三个 uid 都换成非 0 时内核自动清空能力集，不再另调 capset（跨架构模拟下也走得通）。"""
    au, ag = agent_ids()
    os.setgroups([])
    os.setresgid(ag, ag, ag)
    os.setresuid(au, au, au)


def selftest(full: bool = True, emulated: bool = False) -> bool:
    ok = True
    if not arch():
        print("selftest: unsupported arch")
        return False
    rc = _seccomp_probe_rc()
    if emulated and rc == _SECCOMP_REJECTED:
        # 跨架构模拟：模拟器拒绝装 seccomp，与镜像本身无关；要装 seccomp 的身份分离探测在这里也必失败 → 两项都留给真机运行时
        print("selftest: emulated, seccomp rejected by emulator: seccomp / privsep probes skipped")
    else:
        if rc != 0:
            print("selftest: seccomp probe failed:", rc)
            ok = False
        if os.geteuid() == 0 and not _privsep_probe():    # 构建镜像时以 root 跑：身份分离真走一遍
            ok = False
    for f in ("boot.py", "lucia.py", "lucia_kit.py", "trusted/extract.py", "trusted/render_chart.py",
              "trusted/render_plan.py"):
        if not os.path.isfile(os.path.join(sbx_dir(), f)):
            print(f"selftest: missing {f}")
            ok = False
    if full:
        # （预出厂·出厂闸 C1 两架构必失败）：原来 MPLCONFIGDIR 直接指只读的预建缓存 → matplotlib 退到 /tmp 建临时目录，而 C1 以
        # 「去掉全部能力的 root」跑（/tmp 是 20001 的 0700 tmpfs）→ 哪儿都写不了 → OSError。真作业从不在这个身份导库：照真作业
        # 的做法——以 root 跑时导库子进程先降成代理身份（20001），把预建缓存拷进一个可写临时目录再导入。
        code = ("import os, shutil, tempfile\n"
                "d = tempfile.mkdtemp(prefix='mpl-selftest-')\n"
                "if os.path.isdir(os.environ.get('COMPUTE_MPL_SEED', '')):\n"
                "    shutil.copytree(os.environ['COMPUTE_MPL_SEED'], d, dirs_exist_ok=True)\n"
                "os.environ['MPLCONFIGDIR'] = d\n"
                "import pandas, numpy, matplotlib, ezdxf, ezdxf.recover, openpyxl, PIL.Image, pypdf\n"
                "import matplotlib.pyplot as plt\n"
                "import scipy.optimize, statsmodels.api, sklearn.cluster, xlrd, python_calamine, pdfplumber, docx\n"
                "import duckdb, chinese_calendar, holidays, rjieba, networkx, rapidfuzz, pypinyin, ahocorasick\n"
                "import datetime\n"
                "c = duckdb.connect(config={'autoinstall_known_extensions': False, 'autoload_known_extensions': False})\n"
                "assert c.sql('select 41 + 1').fetchone()[0] == 42\n"
                "assert rjieba.cut('客户反馈') and pypinyin.lazy_pinyin('张') == ['zhang']\n"
                "chinese_calendar.is_workday(datetime.date(2026, 1, 5))\n"
                "print('libs ok')\n")
        p = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, timeout=120, check=False,
                           env={"PATH": "/usr/local/bin:/usr/bin:/bin", "MPLBACKEND": "Agg",
                                "COMPUTE_MPL_SEED": mpl_seed(), "HOME": "/tmp"},
                           preexec_fn=_selftest_as_agent if os.geteuid() == 0 else None)
        if p.returncode != 0:
            print("selftest: libs import failed:", p.stderr.decode("utf-8", "replace")[-400:])
            ok = False
        if not os.access(dwg2dxf_path(), os.X_OK):
            print("selftest: dwg2dxf missing")
            ok = False
    print("selftest:", "ok" if ok else "FAILED")
    return ok


def build_mplcache(dest: str) -> int:
    """构建镜像时调：预建 matplotlib 字体缓存 + matplotlibrc（拉丁字母 DejaVu、中文逐字回落 Droid Sans Fallback）。"""
    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(dest, "matplotlibrc"), "w", encoding="utf-8") as fh:
        fh.write("backend: Agg\nfont.family: DejaVu Sans, Droid Sans Fallback\naxes.unicode_minus: False\n"
                 "savefig.dpi: 110\n")
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "MPLCONFIGDIR": dest, "MPLBACKEND": "Agg", "HOME": "/tmp"}
    code = ("from matplotlib import font_manager as fm\n"
            "names={f.name for f in fm.fontManager.ttflist}\n"
            "assert 'Droid Sans Fallback' in names and 'DejaVu Sans' in names, sorted(names)[:20]\nprint('mpl cache ok')\n")
    p = subprocess.run([sys.executable, "-I", "-B", "-c", code], env=env, check=False)
    for root, dirs, fnames in os.walk(dest):
        for d in dirs:
            os.chmod(os.path.join(root, d), 0o755)
        for f in fnames:
            os.chmod(os.path.join(root, f), 0o644)
    return p.returncode


def _health_drop() -> None:
    """健康检查以容器用户（root）起：先降成代理身份再去连套接字 / 读标记（只读操作·降不了也不影响结果）。"""
    if os.geteuid() == 0:
        with contextlib.suppress(Exception):
            _drop_to(*agent_ids())


def main(argv: list[str]) -> int:
    if len(argv) > 1 and argv[1] == "--sandbox-sweep":
        return sweep_main(argv)
    if len(argv) > 1 and argv[1] == "--health":
        _health_drop()
        return 0 if health() else 1
    if len(argv) > 1 and argv[1] == "--selftest":
        return 0 if selftest(full="--quick" not in argv, emulated="--emulated" in argv) else 1
    if len(argv) > 2 and argv[1] == "--build-mplcache":
        return build_mplcache(argv[2])

    def _term(_sig: int, _frm: Any) -> None:
        kill_leftovers()
        os._exit(0)
    signal.signal(signal.SIGTERM, _term)
    return serve()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
