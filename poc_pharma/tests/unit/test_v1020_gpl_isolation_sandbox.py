"""媒体解码助手：笼子、进程池、协议（GPL 隔离）。

- 笼子：真拉起助手进程，让它试做被禁止的事——联网 / 写文件 / 执行程序 / 给主进程发信号全被拦；环境变量只有那几项；
- seccomp 程序本身：两种架构都能生成、跳转不越界、拒绝名单含 socket / execve；
- 进程池：常驻复用、按次数换新、空闲自动退出、进程意外死掉下次自动换新；
- 主服务这端对「坏助手」的防御（用假助手脚本）：超时即杀、回复不合规即杀、载荷超限不读、笼子没装上不用；
- 协议：JSON 标记编码往返、坏魔数 / 超长拒收。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from poc_pharma.media_worker import client, sandbox, wire

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="seccomp 只在 Linux")


@pytest.fixture(autouse=True)
def _fresh_pool(monkeypatch: pytest.MonkeyPatch):
    for k in list(os.environ):
        if k.startswith("MEDIA_WORKER_"):
            monkeypatch.delenv(k, raising=False)
    client.reset_for_tests()
    yield
    client.reset_for_tests()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    st = Path(f"/proc/{pid}/stat")
    return st.exists() and st.read_text().split()[2] != "Z"


# ═══════════════ 笼子 ═══════════════
def test_助手进程里联网写文件执行程序发信号全被拦(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("DB_PASSWORD", "nope")
    r = client.selftest()
    assert r["net"] == "blocked:1"            # EPERM：socket() 被拒 = 不联网
    assert r["write"] == "blocked:13"         # EACCES：以写方式打开被拒
    assert r["exec"] == "blocked:1"           # EPERM：execve 被拒
    assert r["signal_parent"] == "blocked:1"  # 只许给自己发信号
    assert r["read"] == "ok"
    assert r["status"] == {"Seccomp": 2, "NoNewPrivs": 1}
    assert r["env_keys"] == ["LANG", "LC_ALL", "MALLOC_ARENA_MAX", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "PATH"]
    assert len(r["fds"]) <= 6                 # 0/1/2 + 两个协议描述符 + 列目录本身：不继承主服务的连接
    assert r["hello"]["sandbox"]["seccomp"] is True and r["hello"]["sandbox"]["mem_mb"] == 2048


def test_运维应急开关关掉seccomp才放行(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEDIA_WORKER_SECCOMP", "0")
    client.reset_for_tests()
    r = client.selftest()
    assert r["net"] == "allowed" and r["hello"]["sandbox"]["seccomp"] is False


@pytest.mark.parametrize("arch", ["x86_64", "aarch64", "amd64", "arm64"])
def test_seccomp程序结构(arch: str) -> None:
    prog = sandbox.program(arch, 12345)
    a = sandbox.arch_of(arch)
    assert prog[0] == (0x20, 0, 0, 4) and prog[1][3] == sandbox.AUDIT_ARCH[a] and prog[2] == (0x06, 0, 0, sandbox.RET_KILL)
    assert prog[-1] == (0x06, 0, 0, sandbox.RET_ALLOW)
    for i, (code, jt, jf, _k) in enumerate(prog):
        if code & 0x07 == 0x05:                       # 跳转：两个分支都落在程序里
            assert i + 1 + jt < len(prog) and i + 1 + jf < len(prog)
    denied = {k for (c, jt, jf, k) in prog if c == 0x15 and jt == 0 and jf == 1}
    nr = sandbox.DENY[a]
    assert {nr["socket"], nr["socketpair"], nr["execve"], nr["execveat"], nr["ptrace"], nr["pidfd_getfd"]} <= denied
    assert len(prog) < 255                            # BPF 跳转偏移是 u8


def test_不认识的架构不装() -> None:
    with pytest.raises(ValueError):
        sandbox.program("riscv64", 1)


# ═══════════════ 进程池 ═══════════════
def test_常驻复用_一个进程处理多次() -> None:
    for _ in range(5):
        client.selftest()
    st = client.stats()
    assert st["spawned"] == 1 and st["calls"] == 5 and st["idle"] == 1


def test_按次数换新(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEDIA_WORKER_MAX_USES", "1")
    client.reset_for_tests()
    for _ in range(3):
        client.selftest()
    st = client.stats()
    assert st["spawned"] == 3 and st["idle"] == 0


def test_空闲自动退出(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEDIA_WORKER_IDLE_S", "1")
    client.reset_for_tests()
    pid = client.selftest()["hello"]["pid"]
    assert _alive(pid)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (client.stats()["idle"] or _alive(pid)):
        time.sleep(0.2)
    assert client.stats()["idle"] == 0 and not _alive(pid)


def test_助手意外死掉_下次自动换新() -> None:
    pid = client.selftest()["hello"]["pid"]
    os.kill(pid, 9)
    time.sleep(0.2)
    pid2 = client.selftest()["hello"]["pid"]
    assert pid2 != pid and client.stats()["spawned"] == 2


# ═══════════════ 坏助手：主服务这端的防御 ═══════════════
_FAKE_HEAD = r'''
import json, os, struct, sys, time
def send(meta, payload=b""):
    js = json.dumps(meta).encode()
    os.write(1, struct.pack(">4sII", b"LMW1", len(js), len(payload)) + js + payload)
def recv():
    h = os.read(0, 12)
    _, jn, pn = struct.unpack(">4sII", h)
    js = b""
    while len(js) < jn: js += os.read(0, jn - len(js))
    left = pn
    while left: left -= len(os.read(0, min(left, 1 << 16)))
    return json.loads(js)
'''
_FAKES = {
    "hang": "send({'hello': True, 'sandbox': {'seccomp': True, 'Seccomp': 2}})\nrecv()\ntime.sleep(600)\n",
    "garbage": "send({'hello': True, 'sandbox': {'seccomp': True, 'Seccomp': 2}})\nrecv()\nos.write(1, b'XXXX' * 8)\n"
               "time.sleep(600)\n",
    "huge": "send({'hello': True, 'sandbox': {'seccomp': True, 'Seccomp': 2}})\nreq = recv()\n"
            "os.write(1, struct.pack('>4sII', b'LMW1', 2, 0xFFFFFFF0) + b'{}')\ntime.sleep(600)\n",
    "wrong_id": "send({'hello': True, 'sandbox': {'seccomp': True, 'Seccomp': 2}})\nreq = recv()\n"
                "send({'ok': True, 'id': 999999})\ntime.sleep(600)\n",
    "no_sandbox": "send({'hello': True, 'sandbox': {'seccomp': False}})\ntime.sleep(600)\n",
    "dies": "sys.exit(0)\n",
    "bad_mode": "send({'hello': True, 'sandbox': {'seccomp': True, 'Seccomp': 2}})\nreq = recv()\n"
                "send({'ok': True, 'id': req['id'], 'mode': 'XYZ;evil', 'size': [1, 1]}, b'abc')\ntime.sleep(600)\n",
}


def _use_fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str) -> None:
    p = tmp_path / f"fake_{kind}.py"
    p.write_text(_FAKE_HEAD + _FAKES[kind], encoding="utf-8")
    monkeypatch.setattr(client, "WORKER", p)
    client.reset_for_tests()


def _fake_pids(tmp_path: Path) -> list[int]:
    out = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if str(tmp_path) in (d / "cmdline").read_bytes().decode(errors="replace"):
                    out.append(int(d.name))
            except OSError:
                pass
    return out


def test_超时即杀整个进程(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _use_fake(monkeypatch, tmp_path, "hang")
    t0 = time.monotonic()
    with pytest.raises(client.WorkerTimeoutError):
        client.call("selftest", {}, b"", timeout=1.0, max_payload=0)
    assert time.monotonic() - t0 < 6
    assert not [p for p in _fake_pids(tmp_path) if _alive(p)]
    assert client.stats()["killed"] == 1 and client.stats()["idle"] == 0


@pytest.mark.parametrize("kind,exc", [("garbage", client.WorkerCrashedError), ("huge", client.WorkerCrashedError),
                                      ("wrong_id", client.WorkerCrashedError), ("no_sandbox", client.WorkerUnavailableError),
                                      ("dies", client.WorkerUnavailableError)])
def test_坏回复一律杀掉不复用(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, exc: type) -> None:
    _use_fake(monkeypatch, tmp_path, kind)
    with pytest.raises(exc):
        client.call("selftest", {}, b"", timeout=10, max_payload=1 << 20)
    time.sleep(0.1)
    assert not [p for p in _fake_pids(tmp_path) if _alive(p)]
    assert client.stats()["idle"] == 0


def test_回复里的图像模式不认识就拒(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _use_fake(monkeypatch, tmp_path, "bad_mode")
    with pytest.raises(client.WorkerCrashedError):
        client.heif_decode(b"x", frame=0, draft=None, truncated=False)


def test_拉不起来_算不可用(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client.sys, "executable", "/nonexistent/python")
    client.reset_for_tests()
    with pytest.raises(client.WorkerUnavailableError):
        client.selftest()


def test_没装解码库_算不可用而不是文件坏(monkeypatch: pytest.MonkeyPatch) -> None:
    meta = {"ok": False, "code": "lib_missing", "error": {"type": "ImportError", "msg": "No module named av"}}
    with pytest.raises(client.WorkerUnavailableError):
        client._check(meta)
    with pytest.raises(client.RemoteError) as ei:
        client._check({"ok": False, "error": {"type": "EOFError", "msg": "truncated"}})
    assert isinstance(ei.value.as_exception(), EOFError)
    assert isinstance(client.RemoteError("SomethingElse", "x").as_exception(), RuntimeError)


# ═══════════════ 协议 ═══════════════
def test_JSON标记编码往返() -> None:
    v = {"exif": b"Exif\x00\x00II*\x00", "t": (1, (2, b"\x01")), "lst": [1, "a", None, b"z"], "d": {1: "x", (2, 3): b"y"},
         "obj": object(), "objs": [object(), 3], "nested": {"k": {"kk": [b"\xff"]}}, "f": 1.5, "n": None}
    back = wire.from_json(wire.to_json(v))
    assert back["exif"] == v["exif"] and back["t"] == (1, (2, b"\x01")) and back["lst"] == v["lst"]
    assert back["d"] == {1: "x", (2, 3): b"y"} and "obj" not in back and back["objs"] == [None, 3]
    assert back["nested"] == {"k": {"kk": [b"\xff"]}} and back["f"] == 1.5 and back["n"] is None


def test_坏消息头拒收() -> None:
    with pytest.raises(wire.WireError):
        wire.parse_head(b"XXXX" + b"\x00" * 8)
    with pytest.raises(wire.WireError):
        wire.parse_head(wire.HEAD.pack(wire.MAGIC, wire.MAX_META + 1, 0))
    with pytest.raises(wire.WireError):
        wire.parse_meta(b"[1,2]")
    head, js, pl = wire.pack({"a": 1}, b"xyz")
    assert wire.parse_head(bytes(head)) == (len(js), 3) and bytes(pl) == b"xyz"
