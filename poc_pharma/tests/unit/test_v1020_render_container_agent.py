"""专业视频·第一步：渲染容器的作业代理（render_agent）与 main 侧客户端（render_remote）行为锁。

代理在测试进程里起在临时 Unix 套接字上、用本机 ffmpeg 跑（协议与容器里完全相同，只是 ffmpeg 不同）：
① 参数检查：只认 ffmpeg / ffprobe；绝对路径必须在允许目录内（滤镜参数里的 file=/x、movie=/x 也查）；除 pipe:/file: 外的
   协议、concat/hls/dash/tee 格式一律拒；ocio:// 内置配置与 /dev/null、/dev/dri/* 放行；成片真实会发的命令全部放行；
② 文件描述符直传：本端写管道 → 容器里的 ffmpeg 编码；容器里的 ffmpeg 解码 → 本端读管道；日志文件原样交过去；
③ 生命周期：kill 立即生效（-9）、wait 超时抛 TimeoutExpired、communicate 超时后可再调、退出码原样回来；不留进程不漏描述符；
④ 不在 = 回落：没配 LUCIA_RENDER_SOCK → available() 立刻 False 且不碰文件系统；配了但套接字不在 / 不应答 → False；
   代理关闭（容器停）→ 进行中的作业判「断开」、60 秒内一律按不在；被拒的作业抛 RemoteError、对端描述符都关掉。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import render_agent as ra
from poc_pharma.shared import render_remote as rr

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")


@pytest.fixture(autouse=True)
def _reset_state() -> Iterator[None]:
    rr._INFO.update(at=0.0, path="", val=None)
    rr._STATE.update(down_until=0.0, lost_at=0.0)
    yield
    rr._INFO.update(at=0.0, path="", val=None)
    rr._STATE.update(down_until=0.0, lost_at=0.0)


@pytest.fixture
def agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, Path]]:
    if not HAVE_FF:
        pytest.skip("需要 ffmpeg/ffprobe")
    root = tmp_path / "content"
    root.mkdir()
    # Unix 套接字路径上限 108 字节：pytest 的临时目录带中文用例名会超，套接字单独放短目录（生产路径只有 41 字节）
    sock = Path(tempfile.mkdtemp(prefix="rs", dir="/tmp")) / "agent.sock"
    monkeypatch.setenv("RENDER_AGENT_ROOTS", str(root))
    srv = ra.make_server(str(sock))
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    th.start()
    monkeypatch.setenv("LUCIA_RENDER_SOCK", str(sock))
    try:
        yield srv, root
    finally:
        if not srv.closing:
            ra.stop(srv)
        shutil.rmtree(sock.parent, ignore_errors=True)


def _fds() -> int:
    return len(os.listdir("/proc/self/fd"))


# ═══ ① 参数检查 ═══════════════════════════════════════════════════════
def test_参数检查_允许与拒绝(tmp_path: Path) -> None:
    root = str(tmp_path)
    ok_cmds = [
        ["ffmpeg", "-nostdin", "-f", "mov", "-i", f"{root}/1/2/m_a.mov", "-vf",
         f"setpts=(PTS-STARTPTS)/0.5,scale=in_color_matrix=bt709,format=gbrp16le,lut3d=file={root}/1/2/lut_x.cube"
         ":interp=tetrahedral,fps=30000/1001,scale=1080:1920:force_original_aspect_ratio=increase,"
         "crop=1080:1920:(iw-1080)*0.5000:(ih-1920)*0.5000", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        ["ffmpeg", "-y", "-vaapi_device", "/dev/dri/renderD128", "-f", "rawvideo", "-s", "1080x1920", "-r",
         "30000/1001", "-i", "pipe:0", "-f", "wav", "-i", f"{root}/1/2/_render/.render_x/music.wav", "-map", "0:v:0",
         "-c:v", "libx265", "-x265-params", "log-level=error:aq-mode=3:colorprim=bt709:transfer=bt709", "-tag:v",
         "hvc1", "-movflags", "+faststart+negative_cts_offsets", f"{root}/1/2/_render/.render_x/video.mp4"],
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,pix_fmt",
         "-of", "json", f"file:{root}/a.mp4"],
        ["ffmpeg", "-f", "lavfi", "-i", "testsrc2=s=256x144:r=30:d=0.5", "-vf",
         "format=gbrpf32le,ocio=config=ocio\\://studio-config-latest:input='S-Log3 S-Gamut3.Cine':output='Camera Rec.709'",
         "-f", "null", "/dev/null"],
        ["ffmpeg", "-i", "pipe:0", "-af", "loudnorm=I=-16:TP=-1.5:print_format=json", "-f", "null", "-"],
    ]
    for c in ok_cmds:
        out = ra.validate(c, [root])
        assert out[1:] == c[1:] and os.path.basename(out[0]) == c[0]
    bad = [
        (["sh", "-c", "id"], "only ffmpeg"),
        (["ffmpeg", "-i", "/etc/passwd", "-f", "null", "-"], "outside"),
        (["ffmpeg", "-i", f"{root}/../etc/passwd", "-f", "null", "-"], "outside"),
        (["ffmpeg", "-f", "lavfi", "-i", "movie=/etc/hosts", "-f", "null", "-"], "outside"),
        (["ffmpeg", "-i", f"{root}/a.mp4", "-vf", "lut3d=file=/etc/x.cube", "-f", "null", "-"], "outside"),
        (["ffmpeg", "-i", "http://example.com/a.mp4", "-f", "null", "-"], "protocol"),
        (["ffmpeg", "-i", "concat:a.mp4|b.mp4", "-f", "null", "-"], "protocol"),
        (["ffmpeg", "-f", "concat", "-i", f"{root}/list.txt", "-f", "null", "-"], "format"),
        (["ffmpeg", "-i", f"{root}/a.mp4", "-f", "tee", "-"], "format"),
        (["ffmpeg", "-i", "file:/etc/shadow"], "outside"),
        (["ffmpeg", "-i", "a\x00b"], "NUL"),
        ("ffmpeg -i x", "list"),
    ]
    for c, why in bad:
        with pytest.raises(ra.JobRejectedError, match=why):
            ra.validate(c, [root])


def test_参数检查_符号链接逃出允许目录也拒(tmp_path: Path) -> None:
    root = tmp_path / "content"
    root.mkdir()
    (root / "evil").symlink_to("/etc")
    with pytest.raises(ra.JobRejectedError):
        ra.validate(["ffmpeg", "-i", str(root / "evil" / "passwd")], [str(root)])


# ═══ ② 描述符直传 ═════════════════════════════════════════════════════
@needs_ff
def test_本端写帧_容器编码_容器解码_本端读帧(agent: tuple[Any, Path]) -> None:
    _srv, root = agent
    out = root / "o.mp4"
    log = root / "enc.log"
    with open(log, "wb") as lf:
        p = rr.popen(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
                      "-pix_fmt", "rgb24", "-s", "64x48", "-r", "30", "-i", "pipe:0", "-c:v", "mpeg4", str(out)],
                     stdin=rr.PIPE, stdout=rr.DEVNULL, stderr=lf)
        assert p.pid and p.poll() is None
        assert p.stdin is not None
        for i in range(30):
            p.stdin.write(bytes([i * 8]) * (64 * 48 * 3))
        p.stdin.close()
        assert p.wait(timeout=30) == 0
    assert out.stat().st_size > 0
    d = rr.popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(out), "-f", "rawvideo", "-pix_fmt", "rgb24",
                  "pipe:1"], stdin=rr.DEVNULL, stdout=rr.PIPE, stderr=rr.DEVNULL)
    assert d.stdout is not None
    buf = bytearray(64 * 48 * 3)
    n = 0
    while d.stdout.readinto(buf):
        n += 1
    assert n == 30 and d.wait(timeout=10) == 0
    bad = rr.popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(root / "missing.mp4"), "-f", "null", "-"],
                   stderr=open(log, "wb"))  # noqa: SIM115
    assert bad.wait(timeout=10) != 0
    assert b"missing.mp4" in log.read_bytes(), "容器里的 ffmpeg 直接写进本端打开的日志文件"


@needs_ff
def test_run_与_communicate超时后可再调(agent: tuple[Any, Path]) -> None:
    p = rr.run(["ffprobe", "-hide_banner", "-version"], timeout=20)
    assert p.returncode == 0 and p.stdout.startswith(b"ffprobe version")
    echo = rr.run(["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "4x4", "-i", "pipe:0",
                   "-f", "rawvideo", "pipe:1"], timeout=20, input=bytes(range(16)) * 3)
    assert echo.returncode == 0 and echo.stdout == bytes(range(16)) * 3, "stdin 进 / stdout 出原样"
    slow = rr.popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc2=s=32x32:d=0.8:r=10",
                     "-f", "rawvideo", "pipe:1"], stdout=rr.PIPE, stderr=rr.PIPE)
    tries = 0
    while True:
        try:
            out, err = slow.communicate(timeout=0.1)
            break
        except subprocess.TimeoutExpired:
            tries += 1
    assert tries >= 2 and len(out) == 32 * 32 * 3 // 2 * 8 and slow.returncode == 0 and err == b"", \
        "8 帧 yuv420p 一个字节不少（testsrc2 默认 yuv420p）"


# ═══ ③ 生命周期 ═══════════════════════════════════════════════════════
@needs_ff
def test_kill立即生效_不留进程_不漏描述符(agent: tuple[Any, Path]) -> None:
    srv, _root = agent
    before = _fds()
    p = rr.popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc2=d=60",
                  "-f", "null", "-"], stdout=rr.PIPE)
    with pytest.raises(subprocess.TimeoutExpired):
        p.wait(timeout=0.3)
    assert p.poll() is None and srv.busy == 1
    t0 = time.monotonic()
    p.kill()
    assert p.wait(timeout=5) == -9 and time.monotonic() - t0 < 3 and not p.lost
    assert p.stdout is not None and p.stdout.read() == b""
    p.stdout.close()
    for _ in range(50):
        if srv.busy == 0:
            break
        time.sleep(0.05)
    assert srv.busy == 0 and not srv.procs
    assert _fds() <= before + 1


@needs_ff
def test_被拒的作业_抛RemoteError_本端描述符都关(agent: tuple[Any, Path]) -> None:
    before = _fds()
    for _ in range(5):
        with pytest.raises(rr.RemoteError, match="outside"):
            rr.popen(["ffmpeg", "-i", "/etc/passwd", "-f", "null", "-"], stdin=rr.PIPE, stdout=rr.PIPE, stderr=rr.PIPE)
    assert _fds() <= before + 1
    with pytest.raises(TypeError):
        rr.popen(["ffmpeg"], cwd="/")


# ═══ ④ 不在 = 回落 ════════════════════════════════════════════════════
def test_没配套接字_立刻False_不碰文件系统(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LUCIA_RENDER_SOCK", raising=False)

    def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("没配渲染容器时不许碰文件系统 / 套接字")

    monkeypatch.setattr(os.path, "exists", _boom)
    monkeypatch.setattr(rr.socket, "socket", _boom)
    assert not rr.configured() and not rr.available() and rr.info() is None
    for off in ("off", "0", " "):
        monkeypatch.setenv("LUCIA_RENDER_SOCK", off)
        assert not rr.available()


def test_配了但套接字不在_或不应答_按不在(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUCIA_RENDER_SOCK", str(tmp_path / "nope.sock"))
    assert not rr.available()
    import socket
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    p = tmp_path / "mute.sock"
    s.bind(str(p))
    s.listen(1)                      # 只监听不应答
    monkeypatch.setenv("LUCIA_RENDER_SOCK", str(p))
    rr._INFO.update(at=0.0, path="", val=None)
    t0 = time.monotonic()
    assert rr.info(timeout=0.5) is None and time.monotonic() - t0 < 3
    monkeypatch.setattr(rr, "ACK_TIMEOUT", 0.5)
    before = _fds()
    with pytest.raises(rr.RemoteError):
        rr.popen(["ffmpeg", "-version"], stdout=rr.PIPE)
    assert _fds() <= before + 1
    s.close()


@needs_ff
def test_代理关闭_进行中的作业判断开_之后按不在(agent: tuple[Any, Path]) -> None:
    srv, _root = agent
    assert rr.available()
    info = rr.info()
    assert info and info["ffmpeg"]["major"] >= 4 and info["roots"] == [str(_root)]
    p = rr.popen(["ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc2=d=60",
                  "-f", "null", "-"])
    t_mark = time.monotonic()
    time.sleep(0.3)
    ra.stop(srv)                     # 容器停 / 升级：代理杀掉在跑的进程、回「aborted」
    assert p.wait(timeout=10) == rr.LOST_RC and p.lost
    assert rr.lost_since(t_mark) and rr.down() and not rr.available()
    assert not os.path.exists(os.environ["LUCIA_RENDER_SOCK"]), "关闭时删掉套接字文件"
