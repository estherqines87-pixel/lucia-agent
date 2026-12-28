"""计算沙箱·用户代码启动器（在已上锁的子进程里跑·只用标准库·只随计算镜像分发，主镜像里没有它）。

把辅助库目录加进 sys.path（-I 模式不会自动加脚本目录），预导入 `lucia`（用户代码 import lucia 拿到的就是它），
再用 runpy 跑用户代码（/work/main.py）或受信渲染器（trusted/render_*.py）。
"""
from __future__ import annotations

import os
import runpy
import sys

_SBX = os.environ.get("LUCIA_SBX") or os.path.dirname(os.path.abspath(__file__))
if _SBX not in sys.path:
    sys.path.insert(0, _SBX)
import lucia  # noqa: E402,F401 预导入

if __name__ == "__main__":
    target = sys.argv[1]
    sys.argv = [target]
    runpy.run_path(target, run_name="__main__")
