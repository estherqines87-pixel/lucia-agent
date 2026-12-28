# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么（与 pyproject 里同类测试文件同口径）
"""计算沙箱·作业代理（compute_agent）协议与笼子行为锁——在本机起**真进程**（与容器里同一份代码·只是不在容器里）。

每个用例起一个独立的代理进程（一作业即退出模式），临时 Unix 套接字 + 临时工作目录；main 侧用真的 compute_client 发作业：
帧大小上限 / 畸形帧 / 输入超限 / 块长度对不上 / 受信作业不许带代码 / 输出只认白名单类型（xlsx·伪装 png·链接一律拒）/
最多 8 个文件 / 超时整组杀 / 双重 fork 孤儿清理 / main 断开即杀 / 一作业即退出 / seccomp 拒建套接字 / 环境变量白名单（零密钥）/
受信提取把输入文字抽出来（CSV·DXF）。
本机上 RLIMIT_NPROC 按 uid 计数（开发机这个 uid 进程很多），用例把进程数上限放宽——容器里独立 uid 20001 才是正式口径。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import compute_client as cc

PKG = Path(__file__).resolve().parents[2]
AGENT = PKG / "shared" / "compute_agent.py"
SBX = PKG / "compute_sandbox"
HOST_LIMITS = {"timeout_s": 20, "mem_mb": 1536, "cpu_s": 40, "fsize_mb": 64, "nproc": 100000}


class Agent:
    def __init__(self, sock: Path, work: Path, proc: subprocess.Popen[bytes]) -> None:
        self.sock, self.work, self.proc = sock, work, proc

    def wait_exit(self, timeout: float = 10.0) -> int | None:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch) -> Iterator[Agent]:
    base = Path(tempfile.mkdtemp(prefix="cmp", dir="/tmp"))     # 套接字路径上限 108 字节：放短目录
    sock, work = base / "a.sock", base / "work"
    work.mkdir()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "COMPUTE_AGENT_SOCK": str(sock), "COMPUTE_WORK": str(work),
           "COMPUTE_SBX_DIR": str(SBX), "COMPUTE_MPL_SEED": str(base / "noseed"), "COMPUTE_MAX_NPROC": "100000",
           "COMPUTE_RECYCLE": "job", "INTERNAL_SERVICE_TOKEN": "tok-must-not-leak", "CONVO_ENC_KEY": "key-must-not-leak",
           }
    proc = subprocess.Popen([sys.executable, "-B", str(AGENT)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 10
    while not sock.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert sock.exists(), (proc.stderr.read(2000) if proc.poll() is not None and proc.stderr else b"")
    monkeypatch.setenv("LUCIA_COMPUTE_SOCK", str(sock))
    cc.forget_info()
    a = Agent(sock, work, proc)
    try:
        yield a
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        shutil.rmtree(base, ignore_errors=True)
        cc.forget_info()


def _run(code: str, inputs: list[tuple[str, bytes]] | None = None, *, extract: bool = False, **lim: int) -> cc.JobResult:
    limits = dict(HOST_LIMITS, **lim)
    return asyncio.run(cc.run(job_id="t", code=code.encode(), inputs=inputs or [], limits=limits, extract=extract,
                              connect_wait=2.0))


def _raw(sock: Path) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(str(sock))
    return s


def _frame(obj: dict[str, Any]) -> bytes:
    d = json.dumps(obj).encode()
    return struct.pack(">I", len(d)) + d


def _read_frame(s: socket.socket) -> dict[str, Any]:
    n = struct.unpack(">I", s.recv(4))[0]
    buf = b""
    while len(buf) < n:
        buf += s.recv(n - len(buf))
    return json.loads(buf)


# ── 基本 ─────────────────────────────────────────────────────────────────
def test_info_与一作业即退出(agent: Agent) -> None:
    d = asyncio.run(cc.info(force=True))
    assert d and d["ok"] and d["v"] == 1 and d["limits"]["timeout_s"] <= 600   # 硬上限 10 分钟
    res = _run("print('hello 你好')")
    assert res.header["rc"] == 0 and "hello 你好" in res.header["stdout"]
    assert agent.wait_exit() == 0                                    # 跑完一个作业就退出（info 不算）
    assert not any(agent.work.iterdir())                             # 工作目录删光


def test_环境变量白名单_零密钥(agent: Agent) -> None:
    res = _run("import os, json\nprint(json.dumps(sorted(os.environ)))")
    keys = set(json.loads(res.header["stdout"].strip().splitlines()[-1]))
    assert "INTERNAL_SERVICE_TOKEN" not in keys and "CONVO_ENC_KEY" not in keys and "COMPUTE_AGENT_SOCK" not in keys
    assert keys <= {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "MPLBACKEND", "MPLCONFIGDIR", "OPENBLAS_NUM_THREADS",
                    "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_MAX_THREADS", "PYTHONDONTWRITEBYTECODE",
                    "PYTHONHASHSEED", "LUCIA_WORK", "LUCIA_SBX", "LUCIA_DWG2DXF"}


def test_seccomp_用户代码建不了任何套接字(agent: Agent) -> None:
    code = ("import socket\nfor fam in (socket.AF_UNIX, socket.AF_INET):\n"
            "    try:\n        socket.socket(fam, socket.SOCK_STREAM); print('OPEN', fam)\n"
            "    except PermissionError as e: print('EPERM', e.errno)\n"
            "try:\n    socket.socketpair(); print('PAIR')\nexcept PermissionError: print('EPERM-pair')\n"
            "print(open('/proc/self/status').read().split('Seccomp:')[1].split()[0])\n"
            "print('NoNewPrivs', open('/proc/self/status').read().split('NoNewPrivs:')[1].split()[0])")
    out = _run(code).header["stdout"]
    assert "OPEN" not in out and "PAIR" not in out and out.count("EPERM 1") == 2 and "EPERM-pair" in out
    assert "NoNewPrivs 1" in out


def test_超时整组杀(agent: Agent) -> None:
    t0 = time.monotonic()
    res = _run("while True:\n    pass", timeout_s=2)
    assert res.header["timed_out"] is True and time.monotonic() - t0 < 10
    assert 1.8 <= res.header["wall_s"] < 6


def test_双重fork孤儿_收尾杀掉_不卡住(agent: Agent) -> None:
    code = ("import os, time, sys\npid = os.fork()\nif pid == 0:\n    os.setsid()\n    if os.fork() == 0:\n"
            "        time.sleep(300)\n    os._exit(0)\nos.waitpid(pid, 0)\nprint('parent done'); sys.stdout.flush()")
    t0 = time.monotonic()
    res = _run(code, timeout_s=10)
    assert "parent done" in res.header["stdout"] and res.header["leftover_killed"] >= 1
    assert time.monotonic() - t0 < 8                               # 孤儿握着输出管道也不会把外壳卡住


def test_内存上限_MemoryError(agent: Agent) -> None:
    res = _run("x = bytearray(900 * 1024 * 1024)\nprint('allocated')", mem_mb=256)
    assert res.header["rc"] != 0 and "MemoryError" in res.header["stdout"]


def test_写文件上限(agent: Agent) -> None:
    code = ("import lucia, os\np = os.path.join(lucia.WORK, 'tmp', 'big.bin')\n"
            "try:\n    open(p, 'wb').write(b'x' * (8 * 1024 * 1024))\n    print('WROTE')\n"
            "except OSError as e: print('EFBIG', e.errno)")
    out = _run(code, fsize_mb=1).header["stdout"]
    assert "WROTE" not in out


# ── 输出只认白名单 ───────────────────────────────────────────────────────────
def test_输出_只认白名单类型_拒xlsx_伪装png_链接(agent: Agent) -> None:
    code = ("import lucia, os, json\n"
            "lucia.save_table([[1, 'a']], '表', columns=['n', 's'])\n"
            "out = os.path.join(lucia.WORK, 'out')\n"
            "open(os.path.join(out, 'evil.xlsx'), 'wb').write(b'PK\\x03\\x04xxxx')\n"
            "open(os.path.join(out, 'fake.png'), 'wb').write(b'GIF89a.....')\n"
            "open(os.path.join(out, 'zip.table.json'), 'wb').write(b'PK\\x03\\x04{}')\n"
            "os.symlink('/etc/passwd', os.path.join(out, 'link.table.json'))\n")
    res = _run(code)
    assert [f["name"] for f, _b in res.files] == ["表.table.json"]
    why = {r["name"]: r["why"] for r in res.header["rejected"]}
    assert why == {"evil.xlsx": "type_not_allowed", "fake.png": "bad_png", "zip.table.json": "bad_json",
                   "link.table.json": "not_regular_file"}
    t = json.loads(res.files[0][1])
    assert t == {"kind": "table", "fmt": "xlsx", "columns": ["n", "s"], "rows": [[1, "a"]]}


def test_输出_最多8个文件(agent: Agent) -> None:
    res = _run("import lucia\nfor i in range(10):\n    lucia.save_table([[i]], f't{i}')")
    assert len(res.files) == 8 and sum(1 for r in res.header["rejected"] if r["why"] == "too_many_files") == 2


# ── 帧与输入 ───────────────────────────────────────────────────────────────
def test_畸形帧_超大头_坏JSON_不影响下一个连接(agent: Agent) -> None:
    s = _raw(agent.sock)
    s.sendall(struct.pack(">I", 10 * 1024 * 1024))
    assert s.recv(16) == b""                                        # 直接断开，不回任何东西
    s.close()
    s = _raw(agent.sock)
    s.sendall(struct.pack(">I", 5) + b"{oops")
    assert s.recv(16) == b""
    s.close()
    assert asyncio.run(cc.info(force=True))                         # 畸形连接不算作业：代理还在
    assert agent.proc.poll() is None


@pytest.mark.parametrize("hdr,why", [
    ({"v": 1, "op": "run", "code_len": 10, "inputs": [{"name": "a", "size": 70 * 1024 * 1024}]}, "inputs too large"),
    ({"v": 1, "op": "run", "code_len": 10, "inputs": [{"name": str(i), "size": 1} for i in range(17)]}, "too many inputs"),
    ({"v": 1, "op": "run", "code_len": 200 * 1024, "inputs": []}, "code too large"),
    ({"v": 1, "op": "run", "code_len": 5, "trusted": "chart", "inputs": []}, "trusted job carries no code"),
    ({"v": 1, "op": "run", "code_len": 0, "trusted": "shell", "inputs": []}, "unknown trusted renderer"),
    ({"v": 2, "op": "run", "code_len": 5, "inputs": []}, "protocol version"),
])
def test_作业头不合规_回原因(agent: Agent, hdr: dict[str, Any], why: str) -> None:
    s = _raw(agent.sock)
    s.sendall(_frame(hdr))
    assert _read_frame(s) == {"ok": False, "error": why}
    s.close()


def test_块长度对不上_拒(agent: Agent) -> None:
    s = _raw(agent.sock)
    s.sendall(_frame({"v": 1, "op": "run", "code_len": 10, "inputs": []}) + struct.pack(">Q", 5) + b"print")
    assert _read_frame(s) == {"ok": False, "error": "blob size mismatch"}
    s.close()


def test_main断开连接_作业立刻被杀(agent: Agent) -> None:
    code = b"import time\ntime.sleep(60)\n"
    s = _raw(agent.sock)
    s.sendall(_frame({"v": 1, "op": "run", "job": "x", "code_len": len(code), "inputs": [],
                      "limits": HOST_LIMITS | {"timeout_s": 60}}) + struct.pack(">Q", len(code)) + code)
    assert _read_frame(s)["phase"] == "accepted"
    time.sleep(0.5)
    s.close()
    t0 = time.monotonic()
    assert agent.wait_exit(10) == 0 and time.monotonic() - t0 < 5


def test_一作业即退出模式_认出作业就关监听_下一个连接不会排进将死的代理(agent: Agent) -> None:
    code = b"import time\ntime.sleep(1.5)\nprint('ok')\n"
    s = _raw(agent.sock)
    s.sendall(_frame({"v": 1, "op": "run", "job": "x", "code_len": len(code), "inputs": [], "limits": HOST_LIMITS})
              + struct.pack(">Q", len(code)) + code)
    assert _read_frame(s)["phase"] == "accepted"
    assert not agent.sock.exists()                                  # 套接字已删：新连接直接连不上（等新容器）
    with pytest.raises(OSError):
        _raw(agent.sock)
    res = _read_frame(s)
    assert res["rc"] == 0 and "ok" in res["stdout"]
    s.close()
    assert agent.wait_exit() == 0


def test_main侧_确认前被重置_重连_等到新代理(agent: Agent, monkeypatch: pytest.MonkeyPatch) -> None:
    """撞上正在退出的旧代理（连上了但作业头还没被确认就断）= 什么都没执行，客户端在等候期内重连。"""
    first = {"n": 0}
    real = cc._connect

    async def _flaky(path, wait):
        first["n"] += 1
        if first["n"] == 1:
            r, w = await real(path, wait)
            w.close()                                               # 模拟旧代理在确认前断开
            return r, w
        return await real(path, wait)
    monkeypatch.setattr(cc, "_connect", _flaky)
    res = _run("print('second try')")
    assert "second try" in res.header["stdout"] and first["n"] >= 2


def test_输入文件名只留文件名本身(agent: Agent) -> None:
    res = _run("import lucia, os\nprint(sorted(os.path.basename(p) for p in lucia.inputs()))",
               [("../../etc/passwd", b"x"), ("a/b.csv", b"y"), ("b.csv", b"z")])
    assert "['b.csv', 'b_1.csv', 'passwd']" in res.header["stdout"]


# ── 受信提取 ───────────────────────────────────────────────────────────────
def test_受信提取_CSV与DXF文字(agent: Agent, tmp_path: Path) -> None:
    import ezdxf
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    msp.add_text("管制品A 单价", height=1)
    msp.add_mtext("多行里的 GEN-A")
    p = tmp_path / "x.dxf"
    doc.saveas(p)
    res = _run("print('user code never printed the names')",
               [("sales.csv", "产品,数量\n管制品A,3\n".encode()), ("plan.dxf", p.read_bytes())], extract=True)
    blob = "\n".join(res.header["extracted_text"])
    assert "管制品A,3" in blob and "管制品A 单价" in blob and "GEN-A" in blob and res.header["extract_ok"] is True
    assert "names" in res.header["stdout"]
    assert res.header["extract_truncated"] is False


def test_受信提取_撞到上限_报不完整与截断_main据此失败即拦(agent: Agent) -> None:
    """原来超过约 20 万字只截断不报，main 只扫前面那段——后面的受管制名漏扫也照样放行原样图。"""
    big = ("维C泡腾片,1\n" * 30000 + "管制品A,3\n").encode()        # 30 万字以上：受管制名在截断点之后
    res = _run("print('ok')", [("big.csv", big)], extract=True)
    assert res.header["extract_ok"] is False and res.header["extract_truncated"] is True
    assert "管制品A" not in "\n".join(res.header["extracted_text"])   # 确实没读到（所以必须按失败即拦）
