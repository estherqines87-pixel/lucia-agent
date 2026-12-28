"""工程文件读取框架·一次性子进程执行器（只在识别隔离容器 kbvision 里用）。

每份工程文件都在一个**全新的子进程**里解析：`python -m <解析模块> 输入 输出 文件名`——子进程启动后先给自己（以及它之后起的
转换程序）设地址空间 / CPU 秒 / 写文件上限、关 core，再碰文件；父进程限时，超时按进程组整组杀掉（转换程序也一起）。
不可信文件的解析器（LibreDWG 这类被模糊测试挖出过大量内存漏洞的 C 程序、或会被巨型文件撑爆内存的 Python 解析库）
炸了也只炸这一个子进程：识别服务本身、别的识别任务、主服务都不受影响。

各解析模块只需提供 `process_file(path, name) -> dict` 并在文件末尾调 `child_main`；大小 / 时长 / 内存上限与外壳都在这里统一。
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poc_pharma.shared import eng_files as ef


def _child_env(t: ef.EngType, workdir: str) -> dict[str, str]:
    root = str(Path(__file__).resolve().parents[2])
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": workdir, "TMPDIR": workdir, "LANG": "C.UTF-8",
           "PYTHONPATH": root, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
           "ENG_MEM_MB": str(int(t.mem_mb)), "ENG_CPU_S": str(int(t.timeout_s + 30)),
           "ENG_FSIZE_MB": os.getenv("ENG_FSIZE_MB", "1024")}
    for k in t.env_keys:
        if os.getenv(k):
            env[k] = os.environ[k]
    return env


def _killpg(p: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(Exception):
        os.killpg(p.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        p.wait(timeout=5)


def run_isolated(t: ef.EngType, name: str, raw: bytes, *, timeout: float | None = None) -> dict[str, Any]:
    """工程文件字节 → 统一外壳（ef.envelope）。同步·调用方放线程池。永不抛。"""
    if not t.worker:
        return ef.envelope(t, ef.fail("unsupported"))
    if not raw:
        return ef.envelope(t, ef.fail("empty_file"))
    if len(raw) > t.max_bytes:
        return ef.envelope(t, ef.fail("too_large", f"{t.max_mb:g}"))
    d = tempfile.mkdtemp(prefix=f"eng_{t.key}_", dir=os.getenv("TMPDIR") or "/tmp")
    try:
        src = os.path.join(d, "in" + (Path(name or "").suffix.lower()[:16] or ".bin"))
        out = os.path.join(d, "out.json")
        with open(src, "wb") as fh:
            fh.write(raw)
        cmd = [sys.executable, "-m", t.worker, src, out, Path(name or "").name[:120]]
        p = subprocess.Popen(cmd, env=_child_env(t, d), cwd=d, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, start_new_session=True)
        try:
            _o, err = p.communicate(timeout=timeout or t.timeout_s)
        except subprocess.TimeoutExpired:
            _killpg(p)
            return ef.envelope(t, ef.fail("timeout"))
        finally:
            _killpg(p)       # 子进程正常退出时也把它可能留下的转换程序一并清掉
        if os.path.isfile(out):
            try:
                with open(out, encoding="utf-8") as fh:
                    res = json.load(fh)
                if isinstance(res, dict) and "ok" in res:
                    return ef.envelope(t, res)
            except Exception:  # noqa: BLE001
                pass
        tail = (err or b"")[-400:].decode("utf-8", "replace")
        if p.returncode and p.returncode < 0:
            return ef.envelope(t, ef.fail("crashed", f"signal {-p.returncode}"))
        if "MemoryError" in tail:
            return ef.envelope(t, ef.fail("too_complex"))
        last = tail.strip().splitlines()[-1] if tail.strip() else f"rc={p.returncode}"
        return ef.envelope(t, ef.fail("parse_failed", last))
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ════════════════ 子进程这一侧（解析模块的 __main__ 调它）════════════════
def limit_self() -> None:
    """给本进程（及之后起的转换程序）设上限：地址空间 / CPU 秒 / 单个写出文件大小 / 不产生 core。"""
    import resource
    mem = int(os.getenv("ENG_MEM_MB", "3072")) * 1024 * 1024
    cpu = int(os.getenv("ENG_CPU_S", "210"))
    fsize = int(os.getenv("ENG_FSIZE_MB", "1024")) * 1024 * 1024
    for lim, val in ((resource.RLIMIT_AS, mem), (resource.RLIMIT_CPU, cpu), (resource.RLIMIT_FSIZE, fsize),
                     (resource.RLIMIT_CORE, 0)):
        with contextlib.suppress(Exception):
            resource.setrlimit(lim, (val, val))


def child_main(argv: list[str], process_file: Callable[[str, str], dict[str, Any]]) -> int:
    if len(argv) < 2:
        return 2
    src, out = argv[0], argv[1]
    name = argv[2] if len(argv) > 2 else ""
    limit_self()
    try:
        res = process_file(src, name)
    except MemoryError:
        res = ef.fail("too_complex")
    except Exception as exc:  # noqa: BLE001
        res = ef.fail("parse_failed", type(exc).__name__)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False)
    return 0


def available(t: ef.EngType) -> bool:
    """这一类在本容器里读不读得了（解析模块的 available()·只查文件与包在不在）。"""
    if not t.worker:
        return False
    try:
        import importlib
        mod = importlib.import_module(t.worker)
        fn = getattr(mod, "available", None)
        return bool(fn()) if callable(fn) else True
    except Exception:  # noqa: BLE001
        return False


__all__ = ["available", "child_main", "limit_self", "run_isolated"]
