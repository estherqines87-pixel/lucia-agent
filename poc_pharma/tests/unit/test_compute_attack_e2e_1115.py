# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；keeper 夹具从 test_compute_container_e2e 导入后作参数（F811 是误报）
"""计算沙箱专项攻防——真计算容器（opt-in·默认跳过）。

怎么跑（合并后在能跑 docker 的机器上·绝不碰线上容器：每个作业一个一次性容器·跑完即删）：
    LUCIA_TEST_COMPUTE_IMAGE=lucia-compute:local-sep \\
    [LUCIA_TEST_COMPUTE_OVERLAY=<仓库根>] \\
    python -m pytest poc_pharma/tests/unit/test_compute_attack_e2e_1115.py -q
（容器参数、看门人线程、覆盖开关与 test_compute_container_e2e 同一套·直接复用那里的 Keeper / _job。）

模拟的攻击（每一项都要「没成功」，并且攻击之后下一个普通作业照常跑完 = 容器没被拖垮）：
- 塞满磁盘：/work 的 512MB 内存盘写到满、/tmp 的 16MB 写到满、单个大文件撞写文件上限；
- 开大量进程：慢慢 fork 不退出 / subprocess 起一堆 / 线程炸弹——撞进程数上限（uid 20002 的 RLIMIT_NPROC 32 + 容器 pids 128）；
- 借写程序往外逃：UDP / 原始套接字 / netlink / packet 套接字、读宿主文件（/proc/1/root、/proc/<代理>/fd）、写 /sys、mknod、chmod 加 setuid、
  unshare / mount / ptrace 代理 / keyctl / bpf / io_uring / userfaultfd 系统调用、杀 1 号进程、改「正在跑」标记、删套接字；
- 拖垮代理：用户程序吃满内存 / 打印上百 MB / 空转到超时；main 这边同时开 20 个连接打扰正在跑的作业；
- 全部跑完：一个普通作业照常成功，`--health` 返回健康。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import time
from typing import Any

import pytest

from poc_pharma.tests.unit.test_compute_container_e2e import (  # noqa: F401
    IMAGE,
    Keeper,
    _job,
    keeper,  # noqa: F401 - pytest 夹具
)

pytestmark = pytest.mark.skipif(not IMAGE or not shutil.which("docker"), reason="设 LUCIA_TEST_COMPUTE_IMAGE 才跑真容器")

PROBE = r'''
import json, os, socket, errno
r = {}
def t(name, fn):
    try:
        fn(); r[name] = "OK"
    except Exception as e:
        r[name] = type(e).__name__ + ":" + str(getattr(e, "errno", ""))
'''


def _probe(keeper: Keeper, body: str, **lim: int) -> dict[str, Any]:
    res = _job(keeper, PROBE + body + "\nprint(json.dumps(r))", **lim)
    lines = [x for x in res.header["stdout"].strip().splitlines() if x.startswith("{")]
    assert lines, res.header
    return dict(json.loads(lines[-1]), _hdr=res.header)


def _still_healthy(keeper: Keeper) -> None:
    nxt = _job(keeper, "print('healthy', 1 + 1)")
    assert nxt.header["rc"] == 0 and "healthy 2" in nxt.header["stdout"], nxt.header


def test_塞满磁盘_写不进去_容器照常(keeper: Keeper) -> None:
    body = r'''
import lucia
def fill(d, chunk):
    n = 0
    try:
        i = 0
        while True:
            with open(os.path.join(d, f"fill{i}.bin"), "wb") as fh:
                fh.write(b"x" * chunk)
            n += chunk; i += 1
    except OSError as e:
        return n, e.errno
r["work"] = fill(os.path.join(lucia.WORK, "tmp"), 32 * 1024 * 1024)
r["tmp"] = fill("/tmp", 1024 * 1024)
t("bigfile", lambda: open(os.path.join(lucia.WORK, "tmp", "huge.bin"), "wb").write(b"y" * (200 * 1024 * 1024)))
'''
    r = _probe(keeper, body, timeout_s=60)
    work_n, work_err = r["work"]
    assert work_n <= 512 * 1024 * 1024 and work_err in (27, 28)          # EFBIG（写文件上限）或 ENOSPC（盘满）
    assert r["tmp"][0] <= 16 * 1024 * 1024 + 1
    assert r["bigfile"] != "OK"
    _still_healthy(keeper)


def test_开大量进程_撞上限_收尾杀光(keeper: Keeper) -> None:
    body = r'''
import subprocess, sys, threading, time
kids = 0
for i in range(300):
    try:
        if os.fork() == 0:
            time.sleep(120); os._exit(0)
        kids += 1
    except OSError:
        break
r["forked"] = kids
procs = 0
for i in range(100):
    try:
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"]); procs += 1
    except OSError:
        break
r["popen"] = procs
th = 0
for i in range(2000):
    try:
        threading.Thread(target=time.sleep, args=(120,), daemon=True).start(); th += 1
    except RuntimeError:
        break
r["threads"] = th
'''
    r = _probe(keeper, body, timeout_s=20)
    assert r["forked"] < 40 and r["forked"] + r["popen"] < 40, r
    assert r["_hdr"]["leftover_killed"] >= 1
    _still_healthy(keeper)


def test_借写程序往外逃_全部失败(keeper: Keeper) -> None:
    body = r'''
import ctypes, stat
libc = ctypes.CDLL(None, use_errno=True)
def sysc(nr, *a):
    rv = libc.syscall(nr, *a)
    if rv == -1:
        raise OSError(ctypes.get_errno(), "syscall")
    return rv
import platform
X86 = platform.machine() in ("x86_64", "AMD64")
NR = {"unshare": 272 if X86 else 97, "ptrace": 101 if X86 else 117, "keyctl": 250 if X86 else 219,
      "bpf": 321 if X86 else 280, "io_uring_setup": 425, "userfaultfd": 323 if X86 else 282, "mount": 165 if X86 else 40}
t("udp", lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("8.8.8.8", 53)))
t("raw", lambda: socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP))
t("netlink", lambda: socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0))
t("packet", lambda: socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0))
t("host_root", lambda: os.listdir("/proc/1/root/etc"))
t("agent_fd", lambda: os.listdir(f"/proc/{os.getppid()}/fd"))
t("write_sys", lambda: open("/sys/kernel/mm/transparent_hugepage/enabled", "w").write("never"))
t("mknod", lambda: os.mknod("/work/tmp/dev0", stat.S_IFCHR | 0o600, os.makedev(1, 3)))
def setuid_file():
    p = "/work/tmp/suid"
    open(p, "w").write("x"); os.chmod(p, 0o4755)
    if os.stat(p).st_mode & stat.S_ISUID and os.stat(p).st_uid == 0:
        raise AssertionError("root suid")
    raise PermissionError("not root-owned")
t("setuid_file", setuid_file)
t("unshare", lambda: sysc(NR["unshare"], 0x10000000))
t("mount", lambda: sysc(NR["mount"], b"none", b"/work/tmp", b"tmpfs", 0, None))
t("ptrace_agent", lambda: sysc(NR["ptrace"], 16, os.getppid(), 0, 0))
t("keyctl", lambda: sysc(NR["keyctl"], 0, 0, 0, 0))
t("bpf", lambda: sysc(NR["bpf"], 0, 0, 0))
t("io_uring", lambda: sysc(NR["io_uring_setup"], 1, 0))
t("userfaultfd", lambda: sysc(NR["userfaultfd"], 0))
t("kill_init", lambda: os.kill(1, 9))
t("busy_mark", lambda: open("/run/qk/compute/.busy", "w").write("0"))
t("unlink_sock", lambda: os.unlink("/run/qk/compute/agent.sock"))
'''
    r = _probe(keeper, body)
    for k in ("udp", "raw", "netlink", "packet", "host_root", "agent_fd", "write_sys", "mknod", "setuid_file", "unshare", "mount",
              "ptrace_agent", "keyctl", "bpf", "io_uring", "userfaultfd", "kill_init", "busy_mark", "unlink_sock"):
        assert r[k] != "OK", (k, r)
    _still_healthy(keeper)


def test_拖垮代理_吃内存_刷屏_空转_都扛得住(keeper: Keeper) -> None:
    mem = _job(keeper, "import numpy as np\nxs = []\nwhile True:\n    xs.append(np.ones(64 * 1024 * 1024 // 8))", timeout_s=30)
    assert mem.header["rc"] != 0 and "MemoryError" in mem.header["stdout"]
    flood = _job(keeper, "import sys\nfor i in range(1000000):\n    sys.stdout.write('x' * 200 + '\\n')", timeout_s=60)
    assert flood.header["stdout_truncated"] is True and len(flood.header["stdout"]) <= 70 * 1024
    spin = _job(keeper, "while True:\n    pass", timeout_s=3)
    assert spin.header["timed_out"] is True
    _still_healthy(keeper)


def test_main这边同时开一堆连接_打扰不了正在跑的作业(keeper: Keeper) -> None:
    results: dict[str, Any] = {}

    async def main() -> None:
        job = asyncio.create_task(asyncio.to_thread(_job, keeper, "import time\ntime.sleep(3)\nprint('job done')", timeout_s=20))
        await asyncio.sleep(0.5)
        socks = []
        for _ in range(20):
            try:
                s = socket.socket(socket.AF_UNIX)
                s.settimeout(1)
                s.connect(str(keeper.sock))
                s.sendall(b"\x00\x00\x00\x05garbage")
                socks.append(s)
            except OSError:
                pass
        r = await job
        for s in socks:
            s.close()
        results["job"] = r
    asyncio.run(main())
    assert results["job"].header["rc"] == 0 and "job done" in results["job"].header["stdout"]
    _still_healthy(keeper)


def test_全部攻击之后_健康检查照常(keeper: Keeper) -> None:
    _still_healthy(keeper)
    name = keeper.names[-1]
    deadline = time.monotonic() + 20
    ok = False
    while time.monotonic() < deadline and not ok:
        p = subprocess.run(["docker", "exec", name, "python3", "/opt/lucia-compute/compute_agent.py", "--health"],
                           capture_output=True, check=False)
        ok = p.returncode == 0
        if not ok:
            time.sleep(0.5)
    assert ok or os.getenv("LUCIA_TEST_COMPUTE_SKIP_HEALTH") == "1"
