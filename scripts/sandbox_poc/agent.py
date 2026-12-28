"""计算沙箱原型·容器内的作业外壳（只用标准库·不接进任何服务）。

在「无网络 + 只读根 + 去全部权限 + 非 root + cgroup 限额」的一次性容器里，再给用户代码套一层「一次性子进程 + rlimit +
seccomp 拒绝名单 + 环境白名单 + 超时整组杀 + 收尾清孤儿进程」，pandas / matplotlib / ezdxf / openpyxl 照常能跑，PNG /
表格能拿回来，耗时与内存有多少。

原型与正式设计的差别（正式版见设计文档第 4 节）：
  · 原型用只读挂载 /job 送入代码与输入、可写挂载 /out 取回结果；正式版两边只经 Unix 套接字传（不共享任何目录）；
  · 原型的 Python 包放在只读挂载的 /opt/site（官方 python:3.12-slim + 解开的轮子）；正式版烤进独立镜像；
  · seccomp 拒绝名单照抄 media_worker/sandbox.py 的做法，但**不拒** execve / 写文件（要调 dwg2dxf、要写输出），
    额外拒 mount / unshare / setns / bpf / keyctl 等（Docker 默认配置已拒大部分，这里是第二道）。

用法（容器入口）：python -I /opt/sbx/agent.py   读 /job/job.json，写 /out/result.json 与 /out/files/*
"""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
import platform
import resource
import shutil
import signal
import subprocess
import sys
import time

JOB = "/job/job.json"
OUT = "/out"
WORK = "/work"
MAX_STDOUT = 64 * 1024
MAX_FILES = 8
MAX_FILE_BYTES = 16 * 1024 * 1024
ALLOWED_OUT = {".png": b"\x89PNG\r\n\x1a\n", ".json": None, ".csv": None, ".txt": None}

# ── seccomp 拒绝名单（调用号：x86_64 asm/unistd_64.h · aarch64 asm-generic/unistd.h）──────────────────────
DENY = {
    "x86_64": {"socket": 41, "socketpair": 53, "ptrace": 101, "process_vm_readv": 310, "process_vm_writev": 311,
               "pidfd_open": 434, "pidfd_getfd": 438, "pidfd_send_signal": 424, "io_uring_setup": 425,
               "io_uring_enter": 426, "io_uring_register": 427, "process_madvise": 440, "kcmp": 312,
               "mount": 165, "umount2": 166, "unshare": 272, "setns": 308, "bpf": 321, "keyctl": 250,
               "add_key": 248, "request_key": 249, "perf_event_open": 298, "userfaultfd": 323, "personality": 135},
    "aarch64": {"socket": 198, "socketpair": 199, "ptrace": 117, "process_vm_readv": 270, "process_vm_writev": 271,
                "pidfd_open": 434, "pidfd_getfd": 438, "pidfd_send_signal": 424, "io_uring_setup": 425,
                "io_uring_enter": 426, "io_uring_register": 427, "process_madvise": 440, "kcmp": 272,
                "mount": 40, "umount2": 39, "unshare": 97, "setns": 268, "bpf": 280, "keyctl": 219,
                "add_key": 217, "request_key": 218, "perf_event_open": 241, "userfaultfd": 282, "personality": 92},
}
AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
_LD, _JEQ, _JGE, _RET = 0x20, 0x15, 0x35, 0x06
RET_ALLOW, RET_KILL, RET_EPERM = 0x7FFF0000, 0x80000000, 0x00050001


def _arch() -> str:
    m = platform.machine().lower()
    return "x86_64" if m in ("x86_64", "amd64") else ("aarch64" if m in ("aarch64", "arm64") else "")


def install_seccomp() -> None:
    m = _arch()
    if not m:
        raise OSError("unsupported arch")
    p = [(_LD, 0, 0, 4), (_JEQ, 1, 0, AUDIT_ARCH[m]), (_RET, 0, 0, RET_KILL), (_LD, 0, 0, 0)]
    if m == "x86_64":
        p += [(_JGE, 0, 1, 0x40000000), (_RET, 0, 0, RET_EPERM)]          # x32 调用号一律拒
    for nr in sorted(DENY[m].values()):
        p += [(_JEQ, 0, 1, nr), (_RET, 0, 0, RET_EPERM)]
    p.append((_RET, 0, 0, RET_ALLOW))

    class F(ctypes.Structure):
        _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint)]

    class P(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(F))]

    arr = (F * len(p))(*[F(*x) for x in p])
    prog = P(len(p), arr)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(38, 1, 0, 0, 0) != 0:                                     # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "no_new_privs")
    if libc.prctl(22, 2, ctypes.addressof(prog), 0, 0) != 0:               # PR_SET_SECCOMP / FILTER
        raise OSError(ctypes.get_errno(), "seccomp")


def _child_setup(lim: dict) -> None:
    """fork 之后、exec 之前（子进程里）：上限 + seccomp。失败 → 直接退出（宁可不跑也不裸跑）。"""
    try:
        os.setsid()
        mb = 1024 * 1024
        for r, v in ((resource.RLIMIT_AS, lim["mem_mb"] * mb), (resource.RLIMIT_CPU, lim["cpu_s"]),
                     (resource.RLIMIT_FSIZE, lim["fsize_mb"] * mb), (resource.RLIMIT_NOFILE, 256),
                     (resource.RLIMIT_NPROC, lim["nproc"]), (resource.RLIMIT_CORE, 0)):
            resource.setrlimit(r, (v, v))
        install_seccomp()
    except Exception:  # noqa: BLE001
        os._exit(97)


def _kill_leftovers() -> int:
    """收尾：本容器里除自己以外的所有进程一律杀掉（双重 fork 逃出进程组的孤儿也跑不掉）。返回杀了几个。"""
    me, n = os.getpid(), 0
    for _ in range(3):
        found = 0
        for d in os.listdir("/proc"):
            if not d.isdigit() or int(d) in (me, 1):
                continue
            with contextlib.suppress(Exception):
                os.kill(int(d), signal.SIGKILL)
                found += 1
        n += found
        if not found:
            break
        time.sleep(0.05)
    return n


def _sniff_ok(path: str, ext: str) -> bool:
    if ext not in ALLOWED_OUT:
        return False
    magic = ALLOWED_OUT[ext]
    with open(path, "rb") as fh:
        head = fh.read(8)
    if magic is not None:
        return head == magic
    return b"\x00" not in head and not head.startswith(b"PK")       # 文本类：不收二进制 / 压缩包冒充


def main() -> int:
    t0 = time.monotonic()
    os.umask(0)        # 原型专用：写回宿主机目录的结果让宿主机账号删得掉（正式版不写宿主机目录·走套接字）
    with open(JOB, encoding="utf-8") as fh:
        job = json.load(fh)
    lim = {"mem_mb": int(job.get("mem_mb", 1024)), "cpu_s": int(job.get("cpu_s", 60)),
           "fsize_mb": int(job.get("fsize_mb", 64)), "nproc": int(job.get("nproc", 32))}
    timeout = float(job.get("timeout_s", 60))
    os.makedirs(f"{WORK}/in", exist_ok=True)
    os.makedirs(f"{WORK}/out", exist_ok=True)
    for name in job.get("inputs", []):
        shutil.copyfile(f"/job/in/{name}", f"{WORK}/in/{os.path.basename(name)}")
    shutil.copyfile("/job/code.py", f"{WORK}/main.py")
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": WORK, "TMPDIR": f"{WORK}/tmp", "LANG": "C.UTF-8",
           "MPLBACKEND": "Agg", "MPLCONFIGDIR": job.get("mplconfig", f"{WORK}/mpl"),
           "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "LUCIA_WORK": WORK}
    os.makedirs(env["TMPDIR"], exist_ok=True)
    seed = job.get("mpl_seed")             # 预先建好的 matplotlib 字体缓存（只读）→ 拷进本次可写目录，免得每次重建
    if seed and os.path.isdir(seed):
        shutil.copytree(seed, env["MPLCONFIGDIR"], dirs_exist_ok=True)
    t_spawn = time.monotonic()
    proc = subprocess.Popen([sys.executable, "-I", "/opt/sbx/boot.py", f"{WORK}/main.py"], cwd=WORK, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            preexec_fn=lambda: _child_setup(lim), close_fds=True)
    # 输出由后台线程读（封顶 MAX_STDOUT·多的读掉丢弃）；**只等主进程退出、不等管道读到头**——
    # 原型第一版用 communicate()：双重 fork + setsid 的孤儿进程逃出进程组、还握着输出管道，外壳就一直等下去（实测卡死）。
    buf = bytearray()
    total = [0]

    def _reader() -> None:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                return
            total[0] += len(chunk)
            if len(buf) < MAX_STDOUT:
                buf.extend(chunk[: MAX_STDOUT - len(buf)])

    import threading
    th = threading.Thread(target=_reader, daemon=True)
    th.start()
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    with contextlib.suppress(Exception):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        proc.wait(timeout=5)
    wall = time.monotonic() - t_spawn
    leftovers = _kill_leftovers()      # 逃出进程组的也杀掉 → 管道所有写端关闭 → 读线程自然结束
    th.join(timeout=5)
    out = bytes(buf)
    ru = resource.getrusage(resource.RUSAGE_CHILDREN)
    files, rejected = [], []
    os.makedirs(f"{OUT}/files", exist_ok=True)
    for fn in sorted(os.listdir(f"{WORK}/out"))[: MAX_FILES * 4]:
        src = f"{WORK}/out/{fn}"
        ext = os.path.splitext(fn)[1].lower()
        if not os.path.isfile(src) or os.path.islink(src):
            rejected.append({"name": fn, "why": "not_regular_file"})
            continue
        size = os.path.getsize(src)
        if len(files) >= MAX_FILES or size > MAX_FILE_BYTES or not _sniff_ok(src, ext):
            rejected.append({"name": fn, "size": size, "why": "type_or_size"})
            continue
        shutil.copyfile(src, f"{OUT}/files/{fn}")
        files.append({"name": fn, "size": size})
    text = out.decode("utf-8", "replace")
    res = {"rc": proc.returncode, "timed_out": timed_out, "wall_s": round(wall, 3),
           "agent_total_s": round(time.monotonic() - t0, 3), "cpu_user_s": round(ru.ru_utime, 3),
           "cpu_sys_s": round(ru.ru_stime, 3), "maxrss_mb": round(ru.ru_maxrss / 1024, 1),
           "stdout_bytes": total[0], "stdout_truncated": total[0] > MAX_STDOUT,
           "leftover_killed": leftovers, "files": files, "rejected": rejected, "stdout": text}
    with open(f"{OUT}/result.json", "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)
    shutil.rmtree(WORK, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
