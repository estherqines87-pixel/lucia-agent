# ruff: noqa: N802
"""上线前终审·中央宿主机巡检脚本黄项之一：哨兵与醒来报告。
② 醒来 / 停过之后清掉睡前的连败计数、宽限期内只记账不拉起；
③ 醒来报告与补跑分两把锁（补跑期间再醒来马上报）；
④ 断网 / 隧道计时跨过睡眠作废、同类报告 30 分钟一条；
⑦ 关掉外连探测时发件箱照常补发；⑨ 10:00 告警链自测那行会被装进 crontab。全部假命令 / 临时目录 / 假缓存库：不碰真
crontab、真容器、真 .env、真缓存库。"""
from __future__ import annotations

import contextlib
import fcntl
import os
import pathlib
import shutil
import signal
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
NOW = 1_800_000_000.0
needs_bash = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("flock") and shutil.which("timeout")),
                                reason="需要 bash / flock / timeout")


@needs_bash
def test_flock_带o_拉起的常驻进程不继承锁_不带o就把哨兵锁死(tmp_path: pathlib.Path) -> None:
    """哨兵会 setsid nohup 拉起 cloudflared / 醒来报告——不带 -o 时它们继承锁描述符，锁永远不放 = 哨兵再也不跑。"""
    pids: list[int] = []
    try:
        for opt, still_locked in (("-o", False), ("", True)):
            lock, pidf = tmp_path / f"wd{opt}.lock", tmp_path / f"pid{opt}"
            script = tmp_path / f"wd{opt}.sh"
            script.write_text(f'setsid nohup sleep 30 >/dev/null 2>&1 < /dev/null &\necho $! > "{pidf}"\n',
                              encoding="utf-8")
            cmd = ["flock", "-n"] + ([opt] if opt else []) + [str(lock), "timeout", "20", "bash", str(script)]
            assert subprocess.run(cmd, timeout=30).returncode == 0
            pids.append(int(pidf.read_text().strip()))
            again = subprocess.run(["flock", "-n", str(lock), "true"], timeout=30).returncode
            assert (again != 0) is still_locked
        # 锁被占着（上一趟没跑完）→ 这一趟直接跳过
        lock = tmp_path / "busy.lock"
        with open(lock, "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            r = subprocess.run(["flock", "-n", "-o", str(lock), "bash", "-c", "echo ran"], capture_output=True,
                               text=True, timeout=30)
        assert r.returncode != 0 and "ran" not in r.stdout
    finally:
        for p in pids:
            with contextlib.suppress(OSError):
                os.kill(p, signal.SIGTERM)
