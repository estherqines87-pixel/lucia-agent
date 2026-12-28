"""S-A-07：主服务起 ffmpeg / ffprobe / exiftool 一律经 media_subprocess 的笼子。

① 静态锁：仓库里（poc_pharma 非测试 + deploy）不许再有不经 media_subprocess 的 ffmpeg / ffprobe / exiftool 子进程
   （白名单只有本模块与渲染容器代理 render_agent）；
② 环境清洗：子进程只拿白名单，密钥键（TOKEN / KEY / SECRET / DSN / ANTHROPIC / SOUL / FEISHU…）一个不漏；HOME=/tmp；
③ 参数硬化只加不改：已有 -protocol_whitelist / -nostdin / -config "" 的命令一个字不动，没有的补上；幂等；ffprobe 不加 -nostdin；
④ seccomp：笼子里 socket() 被拒（EPERM）、给主进程发信号被拒、/proc/self/status Seccomp=2；装不上默认只做清洗、required 时拒起；
⑤ 超时生效（子进程被杀）、程序不存在照样 FileNotFoundError、shell=True 拒绝；
⑥ 主进程自保：PR_SET_DUMPABLE=0 后同 uid 读不到 /proc/<pid>/environ；service_base / main 启动时都调了；
⑦ 真 ffmpeg（本机有才跑）：取帧 PNG / ffprobe JSON / wav 转码，经笼子与直接跑**逐字节相同**；
⑧ 现有测试钩子不失效：全局打桩 subprocess.run 照样拦得住笼子里的 run。
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.media_worker import sandbox
from poc_pharma.shared import media_subprocess as msp

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
LINUX = sys.platform.startswith("linux")
WHITELIST = {"poc_pharma/shared/media_subprocess.py", "poc_pharma/shared/render_agent.py"}
SPAWN_SUBPROCESS = {"run", "Popen", "call", "check_output", "check_call"}
SPAWN_ASYNCIO = {"create_subprocess_exec", "create_subprocess_shell"}
SPAWN_OS = {"system", "popen", "execv", "execve", "execvp", "execvpe", "execl", "execlp", "execle", "execlpe",
            "spawnv", "spawnve", "spawnvp", "spawnvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe", "posix_spawn",
            "posix_spawnp"}
_DIRECT = re.compile(r"(subprocess\.(run|Popen|call|check_output|check_call)|asyncio\.create_subprocess_exec)\s*\(\s*\[?\s*"
                     r"[\"'](ffmpeg|ffprobe|exiftool)[\"']")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch):
    for k in list(os.environ):
        if k.startswith("MEDIA_SUBPROCESS_"):
            monkeypatch.delenv(k, raising=False)
    msp.reset_for_tests()
    yield
    msp.reset_for_tests()


# ═══════════════ ① 静态锁 ═══════════════
def _py_files() -> list[Path]:
    out = [p for p in (BACK).rglob("*.py") if "/tests/" not in p.as_posix()]
    out += list((ROOT / "deploy").rglob("*.py"))
    return sorted(out)


def _is_tool(s: Any) -> bool:
    return isinstance(s, str) and os.path.basename(s) in msp.MEDIA_TOOLS


def _scan(tree: ast.AST) -> tuple[list[int], list[int]]:
    """(起子进程的行号, 媒体工具证据的行号)：证据 = 列表字面量第一项是 ffmpeg/ffprobe/exiftool、shutil.which(工具)、
    或直接把工具名当第一个参数传给起进程的调用。"""
    spawns: list[int] = []
    evidence: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant) and _is_tool(node.elts[0].value):
            evidence.append(node.lineno)
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            base = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
            if base == "shutil" and name == "which" and node.args and isinstance(node.args[0], ast.Constant) \
                    and _is_tool(node.args[0].value):
                evidence.append(node.lineno)
            is_spawn = ((base == "subprocess" and name in SPAWN_SUBPROCESS) or (base == "asyncio" and name in SPAWN_ASYNCIO)
                        or (base == "os" and name in SPAWN_OS))
            if is_spawn:
                spawns.append(node.lineno)
                if node.args and isinstance(node.args[0], ast.Constant) and _is_tool(node.args[0].value):
                    evidence.append(node.lineno)
    return spawns, evidence


def test_全仓不许绕过笼子起媒体程序() -> None:
    bad: list[str] = []
    for p in _py_files():
        rel = p.relative_to(ROOT).as_posix()
        src = p.read_text(encoding="utf-8")
        if rel in WHITELIST:
            continue
        m = _DIRECT.search(src)
        if m:
            bad.append(f"{rel}: 直接起 {m.group(3)}（第 {src[:m.start()].count(chr(10)) + 1} 行）")
            continue
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        spawns, evidence = _scan(tree)
        if spawns and evidence:
            bad.append(f"{rel}: 既自己起子进程（行 {spawns[:4]}）又拿 ffmpeg/ffprobe/exiftool 当命令（行 {evidence[:4]}）"
                       "——要经 media_subprocess.run/popen/create_subprocess_exec")
    assert not bad, "\n".join(bad)


def test_笼子模块本身的硬约束() -> None:
    src = (BACK / "shared/media_subprocess.py").read_text(encoding="utf-8")
    assert msp.PROTOCOLS == "file,pipe,crypto" and '"file,pipe,crypto"' in src
    assert "shell=True" not in src.replace('kw.get("shell")', "").replace("shell=True is not allowed", "")
    assert "PR_SET_DUMPABLE" in src and "_PR_SET_NO_NEW_PRIVS" in src and "RLIMIT_DATA" in src
    assert 'env["HOME"] = "/tmp"' in src
    for k in msp._KEEP:
        assert not msp.is_secret_key(k), k
    assert (BACK / "shared/media_exiftool.py").read_text(encoding="utf-8").count("mp.run_capped(") >= 1
    sh = (ROOT / "scripts/typecheck_gradual.sh").read_text(encoding="utf-8")
    assert "shared/media_subprocess.py" in sh, "新模块要进 mypy 渐进闸"


def test_解码助手的笼子一字不动() -> None:
    nr = sandbox.DENY["x86_64"]
    assert {"socket", "socketpair", "execve", "execveat", "ptrace", "openat2"} <= set(nr)
    assert "execve" not in msp._DENY_NAMES, "ffmpeg 要被 exec 进来：媒体笼子不禁 execve（与解码助手不同）"
    src = (BACK / "media_worker/worker.py").read_text(encoding="utf-8")
    assert 'SB = _load("sandbox")' in src


# ═══════════════ ② 环境清洗 ═══════════════
_FAKE_SECRETS = {k: f"LEAK-{k.lower()}-9f3a7c" for k in (
    "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "SOUL_TOKEN", "SOUL_REMOTE_URL", "POC_POSTGRES_DSN", "DATABASE_URL",
    "REDIS_URL", "CONVO_ENC_KEY", "FEISHU_APP_SECRET", "FEISHU_APP_ID", "LARK_APP_SECRET", "WECOM_SECRET", "TYPESAFE_API_KEY",
    "CF_ACCESS_CLIENT_SECRET", "POSTGRES_PASSWORD", "DB_PASSWORD", "OPENAI_API_KEY", "SECRETARY_TOKEN", "DASHBOARD_TOKEN",
    "SENTRY_DSN", "META_BROKER_SECRET")}


def test_笼子里的环境只有白名单_密钥一个不漏(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in _FAKE_SECRETS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("TZ", "Asia/Kuala_Lumpur")
    r = msp.run([sys.executable, "-I", "-c", "import os, json; print(json.dumps(dict(os.environ)))"],
                capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    env = json.loads(r.stdout)
    assert env["HOME"] == "/tmp" and env["TZ"] == "Asia/Kuala_Lumpur"
    assert set(env) <= set(msp._KEEP) | {"HOME"}, sorted(env)
    assert not any(msp.is_secret_key(k) for k in env), sorted(env)
    assert not (set(env) & set(_FAKE_SECRETS))
    for v in _FAKE_SECRETS.values():
        assert v not in r.stdout
    # 调用方显式给的 env 同样过筛：密钥丢、无害的留、HOME 改不了
    e = msp.child_env({"ANTHROPIC_API_KEY": "x", "OMP_NUM_THREADS": "1", "HOME": "/root", "MY_PASSWORD": "p"})
    assert "ANTHROPIC_API_KEY" not in e and "MY_PASSWORD" not in e and e["OMP_NUM_THREADS"] == "1" and e["HOME"] == "/tmp"


def test_密钥键判定() -> None:
    for k in ("ANTHROPIC_API_KEY", "SOUL_TOKEN", "POC_POSTGRES_DSN", "CONVO_ENC_KEY", "FEISHU_APP_SECRET", "DB_PASSWORD",
              "CF_ACCESS_CLIENT_ID", "TYPESAFE_API_KEY", "REDIS_URL", "DATABASE_URL", "LARK_APP_ID", "WECOM_CORP_ID",
              "SESSION_COOKIE"):
        assert msp.is_secret_key(k), k
    for k in ("PATH", "HOME", "LANG", "TZ", "TMPDIR", "LD_LIBRARY_PATH", "NVIDIA_VISIBLE_DEVICES", "OMP_NUM_THREADS"):
        assert not msp.is_secret_key(k), k


# ═══════════════ ③ 参数硬化 ═══════════════
def test_参数硬化_已有的一字不动_没有的补上_幂等() -> None:
    from poc_pharma.shared import (
        local_render,
        media_exiftool,
        media_library,
        media_probe,
        media_shots,
    )
    p = Path("/spool/x.mp4")
    probe = {"video": {"width": 1920, "height": 1080, "sar": "1:1"}}
    untouched = [media_probe.ffprobe_cmd(p), media_probe.packets_cmd(p), media_exiftool.command(p, "/usr/bin/exiftool"),
                 media_shots.decode_cmd(p, 2.0, 320, 180), media_shots.refine_cmd(p, 1.0, 0.5, 25.0),
                 media_library.thumb_cmd(p, Path("/spool/t.jpg"), probe), local_render._dhash_cmd(p, 1.0)]
    for cmd in untouched:
        assert msp.harden(cmd) == list(cmd), cmd
    # asr / video_ingest 这类没带白名单的：-nostdin + 每个 -i 前补 -protocol_whitelist
    got = msp.harden(["ffmpeg", "-y", "-i", "/a.mp4", "-vn", "-ar", "16000", "-ac", "1", "-f", "wav", "/b.wav"])
    assert got == ["ffmpeg", "-nostdin", "-y", "-protocol_whitelist", "file,pipe,crypto", "-i", "/a.mp4", "-vn", "-ar", "16000",
                   "-ac", "1", "-f", "wav", "/b.wav"]
    assert got.index("-vn") > got.index("/a.mp4")
    two = msp.harden(["ffmpeg", "-nostdin", "-hide_banner", "-f", "rawvideo", "-i", "pipe:0", "-f", "wav", "-i", "/a.wav",
                      "-map", "0:v:0", "/out.mp4"])
    assert two.count("-protocol_whitelist") == 2 and two[two.index("-i") - 2] == "-protocol_whitelist"
    assert two.count("-nostdin") == 1
    mixed = msp.harden(["ffmpeg", "-nostdin", "-protocol_whitelist", "file", "-i", "/a.mp4", "-i", "/b.wav", "/o.mp4"])
    assert mixed == ["ffmpeg", "-nostdin", "-protocol_whitelist", "file", "-i", "/a.mp4", "-protocol_whitelist", "file,pipe,crypto",
                     "-i", "/b.wav", "/o.mp4"]
    # ffprobe：只补 -protocol_whitelist（ffprobe 不认 -nostdin）；nice 前缀保留
    fp = msp.harden(["nice", "-n", "10", "ffprobe", "-v", "error", "-show_format", "/a.mp4"])
    assert fp == ["nice", "-n", "10", "ffprobe", "-protocol_whitelist", "file,pipe,crypto", "-v", "error", "-show_format", "/a.mp4"]
    assert "-nostdin" not in fp
    # exiftool：-config "" 必须第一个
    assert msp.harden(["/usr/bin/exiftool", "-n", "-j", "/a.mp4"]) == ["/usr/bin/exiftool", "-config", "", "-n", "-j", "/a.mp4"]
    # 不是这三个程序 → 原样
    assert msp.harden(["nvidia-smi", "-L"]) == ["nvidia-smi", "-L"] and msp.harden([]) == []
    for cmd in (got, two, mixed, fp):
        assert msp.harden(cmd) == cmd
    assert msp.tool_name(["nice", "-n", "5", "/usr/bin/ffmpeg"]) == "ffmpeg" and msp.tool_index([]) == -1


# ═══════════════ ④ seccomp ═══════════════
needs_cage = pytest.mark.skipif(not LINUX or not msp.seccomp_available(), reason="本机装不上 seccomp")


@needs_cage
def test_笼子里不能联网_不能摸主进程_状态位对() -> None:
    code = ("import os, socket\n"
            "try:\n socket.socket(); print('net=allowed')\n"
            "except OSError as e: print('net=blocked:%d' % e.errno)\n"
            f"try:\n os.kill({os.getpid()}, 0); print('sig=allowed')\n"
            "except PermissionError: print('sig=blocked')\n"
            "os.kill(os.getpid(), 0); print('self=ok')\n"
            "st = dict(l.split(':', 1) for l in open('/proc/self/status') if ':' in l)\n"
            "print('seccomp=' + st['Seccomp'].strip() + ' nnp=' + st['NoNewPrivs'].strip())\n")
    r = msp.run([sys.executable, "-I", "-S", "-c", code], cage=True, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = r.stdout.split()
    assert "net=blocked:1" in out and "sig=blocked" in out and "self=ok" in out and "seccomp=2" in out and "nnp=1" in out
    # 不是媒体工具（cage 自动判）→ 不装 seccomp：联网照常
    r2 = msp.run([sys.executable, "-I", "-S", "-c", "import socket; socket.socket(); print('ok')"],
                 capture_output=True, text=True, timeout=60)
    assert r2.stdout.strip() == "ok"
    st = msp.status()
    assert st["seccomp"] is True and st["protocols"] == "file,pipe,crypto"


@pytest.mark.parametrize("arch", ["x86_64", "aarch64", "amd64", "arm64"])
def test_seccomp程序结构(arch: str) -> None:
    prog = msp.program(arch, 4242)
    a = sandbox.arch_of(arch)
    assert prog[0] == (0x20, 0, 0, 4) and prog[1][3] == sandbox.AUDIT_ARCH[a] and prog[2] == (0x06, 0, 0, sandbox.RET_KILL)
    assert prog[-1] == (0x06, 0, 0, sandbox.RET_ALLOW)
    for i, (code, jt, jf, _k) in enumerate(prog):
        if code & 0x07 == 0x05:
            assert i + 1 + jt < len(prog) and i + 1 + jf < len(prog)
    denied = {k for (c, jt, jf, k) in prog if c == 0x15 and jt == 0 and jf == 1}
    nr = sandbox.DENY[a]
    assert {nr["socket"], nr["socketpair"], nr["ptrace"], nr["process_vm_readv"], nr["pidfd_getfd"],
            nr["io_uring_enter"], msp._EXTRA_DENY[a]["kcmp"]} <= denied
    assert nr["execve"] not in denied and nr.get("unlinkat", -1) not in denied, "媒体笼子只禁联网 / 摸别的进程，不禁 exec 与写文件"
    assert len(prog) < 255
    with pytest.raises(ValueError):
        msp.program("riscv64", 1)


def test_装不上默认只做清洗_required时拒起(monkeypatch: pytest.MonkeyPatch) -> None:
    msp.reset_for_tests()
    monkeypatch.setitem(msp._SC, "ok", False)
    monkeypatch.setitem(msp._SC, "why", "test")
    argv, kw = msp.prepare(["ffprobe", "-v", "error", "/x"], {}, 5.0, None)
    assert argv[:3] == ["ffprobe", "-protocol_whitelist", "file,pipe,crypto"] and kw["env"]["HOME"] == "/tmp"
    assert kw["stdin"] == subprocess.DEVNULL and kw["cwd"] == "/" and kw["start_new_session"] and kw["close_fds"]
    monkeypatch.setenv("MEDIA_SUBPROCESS_SECCOMP", "required")
    with pytest.raises(RuntimeError):
        msp.prepare(["ffprobe", "/x"], {}, None, None)
    msp.reset_for_tests()
    monkeypatch.setenv("MEDIA_SUBPROCESS_SECCOMP", "0")
    assert msp.seccomp_available() is False and msp.seccomp_mode() == "off"


# ═══════════════ ⑤ 超时 / 缺程序 / shell ═══════════════
def test_超时生效_子进程被杀() -> None:
    t0 = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        msp.run([sys.executable, "-I", "-c", "import time; time.sleep(30)"], timeout=1, capture_output=True)
    assert time.monotonic() - t0 < 10


def test_缺程序照样FileNotFoundError_shell拒绝_input照传() -> None:
    with pytest.raises(FileNotFoundError):
        msp.run(["lucia-no-such-tool-xyz"], capture_output=True)
    with pytest.raises(ValueError):
        msp.run(["ffmpeg", "-version"], shell=True)
    r = msp.run([sys.executable, "-I", "-c", "import sys; sys.stdout.write(sys.stdin.read().upper())"],
                input=b"abc", capture_output=True, timeout=60)
    assert r.stdout == b"ABC"
    lim = dict(msp.limits(10.0))
    import resource
    assert lim[resource.RLIMIT_CORE] == 0 and resource.RLIMIT_CPU in lim and lim[resource.RLIMIT_CPU] >= 70
    assert resource.RLIMIT_CPU not in dict(msp.limits(None))


# ═══════════════ ⑥ 主进程自保 ═══════════════
@pytest.mark.skipif(not LINUX, reason="prctl 只在 Linux")
def test_主进程自保_同uid读不到environ() -> None:
    code = ("import os, sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from poc_pharma.shared import media_subprocess as m\n"
            "print(os.getpid(), m.dumpable(), int(m.protect_process()), m.dumpable(), flush=True)\n"
            "sys.stdin.readline()\n")
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "PYTHONPATH": str(ROOT)})
    try:
        assert p.stdout is not None and p.stdin is not None
        pid, before, ok, after = p.stdout.readline().split()
        assert ok == "1" and after == "0" and before in ("0", "1")
        if os.geteuid() != 0:
            with pytest.raises(PermissionError):
                open(f"/proc/{pid}/environ", "rb").close()
    finally:
        p.stdin.write("\n")
        p.stdin.close()
        p.wait(timeout=10)


def test_启动时调了进程自保() -> None:
    for f, marker in (("shared/service_base.py", "async def lifespan"), ("main.py", "async def lifespan")):
        src = (BACK / f).read_text(encoding="utf-8")
        body = src[src.index(marker):]
        i = body.index("protect_process()")
        assert "media_subprocess" in body[:i] and i < 2500, f


# ═══════════════ ⑦ 真 ffmpeg：逐字节一致 ═══════════════
needs_ff = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="本机没有 ffmpeg")


@needs_ff
def test_真ffmpeg_经笼子与直接跑输出逐字节相同(tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=160x90:rate=25:duration=1", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)], check=True)
    frame = ["ffmpeg", "-v", "error", "-i", str(clip), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"]
    a = subprocess.run(frame, capture_output=True, timeout=60, check=False)
    b = msp.run(frame, capture_output=True, timeout=60, check=False)
    assert a.returncode == 0 and b.returncode == 0 and a.stdout[:8] == b"\x89PNG\r\n\x1a\n"
    assert a.stdout == b.stdout, "取帧 PNG 不一致"
    probe = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(clip)]
    pa = subprocess.run(probe, capture_output=True, timeout=60, check=False)
    pb = msp.run(probe, capture_output=True, timeout=60, check=False)
    assert pa.returncode == 0 and pa.stdout == pb.stdout and json.loads(pb.stdout)["streams"]
    wav_a, wav_b = tmp_path / "a.wav", tmp_path / "b.wav"
    base = ["ffmpeg", "-y", "-i", str(clip), "-vn", "-ar", "16000", "-ac", "1", "-f", "wav"]
    subprocess.run([*base, str(wav_a)], capture_output=True, timeout=60, check=True)
    r = msp.run([*base, str(wav_b)], capture_output=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-300:]
    assert wav_a.read_bytes() == wav_b.read_bytes() and wav_b.stat().st_size > 1000
    # 伪装成媒体的「播放列表」：白名单之外的协议被拒（http 取不到 → 读不出来），而不是让 ffmpeg 去联网
    bad = tmp_path / "evil.m3u8"
    bad.write_text("#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:1.0,\nhttp://127.0.0.1:9/seg.ts\n#EXT-X-ENDLIST\n", encoding="utf-8")
    e = msp.run(["ffprobe", "-v", "error", "-show_format", "-of", "json", str(bad)], capture_output=True, timeout=60, check=False)
    assert e.returncode != 0 and (b"not on whitelist" in e.stderr or b"Protocol" in e.stderr or b"Invalid" in e.stderr)


@needs_ff
async def test_异步口_run_capped_经笼子(tmp_path: Path) -> None:
    from poc_pharma.shared import media_probe as mp
    clip = tmp_path / "c.mp4"
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=64x64:rate=10:duration=0.5", "-pix_fmt", "yuv420p", str(clip)], check=True)
    code, raw = await mp.run_capped(mp.ffprobe_cmd(clip), 30.0)
    assert code == 0 and json.loads(raw)["streams"][0]["codec_type"] == "video"
    proc = await msp.create_subprocess_exec(sys.executable, "-I", "-c", "import os, json; print(json.dumps(sorted(os.environ)))",
                                            stdout=subprocess.PIPE, timeout=30)
    out, _ = await proc.communicate()
    assert set(json.loads(out)) <= set(msp._KEEP) | {"HOME"}


# ═══════════════ ⑧ 现有测试钩子不失效 ═══════════════
def test_全局打桩subprocess_run照样拦得住笼子(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class _R:
        returncode = 0
        stdout = b""
        stderr = b""

    def _fake(cmd: list[str], **kw: Any) -> _R:
        seen["cmd"], seen["kw"] = list(cmd), kw
        return _R()
    monkeypatch.setattr(subprocess, "run", _fake)
    monkeypatch.setenv("SOUL_TOKEN", "leak")
    from poc_pharma.shared import asr
    asr._probe_duration("/tmp/x.mp4")
    assert seen["cmd"][:3] == ["ffprobe", "-protocol_whitelist", "file,pipe,crypto"] and "/tmp/x.mp4" in seen["cmd"]
    assert "SOUL_TOKEN" not in seen["kw"]["env"] and seen["kw"]["env"]["HOME"] == "/tmp" and callable(seen["kw"]["preexec_fn"])
