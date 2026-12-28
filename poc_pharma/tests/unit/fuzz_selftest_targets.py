"""乱输入执行器自检用的「坏入口」（只给 test_fuzz_light 用，在隔离子进程里被调用）。"""
from __future__ import annotations


def spin(raw: bytes) -> None:          # Python 层死循环 → 子进程闹钟判挂死
    while True:
        pass


def c_hang(raw: bytes) -> None:        # 屏蔽闹钟后睡死（模拟卡在 C 扩展里）→ 只有父进程看门狗能判挂死
    import signal
    import time
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
    time.sleep(3600)


def segv(raw: bytes) -> None:          # 段错误 → 子进程被信号杀死=崩溃
    import ctypes
    ctypes.string_at(0)


def hog(raw: bytes) -> None:           # 吃内存 → 撞 RLIMIT_AS=内存失控
    blocks = []
    while True:
        blocks.append(bytearray(64 * 1024 * 1024))


def boom(raw: bytes) -> None:          # 「永不抛」入口却抛了
    raise ValueError("x")


def fine(raw: bytes) -> str:
    return "ok"
