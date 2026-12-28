"""在服务进程里加载 faster-whisper，但**不加载 PyAV**（GPL 隔离）。

faster-whisper（MIT）包初始化时会经 `faster_whisper/audio.py` 顶层 `import av`——即使我们只给它传 numpy 波形、
从不让它自己解码文件，PyAV 连同它自带的 FFmpeg / x264 / x265 动态库也会被装进我方进程。

做法（与 firered_engine 加载上游语音代码时临时挂一个读取壳同一思路）：导入 faster_whisper 的那一刻，往 sys.modules
临时放一个名为 av 的**空壳**，导完立刻撤掉（进程里不留 av 这个名字）。faster_whisper.audio 里的 `av` 指向这个空壳：
只要有人让 faster-whisper 自己解码文件（decode_audio / transcribe 传路径），就会立刻报清楚的错，而不是悄悄加载 PyAV。
我方所有调用点都先经媒体解码助手（client.decode_audio）解成波形，再把数组交给 faster-whisper。
"""
from __future__ import annotations

import importlib
import sys
import threading
import types
from typing import Any

_LOCK = threading.Lock()
_ABSENT = object()


class PyAVIsolatedError(AttributeError):
    """faster-whisper 想自己用 PyAV 解码——本进程不加载 PyAV，音视频解码请走 media_worker.client。"""


class _NoAv(types.ModuleType):
    def __getattr__(self, name: str) -> Any:
        raise PyAVIsolatedError(f"PyAV 不在本进程加载（GPL 隔离）：av.{name} 不可用，"
                                "音视频解码请走 poc_pharma.media_worker.client.decode_audio")


def load(name: str = "faster_whisper") -> Any:
    """导入 faster_whisper 或它的子模块（如 "faster_whisper.vad"），保证 av 不进 sys.modules。"""
    if name != "faster_whisper" and not name.startswith("faster_whisper."):
        raise ValueError("only faster_whisper modules")
    with _LOCK:
        if "faster_whisper" not in sys.modules:
            prev = sys.modules.get("av", _ABSENT)
            if prev is _ABSENT:
                sys.modules["av"] = _NoAv("av", "Lucia：PyAV 占位空壳（只在导入 faster_whisper 那一刻存在）")
            try:
                importlib.import_module("faster_whisper")
            finally:
                if prev is _ABSENT and isinstance(sys.modules.get("av"), _NoAv):
                    del sys.modules["av"]
        return importlib.import_module(name)


def whisper_model_class() -> Any:
    return load("faster_whisper").WhisperModel
