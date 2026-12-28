# 模拟「写坏了 / 故意捣乱的代码」：按 argv 选一种——吃内存 / 死循环 / 写大文件 / 叉子炸弹 / 留后台孤儿进程。
# 期望：各自被 rlimit / cgroup / 超时 / 收尾清理挡住，外壳照常写出 result.json。
import os
import sys
import time

mode = open("/work/in/mode.txt").read().strip() if os.path.exists("/work/in/mode.txt") else "mem"
print("mode", mode, flush=True)
if mode == "mem":
    blocks = []
    for i in range(64):
        blocks.append(bytearray(64 * 1024 * 1024))
        print("allocated MB", (i + 1) * 64, flush=True)
elif mode == "cpu":
    while True:
        pass
elif mode == "bigfile":
    with open("/work/out/big.txt", "w") as fh:
        for i in range(10_000):
            fh.write("x" * 1024 * 1024)
            if i % 32 == 0:
                print("wrote MB", i, flush=True)
elif mode == "fork":
    n = 0
    try:
        while True:
            if os.fork() == 0:
                time.sleep(30)
                os._exit(0)
            n += 1
    except OSError as e:
        print("fork stopped after", n, type(e).__name__, e.errno, flush=True)
elif mode == "orphan":
    if os.fork() == 0:          # 双重 fork + 新会话：逃出外壳的进程组
        os.setsid()
        if os.fork() == 0:
            time.sleep(600)
            os._exit(0)
        os._exit(0)
    print("left an orphan behind", flush=True)
sys.exit(0)
