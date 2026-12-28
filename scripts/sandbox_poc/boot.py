"""计算沙箱原型·用户代码的启动器（在已上锁的子进程里跑·只用标准库）。

原型专用：把只读挂载的 /opt/site 加进 sys.path（正式镜像里包装在标准 site-packages，`-I` 即可）；
注册辅助库 `lucia`（取输入 / 存表格 / 存图 / DWG 转 DXF），再用 runpy 跑用户代码。
"""
from __future__ import annotations

import runpy
import sys

sys.path[:0] = ["/opt/site", "/opt/sbx"]
import lucia  # noqa: E402,F401 (预导入：用户代码 import lucia 拿到的就是它)

if __name__ == "__main__":
    target = sys.argv[1]
    sys.argv = [target]
    runpy.run_path(target, run_name="__main__")
