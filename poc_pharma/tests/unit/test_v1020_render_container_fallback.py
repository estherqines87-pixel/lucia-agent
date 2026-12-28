"""专业视频·第一步：main 调渲染容器 + 不在时回落本机（成片模块 short_video）。

代理起在测试进程里（协议与容器里相同，ffmpeg 用本机的）：
① 没配渲染容器：成片一下都不碰它（popen / info / run 一调就炸），产物与以前同口径（成片记录里没有 engine 项）；
② 配了但不在（套接字不存在）：回落本机、没有任何警告；
③ 走渲染容器：成片里的每个 ffmpeg / ffprobe（解码 / 编码 / 响度 / 回读）都经代理跑，画面与声音逐帧和本机成片完全相同；
④ 成片途中渲染容器没了（代理关掉）：整段改本机重做、成片照样出来、带一句人话警告、之后 60 秒按不在；
⑤ 渲染容器里没有这一路要的编码器（lgpl 档没有 x264/x265、机器上又没有能用的硬件编码）：整条成片改本机。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from poc_pharma.shared import render_agent as ra
from poc_pharma.shared import render_remote as rr
from poc_pharma.shared import short_video as sv
from poc_pharma.shared import video_encoders as venc

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
pytestmark = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")


@pytest.fixture(autouse=True)
def _iso(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    monkeypatch.delenv("LUCIA_RENDER_SOCK", raising=False)
    venc._MEM.clear()
    rr._INFO.update(at=0.0, path="", val=None)
    rr._STATE.update(down_until=0.0, lost_at=0.0)
    yield
    venc._MEM.clear()
    rr._INFO.update(at=0.0, path="", val=None)
    rr._STATE.update(down_until=0.0, lost_at=0.0)


@pytest.fixture
def content(tmp_path: Path) -> Path:
    """素材目录（与生产一样：素材、成片工作目录都在它下面）。"""
    root = tmp_path / "content"
    m = root / "7" / "3"
    m.mkdir(parents=True)
    Image.new("RGB", (480, 320), (240, 200, 120)).save(m / "photo.png")
    rng = np.random.default_rng(3)
    Image.fromarray((rng.random((320, 480, 3)) * 255).astype(np.uint8)).save(m / "noise.png")
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x240:rate=25:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(m / "clip.mp4")], check=True)
    return root


@pytest.fixture
def agent(content: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("RENDER_AGENT_ROOTS", str(content))
    sock_dir = Path(tempfile.mkdtemp(prefix="rs", dir="/tmp"))      # Unix 套接字路径 ≤108 字节
    srv = ra.make_server(str(sock_dir / "agent.sock"))
    seen: list[list[str]] = []
    real = ra.validate

    def _count(argv: Any, allowed: list[str] | None = None) -> list[str]:
        seen.append(list(argv))
        return real(argv, allowed)

    monkeypatch.setattr(ra, "validate", _count)
    srv.seen = seen  # type: ignore[attr-defined]
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    th.start()
    monkeypatch.setenv("LUCIA_RENDER_SOCK", str(sock_dir / "agent.sock"))
    try:
        yield srv
    finally:
        if not srv.closing:
            ra.stop(srv)
        shutil.rmtree(sock_dir, ignore_errors=True)


def _spec(content: Path, **kw: Any) -> dict[str, Any]:
    m = content / "7" / "3"
    base: dict[str, Any] = {
        "aspect": "9:16", "fps": 25, "short_side": 160, "quality": "draft", "music": "soft_keys", "end_card": None,
        "lang": "en", "encoder": "auto",
        "shots": [{"path": str(m / "photo.png"), "kind": "image", "dur": 1.2, "caption": "Hello"},
                  {"path": str(m / "clip.mp4"), "kind": "video", "dur": 1.5, "demuxer": "mov"},
                  {"path": str(m / "noise.png"), "kind": "image", "dur": 1.2}]}
    base.update(kw)
    return base


def _md5s(p: str) -> str:
    """逐帧画面 + 声音的 md5（与容器 / 文件头无关，只看解出来的内容）。"""
    r = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", p, "-map", "0", "-f", "framemd5", "-"],
                       capture_output=True, check=True)
    return "\n".join(ln for ln in r.stdout.decode().splitlines() if not ln.startswith("#"))


# ═══ ① ② 不在 = 回落 ════════════════════════════════════════════════════
def test_没配渲染容器_成片一下都不碰它(content: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("没配渲染容器时不许碰它")

    for name in ("popen", "run", "info", "check_lost"):
        monkeypatch.setattr(rr, name, _boom)
    res = sv.render(_spec(content), content / "7" / "3" / "_render")
    info = res["encodes"]["e0"]["info"]
    assert info["encoder"] == "libx264" and "engine" not in info and not res["timeline"]["warnings"]


def test_配了但套接字不在_回落本机无警告(content: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUCIA_RENDER_SOCK", str(content / "_render" / "agent.sock"))
    res = sv.render(_spec(content), content / "7" / "3" / "_render")
    assert "engine" not in res["encodes"]["e0"]["info"] and not res["timeline"]["warnings"]


# ═══ ③ 走渲染容器 ═══════════════════════════════════════════════════════
def test_走渲染容器_每个进程都经代理_与本机逐帧相同(content: Path, agent: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    wd = content / "7" / "3" / "_render"
    remote = sv.render(_spec(content), wd)
    r_md5 = _md5s(remote["mp4"])
    tools = [c[0] for c in agent.seen]
    assert remote["encodes"]["e0"]["info"]["engine"] == "render" and not remote["timeline"]["warnings"]
    joined = [" ".join(c) for c in agent.seen]
    assert any("rawvideo" in j and "pipe:1" in j for j in joined), "视频素材解码在容器里"
    assert any("pipe:0" in j and "libx264" in j for j in joined), "编码在容器里（帧从本端管道进）"
    assert any("loudnorm" in j for j in joined), "配乐响度标准化在容器里"
    assert "ffprobe" in tools, "成片回读在容器里"
    monkeypatch.delenv("LUCIA_RENDER_SOCK")
    n = len(agent.seen)
    local = sv.render(_spec(content), content / "7" / "3" / "_render_local")
    assert len(agent.seen) == n and "engine" not in local["encodes"]["e0"]["info"]
    assert _md5s(local["mp4"]) == r_md5, "同一个 ffmpeg 程序：走不走渲染容器，画面与声音逐帧相同"


# ═══ ④ 途中断开 ═══════════════════════════════════════════════════════
def test_成片途中渲染容器没了_整段改本机重做(content: Path, agent: Any) -> None:
    fired = threading.Event()

    def _prog(frac: float) -> None:
        if frac > 0.3 and not fired.is_set():
            fired.set()
            ra.stop(agent)              # 容器停 / 被杀：代理杀掉在跑的编码与解码进程

    spec = _spec(content, shots=_spec(content)["shots"] * 2)
    res = sv.render(spec, content / "7" / "3" / "_render", progress=_prog)
    assert fired.is_set()
    info = res["encodes"]["e0"]["info"]
    assert sv._W_REMOTE_LOST in res["timeline"]["warnings"] and "engine" not in info
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", res["mp4"]],
                         capture_output=True, text=True, check=True).stdout
    assert abs(float(out) - res["duration"]) < 0.2
    assert rr.down() and not rr.available(), "之后 60 秒按不在（下一条成片直接本机）"


def test_渲染容器里的编码进程自己失败_不当作断开(content: Path, agent: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """代理还在、只是编码失败（比如参数错）：照旧报成片失败，不偷偷改本机重做（不掩盖真错误）。"""
    real = sv._encoder_cmd

    def _bad(*a: Any, **k: Any) -> list[str]:
        cmd = real(*a, **k)
        cmd[cmd.index("-preset") + 1] = "no-such-preset"
        return cmd

    monkeypatch.setattr(sv, "_encoder_cmd", _bad)
    with pytest.raises(sv.RenderError):
        sv.render(_spec(content), content / "7" / "3" / "_render")
    assert not rr.down()


# ═══ ⑤ 容器缺编码器 ════════════════════════════════════════════════════
def test_渲染容器没有要的编码器_整条改本机(content: Path, agent: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(venc, "engine_supports", lambda enc: venc.current_engine() != "remote" or "x26" not in enc)
    res = sv.render(_spec(content), content / "7" / "3" / "_render")
    info = res["encodes"]["e0"]["info"]
    assert info["encoder"] == "libx264" and "engine" not in info and not res["timeline"]["warnings"]
    assert not any("pipe:0" in " ".join(c) and "libx264" in c for c in agent.seen), "编码没进容器"
    assert os.path.isfile(res["mp4"])
