"""专业视频·第一步：编码器探测认渲染容器的 FFmpeg（video_encoders 的 remote 引擎）。

① 本机引擎一字不变：指纹算法与以前逐字节相同、探测仍走本机；
② 渲染容器引擎：版本 / 编码器 / 试编全在容器里跑；指纹另含「引擎 + buildconf 指纹 + 许可档」——构建一变就重探，
   同一构建第二次直接用缓存（不起任何进程）；FFmpeg 9.0.2 的版本号、hevc_nvenc 的 p210le 都认；
③ 新能力（H.264 10bit 硬编、H.264/HEVC 4:2:2 10bit 硬编 / 硬解）**只在真实试编 + 回读核对通过后才标可用**：
   退出码 0 但回读不对（悄悄换了像素格式 / profile）、硬解与 CPU 解码字节不同、硬解报错 → 都不标；构建没有
   nv-codec-headers 13（没有 p210）→ 一项都不试；lgpl 档没有 x264/x265 → 硬解样片改用试编通过的 NVENC 出；
④ 中途失败标记只记当前引擎；VA-API 设备节点按当前引擎取；渲染容器缺编码器时 engine_supports 说「没有」。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import render_remote as rr
from poc_pharma.shared import video_encoders as venc

V9 = "ffmpeg version 9.0.2-lucia-gpl Copyright (c) 2000-2026 the FFmpeg developers"
PIX13 = "yuv420p nv12 p010le yuv444p p012le p016le nv16 p210le p212le p216le cuda"


@pytest.fixture(autouse=True)
def _iso(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("CONTENT_HWENC", "auto")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    venc._MEM.clear()
    venc.set_engine("local")
    yield
    venc._MEM.clear()
    venc.set_engine("local")


def _info(*, build: str = "b" * 64, gpu: str = "NVIDIA GeForce RTX 5090", cc: float = 12.0, driver: str = "580.95",
          dri: list[str] | None = None, license: str = "gpl") -> dict[str, Any]:
    return {"ok": True, "agent": 1, "ffmpeg": {"version": V9, "major": 9, "minor": 0, "buildconf_sha256": build,
                                               "license": license},
            "devices": {"nvidia": True, "wsl_dxg": False, "dri": dri or [], "darwin": False},
            "gpu": {"vendor": "nvidia", "name": gpu, "driver": driver, "cc": cc}}


class FakeContainer:
    """假渲染容器：按命令内容给出 Blackwell 那样的结果；可配置哪些项「悄悄出错」。"""

    def __init__(self, encoders: tuple[str, ...] = ("h264_nvenc", "hevc_nvenc", "libx264", "libx265"),
                 pix: str = PIX13, silent_422: bool = False, hw_dec_diff: bool = False, hw_dec_fail: bool = False,
                 enc_fail: tuple[str, ...] = ()) -> None:
        self.encoders, self.pix = encoders, pix
        self.silent_422, self.hw_dec_diff, self.hw_dec_fail, self.enc_fail = silent_422, hw_dec_diff, hw_dec_fail, enc_fail
        self.calls: list[list[str]] = []
        self.last_enc: dict[str, str] = {}

    @staticmethod
    def _cp(cmd: list[str], rc: int = 0, out: bytes = b"", err: bytes = b"") -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(cmd, rc, out, err)

    def __call__(self, cmd: list[str], timeout: float, input: bytes | None = None) -> Any:
        self.calls.append(cmd)
        if cmd[:3] == ["ffmpeg", "-hide_banner", "-version"]:
            return self._cp(cmd, out=(V9 + "\n").encode())
        if cmd[:3] == ["ffmpeg", "-hide_banner", "-encoders"]:
            return self._cp(cmd, out="".join(f" V....D {e:<20} x\n" for e in self.encoders).encode())
        if cmd[:3] == ["ffmpeg", "-hide_banner", "-h"]:
            return self._cp(cmd, out=f"Encoder hevc_nvenc:\n    Supported pixel formats: {self.pix}\n".encode())
        if cmd[0] == "ffprobe":
            enc = self.last_enc
            codec = "h264" if "h264" in enc.get("enc", "") else "hevc"
            pix = enc.get("pix", "yuv420p")
            prof = enc.get("prof", "")
            want_pix = {"p010le": "yuv420p10le", "p210le": "yuv422p10le", "yuv420p": "yuv420p",
                        "nv12": "yuv420p"}.get(pix, pix)
            if self.silent_422 and pix == "p210le":
                want_pix = "yuv420p10le"            # 退出码 0，但偷偷换成了 4:2:0
            profile = {"high10": "High 10", "high422": "High 4:2:2", "rext": "Rext", "main10": "Main 10",
                       "main": "Main", "high": "High"}.get(prof, "Main")
            return self._cp(cmd, out=json.dumps({"streams": [{"codec_name": codec, "pix_fmt": want_pix,
                                                              "profile": profile}]}).encode())
        # ffmpeg 作业
        if "-hwaccel" in cmd:                       # GPU 强制硬解
            if self.hw_dec_fail:
                return self._cp(cmd, rc=218, err=b"[hevc @ 0x1] Hardware is lacking required capabilities\n")
            return self._cp(cmd, out=b"FRAMES-DIFF" if self.hw_dec_diff else b"FRAMES")
        if "rawvideo" in cmd:                       # CPU 参考解码
            return self._cp(cmd, out=b"FRAMES")
        enc = cmd[cmd.index("-c:v") + 1] if "-c:v" in cmd else ""
        vf = cmd[cmd.index("-vf") + 1] if "-vf" in cmd else ""
        pix = cmd[cmd.index("-pix_fmt") + 1] if "-pix_fmt" in cmd else vf.replace("format=", "").split(",")[0]
        prof = cmd[cmd.index("-profile:v") + 1] if "-profile:v" in cmd else ""
        self.last_enc = {"enc": enc, "pix": pix, "prof": prof}
        if enc in self.enc_fail:
            return self._cp(cmd, rc=187, err=b"[x] YUV422P not supported\n[x] No capable devices found\n")
        return self._cp(cmd, out=b"\x00\x00\x00\x18ftyp-fragmented")


def _use_fake(monkeypatch: pytest.MonkeyPatch, fake: FakeContainer, info: dict[str, Any] | None = None) -> None:
    monkeypatch.setattr(rr, "info", lambda *a, **k: info if info is not None else _info())
    monkeypatch.setattr(venc, "_rrun", fake)


# ═══ ① 本机引擎一字不变 ═════════════════════════════════════════════════
def test_本机引擎指纹算法与以前逐字节相同() -> None:
    dev = {"nvidia": True, "wsl_dxg": False, "dri": [], "darwin": False}
    gpu = {"name": "NVIDIA GeForce RTX 4070", "driver": "610.88", "cc": 8.9}
    ff = {"version": "ffmpeg version 7.1.5", "encoders": ["h264_nvenc", "libx264"]}
    old = hashlib.sha256(json.dumps({"dev": dev, "gpu": gpu, "ff": ff["version"], "enc": ["h264_nvenc"],
                                     "mode": "auto"}, sort_keys=True).encode()).hexdigest()[:24]
    assert venc._fingerprint(dev, gpu, ff, "auto") == old
    assert venc._fingerprint(dev, gpu, ff, "auto", {"engine": "remote", "build": "x"}) != old
    assert venc.current_engine() == "local"


def test_本机引擎_探测不碰渲染容器(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(venc, "devices", lambda: {"nvidia": False, "wsl_dxg": False, "dri": [], "darwin": False})

    def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("本机引擎不许问渲染容器")

    monkeypatch.setattr(rr, "info", _boom)
    monkeypatch.setattr(venc, "_rrun", _boom)
    rep = venc.detect()
    assert rep["family"] == "cpu" and "engine" not in rep and "hw_caps" not in rep


# ═══ ② 渲染容器引擎 ═════════════════════════════════════════════════════
def test_容器引擎_认9_0_试编走容器_新能力全试并标可用(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeContainer()
    _use_fake(monkeypatch, fake)
    with venc.using("remote"):
        rep = venc.detect()
        assert venc.select("h264", 10) == "h264_nvenc", "H.264 10bit 硬编试编通过才选它"
        assert venc.select("hevc", 10) == "hevc_nvenc"
    assert rep["engine"] == "remote" and rep["ffmpeg"]["major"] == 9 and rep["ffmpeg"]["license"] == "gpl"
    assert rep["gpu"]["chip"] == "nv_blackwell" and rep["nv_422"] == "supported"
    assert rep["pick"] == {"h264_8": "h264_nvenc", "hevc_8": "hevc_nvenc", "hevc_10": "hevc_nvenc",
                           "h264_10": "h264_nvenc"}
    assert {k: v["ok"] for k, v in rep["hw_caps"].items()} == {
        "h264_10_enc": True, "h264_422_10_enc": True, "hevc_422_10_enc": True,
        "hevc_10_dec": True, "hevc_422_10_dec": True, "h264_422_10_dec": True}
    assert not rep["notes"]
    trials = [c for c in fake.calls if c[0] == "ffmpeg" and "-f" in c and "mp4" in c]
    assert trials and all(c[-1] == "pipe:1" for c in trials), "试编输出走管道（容器里不落文件）"
    n = len(fake.calls)
    with venc.using("remote"):
        assert venc.detect()["fp"] == rep["fp"]
    assert len(fake.calls) == n, "同一构建第二次直接用缓存"
    venc._MEM.clear()
    with venc.using("remote"):
        assert venc.detect()["fp"] == rep["fp"] and len(fake.calls) == n, "重启后读文件缓存"
    monkeypatch.setattr(rr, "info", lambda *a, **k: _info(build="c" * 64))
    with venc.using("remote"):
        rep2 = venc.detect()
    assert rep2["fp"] != rep["fp"] and len(fake.calls) > n, "构建（buildconf 指纹）一变就重探"
    with venc.using("remote"):
        st = venc.status()
    assert st["engine"] == "remote" and all(st["hw_caps"].values())


def test_新能力_退出码0但回读不对_不标可用(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_fake(monkeypatch, FakeContainer(silent_422=True, hw_dec_diff=True))
    with venc.using("remote"):
        rep = venc.detect()
        assert venc.select("h264", 10) == "h264_nvenc"
    caps = rep["hw_caps"]
    assert caps["h264_10_enc"]["ok"] and not caps["h264_422_10_enc"]["ok"] and not caps["hevc_422_10_enc"]["ok"]
    assert "mismatch" in caps["hevc_422_10_enc"]["why"]
    assert not caps["hevc_10_dec"]["ok"] and "differ" in caps["hevc_10_dec"]["why"], "硬解结果与 CPU 解码不同 = 不可用"
    assert any("试编" in n for n in rep["notes"]), "登记表说支持、实测没过 → 如实写进说明"


def test_新能力_试编报错_硬解报错_不标可用并写原因(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeContainer(hw_dec_fail=True, enc_fail=("h264_nvenc",))
    _use_fake(monkeypatch, fake, _info(gpu="NVIDIA GeForce RTX 4070", cc=8.9))
    with venc.using("remote"):
        rep = venc.detect()
        assert venc.select("h264", 8) == "libx264" and venc.select("h264", 10) == "libx264"
    caps = rep["hw_caps"]
    assert caps["h264_10_enc"] == {"ok": False, "encoder": "h264_nvenc", "why": "YUV422P not supported"}
    assert caps["hevc_422_10_dec"]["why"] == "Hardware is lacking required capabilities"
    assert rep["nv_422"] == "unsupported" and "h264_10" not in rep["pick"]


def test_构建没有13头文件_新能力一项都不试(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeContainer(pix="yuv420p nv12 p010le yuv444p cuda")
    _use_fake(monkeypatch, fake)
    with venc.using("remote"):
        rep = venc.detect()
    assert rep["hw_caps"] and not any(v["ok"] for v in rep["hw_caps"].values())
    assert all("nv-codec-headers 13" in v["why"] for v in rep["hw_caps"].values())
    assert not any("p210le" in " ".join(c) or "-hwaccel" in c for c in fake.calls)
    assert rep["nv_422"] == "need_stage1"


def test_lgpl档_硬解样片用试编通过的NVENC出(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeContainer(encoders=("h264_nvenc", "hevc_nvenc"))
    _use_fake(monkeypatch, fake, _info(license="lgpl"))
    with venc.using("remote"):
        rep = venc.detect()
        assert venc.engine_supports("hevc_nvenc") and not venc.engine_supports("libx264")
    assert rep["ffmpeg"]["license"] == "lgpl" and all(v["ok"] for v in rep["hw_caps"].values())
    samples = [c for c in fake.calls if c[0] == "ffmpeg" and c[-1] == "pipe:1" and "-hwaccel" not in c
               and "rawvideo" not in c and "-frames:v" in c and c[c.index("-frames:v") + 1] == "12"]
    assert samples and all("libx26" not in " ".join(c) for c in samples)
    assert any("hevc_nvenc" in c for c in samples)


def test_没有显卡的渲染容器_全CPU_不试硬件(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeContainer(encoders=("libx264", "libx265"))
    inf = _info()
    inf["devices"] = {"nvidia": False, "wsl_dxg": False, "dri": [], "darwin": False}
    inf["gpu"] = {}
    _use_fake(monkeypatch, fake, inf)
    with venc.using("remote"):
        rep = venc.detect()
    assert rep["family"] == "cpu" and rep["hw_caps"] == {} and not rep["trials"]
    assert set(rep["pick"].values()) == {"libx264", "libx265"}
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setattr(venc, "_rrun", FakeContainer(encoders=("h264_nvenc",)))
    with venc.using("remote"):
        off = venc.detect()
        assert off["mode"] == "off" and off["engine"] == "remote" and not venc.engine_supports("libx264")


def test_渲染容器不应答_按CPU报告且不抛(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rr, "info", lambda *a, **k: None)
    with venc.using("remote"):
        rep = venc.detect()
        assert venc.select("hevc", 10) == "libx265"
    assert rep["engine"] == "remote" and rep["family"] == "cpu" and "不可用" in rep["notes"][0]


# ═══ ④ 引擎范围 ═══════════════════════════════════════════════════════
def test_中途失败标记只记当前引擎(monkeypatch: pytest.MonkeyPatch) -> None:
    venc._MEM["L"] = {"pick": {"hevc_8": "hevc_nvenc"}, "trials": {}}
    venc._MEM["R"] = {"pick": {"hevc_8": "hevc_nvenc"}, "trials": {}, "engine": "remote"}
    with venc.using("remote"):
        venc.mark_failed("hevc_nvenc", "session limit")
    assert venc._MEM["R"]["pick"]["hevc_8"] == "libx265" and venc._MEM["L"]["pick"]["hevc_8"] == "hevc_nvenc"
    venc.mark_failed("hevc_nvenc", "x")
    assert venc._MEM["L"]["pick"]["hevc_8"] == "libx265"


def test_VAAPI设备节点按当前引擎取(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(venc, "devices", lambda: {"nvidia": False, "wsl_dxg": False, "dri": ["/dev/dri/renderD128"],
                                                  "darwin": False})
    monkeypatch.setattr(rr, "info", lambda *a, **k: _info(dri=["/dev/dri/renderD129", "/etc/x"]))
    assert venc.hw_global_args("h264_vaapi") == ["-vaapi_device", "/dev/dri/renderD128"]
    with venc.using("remote"):
        assert venc.hw_global_args("h264_vaapi") == ["-vaapi_device", "/dev/dri/renderD129"]
        assert venc.hw_global_args("hevc_nvenc") == []
    assert venc.engine_supports("anything"), "本机引擎恒 True（以前的行为）"


def test_ffmpeg9_解析_422判定_H264十位用high10() -> None:
    def run(cmd: list[str], _t: float) -> Any:
        out = {"-version": V9 + "\n", "-encoders": " V....D hevc_nvenc   x\n V....D h264_nvenc  x\n",
               "-h": f"    Supported pixel formats: {PIX13}\n"}[cmd[2]]
        return subprocess.CompletedProcess(cmd, 0, out.encode(), b"")

    ff = venc._ffmpeg_info_with(run)
    assert (ff["major"], ff["minor"]) == (9, 0) and "p210le" in ff["nvenc_pix"]
    assert venc.nvidia_422("nv_blackwell", ff, "580.95") == "supported"
    assert venc.nvidia_422("nv_dgx_spark", ff, "580.95") == "supported", "DGX Spark 驱动 580 配 headers 13.0"
    assert venc.nvidia_422("nv_ada", ff, "610.88") == "unsupported"
    rate = {"mode": "crf"}
    assert "high10" in venc.codec_args("h264_nvenc", "h264", 10, "sdr", rate, gop=60)
    a8 = venc.codec_args("h264_nvenc", "h264", 8, "sdr", rate, gop=60)
    assert a8[a8.index("-profile:v") + 1] == "high", "8bit 与以前同参数"


# ═══ 真渲染容器（可选：设了 LUCIA_RENDER_E2E_SOCK 且套接字在才跑）═══════════════════
@pytest.mark.skipif(not os.path.exists(os.getenv("LUCIA_RENDER_E2E_SOCK") or "/nonexistent"),
                    reason="没有在跑的渲染容器（LUCIA_RENDER_E2E_SOCK）")
def test_真渲染容器_探测认9_0(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUCIA_RENDER_SOCK", os.environ["LUCIA_RENDER_E2E_SOCK"])
    rr._INFO.update(at=0.0, path="", val=None)
    rr._STATE.update(down_until=0.0, lost_at=0.0)
    with venc.using("remote"):
        rep = venc.detect(force=True)
    assert rep["engine"] == "remote" and rep["ffmpeg"]["major"] == 9 and rep["ffmpeg"]["license"] in ("gpl", "lgpl")
    if rep["gpu"]:
        assert set(rep["hw_caps"]) == set(venc.hw_cap_keys())
