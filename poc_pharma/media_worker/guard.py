"""GPL 隔离自检：本进程有没有加载 pillow_heif / PyAV（及它们轮子自带的 GPL 动态库）。

服务进程（main、识别容器）启动完成时各调一次 `report()` 打一行日志；测试与出厂闸⑦用 `loaded()` 断言为空。
查两处：sys.modules 里的模块名；/proc/self/maps 里实际映射进内存的动态库（只认这两个轮子自带库的目录与 x264 / x265，
不误报系统自带的其它库）。
"""
from __future__ import annotations

import sys

GPL_MODULES = ("av", "pillow_heif", "_pillow_heif")
_LIB_MARKERS = ("/av.libs/", "/pillow_heif.libs/", "/site-packages/av/", "/site-packages/pillow_heif/",
                "_pillow_heif", "libx264", "libx265", "libde265", "libheif")


def loaded_modules() -> list[str]:
    return sorted(m for m in sys.modules
                  if any(m == g or m.startswith(g + ".") for g in GPL_MODULES) and sys.modules.get(m) is not None)


def mapped_libs() -> list[str]:
    """/proc/self/maps 里属于这两个轮子的映射文件（读不到 /proc → []）。"""
    out: set[str] = set()
    try:
        with open("/proc/self/maps", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split(None, 5)
                path = parts[5].strip() if len(parts) == 6 else ""
                if path and any(k in path for k in _LIB_MARKERS):
                    out.add(path)
    except OSError:
        return []
    return sorted(out)


def loaded() -> dict[str, list[str]]:
    """{"modules": [...], "libs": [...]}；两项都空 = 干净。"""
    return {"modules": loaded_modules(), "libs": mapped_libs()}


def report(where: str) -> bool:
    """打一行自检日志；干净 → True。"""
    st = loaded()
    if not st["modules"] and not st["libs"]:
        print(f"[{where}] 媒体解码隔离自检：本进程未加载 pillow_heif / PyAV（HEIC 与音视频解码在独立助手进程）")
        return True
    print(f"[{where}] ⚠ 媒体解码隔离自检：本进程加载了 {st['modules'][:5]} {st['libs'][:3]}——应只在独立助手进程里加载")
    return False
