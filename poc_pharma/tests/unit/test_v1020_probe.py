"""专业视频全做·G2——行为锁。

覆盖：
① 真识别：本机 ffmpeg 现场合成几秒、低分辨率的小样本（10bit HEVC + HLG/PQ 标记、120/240fps、SAR 2:1 变形 + 10bit 4:2:2 + 23.976、
  显示矩阵旋转 90°、原生竖拍、32bit 浮点 WAV + bext 时间码、可变帧率、苹果/安卓元数据键、灰平画面）跑 media_probe；
  杜比视界 / 360 / 视频 RAW / Apple Log 疑似这几种 ffmpeg 合成不出来的，用 ffprobe JSON 夹具喂 analyze()；照片 EXIF + GPS。
② 隐私：GPS 只存约 1km 粗化坐标、可关；probe 里不出现原始位置字段。
③ 只读本地、超时杀进程（假 ffprobe 睡 30 秒 → 很快返回 timeout、进程已不在）。
④ 人工点选 > 同机型记忆 > 自动识别；非法值拒绝；厂商私有块读取器接口只升不降。
⑤ 后台识别循环：一次一个、带条件写回（只改那一个素材条目·不动状态/更新时间/内容指纹）、期间素材被删/被换/被别人先写 → 不覆盖；
  失败退避与重试上限；成片中让路；挂进 main lifespan。
⑥ 素材库：企业隔离、员工只看自己的、分组与筛选、缩略图端点鉴权、人工点选端点与「同机型记住」。
⑦ 迁移三保险、mypy 渐进闸收编、出厂 import 闸、前端静态锁。
数据库用内存假后端（与 _PgBackend 同接口·同条件语义）；真 SQL 已另在 Postgres 临时表里跑过（事务回滚·不碰真表）。
"""
from __future__ import annotations

import asyncio
import copy
import itertools
import json
import os
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import dashboard_api, media_library_api
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_library as ml
from poc_pharma.shared import media_probe as mp

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
SRC = ROOT / "frontend" / "src"
HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="本机没有 ffmpeg/ffprobe")

BOSS = {"role": "boss", "account": "boss@x", "name": "王老板", "user_id": 1, "enterprise_id": 7, "open_id": ""}
MGR = {"role": "manager", "account": "mgr@x", "name": "李经理", "user_id": 2, "enterprise_id": 7, "open_id": ""}
EMP = {"role": "sales", "account": "emp@x", "name": "小陈", "user_id": 3, "enterprise_id": 7, "open_id": ""}
EMP2 = {"role": "sales", "account": "emp2@x", "name": "小周", "user_id": 4, "enterprise_id": 7, "open_id": ""}
OTHER = {"role": "boss", "account": "boss@y", "name": "别家老板", "user_id": 9, "enterprise_id": 8, "open_id": ""}


# ══ 合成样本（几秒·低分辨率·不下载任何样片）═══════════════════════════════════
def _ff(out: Path, *args: str) -> Path:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(out)], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        pytest.skip(f"ffmpeg 合成失败（本机编码器缺？）：{r.stderr[-200:]}")
    return out


def _has_encoder(name: str) -> bool:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30)
    return f" {name} " in r.stdout


@pytest.fixture(scope="module")
def smp(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    if not HAVE_FF:
        pytest.skip("本机没有 ffmpeg/ffprobe")
    d = tmp_path_factory.mktemp("g2samples")
    src = ["-f", "lavfi", "-i"]
    s: dict[str, Path] = {}
    if _has_encoder("libx265"):
        x265 = ["-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1", "-x265-params", "log-level=error"]
        s["hlg"] = _ff(d / "hlg.mp4", *src, "testsrc2=s=320x180:r=30", "-t", "0.5", *x265,
                       "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc")
        s["pq"] = _ff(d / "pq.mp4", *src, "testsrc2=s=320x180:r=25", "-t", "0.5", *x265,
                      "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc")
    h264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    s["sony"] = _ff(d / "sony.mov", *src, "testsrc2=s=320x180:r=120", *src, "sine=f=440:sample_rate=48000", "-t", "1",
                    *h264, "-c:a", "aac", "-timecode", "01:02:03:04", "-metadata", "make=Sony",
                    "-metadata", "model=ILME-FX3", "-metadata", "location=+31.2304+121.4737/",
                    "-metadata", "creation_time=2026-10-01T08:30:00Z")
    s["rot"] = _ff(d / "rot.mov", "-display_rotation", "90", "-i", str(s["sony"]), "-c", "copy")
    s["vert"] = _ff(d / "vert.mp4", *src, "testsrc2=s=180x320:r=30", "-t", "0.5", *h264)
    s["sar"] = _ff(d / "sar.mov", *src, "testsrc2=s=320x240:r=24000/1001", "-t", "0.5", "-vf", "setsar=2",
                   "-c:v", "libx264", "-pix_fmt", "yuv422p10le")
    s["f32"] = _ff(d / "f32.wav", *src, "sine=f=440:sample_rate=48000", "-t", "0.5", "-c:a", "pcm_f32le",
                   "-write_bext", "1", "-metadata", "time_reference=172800000", "-metadata", "originator=ZOOM F3")
    s["vfr"] = _ff(d / "vfr.mp4", *src, "testsrc2=s=160x90:r=30", "-t", "3",
                   "-vf", "setpts='if(lt(N,30),N/30,if(lt(N,60),1+(N-30)/15,3+(N-60)/30))/TB'",
                   "-fps_mode", "passthrough", *h264)
    meta = ["-movflags", "use_metadata_tags"]
    apple = ["-metadata", "com.apple.quicktime.make=Apple", "-metadata", "com.apple.quicktime.model=iPhone 16 Pro",
             "-metadata", "com.apple.quicktime.creationdate=2026-10-01T23:30:00+0800",
             "-metadata", "com.apple.quicktime.location.ISO6709=+31.2304+121.4737+005.000/"]
    s["apple0"] = _ff(d / "apple0.mov", *src, "testsrc2=s=320x180:r=240", "-t", "0.3", *h264, *meta, *apple,
                      "-metadata", "com.apple.quicktime.full-frame-rate-playback-intent=0")
    s["apple1"] = _ff(d / "apple1.mov", *src, "testsrc2=s=320x180:r=240", "-t", "0.3", *h264, *meta, *apple,
                      "-metadata", "com.apple.quicktime.full-frame-rate-playback-intent=1")
    andr = ["-metadata", "com.android.manufacturer=samsung", "-metadata", "com.android.model=SM-S948B"]
    s["and_slow"] = _ff(d / "and_slow.mp4", *src, "testsrc2=s=180x320:r=30", "-t", "0.5", *h264, *meta, *andr,
                        "-metadata", "com.android.capture.fps=240")
    s["and_tl"] = _ff(d / "and_tl.mp4", *src, "testsrc2=s=320x180:r=30", "-t", "0.5", *h264, *meta, *andr,
                      "-metadata", "com.android.capture.fps=1")
    s["flat"] = _ff(d / "flat.mp4", *src, "testsrc2=s=320x180:r=30", "-t", "1", "-vf", "eq=contrast=0.25:brightness=0.02",
                    *h264)
    return s


def _jpeg(path: Path, *, gps: bool = True, orient: int = 6) -> Path:
    from PIL import Image
    from PIL.TiffImagePlugin import IFDRational as R
    im = Image.new("RGB", (64, 48), (120, 160, 200))
    ex = Image.Exif()
    ex[0x010F] = "Canon"
    ex[0x0110] = "Canon EOS R5m2"
    ex[0x0112] = orient
    exi = ex.get_ifd(0x8769)
    exi[0x9003] = "2026:10:02 09:15:00"
    exi[0x9011] = "+08:00"
    exi[0x829A] = R(1, 125)
    exi[0x829D] = R(28, 10)
    exi[0x8827] = 400
    if gps:
        g = ex.get_ifd(0x8825)
        g[1], g[2] = "N", (R(31, 1), R(13, 1), R(49497, 1000))     # 31.230416…
        g[3], g[4] = "E", (R(121, 1), R(28, 1), R(25323, 1000))    # 121.473701…
    im.save(path, "JPEG", exif=ex.tobytes())
    return path


async def _probe(p: Path, kind: str | None = None) -> dict[str, Any]:
    return await mp.probe_path(p, kind=kind, label=p.name)


# ══ ① 真识别 ═══════════════════════════════════════════════════════════════
@needs_ff
async def test_10bit_HEVC_HLG与PQ_标准字段高置信(smp: dict[str, Path]) -> None:
    if "hlg" not in smp:
        pytest.skip("本机 ffmpeg 没有 libx265")
    p = await _probe(smp["hlg"])
    v = p["video"]
    assert p["ok"] and p["kind"] == "video" and p["v"] == mp.PROBE_VERSION and p["tool"] == "ffprobe"
    assert (v["codec"], v["codec_label"], v["profile"], v["bit_depth"], v["chroma"]) == ("hevc", "H.265", "Main 10", 10, "4:2:0")
    assert v["color"]["transfer"] == "arib-std-b67" and v["hdr"]["format"] == "hlg"
    c = p["detect"]["color"]
    assert (c["value"], c["conf"], c["rule"], c["family"]) == ("hlg", "high", "R4", "hdr")
    assert "color" not in p["needs_confirm"]
    q = await _probe(smp["pq"])
    assert (q["detect"]["color"]["value"], q["detect"]["color"]["rule"]) == ("pq", "R5")
    assert q["video"]["fps"]["label"] == "25" and q["signature"] != p["signature"]


@needs_ff
async def test_高帧率素材_机型_时间码_拍摄日期_粗化地点(smp: dict[str, Path]) -> None:
    p = await _probe(smp["sony"])
    cam = p["camera"]
    assert (cam["brand"], cam["brand_label"], cam["model"], cam["model_label"]) == ("sony", "Sony", "ILME-FX3", "FX3")
    assert p["detect"]["camera"]["conf"] == "high" and p["detect"]["camera"]["rule"] == "R1"
    sp = p["detect"]["speed"]
    assert (sp["value"], sp["rule"], sp["conf"], sp["to_fps"], sp["factor"]) == ("slowmo", "R15", "medium", "30/1", 4.0)
    assert p["video"]["fps"]["label"] == "120" and not p["video"]["vfr"]
    # 8bit 的 Sony：标准字段看不出是不是 S-Log → 色彩待确认（同机型同设置记住一次即可）
    assert p["detect"]["color"]["value"] == "unknown" and p["detect"]["color"]["rule"] == "L2"
    assert set(p["needs_confirm"]) == {"color", "speed"}
    assert p["detect"]["timecode"]["rule"] == "R26" and p["detect"]["timecode"]["value"].startswith("01:02:03")
    assert p["shot"]["tz"] == "utc" and p["shot"]["at"].startswith("2026-10-01T08:30:00")
    assert p["place"] == {"lat": 31.23, "lon": 121.47, "precision_km": 1.1, "source": "ISO6709"}
    assert p["audio"][0]["codec"] == "aac" and p["audio"][0]["float"] is False
    eff = mp.resolve(p)
    assert eff["label"] == "Sony FX3 · 色彩待确认 · 180p 120fps → 需要慢放"
    assert eff["speed"]["to_fps"] == "30/1" and eff["speed"]["factor"] == 4.0


@needs_ff
async def test_显示矩阵旋转90度与原生竖拍_都判竖拍(smp: dict[str, Path]) -> None:
    r = await _probe(smp["rot"])
    v = r["video"]
    assert v["rotation"] == 90 and (v["width"], v["height"]) == (320, 180)
    assert (v["display_width"], v["display_height"]) == (180, 320)
    assert r["detect"]["orientation"]["value"] == "portrait" and r["detect"]["orientation"]["rule"] == "R3"
    n = await _probe(smp["vert"])
    assert n["video"]["rotation"] == 0 and n["detect"]["orientation"]["value"] == "portrait"
    assert "竖拍" in mp.resolve(n)["label"]


@needs_ff
async def test_SAR变形_10bit_422_NTSC有理数帧率(smp: dict[str, Path]) -> None:
    p = await _probe(smp["sar"])
    v = p["video"]
    assert (v["sar"], v["bit_depth"], v["chroma"]) == ("2:1", 10, "4:2:2")
    assert (v["fps"]["num"], v["fps"]["den"], v["fps"]["label"]) == (24000, 1001, "23.976")
    assert (v["display_width"], v["display_height"]) == (640, 240)
    ln = p["detect"]["lens"]
    assert (ln["value"], ln["conf"], ln["rule"]) == (2.0, "high", "R19")
    # 10bit 又没有 HLG/PQ 标记 → 可能是 Log（厂商标识在私有块里读不到）
    assert p["detect"]["color"]["value"] == "unknown" and p["detect"]["color"]["rule"] == "L1"
    assert "lens" not in p["needs_confirm"] and "color" in p["needs_confirm"]
    assert "变形 ×2" in mp.resolve(p)["label"]


@needs_ff
async def test_32bit浮点WAV_bext时间码与录音机型号(smp: dict[str, Path]) -> None:
    p = await _probe(smp["f32"])
    assert p["kind"] == "audio" and p["video"] is None
    a = p["audio"][0]
    assert (a["codec"], a["float"], a["bit_depth"], a["sample_rate"]) == ("pcm_f32le", True, 32, 48000)
    assert p["detect"]["audio_float"]["value"] is True and p["detect"]["audio_float"]["rule"] == "R25"
    tc = p["detect"]["timecode"]
    assert (tc["value"], tc["source"]) == ("01:00:00.000", "bext")    # 172800000 ÷ 48000 = 3600 秒
    assert (p["camera"]["brand"], p["camera"]["model"]) == ("zoom", "F3")
    assert p["needs_confirm"] == [] and "32bit 浮点录音" in mp.resolve(p)["label"]


@needs_ff
async def test_可变帧率_用平均帧率判速度(smp: dict[str, Path]) -> None:
    p = await _probe(smp["vfr"])
    assert p["video"]["vfr"] is True and p["detect"]["vfr"]["rule"] == "V1" and p["detect"]["vfr"]["conf"] == "high"
    assert p["video"]["fps"] == p["video"]["avg_fps"] and p["video"]["fps"]["value"] < 30
    c = await _probe(smp["sony"])                       # 120 帧均匀
    assert c["video"]["vfr"] is False and c["detect"]["vfr"]["value"] is False and c["detect"]["vfr"]["conf"] == "high"


@needs_ff
async def test_苹果全帧率标记_安卓采集帧率(smp: dict[str, Path]) -> None:
    a0, a1 = await _probe(smp["apple0"]), await _probe(smp["apple1"])
    assert (a0["detect"]["speed"]["value"], a0["detect"]["speed"]["conf"]) == ("slowmo", "high")
    assert a0["detect"]["speed"]["factor"] == 8.0 and "speed" not in a0["needs_confirm"]
    assert (a1["detect"]["speed"]["value"], a1["detect"]["speed"]["rule"]) == ("normal", "R16")
    assert (a0["camera"]["brand"], a0["camera"]["model"]) == ("apple", "iPhone 16 Pro")
    assert a0["shot"] == {"at": "2026-10-01T23:30:00+08:00", "date": "2026-10-01", "tz": "local",
                          "source": "com.apple.quicktime.creationdate"}   # 当地时间：日期按当地
    assert a0["place"]["lat"] == 31.23 and a0["place"]["lon"] == 121.47
    s1, s2 = await _probe(smp["and_slow"]), await _probe(smp["and_tl"])
    assert (s1["detect"]["speed"]["value"], s1["detect"]["speed"]["rule"]) == ("already", "R17")
    assert (s2["detect"]["speed"]["value"], s2["detect"]["speed"]["rule"]) == ("timelapse", "R18")
    assert s1["camera"]["brand"] == "samsung" and "机内已变速" in mp.resolve(s1)["label"]


def _ff_json(**v: Any) -> dict[str, Any]:
    st = {"codec_type": "video", "codec_name": "hevc", "profile": "Main 10", "pix_fmt": "yuv420p10le", "width": 3840,
          "height": 1920, "sample_aspect_ratio": "1:1", "r_frame_rate": "30/1", "avg_frame_rate": "30/1",
          "color_primaries": "bt2020", "color_transfer": "bt709", "codec_tag_string": "hvc1", **v}
    return {"format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "5.0",
                       "tags": {"major_brand": "qt  ", "com.apple.quicktime.make": "Apple",
                                "com.apple.quicktime.model": "iPhone 16 Pro"}}, "streams": [st]}


def test_夹具_杜比视界_全景_视频RAW_疑似AppleLog() -> None:
    dv = mp.analyze(_ff_json(color_transfer="arib-std-b67", side_data_list=[
        {"side_data_type": "DOVI configuration record", "dv_profile": 8, "dv_level": 6,
         "dv_bl_signal_compatibility_id": 4}]))
    c = dv["detect"]["color"]
    assert (c["value"], c["rule"], c["family"]) == ("dolby_vision_hlg", "R6", "hdr")
    assert dv["video"]["hdr"]["dv_profile"] == 8 and dv["video"]["hdr"]["dv_compat_id"] == 4
    sph = mp.analyze(_ff_json(side_data_list=[{"side_data_type": "Spherical Mapping", "projection": "equirectangular",
                                               "yaw": 0, "pitch": 0, "roll": 0},
                                              {"side_data_type": "Stereo 3D", "type": "top and bottom"}]))
    assert (sph["detect"]["spherical"]["value"], sph["detect"]["spherical"]["rule"]) == ("equirect", "R22")
    assert sph["video"]["stereo3d"] == "top and bottom" and "360°" in mp.resolve(sph)["label"]
    # 苹果 + BT.2020 原色 + 不是 HLG/PQ → 疑似 Apple Log（低置信·让人确认）
    al = mp.analyze(_ff_json())
    assert (al["detect"]["color"]["value"], al["detect"]["color"]["rule"], al["detect"]["color"]["suspect"]) == \
        ("unknown", "R12", "apple_log")
    assert "color" in al["needs_confirm"]
    raw = mp.analyze(_ff_json(codec_name="", codec_tag_string="aprn"))
    assert (raw["detect"]["raw"]["value"], raw["detect"]["raw"]["evidence"]) == ("video_raw", "ProRes RAW")
    assert mp.analyze(_ff_json(), head=b"\x00\x00\x00\x14RED2")["detect"]["raw"]["value"] == "video_raw"


@needs_ff
async def test_灰平画面_缩略图判出疑似Log(smp: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = await _probe(smp["flat"])
    assert p["detect"]["color"]["value"] == "sdr"
    sha = "f" * 64
    tdir = tmp_path / "content" / "7" / "1"
    monkeypatch.setenv("CONTENT_MEDIA_DIR", str(tmp_path / "content"))
    name, spread = await ml.make_thumb(7, 1, smp["flat"], "video", sha, p)
    assert name == "thumb_ffffffffffffffff.jpg" and (tdir / name).is_file() and spread is not None and spread < 0.45
    mp.apply_flat_hint(p, spread)
    assert (p["detect"]["color"]["value"], p["detect"]["color"]["rule"]) == ("unknown", "R14")
    assert "color" in p["needs_confirm"]


# ══ ② 隐私：GPS 粗化 ══════════════════════════════════════════════════════════
def test_照片EXIF_机型时间转正与GPS只存粗化(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEDIA_GPS_MODE", raising=False)
    p = mp.probe_image_sync(_jpeg(tmp_path / "a.jpg"), "IMG_0001.JPG")
    assert p["ok"] and p["kind"] == "image"
    assert (p["camera"]["brand"], p["camera"]["model_label"]) == ("canon", "EOS R5 Mark II")
    assert p["shot"] == {"at": "2026-10-02T09:15:00+08:00", "date": "2026-10-02", "tz": "local", "source": "EXIF"}
    assert p["place"] == {"lat": 31.23, "lon": 121.47, "precision_km": 1.1, "source": "EXIF"}
    assert p["photo"]["exposure"] == "1/125" and p["photo"]["f_number"] == 2.8 and p["photo"]["iso"] == 400
    assert (p["photo"]["display_width"], p["photo"]["display_height"]) == (48, 64)       # EXIF 方向 6 → 转正后竖
    assert p["detect"]["orientation"]["value"] == "portrait" and p["needs_confirm"] == []
    blob = json.dumps(p, ensure_ascii=False)
    assert "31.2304" not in blob and "121.4737" not in blob and "GPS" not in blob
    monkeypatch.setenv("MEDIA_GPS_MODE", "off")
    assert mp.probe_image_sync(tmp_path / "a.jpg", "a.jpg")["place"] is None


@needs_ff
async def test_视频probe里没有原始位置字段(smp: dict[str, Path]) -> None:
    for k in ("sony", "apple0"):
        blob = json.dumps(await _probe(smp[k]), ensure_ascii=False)
        assert "ISO6709\":" not in blob and "+31.2304" not in blob and "location" not in blob


def test_ISO6709解析与粗化边界(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEDIA_GPS_MODE", raising=False)
    assert mp.parse_iso6709("+31.2304+121.4737+005.000/") == (31.2304, 121.4737)
    lat, lon = mp.parse_iso6709("+4043.9-07359.6/") or (0, 0)          # DDMM.m 写法
    assert abs(lat - 40.7317) < 0.001 and abs(lon + 73.9933) < 0.001
    assert mp.parse_iso6709("garbage") is None
    assert mp.coarse_gps(0.0, 0.0, "x") is None and mp.coarse_gps(91, 0, "x") is None
    assert mp.coarse_gps(-33.86785, 151.20732, "x") == {"lat": -33.87, "lon": 151.21, "precision_km": 1.1, "source": "x"}


# ══ ③ 只读本地 · 超时杀进程 ═══════════════════════════════════════════════════
def test_ffprobe命令_只许file协议_参数数组(tmp_path: Path) -> None:
    for cmd in (mp.ffprobe_cmd(tmp_path / "x.mp4"), mp.packets_cmd(tmp_path / "x.mp4"),
                ml.thumb_cmd(tmp_path / "x.mp4", tmp_path / "t.jpg", {})):
        i = cmd.index("-protocol_whitelist")
        assert cmd[i + 1] == "file"
        assert f"file:{tmp_path / 'x.mp4'}" in cmd
    assert "-skip_frame" in ml.thumb_cmd(tmp_path / "x.mp4", tmp_path / "t.jpg", {})   # 缩略图只解关键帧


async def test_超时杀掉ffprobe进程_不留孤儿(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    pidf = tmp_path / "pid"
    fake = bindir / "ffprobe"
    fake.write_text(f"#!/bin/sh\necho $$ > {pidf}\nexec sleep 30\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("MEDIA_PROBE_NICE", "0")
    media = tmp_path / "x.mp4"
    media.write_bytes(b"\x00" * 64)
    t0 = time.monotonic()
    p = await mp.probe_path(media, timeout=0.6)
    assert p["ok"] is False and p["error"] == "timeout" and time.monotonic() - t0 < 8
    pid = int(pidf.read_text().strip())
    await asyncio.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_文件不在_链接不跟(tmp_path: Path) -> None:
    p = await mp.probe_path(tmp_path / "nope.mp4")
    assert (p["ok"], p["error"]) == (False, "file_missing")
    real = tmp_path / "real.mp4"
    real.write_bytes(b"x")
    (tmp_path / "link.mp4").symlink_to(real)
    assert (await mp.probe_path(tmp_path / "link.mp4"))["error"] == "file_missing"


# ══ ④ 合并口径 / 点选校验 / 厂商读取器接口 ═══════════════════════════════════════
def test_人工选择优先于同机型记忆优先于自动() -> None:
    p = mp.analyze(_ff_json(**{"r_frame_rate": "120000/1001", "avg_frame_rate": "120000/1001"}))
    p["camera"] = mp.camera_block("Sony", "ILME-FX3")
    auto = mp.resolve(p)
    assert auto["color"]["source"] == "auto" and "color" in auto["needs_confirm"]
    rem = mp.resolve(p, None, {"color": "slog3_sgamut3cine"})
    assert (rem["color"]["value"], rem["color"]["source"], rem["color"]["family"]) == ("slog3_sgamut3cine", "remembered", "log")
    assert "color" not in rem["needs_confirm"] and "S-Log3" in rem["label"]
    man = mp.resolve(p, {"color": "hlg", "speed": "normal"}, {"color": "slog3_sgamut3cine", "speed": "slowmo"})
    assert (man["color"]["value"], man["color"]["source"]) == ("hlg", "manual")
    assert (man["speed"]["value"], man["speed"]["source"]) == ("normal", "manual") and "需要慢放" not in man["label"]
    sl = mp.resolve(p, {"speed": "slowmo"})
    assert sl["speed"]["to_fps"] == "30000/1001" and sl["speed"]["factor"] == 4.0
    cam = mp.resolve(p, {"camera": {"brand": "canon", "model": "EOS C70"}})
    assert (cam["camera"]["brand_label"], cam["camera"]["source"]) == ("Canon", "manual")


def test_点选值校验_auto恢复自动() -> None:
    sets, resets = mp.norm_choice({"camera": {"brand": "DJI", "model": " Mini 5 Pro "}, "color": "dlog_m",
                                   "speed": "auto", "lens": "1.33"})
    assert sets == {"camera": {"brand": "dji", "model": "Mini 5 Pro"}, "color": "dlog_m", "lens": 1.33}
    assert resets == ["speed"]
    for bad in ({"color": "xlog"}, {"color": "dolby_vision_hlg"}, {"color": "unknown"}, {"camera": {"brand": "nokia"}},
                {"lens": 1.4},
                {"speed": "fast"}, {"camera": "sony"}):
        with pytest.raises(ValueError):
            mp.norm_choice(bad)
    meta = mp.choice_meta()
    assert {b["key"] for b in meta["brands"]} >= {"sony", "canon", "nikon", "dji", "apple", "blackmagic", "other"}
    assert all(c["key"] not in ("dolby_vision_hlg", "unknown") for c in meta["colors"])   # 自动识别专用值不给人选
    assert mp.norm_choice({"color": "as_is"})[0] == {"color": "as_is"}                       # 人选「不确定（不调色）」
    assert mp.resolve(mp.analyze(_ff_json()), {"color": "as_is"})["color"]["family"] == "unknown"
    assert [x["value"] for x in meta["lenses"]] == [1.0, 1.33, 1.5, 1.6, 1.8, 2.0]


def test_厂商私有块读取器接口_只升不降(tmp_path: Path) -> None:
    p = mp.analyze(_ff_json(color_transfer="", color_primaries=""))
    p["camera"] = mp.camera_block("Sony", "ILME-FX3")

    def _reader(path: Path, probe: dict[str, Any]) -> dict[str, Any]:
        return {"color": {"value": "slog3_sgamut3cine", "conf": "high", "rule": "R7", "evidence": "rtmd"},
                "orientation": {"value": "landscape", "conf": "low", "rule": "X"},
                "bogus": {"value": 1, "conf": "high"}}

    mp.register_vendor_reader(_reader)
    try:
        before = copy.deepcopy(p["detect"]["orientation"])
        mp._apply_vendor(tmp_path / "x.mp4", p)
        assert p["detect"]["color"]["value"] == "slog3_sgamut3cine" and "color" not in p["needs_confirm"]
        assert "bogus" not in p["detect"] and p["detect"].get("orientation") == before
    finally:
        mp._VENDOR_READERS.remove(_reader)


# ══ ⑤ 后台识别循环（内存假后端·同 _PgBackend 条件语义）══════════════════════════
class MemCS:
    """content_store 的最小内存后端（只用到 get / insert）。"""

    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.ids = itertools.count(1)

    async def insert(self, row: dict[str, Any]) -> dict[str, Any]:
        i = next(self.ids)
        now = datetime.now(UTC)
        r = {"id": i, "guard": None, "approval_id": None, "content_hash": None, "scheduled_at": None,
             "created_at": now, "updated_at": now, "results": {}, "media": [], "video": {}, "platform_opts": {},
             "title": "", "status": "draft", **copy.deepcopy(row)}
        self.rows[i] = r
        return copy.deepcopy(r)

    async def get(self, eid: int, draft_id: int) -> dict[str, Any] | None:
        r = self.rows.get(int(draft_id))
        return copy.deepcopy(r) if r and r["eid"] == int(eid) else None


class MemLib:
    """media_library 的内存后端：条件与 _PgBackend 的 SQL 一致（同 id + 同指纹 + probe.at 仍是读到时那一版才写·不动 updated_at）。"""

    def __init__(self, c: MemCS) -> None:
        self.c = c
        self.ch: dict[tuple[int, str, str], dict[str, Any]] = {}
        self.writes = 0

    async def pending(self, version: int, max_tries: int, limit: int) -> list[dict[str, Any]]:
        out = []
        for r in sorted(self.c.rows.values(), key=lambda r: r["updated_at"], reverse=True):
            for m in r["media"]:
                if not isinstance(m, dict) or not m.get("sha256") \
                        or m.get("kind") not in ("image", "video", "audio", "transcode"):
                    continue
                p = m.get("probe")
                if (not isinstance(p, dict) or int(p.get("v") or 0) < version
                        or (p.get("ok") is False and int(p.get("tries") or 0) < max_tries)):
                    out.append({"draft_id": r["id"], "eid": r["eid"], "media": copy.deepcopy(m)})
        out.sort(key=lambda x: x["media"].get("probe") is not None)
        return out[:limit]

    async def write_probe(self, eid: int, draft_id: int, media_id: str, sha256: str, expect_at: str,
                          patch: dict[str, Any]) -> bool:
        r = self.c.rows.get(int(draft_id))
        if not r or r["eid"] != int(eid):
            return False
        if not any(m.get("id") == media_id and m.get("sha256") == sha256
                   and str((m.get("probe") or {}).get("at") or "") == expect_at for m in r["media"]):
            return False
        r["media"] = [{**m, **copy.deepcopy(patch)} if (m.get("id") == media_id and m.get("sha256") == sha256) else m
                      for m in r["media"]]
        self.writes += 1
        return True

    async def drafts(self, eid: int, owners: list[str] | None, draft_id: int | None, limit: int) -> list[dict[str, Any]]:
        rows = [copy.deepcopy(r) for r in self.c.rows.values() if r["eid"] == int(eid) and r["media"]
                and (owners is None or r["created_by"] in owners) and (draft_id is None or r["id"] == draft_id)]
        return sorted(rows, key=lambda r: (r["updated_at"], r["id"]), reverse=True)[:limit]

    async def choices(self, eid: int, scope: str | None = None) -> list[dict[str, Any]]:
        return [copy.deepcopy(v) for (e, s, _k), v in self.ch.items() if e == int(eid) and (scope is None or s == scope)]

    async def set_choice(self, eid: int, scope: str, key: str, choice: dict[str, Any], label: str, by: str,
                         by_name: str) -> None:
        self.ch[(int(eid), scope, key)] = {"scope": scope, "key": key, "choice": copy.deepcopy(choice), "label": label,
                                           "set_by": by, "set_by_name": by_name, "updated_at": datetime.now(UTC)}

    async def delete_choice(self, eid: int, scope: str, key: str) -> bool:
        return self.ch.pop((int(eid), scope, key), None) is not None


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[MemCS, MemLib]:
    c = MemCS()
    lib = MemLib(c)
    monkeypatch.setattr(cs, "_backend", c)
    monkeypatch.setattr(ml, "_backend", lib)
    monkeypatch.setattr(ml, "PAUSE_S", 0.0)
    monkeypatch.setenv("CONTENT_MEDIA_DIR", str(tmp_path / "content"))
    monkeypatch.delenv("MEDIA_GPS_MODE", raising=False)
    return c, lib


_mid = itertools.count(1)


async def _draft(c: MemCS, user: dict[str, Any], files: list[tuple[Path, str]], **kw: Any) -> dict[str, Any]:
    """建一条草稿并把样本文件「上传」进它的媒体目录（不经上传函数·与上传后的素材条目同形）。"""
    eid = int(user["enterprise_id"])
    d = await c.insert({"eid": eid, "created_by": user["account"], "created_by_name": user["name"],
                        "title": kw.pop("title", "测试内容"), **kw})
    media = []
    for src, kind in files:
        mid = f"m_{next(_mid):012x}"
        name = f"{mid}{src.suffix.lower()}"
        dst = cs.media_dir(eid, d["id"]) / name
        shutil.copy2(src, dst)
        import hashlib
        media.append({"id": mid, "kind": kind, "name": name, "rel_path": cs.rel_path(eid, d["id"], name),
                      "size": dst.stat().st_size, "sha256": hashlib.sha256(dst.read_bytes()).hexdigest(),
                      "label": src.name, "added_at": "2026-10-20T01:00:00+00:00"})
    c.rows[d["id"]]["media"] = media
    return copy.deepcopy(c.rows[d["id"]])


@needs_ff
async def test_识别循环_写回素材条目_不动状态更新时间与内容指纹(mem: tuple[MemCS, MemLib], smp: dict[str, Path],
                                                    tmp_path: Path) -> None:
    c, lib = mem
    d = await _draft(c, EMP, [(smp["sony"], "video"), (_jpeg(tmp_path / "p.jpg"), "image"), (smp["f32"], "audio")],
                     status="pending", approval_id=55)
    c.rows[d["id"]]["content_hash"] = cs.content_hash(c.rows[d["id"]])
    before = copy.deepcopy(c.rows[d["id"]])
    n = await ml.index_once()
    assert n == 3 and lib.writes == 3
    after = c.rows[d["id"]]
    assert (after["status"], after["updated_at"], after["approval_id"]) == ("pending", before["updated_at"], 55)
    assert cs.content_hash(after) == before["content_hash"] == after["content_hash"]     # 识别结果不进内容指纹
    assert [m["id"] for m in after["media"]] == [m["id"] for m in before["media"]]     # 顺序原样
    v, img, aud = after["media"]
    assert v["probe"]["ok"] and v["probe"]["camera"]["model_label"] == "FX3"
    assert img["probe"]["kind"] == "image" and aud["probe"]["kind"] == "audio"
    ddir = cs.media_dir(7, d["id"], create=False)
    for m in (v, img):
        assert m["thumb"] == f"thumb_{m['sha256'][:16]}.jpg" and (ddir / m["thumb"]).is_file()
    assert "thumb" not in aud
    assert await ml.index_once() == 0          # 都识别过了：下一轮无事可做


@needs_ff
async def test_条件写回_期间素材被删被换或别人先写_一律不覆盖(mem: tuple[MemCS, MemLib], smp: dict[str, Path]) -> None:
    c, lib = mem
    d = await _draft(c, EMP, [(smp["vert"], "video"), (smp["sar"], "video")])
    rows = await lib.pending(mp.PROBE_VERSION, ml.MAX_TRIES, 10)
    m0, m1 = rows[0]["media"], rows[1]["media"]
    # ① 读到之后素材被删了
    c.rows[d["id"]]["media"] = [x for x in c.rows[d["id"]]["media"] if x["id"] != m0["id"]]
    assert await ml.index_item(7, d["id"], m0) is False
    assert not (cs.media_dir(7, d["id"], create=False) / ml.thumb_name(m0["sha256"])).exists()   # 刚生成的缩略图不留
    # ② 别人（另一个进程）先写了一份 probe → 期望的「probe 仍为空」对不上
    theirs = {"v": mp.PROBE_VERSION, "ok": True, "at": "2026-10-20T09:00:00+00:00", "kind": "video", "mark": "theirs"}
    c.rows[d["id"]]["media"][0]["probe"] = theirs
    assert await ml.index_item(7, d["id"], m1) is False
    assert c.rows[d["id"]]["media"][0]["probe"] == theirs
    # ③ 文件被换（同 id 不同指纹）
    c.rows[d["id"]]["media"][0].pop("probe")
    c.rows[d["id"]]["media"][0]["sha256"] = "0" * 64
    assert await ml.index_item(7, d["id"], m1) is False and lib.writes == 0
    # ④ 别家企业的同号草稿：写不进去
    assert await lib.write_probe(8, d["id"], m1["id"], "0" * 64, "", {"probe": {}}) is False
    # ⑤ 识别期间整条草稿被删：生成缩略图时重新建出来的目录一并删掉（不留孤儿目录）
    del c.rows[d["id"]]
    assert await ml.index_item(7, d["id"], m1) is False
    assert not (Path(os.environ["CONTENT_MEDIA_DIR"]) / "7" / str(d["id"])).exists()


async def test_识别失败_退避后重试_到上限不再试(mem: tuple[MemCS, MemLib]) -> None:
    c, lib = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "x"})
    c.rows[d["id"]]["media"] = [{"id": "m_00000000dead", "kind": "video", "name": "m_00000000dead.mp4",
                                 "rel_path": f"7/{d['id']}/m_00000000dead.mp4", "sha256": "d" * 64}]
    assert await ml.index_once() == 1
    p = c.rows[d["id"]]["media"][0]["probe"]
    assert (p["ok"], p["error"], p["tries"]) == (False, "file_missing", 1)
    assert await ml.index_once() == 0                       # 退避中：不马上重试
    assert ml._retry_due(p, datetime.now(UTC) + timedelta(minutes=11))
    p["at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds")
    assert await ml.index_once() == 1 and c.rows[d["id"]]["media"][0]["probe"]["tries"] == 2
    c.rows[d["id"]]["media"][0]["probe"]["tries"] = ml.MAX_TRIES
    assert await lib.pending(mp.PROBE_VERSION, ml.MAX_TRIES, 10) == []


async def test_成片中让路(mem: tuple[MemCS, MemLib], monkeypatch: pytest.MonkeyPatch) -> None:
    c, _lib = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x"})
    c.rows[d["id"]]["media"] = [{"id": "m_0000000000aa", "kind": "video", "name": "m_0000000000aa.mp4", "sha256": "a" * 64}]
    from poc_pharma.shared import content_jobs as cj
    monkeypatch.setitem(cj._RUNNING, (7, 999), __import__("threading").Event())
    assert await ml.index_once() == 0
    assert "probe" not in c.rows[d["id"]]["media"][0]


def test_迁移三保险_同DDL() -> None:
    migs = sorted(p.name for p in (BACK / "db/migrations").glob("*.sql"))
    assert "0019_media_probe_choices.sql" in migs
    mig = (BACK / "db/migrations/0019_media_probe_choices.sql").read_text(encoding="utf-8")
    base = (BACK / "db/schema.sql").read_text(encoding="utf-8")
    for line in ("CREATE TABLE IF NOT EXISTS media_probe_choices (", "scope           TEXT NOT NULL CHECK (scope IN ('file', 'preset'))",
                 "choice          JSONB NOT NULL DEFAULT '{}'::jsonb", "PRIMARY KEY (eid, scope, key)"):
        assert line in mig and line in base and line in ml._DDL, line
    # 写回 SQL：只改匹配的那一项、不碰 updated_at/status/content_hash、带企业与期望条件
    w = ml._WRITE_SQL
    assert "updated_at" not in w and "status" not in w and "content_hash" not in w
    assert "d.eid = $2" in w and "COALESCE(x.value->'probe'->>'at', '') = $5" in w and "WITH ORDINALITY" in w


# ══ ⑥ 素材库 / 端点：企业隔离 · 员工只看自己的 · 点选与记住 ═══════════════════════
@pytest.fixture
def client(mem: tuple[MemCS, MemLib]) -> tuple[TestClient, dict[str, Any]]:
    who: dict[str, Any] = {"u": EMP}

    async def _user() -> dict[str, Any]:
        return who["u"]

    app = FastAPI()
    app.include_router(media_library_api.router)
    app.dependency_overrides[dashboard_api.current_user] = _user
    return TestClient(app), who


@needs_ff
async def test_素材库_企业隔离_员工只看自己的_分组筛选(client: tuple, mem: tuple[MemCS, MemLib],
                                          smp: dict[str, Path], tmp_path: Path) -> None:
    c, who = client
    cmem, _lib = mem
    d1 = await _draft(cmem, EMP, [(smp["sony"], "video"), (smp["vert"], "video")], title="小陈的稿")
    d2 = await _draft(cmem, EMP2, [(smp["rot"], "video"), (_jpeg(tmp_path / "q.jpg"), "image")], title="小周的稿")
    d3 = await _draft(cmem, OTHER, [(smp["sony"], "video")], title="别家的稿")
    while await ml.index_once():
        pass
    r = c.get("/api/content/library").json()
    assert {it["draft_id"] for it in r["items"]} == {d1["id"]} and r["total"] == 2
    who["u"] = MGR
    r = c.get("/api/content/library", params={"group": "camera"}).json()
    assert {it["draft_id"] for it in r["items"]} == {d1["id"], d2["id"]} and d3["id"] not in {it["draft_id"] for it in r["items"]}
    gl = {g["key"]: g for g in r["groups"]}
    assert gl["sony|ILME-FX3"]["n"] == 2 and gl[""]["n"] == 1 and gl["canon|Canon EOS R5m2"]["n"] == 1
    assert gl["sony|ILME-FX3"]["label"] == "Sony FX3"
    only_unknown = c.get("/api/content/library", params={"camera": ""}).json()["items"]
    assert only_unknown and all(not it["eff"]["camera"]["brand"] for it in only_unknown)
    port = c.get("/api/content/library", params={"orientation": "portrait"}).json()["items"]
    assert {it["media_id"] for it in port} == {cmem.rows[d1["id"]]["media"][1]["id"], cmem.rows[d2["id"]]["media"][0]["id"],
                                              cmem.rows[d2["id"]]["media"][1]["id"]}
    fps = {g["key"]: g["label"] for g in c.get("/api/content/library", params={"group": "fps"}).json()["groups"]}
    assert fps["120"] == "120fps（高帧率）" and fps["image"] == "照片"
    it = next(x for x in r["items"] if x["media_id"] == cmem.rows[d1["id"]]["media"][0]["id"])
    assert it["eff"]["label"].startswith("Sony FX3") and it["thumb_url"].endswith("/thumb") and it["can_remember"]
    assert "rel_path" not in json.dumps(r) and "/var/spool" not in json.dumps(r)
    who["u"] = OTHER
    assert {x["draft_id"] for x in c.get("/api/content/library").json()["items"]} == {d3["id"]}
    # 单个素材 / 缩略图：别人的草稿 404（不暴露存在）
    mid = cmem.rows[d1["id"]]["media"][0]["id"]
    for path in (f"/api/content/drafts/{d1['id']}/media/{mid}/probe", f"/api/content/drafts/{d1['id']}/media/{mid}/thumb"):
        who["u"] = EMP2
        assert c.get(path).status_code == 404
        who["u"] = OTHER
        assert c.get(path).status_code == 404
        who["u"] = EMP
        assert c.get(path).status_code == 200
    th = c.get(f"/api/content/drafts/{d1['id']}/media/{mid}/thumb")
    assert th.headers["content-type"] == "image/jpeg" and th.content[:3] == b"\xff\xd8\xff"
    who["u"] = EMP2
    assert c.put(f"/api/content/drafts/{d1['id']}/media/{mid}/probe", json={"color": "hlg"}).status_code == 404
    who["u"] = {**EMP, "role": "vendor"}
    assert c.get("/api/content/library").status_code == 403


@needs_ff
async def test_手动点选与同机型同设置记住_不改草稿内容(client: tuple, mem: tuple[MemCS, MemLib], smp: dict[str, Path]) -> None:
    c, who = client
    cmem, lib = mem
    d1 = await _draft(cmem, EMP, [(smp["sony"], "video"), (smp["vert"], "video")], status="pending", approval_id=9)
    d2 = await _draft(cmem, EMP, [(smp["rot"], "video")])        # 同一台 FX3 同样设置（旋转不进签名）
    d9 = await _draft(cmem, OTHER, [(smp["sony"], "video")])     # 别家企业同机型
    while await ml.index_once():
        pass
    before = copy.deepcopy(cmem.rows[d1["id"]])
    mid = before["media"][0]["id"]
    path = f"/api/content/drafts/{d1['id']}/media/{mid}/probe"
    g = c.get(path).json()
    assert g["probe"]["camera"]["model"] == "ILME-FX3" and set(g["item"]["eff"]["needs_confirm"]) == {"color", "speed"}
    # 「同机型同设置以后自动套用」是企业级记忆，只有老板、经理能设——员工要记 → 403 人话，这一次什么都不存
    assert g["can_set_preset"] is False
    r = c.put(path, json={"color": "slog3_sgamut3cine", "speed": "slowmo", "remember": True})
    assert r.status_code == 403 and r.json()["detail"] == media_library_api.MSG["preset_need_manager"]
    assert not lib.ch, "403 时单个素材的点选也不存（不做半截）"
    # 员工只改这一个素材（file 级）照旧可以；不传 remember = 员工默认不记
    r = c.put(path, json={"color": "slog3_sgamut3cine", "speed": "slowmo"})
    assert r.status_code == 200, r.text
    eff = r.json()["item"]["eff"]
    assert (eff["color"]["value"], eff["color"]["source"], eff["speed"]["source"]) == ("slog3_sgamut3cine", "manual", "manual")
    assert eff["needs_confirm"] == [] and eff["label"] == "Sony FX3 · S-Log3 · 180p 120fps → 需要慢放"
    assert [k[1] for k in lib.ch] == ["file"] and r.json()["can_set_preset"] is False
    assert c.put(path, json={"speed": "slowmo", "remember": False}).status_code == 200
    after = cmem.rows[d1["id"]]
    assert (after["status"], after["updated_at"], after["media"]) == (before["status"], before["updated_at"], before["media"])
    # 经理：同机型同设置记住（不传 remember = 老板/经理默认记）
    who["u"] = MGR
    assert c.get(path).json()["can_set_preset"] is True
    r = c.put(path, json={"color": "slog3_sgamut3cine", "speed": "slowmo"})
    assert r.status_code == 200, r.text
    assert sorted(k[1] for k in lib.ch) == ["file", "preset"]
    after = cmem.rows[d1["id"]]
    assert (after["status"], after["updated_at"], after["media"]) == (before["status"], before["updated_at"], before["media"])
    # 同企业同机型同设置的另一条素材：自动套用（来源=记忆）；别的机型/别家企业不受影响
    items = {(x["draft_id"], x["media_id"]): x for x in c.get("/api/content/library").json()["items"]}
    twin = items[(d2["id"], cmem.rows[d2["id"]]["media"][0]["id"])]["eff"]
    assert (twin["color"]["value"], twin["color"]["source"]) == ("slog3_sgamut3cine", "remembered")
    other_cam = items[(d1["id"], before["media"][1]["id"])]["eff"]
    assert other_cam["color"]["source"] == "auto"
    who["u"] = OTHER
    there = c.get("/api/content/library").json()["items"]
    assert [x["draft_id"] for x in there] == [d9["id"]]
    assert there[0]["eff"]["color"]["source"] == "auto" and there[0]["eff"]["color"]["value"] == "unknown"
    # 记忆清单 / 删除权限（只有老板、经理能删·原来记下的人也能删）
    who["u"] = EMP2
    lst = c.get("/api/content/library/presets").json()
    pre = lst["items"]
    assert len(pre) == 1 and pre[0]["label"].startswith("Sony FX3 · H.264 8bit 4:2:0") and pre[0]["can_delete"] is False
    assert "set_by" not in pre[0] and pre[0]["set_by_name"] == "李经理" and lst["can_manage"] is False
    assert c.delete(f"/api/content/library/presets/{pre[0]['key']}").status_code == 403
    who["u"] = EMP
    assert c.delete(f"/api/content/library/presets/{pre[0]['key']}").json()["detail"] == \
        media_library_api.MSG["preset_forbidden"]
    assert c.put(path, json={"color": "auto", "remember": True}).status_code == 403    # 员工也不能从记忆里拿掉
    assert c.put(path, json={"color": "xlog"}).status_code == 400
    assert c.put(f"/api/content/drafts/{d1['id']}/media/m_nope00000000/probe", json={"color": "hlg"}).status_code == 404
    # 恢复自动（这一条的人工选择删掉；经理 remember=True 时同步从记忆里拿掉）
    who["u"] = MGR
    r = c.put(path, json={"color": "auto", "remember": True}).json()
    assert r["item"]["eff"]["color"]["source"] == "auto" and r["item"]["eff"]["speed"]["source"] == "manual"
    assert lib.ch[(7, "preset", pre[0]["key"])]["choice"] == {"speed": "slowmo"}
    assert c.get("/api/content/library/presets").json()["items"][0]["can_delete"] is True
    who["u"] = BOSS
    assert c.delete(f"/api/content/library/presets/{pre[0]['key']}").json()["ok"] is True
    assert (7, "preset", pre[0]["key"]) not in lib.ch
    # 成片组的接口：effective_for 给每个素材合并后的结果
    eff_map = await ml.effective_for(7, cmem.rows[d1["id"]])
    assert eff_map[mid]["speed"]["value"] == "slowmo" and eff_map[mid]["speed"]["source"] == "manual"


async def test_孤儿缩略图清扫(mem: tuple[MemCS, MemLib]) -> None:
    c, _lib = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x"})
    c.rows[d["id"]]["media"] = [{"id": "m_0000000000bb", "kind": "video", "sha256": "b" * 64, "thumb": "thumb_" + "b" * 16 + ".jpg"}]
    ddir = cs.media_dir(7, d["id"])
    keep, orphan, tmp = ddir / ("thumb_" + "b" * 16 + ".jpg"), ddir / ("thumb_" + "c" * 16 + ".jpg"), ddir / ".thumb_ab12cd34.jpg"
    other = ddir / "m_0000000000cc.mp4"
    for f in (keep, orphan, tmp, other):
        f.write_bytes(b"x")
        os.utime(f, (time.time() - 7200, time.time() - 7200))
    assert await ml.sweep_thumbs() == 2
    assert keep.exists() and other.exists() and not orphan.exists() and not tmp.exists()


# ══ ⑧ 补：上传组（G1）的「需要转码」素材与冲印过的照片 RAW ═══════════════════════
def _g1(c: MemCS, did: int, data: bytes, ext: str, *, kind: str, label: str, **extra: Any) -> dict[str, Any]:
    """按 content_upload.finish_item 的形状往草稿里加一条素材（文件 m_<id>.<ext> 落在草稿目录）。"""
    import hashlib
    mid = f"m_{next(_mid):012x}"
    name = f"{mid}.{ext}"
    (cs.media_dir(7, did) / name).write_bytes(data)
    item = {"id": mid, "kind": kind, "name": name, "rel_path": cs.rel_path(7, did, name), "mime": "application/octet-stream",
            "size": len(data), "w": None, "h": None, "dur": None, "sha256": hashlib.sha256(data).hexdigest(),
            "label": label, "added_at": "2026-10-21T01:00:00+00:00", "fmt": ext, "fmt_label": ext.upper(), "source": "upload",
            **extra}
    c.rows[did]["media"].append(item)
    return item


def _tc(key: str, label: str) -> dict[str, Any]:
    return {"key": key, "label": label, "guide": "（做法略）"}


async def test_需要转码_读不出来的视频RAW_给R28与R1c部分结论_退避到上限就停(mem: tuple[MemCS, MemLib]) -> None:
    c, lib = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "RAW"})
    braw = _g1(c, d["id"], b"\x00\x00\x00\x08junk" + b"\x00" * 200, "braw", kind="transcode", label="A001_C014_0920.braw",
               family="video_raw", transcode=_tc("braw", "Blackmagic RAW"))
    r3d = _g1(c, d["id"], b"\x00\x00\x00\x14RED2" + b"\x00" * 200, "r3d", kind="transcode", label="clip_0001",
              family="video_raw", transcode=_tc("r3d", "RED R3D"))
    nev = _g1(c, d["id"], b"\x00" * 64, "nev", kind="transcode", label="DSC_0001.NEV", family="video_raw",
              transcode=_tc("nraw", "Nikon N-RAW"))
    assert await ml.index_once() == 3
    got = {m["id"]: m for m in c.rows[d["id"]]["media"]}
    p = got[braw["id"]]["probe"]
    assert (p["ok"], p["partial"], p["tries"], p["kind"]) == (False, True, 1, "video")
    assert (p["detect"]["raw"]["value"], p["detect"]["raw"]["rule"], p["detect"]["raw"]["evidence"]) == \
        ("video_raw", "R28", "Blackmagic RAW")
    cam = p["detect"]["camera"]
    assert (cam["value"], cam["conf"], cam["rule"]) == ("blackmagic", "low", "R1c") and p["camera"]["brand_label"] == "Blackmagic"
    assert "thumb" not in got[braw["id"]]                       # 缩略图做不出来就不做
    assert got[braw["id"]]["transcode"]["key"] == "braw" and got[braw["id"]]["fmt"] == "braw"   # 上传组的键原样保留
    pr = got[r3d["id"]]["probe"]                                 # 没扩展名：靠文件头 RED2 + 上传组的 fmt
    assert pr["detect"]["raw"]["evidence"] == "RED R3D" and pr["detect"]["camera"]["value"] == "red"
    assert got[nev["id"]]["probe"]["detect"]["camera"]["value"] == "nikon"
    # 不卡住：退避中不重试；到上限后不再进待识别
    assert await ml.index_once() == 0
    for m in c.rows[d["id"]]["media"]:
        m["probe"]["tries"] = ml.MAX_TRIES
    assert await lib.pending(mp.PROBE_VERSION, ml.MAX_TRIES, 10) == []
    # 素材库：照样显示机型（低置信）+ 视频 RAW；类型筛选是「需要转码」；帧率组不出「transcodefps」
    lib_r = await ml.library(7, owners=None, group="fps")
    it = next(x for x in lib_r["items"] if x["media_id"] == braw["id"])
    assert it["state"] == "failed" and it["kind"] == "transcode" and it["transcode"] == "Blackmagic RAW"
    assert it["eff"]["label"] == "Blackmagic · 视频 RAW" and it["eff"]["needs_confirm"] == []
    assert it["keys"]["kind"] == "transcode" and it["keys"]["fps"] == "" and it["thumb_url"] is None
    assert {g["key"] for g in lib_r["facets"]["kind"]} == {"transcode"} and "transcode" not in {g["key"] for g in lib_r["groups"]}


@needs_ff
async def test_需要转码_ffprobe读得出元数据_照常出probe_画面解不了不做缩略图(mem: tuple[MemCS, MemLib], tmp_path: Path) -> None:
    c, _lib = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "MXF"})
    src = tmp_path / "mj.mov"                      # MJPEG MOV 的 stsd 四字符码改成 brxq：ffprobe 读得出宽高帧率、解不了画面
    _ff(src, "-f", "lavfi", "-i", "testsrc2=s=160x90:r=24", "-t", "0.3", "-c:v", "mjpeg")
    b = bytearray(src.read_bytes())
    j = b.index(b"jpeg", b.index(b"stsd"))
    b[j:j + 4] = b"brxq"
    it = _g1(c, d["id"], bytes(b), "mov", kind="transcode", label="A002_C003.mov", family="video",
             transcode=_tc("braw", "Blackmagic RAW"))
    assert await ml.index_once() == 1
    m = c.rows[d["id"]]["media"][0]
    p = m["probe"]
    assert p["ok"] is True and not p.get("partial") and p["video"]["width"] == 160 and p["video"]["fps"]["label"] == "24"
    assert (p["detect"]["raw"]["value"], p["detect"]["raw"]["evidence"]) == ("video_raw", "Blackmagic RAW")
    assert "thumb" not in m and it["id"] == m["id"]


@needs_ff
async def test_需要转码_全景原片_读得出就照常识别_标要先拼接(mem: tuple[MemCS, MemLib], smp: dict[str, Path]) -> None:
    c, _lib = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "360"})
    it = _g1(c, d["id"], smp["vert"].read_bytes(), "insv", kind="transcode", label="VID_20261021_120000_00_001.insv",
             family="video_raw", transcode=_tc("insv", "Insta360 360°"))
    assert await ml.index_once() == 1
    m = c.rows[d["id"]]["media"][0]
    p = m["probe"]
    assert p["ok"] and (p["detect"]["spherical"]["value"], p["detect"]["spherical"]["rule"]) == ("unstitched", "R23")
    assert p["camera"]["brand"] == "insta360" and p["detect"]["camera"]["rule"] == "R1c"
    assert m["thumb"] == ml.thumb_name(it["sha256"])            # 画面解得开：缩略图照做
    assert "全景原片（需拼接）" in mp.resolve(p)["label"]


def _tiff_raw(make: str, model: str, magic: bytes = b"") -> bytes:
    """一份带 IFD0 Make/Model 的 TIFF（冒充 TIFF 族相机 RAW）；magic 给了就改文件头（如 ORF 的 IIRO·Pillow 打不开）。"""
    import io as _io

    from PIL import Image
    buf = _io.BytesIO()
    Image.new("RGB", (40, 30), (90, 90, 90)).save(buf, "TIFF", tiffinfo={271: make, 272: model})
    raw = buf.getvalue()
    return (magic + raw[4:]) if magic else raw


async def test_照片RAW_读原文件认机型_原文件不在退回JPEG(mem: tuple[MemCS, MemLib], tmp_path: Path) -> None:
    c, _lib = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "RAW 照片"})
    did = d["id"]
    jpg = (tmp_path / "dev.jpg")
    from PIL import Image
    Image.new("RGB", (60, 90), (200, 180, 160)).save(jpg, "JPEG")      # 冲印出的 JPEG：竖·没有 EXIF
    jb = jpg.read_bytes()

    def _photo(raw: bytes, ext: str, label: str, *, keep_original: bool = True) -> dict[str, Any]:
        import hashlib
        item = _g1(c, did, jb, "jpg", kind="image", label=label, w=60, h=90, family="photo_raw")
        orig_name = f"{item['id']}.{ext}"
        if keep_original:
            (cs.media_dir(7, did) / orig_name).write_bytes(raw)
        c.rows[did]["media"][-1].update(fmt=ext, original={"name": orig_name, "size": len(raw),
                                                            "sha256": hashlib.sha256(raw).hexdigest(), "fmt": ext,
                                                            "mime": "image/x-raw"})
        return item

    nef = _photo(_tiff_raw("NIKON CORPORATION", "NIKON Z 8"), "nef", "DSC_0001.NEF")
    orf = _photo(_tiff_raw("OLYMPUS CORPORATION", "E-M1MarkIII", b"IIRO"), "orf", "P1010001.ORF")   # Pillow 打不开·读文件头
    gone = _photo(_tiff_raw("SONY", "ILCE-7M4"), "arw", "DSC09999.ARW", keep_original=False)
    assert await ml.index_once() == 3
    got = {m["id"]: m for m in c.rows[did]["media"]}
    p = got[nef["id"]]["probe"]
    assert p["ok"] and p["source_file"] == "original" and p["photo"]["raw"] is True
    assert (p["camera"]["brand"], p["camera"]["model_label"]) == ("nikon", "Z 8") and p["detect"]["camera"]["rule"] == "R1"
    assert (p["photo"]["display_width"], p["photo"]["display_height"]) == (60, 90)      # 横竖以冲出来的 JPEG 为准
    assert p["detect"]["orientation"]["value"] == "portrait"
    assert got[nef["id"]]["thumb"] == ml.thumb_name(nef["sha256"])                    # 缩略图用冲出来的 JPEG
    po = got[orf["id"]]["probe"]
    assert po["ok"] and po["source_file"] == "original" and po["camera"]["brand"] == "om"
    pg = got[gone["id"]]["probe"]
    assert pg["ok"] and pg["source_file"] == "derived" and pg["camera"]["brand"] == ""     # 原文件读不到 → 读 JPEG
    # 原文件名不许越出这个目录
    bad = dict(got[nef["id"]], original={"name": "../../8/1/m_x.nef"})
    assert ml.original_path(7, did, bad) is None


async def test_照片RAW冲印失败的需要转码素材_按照片读EXIF_不做缩略图(mem: tuple[MemCS, MemLib]) -> None:
    c, _lib = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "RAW"})
    _g1(c, d["id"], _tiff_raw("Canon", "Canon EOS R5m2"), "cr2", kind="transcode", label="IMG_0001.CR2",
        family="photo_raw", transcode=_tc("photo_raw", ""))
    assert await ml.index_once() == 1
    m = c.rows[d["id"]]["media"][0]
    assert m["probe"]["kind"] == "image" and m["probe"]["camera"]["model_label"] == "EOS R5 Mark II"
    assert "thumb" not in m
    it = (await ml.library(7, owners=None))["items"][0]
    assert it["keys"]["fps"] == "image" and "照片 RAW" in it["eff"]["label"]


def test_前端_同机型记住只给老板经理_员工置灰写明由谁设置() -> None:
    """非老板、经理看到的勾选框是灰的、不勾、旁边写「由老板或经理设置」，提交一律 remember=false。"""
    ml_tsx = (SRC / "MediaLibrary.tsx").read_text(encoding="utf-8")
    assert "const canPreset = det?.can_set_preset !== false;" in ml_tsx          # 旧后端没这个字段 → 按能设处理
    assert "const body: Record<string, any> = { remember: canPreset && remember };" in ml_tsx
    assert '<input type="checkbox" checked={canPreset && remember} disabled={!canPreset}' in ml_tsx
    assert '{canPreset ? det.settings_label : t("由老板或经理设置")}' in ml_tsx
    css = (SRC / "medialib.css").read_text(encoding="utf-8")
    assert ".qk-ml-rem.off" in css
    assert "can_set_preset: true" in ml_tsx                                       # 演示模式按老板


def test_待识别SQL含需要转码() -> None:
    assert "IN ('image', 'video', 'audio', 'transcode')" in ml._PENDING_SQL


# ══ ⑦ 前端静态锁 ═══════════════════════════════════════════════════════════════
def test_前端_素材库入口_格子标签_点选面板_缩略图带鉴权() -> None:
    ml_tsx = (SRC / "MediaLibrary.tsx").read_text(encoding="utf-8")
    cc = (SRC / "ContentCenter.tsx").read_text(encoding="utf-8")
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    css = (SRC / "medialib.css").read_text(encoding="utf-8")
    assert 'import MediaLibrary, { DraftProbeChip, ProbeEditor, useDraftProbes } from "./MediaLibrary";' in cc
    assert '<QsBtn onClick={onLib}>{t("素材库")}</QsBtn>' in cc
    assert "{probes[m.id] && <DraftProbeChip it={probes[m.id]} onOpen={() => setPe(m.id)} />}" in cc
    assert "onSaved={() => { setPe(null); setPeRev((v) => v + 1); }}" in cc       # 改完格子上的标签跟着刷新
    # 分组六轴 + 点选三开关 + 品牌→型号 + 同机型记住
    assert '[["date", "日期"], ["camera", "机型"], ["draft", "项目"], ["orientation", "横竖"], ["color", "色彩"], ["fps", "帧率"]]' in ml_tsx
    for s in ('axisRow("camera"', 'axisRow("color"', 'axisRow("speed"', 'axisRow("lens"', 't("同机型同设置的素材以后自动套用")',
              't("其他型号（可手填）")', "<em> → {l.act}</em>", 't("需要慢放")', "qs-day flat"):
        assert s in ml_tsx, s
    # 需要转码的素材只标「需要转码」不叠「需确认」；读不出来的（partial）也显示机型与 RAW 标识；内容里的格子那层归上传组不改
    assert '{it.kind === "transcode" ? <span className="cf">{t("需要转码")}</span> : l.warn && <span className="cf">{t("需确认")}</span>}' in ml_tsx
    assert 'if (e.raw?.value === "video_raw") parts.push(t("视频 RAW"));' in ml_tsx
    assert '(it?.kind === "transcode" && p?.kind === "video" && !p?.partial)' in ml_tsx
    assert '{m.kind !== "transcode" && <>{probes[m.id] && <DraftProbeChip' in cc
    # 缩略图一律带会话 fetch 成 blob（桌面端 file:// 跨源·<img src> 带不上会话头）
    assert "contentFileUrl(path)" in ml_tsx and "src={it.thumb_url" not in ml_tsx
    for ep in ("/api/content/library/meta", "/api/content/library?", "/media/${_cid(mediaId)}/probe", "/api/content/library/presets"):
        assert ep in api, ep
    assert 'export type MediaProbeChoiceBody = _CS["ProbeChoiceBody"];' in api
    gen = (SRC / "api-types.gen.ts").read_text(encoding="utf-8")
    assert "ProbeChoiceBody: {" in gen and '"/api/content/drafts/{draft_id}/media/{media_id}/probe"' in gen
    # 样式只作用在素材库自己的类名上（不改动全站样式）
    import re
    sels = [m.group(1).strip() for m in re.finditer(r"(?m)^([^@/{}\s][^{]*)\{", css)]
    assert sels and all(".qk-ml-" in s for s in sels), [s for s in sels if ".qk-ml-" not in s]
    # 演示素材与后端取值表对得上（演示里的品牌/色彩键都是后端认识的）
    keys_b = {b[0] for b in mp.BRANDS}
    for k in re.findall(r'\{ key: "([a-z0-9_]+)", label: "[^"]*", models', ml_tsx):
        assert k in keys_b, k
    for k in re.findall(r'\{ key: "([a-z0-9_]+)", label: "[^"]*", brands', ml_tsx):
        assert k in mp.COLOR_OPTS and mp.COLOR_OPTS[k][3], k
