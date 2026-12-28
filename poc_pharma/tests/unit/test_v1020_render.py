"""专业视频全做·G3 成片引擎 行为锁。

本机 ffmpeg **真出 1~2 秒低分辨率小片**再用 ffprobe 回读核对（不下载任何样片·素材全是现场合成的）：
① 画幅预设（9:16 / 4:5 / 3:4 / 1:1 / 16:9 / 17:9 / 2.39:1 / 3:2 / 4:3 / 6:5）每个一条 → 宽高、H.264 8bit 4:2:0、BT.709、
   moov 在前、不写 edit list、音画都从 0 开始；
② 帧率预设（23.976 / 24 / 25 / 29.97 / 30 / 48 / 50 / 59.94 / 60）每个一条 → r_frame_rate 带 1001 分母、帧数与时长；
③ 编码 / 位深 / HDR（H.264 8bit、HEVC 8/10bit、HLG、PQ）→ profile / 像素格式 / 传递特性；SDR 白进 HLG ≈ 75% 信号；
④ 峰值码率封顶真生效；加黑边进外框；变形去挤压（合成样本）；高帧率慢放（合成样本·逐帧亮度斜率）；旋转；用户 LUT；
   HDR 素材出 SDR 色调映射（含「文件没标但识别说是 HDR」与「人工选不调色」）；一次合成多路输出；硬件编码中途失败整段改 CPU；
⑤ 编码器探测：没设备零开销（不起任何子进程）、试编失败 / 输出不对回落 CPU、N 卡按代判 4:2:2（Blackwell 要 升级）、指纹
   缓存与中途失败标记；本机真有 NVENC 时实跑一条；
⑥ 工程包 1001 帧率：OTIO rate=30000/1001、FCP7 timebase 30 + ntsc TRUE、FCPXML frameDuration 1001/30000s 且所有时间是它的
   整数倍、EDL 30 帧非丢帧、README 写明；
⑦ 选路（各平台各出一版 / 出一版兼容·官方码率上限·HDR 只给 YouTube/抖音）+ 前端同款纯函数用 node 逐条对拍 + 前端副本逐字节；
⑧ 内容中心接线：规格规整只存非默认项、LUT 上传与核对、素材识别合并结果（G2 effective_for·夹具字典模拟）→ 镜头键、
   软导入没模块走老逻辑、成片后按平台存 variants（内容指纹 / 登记文件 / 素材包 / 视图都认）、超时预算按工作量放宽；
⑨ 发布适配器（FB/IG/Threads/TikTok/YouTube/B站/快手/公众号/企业微信客户朋友圈）一律经 content_jobs.video_for 拿本平台
   那一版与真实宽高（规则表 / YouTube Shorts / 幂等指纹 / 素材包同口径·不再三种比例查表）+ 前端每个平台一块 node 对拍。
"""
from __future__ import annotations

import copy
import io
import json
import os
import re
import shutil
import subprocess
import types
import zipfile
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from poc_pharma import content_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import short_video as sv
from poc_pharma.shared import timeline_export as te
from poc_pharma.shared import video_color as vc
from poc_pharma.shared import video_encoders as venc
from poc_pharma.shared import video_lut as vl
from poc_pharma.shared import video_presets as vp
from poc_pharma.tests.unit import test_content_center_1018 as cc

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")
mem = cc.mem
EMP = cc.EMP


@pytest.fixture(autouse=True)
def _cpu_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """真出片默认只用 CPU（结果与机器无关）；探测缓存写到临时目录。专测硬件的用例自己改回来。"""
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    venc._MEM.clear()


# ── 小工具 ──────────────────────────────────────────────────────────────
def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *args], check=True)


def _probe(path: str | Path) -> dict[str, Any]:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                       capture_output=True, check=True)
    return json.loads(r.stdout)


def _v(info: dict[str, Any]) -> dict[str, Any]:
    return next(s for s in info["streams"] if s["codec_type"] == "video")


def _boxes(path: str | Path) -> list[str]:
    d = Path(path).read_bytes()
    i, out = 0, []
    while i + 8 <= len(d):
        size = int.from_bytes(d[i:i + 4], "big")
        out.append(d[i + 4:i + 8].decode("latin1"))
        if size == 1:
            size = int.from_bytes(d[i + 8:i + 16], "big")
        if size < 8:
            break
        i += size
    return out


def _yplane(path: str | Path, n: int, w: int, h: int, bits: int = 8) -> np.ndarray:
    """解第 n 帧的亮度平面（码值·不做范围换算）。"""
    pf = "yuv420p10le" if bits == 10 else "yuv420p"
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{n})", "-frames:v", "1",
                        "-f", "rawvideo", "-pix_fmt", pf, "-"], capture_output=True, check=True)
    dt = np.dtype("<u2") if bits == 10 else np.dtype(np.uint8)
    return np.frombuffer(r.stdout, dtype=dt)[: w * h].reshape(h, w)


def _rgb(path: str | Path, n: int, w: int, h: int) -> np.ndarray:
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{n})", "-frames:v", "1",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True)
    return np.frombuffer(r.stdout, dtype=np.uint8)[: w * h * 3].reshape(h, w, 3)


def _spec(media: Path, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"short_side": 120, "quality": "draft", "music": None, "end_card": None, "lang": "en",
                            "shots": [{"path": str(media / "white.png"), "kind": "image", "dur": 1.0, "motion": "none"}]}
    base.update(kw)
    return base


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not HAVE_FF:
        pytest.skip("需要 ffmpeg/ffprobe")
    d = tmp_path_factory.mktemp("g3_media")
    Image.new("RGB", (480, 320), (255, 255, 255)).save(d / "white.png")
    rng = np.random.default_rng(7)
    Image.fromarray((rng.random((480, 640, 3)) * 255).astype(np.uint8)).save(d / "noise.png")
    _ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        str(d / "clip25.mp4"))
    # 变形样本：黑底中间一个 40×80 白块（2 倍挤压拍出来的样子）
    _ff("-f", "lavfi", "-i", "color=black:s=320x240:r=25:d=2,drawbox=x=140:y=80:w=40:h=80:color=white:t=fill",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(d / "squeezed.mp4"))
    # 高帧率样本：120 帧，第 N 帧亮度 = N（慢放后每帧亮度只涨约 1，不慢放约涨 4）
    _ff("-f", "lavfi", "-i", "color=black:s=64x64:r=120:d=2,format=gray,geq=lum='N'", "-pix_fmt", "yuv420p",
        "-c:v", "libx264", "-crf", "0", str(d / "hfr120.mp4"))
    # HLG 10bit 样本（文件里标了 HLG）与同内容没标的
    _ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2", "-pix_fmt", "yuv420p10le", "-c:v", "libx265",
        "-x265-params", "log-level=error:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
        "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc", str(d / "hlg.mp4"))
    _ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2", "-pix_fmt", "yuv420p10le", "-c:v", "libx265",
        "-x265-params", "log-level=error", str(d / "untagged10.mp4"))
    return d


# ═══ ⑦ 预设与选路（纯函数）══════════════════════════════════════════════
def test_画幅预设齐全_尺寸按档位() -> None:
    must = ("9:16", "4:5", "3:4", "1:1", "16:9", "17:9", "2.39:1", "3:2", "4:3", "6:5")
    assert all(k in vp.ASPECTS for k in must)
    want = {("9:16", 1080): (1080, 1920), ("4:5", 1080): (1080, 1350), ("3:4", 1080): (1080, 1440),
            ("1:1", 1080): (1080, 1080), ("16:9", 1080): (1920, 1080), ("17:9", 1080): (2048, 1080),
            ("2.39:1", 1080): (1920, 804), ("3:2", 1080): (1620, 1080), ("4:3", 1080): (1440, 1080),
            ("6:5", 1080): (1296, 1080), ("16:9", 2160): (3840, 2160), ("17:9", 2160): (4096, 2160),
            ("9:16", 2160): (2160, 3840), ("16:9", 1440): (2560, 1440), ("16:9", 720): (1280, 720)}
    for (k, s), wh in want.items():
        r = vp.ratio_of(k)
        assert r is not None and vp.frame_size(r, s) == wh, (k, s)
    assert vp.ratio_of("8:3") == Fraction(8, 3) and vp.ratio_of("9:1") is None and vp.ratio_of("source") is None
    assert vp.snap_aspect(16 / 9 * 1.33) == "2.39:1" and vp.snap_aspect(4 / 3 * 2) == "8:3"
    assert vp.ANAMORPHIC == (1.0, 1.25, 1.33, 1.5, 1.6, 1.8, 2.0)
    assert vp.RES == {"720p": 720, "1080p": 1080, "1440p": 1440, "2160p": 2160}


def test_帧率预设_有理数与制式() -> None:
    # 各种帧率：1001 系列加了 47.952 / 95.904 / 119.88（详细锁在 test_v1020_fps.py）
    assert {k: v for k, v in vp.FPS.items() if v[1] == 1001} == {"23.976": (24000, 1001), "29.97": (30000, 1001),
                                                                    "47.952": (48000, 1001), "59.94": (60000, 1001),
                                                                    "95.904": (96000, 1001), "119.88": (120000, 1001)}
    for v in ("29.97", 29.97, "30000/1001", [30000, 1001]):
        assert vp.parse_fps(v) == "29.97", v
    for bad in (29.5, "abc", None, True, 0):
        with pytest.raises(vp.PresetError):
            vp.parse_fps(bad)
    fam = {23.976: "23.976", 24: "24", 48: "24", 25: "25", 50: "25", 100: "25", 29.97: "29.97", 59.94: "29.97",
           119.88: "29.97", 30: "30", 60: "30", 120: "30", 240: "30"}
    for f, k in fam.items():
        assert vp.family_fps(f) == k, f
    assert vp.auto_fps([]) == "30"
    assert vp.auto_fps([(59.94, 3.0), (25.0, 1.0)]) == "29.97", "按时长占多数的制式·不自动升 60"
    assert vp.auto_fps([(59.94, 1.0)], mode="source") == "59.94"
    assert vp.auto_fps([(23.976, 1.0)], fps_min=24) == "24", "Facebook 24～60"
    assert vp.check_fps(30) == 30 and vp.check_fps("29.97") == "29.97" and vp.check_fps(None) == "auto"


def test_平台预设_官方上限与出处() -> None:
    assert set(cs.CHANNELS) <= set(vp.PLATFORMS)
    assert vp.PLATFORMS["instagram"]["cap_mbps"] == 25.0 and vp.PLATFORMS["threads"]["cap_mbps"] == 100.0
    assert vp.PLATFORMS["wechat_channels"]["cap_mbps"] == 10.0 and vp.PLATFORMS["wechat_channels"]["hdr"] == ()
    assert set(vp.PLATFORMS["youtube"]["hdr"]) == {"hlg", "pq"} and set(vp.PLATFORMS["douyin"]["hdr"]) == {"hlg", "pq"}
    assert all(not p["hdr"] for k, p in vp.PLATFORMS.items() if k not in ("youtube", "douyin"))
    assert vp.PLATFORMS["youtube"]["vertical_max_res"] == 1080, "Shorts 最高 1080p"
    for k, p in vp.PLATFORMS.items():
        assert p["codecs"][0] == "h264", ("默认交付 H.264", k)
        assert k == "moments" or p["src"].startswith("https://"), k
    assert vp.YT_SDR[1080] == (8.0, 12.0) and vp.YT_SDR[2160] == (45.0, 68.0)
    # 国内平台：快手 1080p H.264；B站 4K 以内 SDR；企业微信客户朋友圈 ≤30 秒 ≤10MB → 720p 封顶 2Mbps
    assert vp.PLATFORMS["kuaishou"]["max_res"] == 1080 and vp.PLATFORMS["kuaishou"]["codecs"] == ("h264",)
    assert vp.PLATFORMS["bilibili"]["max_res"] == 2160 and vp.PLATFORMS["bilibili"]["hdr"] == ()
    wc = vp.PLATFORMS["wecom_moments"]
    assert wc["max_res"] == 720 and wc["cap_mbps"] == 2.0
    worst = (wc["cap_mbps"] * 1e6 * 30 + wc["cap_mbps"] * vp.BUF_FACTOR * 1e6 + wc["audio_kbps"] * 1e3 * 30) / 8
    assert worst < 10 * 1000 * 1000, "30 秒成片连缓冲与音频也装得进 10MB"
    assert vp.target_mbps(1080, 30, False) == 8.0 and vp.target_mbps(1080, 60, False) == 12.0


def test_选路_各出各的_出一版兼容_上限与HDR() -> None:
    p = vp.plan_outputs({"aspect": "9:16"}, ["instagram", "facebook", "threads", "tiktok", "douyin", "xiaohongshu"])
    assert len(p["encodes"]) == 1 and p["notes"] == [], "默认全是 1080p H.264 → 只出一版"
    e = p["encodes"][0]
    assert (e["short_side"], e["codec"], e["bit_depth"], e["hdr"]) == (1080, "h264", 8, "sdr")
    assert e["rate"] == {"mode": "crf", "quality": "high", "target_mbps": 8.0, "max_mbps": 12.0, "buf_mbps": 24.0}

    p = vp.plan_outputs({"aspect": "9:16", "res": "2160p"}, ["instagram", "douyin"])
    assert [(x["short_side"], x["platforms"]) for x in p["encodes"]] == [(1080, ["instagram"]), (2160, ["douyin"])]
    assert {"kind": "max_res", "platform": "instagram", "value": "1080p"} in p["notes"]
    single = vp.plan_outputs({"aspect": "9:16", "res": "2160p", "outputs": "single"}, ["instagram", "douyin"])
    assert len(single["encodes"]) == 1 and single["encodes"][0]["short_side"] == 1080

    h = vp.plan_outputs({"aspect": "9:16", "hdr": "hlg", "codec": "hevc", "bit_depth": 10}, ["tiktok", "douyin"])
    by = {pl: e for e in h["encodes"] for pl in e["platforms"]}
    assert (by["tiktok"]["codec"], by["tiktok"]["hdr"], by["tiktok"]["bit_depth"]) == ("h264", "sdr", 8)
    assert (by["douyin"]["codec"], by["douyin"]["hdr"], by["douyin"]["bit_depth"]) == ("hevc", "hlg", 10)
    assert h["encodes"][0]["hdr"] == "sdr", "主版本 = SDR 那一路"
    assert len(vp.groups(h)) == 2, "HDR 与 SDR 是两个合成域 → 两次合成"

    c = vp.plan_outputs({"aspect": "9:16", "rate": {"mode": "bitrate", "mbps": 30}}, ["instagram", "threads"])
    by = {pl: e for e in c["encodes"] for pl in e["platforms"]}
    assert by["instagram"]["rate"]["max_mbps"] == 25.0 and by["instagram"]["rate"]["target_mbps"] == 25.0
    assert by["threads"]["rate"]["max_mbps"] == 45.0
    assert {"kind": "cap", "platform": "instagram", "value": "25"} in c["notes"]
    w = vp.plan_outputs({"aspect": "9:16"}, ["wechat_channels"])
    assert w["encodes"][0]["rate"]["max_mbps"] == 10.0, "视频号 ≤10Mbps"
    yt = vp.plan_outputs({"aspect": "9:16", "res": "2160p"}, ["youtube"])
    assert yt["encodes"][0]["short_side"] == 1080 and yt["encodes"][0]["audio_kbps"] == 384
    assert vp.plan_outputs({"aspect": "16:9", "res": "2160p"}, ["youtube"])["encodes"][0]["short_side"] == 2160
    fb = vp.plan_outputs({"aspect": "9:16", "fps": "23.976"}, ["facebook"])
    # 原来只提示「23.976 可能被拒」→ 现在 Facebook 那一版每帧重复一次出 47.952（24～60 之内），成片原版仍是 23.976
    assert {"kind": "fps_up", "platform": "facebook", "value": "47.952"} in fb["notes"]
    assert [(e["fps"], e["master"], e["platforms"]) for e in fb["encodes"]] == [("23.976", True, []),
                                                                                ("47.952", False, ["facebook"])]


def test_规整_只存跟默认值不同的项_取值不对说人话() -> None:
    assert vp.normalize({}, {}) == {}
    assert vp.normalize({"res": "1080p", "codec": "h264", "hdr": "sdr", "bit_depth": 8, "rate": {"mode": "auto"},
                         "outputs": "per_platform", "anamorphic": 1.0, "conform": "auto", "frame_mode": "platform",
                         "lut_scope": "log"}, {}) == {}
    got = vp.normalize({"res": "2160p", "hdr": "hlg", "rate": {"mode": "quality", "quality": "max", "max_mbps": 40},
                        "frame_mode": "source", "source_fit": "scope_matte", "matte_in": "9:16", "anamorphic": 1.33},
                       {})
    assert got == {"res": "2160p", "hdr": "hlg", "codec": "hevc", "bit_depth": 10, "frame_mode": "source",
                   "source_fit": "scope_matte", "matte_in": "9:16", "anamorphic": 1.33,
                   "rate": {"mode": "quality", "quality": "max", "max_mbps": 40.0}}
    for bad in ({"res": "8k"}, {"codec": "av1"}, {"hdr": "dv"}, {"anamorphic": 1.4}, {"rate": {"mode": "x"}},
                {"rate": {"mode": "bitrate", "mbps": 9999}}, {"frame_mode": "source", "source_fit": "x"}):
        with pytest.raises(vp.PresetError) as ei:
            vp.normalize(bad, {})
        assert re.search(r"[一-鿿]", str(ei.value)), bad


def test_前端副本与后端逐字节一致() -> None:
    assert (SRC / "videoPresets.gen.ts").read_text(encoding="utf-8") == vp.gen_ts(), \
        "改了 video_presets 要跑 python scripts/export_video_presets.py"


def _node_ok() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    try:
        v = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip().lstrip("v")
        major, minor = (int(x) for x in v.split(".")[:2])
        return (major, minor) >= (22, 6)
    except Exception:  # noqa: BLE001
        return False


def _num_norm(o: Any) -> Any:
    if isinstance(o, dict):
        return {k: _num_norm(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_num_norm(v) for v in o]
    if isinstance(o, bool) or o is None or isinstance(o, str):
        return o
    if isinstance(o, (int, float)):
        return round(float(o), 6)
    return o


@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_前端选路纯函数与后端逐条对拍(tmp_path: Path) -> None:
    (tmp_path / "videoPresets.gen.ts").write_text((SRC / "videoPresets.gen.ts").read_text(encoding="utf-8"),
                                                  encoding="utf-8")
    src = (SRC / "videoPlan.ts").read_text(encoding="utf-8").replace('from "./videoPresets.gen";',
                                                                     'from "./videoPresets.gen.ts";')
    (tmp_path / "videoPlan.ts").write_text(src, encoding="utf-8")
    chan_sets = [[], ["tiktok"], ["instagram", "douyin"], ["facebook", "threads", "tiktok"], ["youtube", "douyin"],
                 ["wechat_channels", "xiaohongshu", "moments"], ["douyin", "instagram", "youtube", "wechat_mp"],
                 ["bilibili", "kuaishou", "wecom_moments"], ["wecom_moments", "youtube"]]
    specs: list[dict[str, Any]] = []
    for asp in ("9:16", "16:9", "4:5", "2.39:1", "source"):
        for res in ("720p", "1080p", "1440p", "2160p"):
            specs.append({"aspect": asp, "res": res})
    for extra in ({"codec": "hevc"}, {"codec": "hevc", "bit_depth": 10}, {"hdr": "hlg", "codec": "hevc", "bit_depth": 10},
                  {"hdr": "pq", "codec": "hevc", "bit_depth": 10}, {"outputs": "single"},
                  {"outputs": "single", "res": "2160p", "hdr": "hlg", "codec": "hevc", "bit_depth": 10},
                  {"rate": {"mode": "quality", "quality": "max"}}, {"rate": {"mode": "bitrate", "mbps": 30}},
                  {"rate": {"mode": "bitrate", "mbps": 6, "max_mbps": 9}}, {"rate": {"mode": "quality", "max_mbps": 15}},
                  {"fps": 60}, {"fps": "59.94"}, {"fps": "23.976"}, {"fps": "auto"}, {"fps": 30}):
        specs.append({"aspect": "9:16", **extra})
        specs.append({"aspect": "16:9", "res": "2160p", **extra})
    cases = [{"spec": s, "ch": c} for s in specs for c in chan_sets]
    (tmp_path / "in.json").write_text(json.dumps(cases), encoding="utf-8")
    (tmp_path / "run.mjs").write_text(
        f'import {{ vpPlan }} from {json.dumps(str(tmp_path / "videoPlan.ts"))};\nimport fs from "node:fs";\n'
        f'const I = JSON.parse(fs.readFileSync({json.dumps(str(tmp_path / "in.json"))}, "utf8"));\n'
        'console.log(JSON.stringify(I.map((c) => vpPlan(c.spec, c.ch))));\n', encoding="utf-8")
    r = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-1500:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert len(got) == len(cases) >= 350
    for c, g in zip(cases, got, strict=True):
        assert _num_norm(g) == _num_norm(vp.plan_outputs(c["spec"], c["ch"])), c


# ═══ ① ② ③ 真出片 ═══════════════════════════════════════════════════════
@needs_ff
@pytest.mark.parametrize("aspect", list(vp.ASPECTS))
def test_每个画幅真出片_尺寸与交付统一前提(media: Path, tmp_path: Path, aspect: str) -> None:
    res = sv.render(_spec(media, aspect=aspect, fps=30), tmp_path / "o")
    info = _probe(res["mp4"])
    v = _v(info)
    r = vp.ratio_of(aspect)
    assert r is not None
    assert (v["width"], v["height"]) == vp.frame_size(r, 120)
    assert v["codec_name"] == "h264" and v["pix_fmt"] == "yuv420p" and v["profile"] == "High"
    assert (v.get("color_primaries"), v.get("color_transfer"), v.get("color_space")) == ("bt709", "bt709", "bt709")
    boxes = _boxes(res["mp4"])
    assert boxes.index("moov") < boxes.index("mdat"), "faststart：moov 在前"
    assert b"elst" not in Path(res["mp4"]).read_bytes(), "不写 edit list（Meta / YouTube 官方要求）"
    assert all(float(s.get("start_time") or 0) == 0 for s in info["streams"]), "音画都从 0 开始"
    assert res["timeline"]["aspect"] == aspect and res["encodes"]["e0"]["info"]["encoder"] == "libx264"


@needs_ff
@pytest.mark.parametrize("key", list(vp.FPS))
def test_每个帧率真出片_有理数原样写入(media: Path, tmp_path: Path, key: str) -> None:
    num, den = vp.FPS[key]
    res = sv.render(_spec(media, aspect="16:9", fps=key), tmp_path / "o")
    info = _probe(res["mp4"])
    v = _v(info)
    assert v["r_frame_rate"] == f"{num}/{den}"
    frames = round(1.0 * num / den)
    cnt = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                          "stream=nb_read_frames", "-of", "csv=p=0", res["mp4"]], capture_output=True, text=True)
    assert int(cnt.stdout.strip().rstrip(",")) == frames
    assert float(info["format"]["duration"]) == pytest.approx(frames * den / num, abs=0.05)
    tl = res["timeline"]
    assert tl["rate"] == [num, den] and tl["fps_label"] == key and tl["duration_frames"] == frames
    assert tl["fps"] == (num if den == 1 else round(num / den, 3))


@needs_ff
@pytest.mark.parametrize("enc,want", [
    ({"codec": "h264", "bit_depth": 8, "hdr": "sdr"}, ("h264", "High", "yuv420p", "bt709", "bt709")),
    ({"codec": "hevc", "bit_depth": 8, "hdr": "sdr"}, ("hevc", "Main", "yuv420p", "bt709", "bt709")),
    ({"codec": "hevc", "bit_depth": 10, "hdr": "sdr"}, ("hevc", "Main 10", "yuv420p10le", "bt709", "bt709")),
    ({"codec": "hevc", "bit_depth": 10, "hdr": "hlg"}, ("hevc", "Main 10", "yuv420p10le", "arib-std-b67", "bt2020")),
    ({"codec": "hevc", "bit_depth": 10, "hdr": "pq"}, ("hevc", "Main 10", "yuv420p10le", "smpte2084", "bt2020")),
])
def test_编码位深HDR真出片(media: Path, tmp_path: Path, enc: dict[str, Any], want: tuple[str, ...]) -> None:
    spec = _spec(media, aspect="9:16", fps=30, encodes=[enc],
                 shots=[{"path": str(media / "white.png"), "kind": "image", "dur": 2.0, "motion": "none"}])
    res = sv.render(spec, tmp_path / "o")
    v = _v(_probe(res["mp4"]))
    assert (v["codec_name"], v["profile"], v["pix_fmt"], v.get("color_transfer"), v.get("color_primaries")) == want
    assert b"elst" not in Path(res["mp4"]).read_bytes()
    if v["codec_name"] == "hevc":
        assert v.get("codec_tag_string") == "hvc1", "苹果设备认 hvc1"
    bits = 10 if "10" in v["pix_fmt"] else 8
    y = _yplane(res["mp4"], 30, v["width"], v["height"], bits)[20:-20, 20:-20]       # 淡入淡出之间的一帧·纯白照片
    code = float(np.median(y))
    sig = {"sdr": 1.0, "hlg": vc.sdr_white_signal("hlg"), "pq": vc.sdr_white_signal("pq")}[enc["hdr"]]
    lo, rng = (64, 876) if bits == 10 else (16, 219)
    assert code == pytest.approx(lo + sig * rng, abs=8 if bits == 10 else 3), (enc, code)
    assert res["timeline"]["color"] == {"domain": vc.domain_of(enc["bit_depth"], enc["hdr"]), "hdr": enc["hdr"]}


def test_SDR白放进HLG约四分之三_PQ约203尼特_查表与公式一致() -> None:
    assert vc.sdr_white_signal("hlg") == pytest.approx(0.75, abs=0.003)
    assert vc.sdr_white_signal("pq") == pytest.approx(0.5807, abs=0.002)
    rng = np.random.default_rng(3)
    a = (rng.random((64, 64, 3)) * 255).astype(np.uint8)
    for dom in ("hlg", "pq"):
        assert int(np.abs(vc.sdr8_to(a, dom).astype(int) - vc.sdr8_to_exact(a, dom).astype(int)).max()) <= 8
        back = vc.to_sdr8(vc.sdr8_to(a, dom), dom)
        assert int(np.abs(back.astype(int) - a.astype(int)).max()) <= 6, dom
    h = vc.sdr8_to(a, "hlg")
    assert int(np.abs(vc.hdr16_convert(h, "hlg", "pq").astype(int) - vc.sdr8_to(a, "pq").astype(int)).max()) <= 64


@needs_ff
def test_峰值码率封顶真生效(media: Path, tmp_path: Path) -> None:
    shots = [{"path": str(media / "noise.png"), "kind": "image", "dur": 2.0, "motion": "in"}]
    free = sv.render(_spec(media, short_side=240, aspect="16:9", fps=30, shots=shots,
                           encodes=[{"codec": "h264", "bit_depth": 8, "hdr": "sdr", "rate": {"mode": "crf", "crf": 12}}]),
                     tmp_path / "free")
    capped = sv.render(_spec(media, short_side=240, aspect="16:9", fps=30, shots=shots,
                             encodes=[{"codec": "h264", "bit_depth": 8, "hdr": "sdr",
                                       "rate": {"mode": "crf", "crf": 12, "max_mbps": 0.25, "buf_mbps": 0.25}}]),
                       tmp_path / "cap")
    b_free = int(_v(_probe(free["mp4"]))["bit_rate"])
    b_cap = int(_v(_probe(capped["mp4"]))["bit_rate"])
    vbv = (0.25e6 * 0.9 + 0.25e6 * 2.0) / 2.0        # 缓冲区起始约 9 成满 + 峰值 × 时长：2 秒小片平均码率的理论上界
    assert b_free > 3 * vbv, "不封顶时这段噪声画面远超上限（证明封顶真起作用）"
    assert b_cap <= vbv * 1.05, (b_cap, vbv)
    cmd = sv._encoder_cmd(types.SimpleNamespace(quality="final", fw=1080, fh=1920, fps=30, nfr=90),  # type: ignore[arg-type]
                          Path("/a.wav"), Path("/o.mp4"),
                          {"codec": "h264", "bit_depth": 8, "hdr": "sdr",
                           "rate": {"mode": "crf", "max_mbps": 25.0, "buf_mbps": 50.0}})
    assert cmd[cmd.index("-maxrate") + 1] == "25000k" and cmd[cmd.index("-bufsize") + 1] == "50000k"


@needs_ff
def test_宽银幕加黑边进外框(media: Path, tmp_path: Path) -> None:
    res = sv.render(_spec(media, aspect="2.39:1", fps=30, matte={"container": "16:9"},
                          shots=[{"path": str(media / "white.png"), "kind": "image", "dur": 2.0, "motion": "none"}]),
                    tmp_path / "o")
    v = _v(_probe(res["mp4"]))
    assert (v["width"], v["height"]) == vp.frame_size(Fraction(16, 9), 120) == (214, 120)
    y = _yplane(res["mp4"], 30, 214, 120).astype(int)
    pic_h = 90                                                                  # 214 / 2.39 ≈ 89.5 → 90
    bar = (120 - pic_h) // 2
    assert y[: bar - 2].max() <= 20 and y[-(bar - 2):].max() <= 20, "上下黑边"
    assert np.median(y[60]) >= 200, "中间是画面"
    assert res["timeline"]["matte"] == {"container": "16:9", "width": 214, "height": 120}


def _white_box_ratio(path: str, w: int, h: int, n: int) -> float:
    y = _yplane(path, n, w, h).astype(int)
    ys, xs = np.nonzero(y > 128)
    return float((xs.max() - xs.min() + 1) / (ys.max() - ys.min() + 1))


@needs_ff
def test_变形镜头去挤压_合成样本(media: Path, tmp_path: Path) -> None:
    shot = {"path": str(media / "squeezed.mp4"), "kind": "video", "dur": 1.5}
    plain = sv.render(_spec(media, aspect="source", fps=25, shots=[shot]), tmp_path / "plain")
    pv = _v(_probe(plain["mp4"]))
    assert (pv["width"], pv["height"]) == vp.frame_size(Fraction(4, 3), 120)
    assert _white_box_ratio(plain["mp4"], pv["width"], pv["height"], 20) == pytest.approx(0.5, abs=0.12)
    ana = sv.render(_spec(media, aspect="source", source_desqueeze=True, anamorphic=2.0, fps=25, shots=[shot]),
                    tmp_path / "ana")
    av = _v(_probe(ana["mp4"]))
    assert (av["width"], av["height"]) == vp.frame_size(Fraction(8, 3), 120), "去挤压后的成片比例 = 4:3 × 2"
    assert _white_box_ratio(ana["mp4"], av["width"], av["height"], 20) == pytest.approx(1.0, abs=0.15)
    per_shot = sv.render(_spec(media, aspect="16:9", fps=25, shots=[{**shot, "desqueeze": 2.0}]), tmp_path / "ps")
    sv_ = _v(_probe(per_shot["mp4"]))
    assert _white_box_ratio(per_shot["mp4"], sv_["width"], sv_["height"], 20) == pytest.approx(1.0, abs=0.15), \
        "识别 / 人工给的镜头倍率（G2 lens）同样生效"
    with pytest.raises(sv.SpecError, match="变形倍率不在可选范围内"):
        sv.render(_spec(media, anamorphic=1.4, shots=[shot]), tmp_path / "bad")


def _slope(path: str, w: int, h: int, frames: range) -> float:
    vals = [float(_yplane(path, n, w, h).mean()) for n in frames]
    return float(np.polyfit(list(frames), vals, 1)[0])


@needs_ff
def test_高帧率慢放_conform_合成样本(media: Path, tmp_path: Path) -> None:
    shot = {"path": str(media / "hfr120.mp4"), "kind": "video", "dur": 2.0, "focus": [0.5, 0.5]}
    base = _spec(media, aspect="1:1", fps=30, conform="off")
    normal = sv.render({**base, "shots": [shot]}, tmp_path / "n")
    slow = sv.render({**base, "conform": "auto", "shots": [{**shot, "conform": True}]}, tmp_path / "s")
    by_speed = sv.render({**base, "shots": [{**shot, "speed": 0.25}]}, tmp_path / "v")
    fr = range(18, 30)
    s_norm, s_slow, s_speed = (_slope(r["mp4"], 120, 120, fr) for r in (normal, slow, by_speed))
    assert s_norm > 2.5, s_norm
    assert 0.5 < s_slow < 1.5 and 0.5 < s_speed < 1.5, (s_slow, s_speed)
    clip = slow["timeline"]["clips"][0]
    assert clip["speed"] == 0.25 and clip["source"].endswith("conform_00.mp4"), "工程包引用已重排的慢放素材"
    assert Path(clip["original_source"]).name == "hfr120.mp4"
    cf = _v(_probe(clip["source"]))
    assert cf["r_frame_rate"] == "30/1"
    assert normal["timeline"]["clips"][0].get("speed") is None


@needs_ff
def test_旋转校正(media: Path, tmp_path: Path) -> None:
    res = sv.render(_spec(media, aspect="source", fps=25,
                          shots=[{"path": str(media / "clip25.mp4"), "kind": "video", "dur": 1.0, "rotate": 90}]),
                    tmp_path / "o")
    v = _v(_probe(res["mp4"]))
    assert (v["width"], v["height"]) == vp.frame_size(Fraction(3, 4), 120), "横拍素材转 90° → 竖版"
    assert res["timeline"]["clips"][0]["source_width"] == 240 and res["timeline"]["clips"][0]["source_height"] == 320
    with pytest.raises(sv.SpecError, match="旋转"):
        sv.render(_spec(media, shots=[{"path": str(media / "clip25.mp4"), "kind": "video", "rotate": 45}]),
                  tmp_path / "bad")


def _cube(size: int, rgb: tuple[float, float, float]) -> bytes:
    rows = "\n".join(f"{rgb[0]} {rgb[1]} {rgb[2]}" for _ in range(size ** 3))
    return f'TITLE "all red"\n# 注释\nLUT_3D_SIZE {size}\nVENDOR_THING 1\n{rows}\n'.encode()


def test_LUT_只收3D_cube_重写成我们的格式(tmp_path: Path) -> None:
    good = _cube(2, (1.0, 0.0, 0.0))
    info = vl.save(tmp_path, good, "我的 LUT.cube")
    p = tmp_path / info["name"]
    assert vl.NAME_RE.match(info["name"]) and info["size"] == 2
    body = p.read_text(encoding="ascii")
    assert body.startswith("LUT_3D_SIZE 2\nDOMAIN_MIN 0.000000 0.000000 0.000000\n")
    assert "TITLE" not in body and "VENDOR" not in body and "注释" not in body, "用户原文件的其它内容一律不进 ffmpeg"
    assert vl.ref_ok(tmp_path, {"name": info["name"], "label": "x"})["sha256"] == info["sha256"]
    p.write_text(body.replace("1.000000", "0.900000", 1), encoding="ascii")
    assert vl.ref_ok(tmp_path, {"name": info["name"]}) is None, "内容被改 → 指纹对不上"
    for bad, msg in ((b"LUT_1D_SIZE 4\n0 0 0\n", "3D"), (b"LUT_3D_SIZE 2\n0 0 0\n", "行数"),
                     (b"LUT_3D_SIZE 99\n", "尺寸"), (_cube(2, (float("nan"), 0, 0)), "超出范围"),
                     (b"hello", "不是 .cube"), (b"x" * (vl.MAX_BYTES + 1), "太大")):
        with pytest.raises(vl.LutError, match=msg):
            vl.normalized(bad)


@needs_ff
def test_用户LUT真套上(media: Path, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    ld = tmp_path_factory.mktemp("lut")          # 路径只含安全字符（测试名是中文·写进滤镜参数的路径要 ASCII）
    info = vl.save(ld, _cube(2, (1.0, 0.0, 0.0)))
    lut = str(ld / info["name"])
    res = sv.render(_spec(media, aspect="4:3", fps=25,
                          shots=[{"path": str(media / "clip25.mp4"), "kind": "video", "dur": 1.0, "lut": lut}]),
                    tmp_path / "o")
    v = _v(_probe(res["mp4"]))
    px = _rgb(res["mp4"], 15, v["width"], v["height"]).reshape(-1, 3).astype(int)
    assert px[:, 0].mean() > 150 and px[:, 1].mean() < 40 and px[:, 2].mean() < 40, "整个画面被 LUT 映射成红色"
    with pytest.raises(sv.SpecError, match="LUT"):
        bad = tmp_path / "x.txt"
        bad.write_text("x")
        sv.render(_spec(media, shots=[{"path": str(media / "clip25.mp4"), "kind": "video", "lut": str(bad)}]),
                  tmp_path / "bad")


@needs_ff
def test_HDR素材出SDR_色调映射_识别强制与人工不调色(media: Path, tmp_path: Path) -> None:
    def mean_y(path: str) -> float:
        v = _v(_probe(path))
        return float(_yplane(path, 15, v["width"], v["height"]).mean())

    base = _spec(media, aspect="4:3", fps=25)
    tagged = sv.render({**base, "shots": [{"path": str(media / "hlg.mp4"), "kind": "video", "dur": 1.0}]},
                       tmp_path / "t")
    assert _v(_probe(tagged["mp4"])).get("color_transfer") == "bt709", "HLG 素材默认转 SDR 交付"
    no_tm = sv.render({**base, "shots": [{"path": str(media / "hlg.mp4"), "kind": "video", "dur": 1.0,
                                          "color": "sdr"}]}, tmp_path / "n")
    assert abs(mean_y(tagged["mp4"]) - mean_y(no_tm["mp4"])) > 3, "人工选「不调色」→ 不做色调映射"
    plain = sv.render({**base, "shots": [{"path": str(media / "untagged10.mp4"), "kind": "video", "dur": 1.0}]},
                      tmp_path / "p")
    forced = sv.render({**base, "shots": [{"path": str(media / "untagged10.mp4"), "kind": "video", "dur": 1.0,
                                           "color": "hlg"}]}, tmp_path / "f")
    assert abs(mean_y(plain["mp4"]) - mean_y(forced["mp4"])) > 3, "文件没标但识别说是 HLG → 照样色调映射"
    hdr_out = sv.render({**base, "encodes": [{"codec": "hevc", "bit_depth": 10, "hdr": "hlg"}],
                         "shots": [{"path": str(media / "hlg.mp4"), "kind": "video", "dur": 1.0}]}, tmp_path / "h")
    assert _v(_probe(hdr_out["mp4"])).get("color_transfer") == "arib-std-b67", "出 HDR 时保留 HDR"


@needs_ff
def test_一次合成多路输出_各路尺寸编码不同(media: Path, tmp_path: Path) -> None:
    res = sv.render(_spec(media, short_side=240, aspect="9:16", fps=30, music="soft_keys",
                          encodes=[{"name": "e0", "codec": "h264", "bit_depth": 8, "hdr": "sdr", "short_side": 240},
                                   {"name": "e1", "codec": "hevc", "bit_depth": 8, "hdr": "sdr", "short_side": 120,
                                    "audio_kbps": 384}]), tmp_path / "o")
    a, b = _v(_probe(res["encodes"]["e0"]["mp4"])), _v(_probe(res["encodes"]["e1"]["mp4"]))
    assert (a["width"], a["height"], a["codec_name"]) == (240, 426, "h264")
    assert (b["width"], b["height"], b["codec_name"]) == (120, 214, "hevc")
    assert Path(res["encodes"]["e1"]["mp4"]).name == "video_e1.mp4" and res["mp4"] == res["encodes"]["e0"]["mp4"]
    au0, au1 = (next(s for s in _probe(res["encodes"][k]["mp4"])["streams"] if s["codec_type"] == "audio")
                for k in ("e0", "e1"))
    assert int(au1["bit_rate"]) > int(au0["bit_rate"]) * 1.2, "YouTube 那一路 AAC 384k（另一路 192k）"
    with pytest.raises(sv.SpecError, match="位深和 HDR 要一致"):
        sv.render(_spec(media, encodes=[{"codec": "h264"}, {"codec": "hevc", "bit_depth": 10}]), tmp_path / "x")
    # 再出一次只有一路
    sv.render(_spec(media, aspect="9:16", fps=30), tmp_path / "o")
    assert not (tmp_path / "o" / "video_e1.mp4").exists()


def test_老调用方式的编码参数不变_统一交付前提() -> None:
    plan = types.SimpleNamespace(quality="final", fw=1080, fh=1920, fps=30, nfr=90)
    cmd = sv._encoder_cmd(plan, Path("/a.wav"), Path("/o.mp4"))  # type: ignore[arg-type]
    j = " ".join(cmd)
    for must in ("-c:v libx264", "-preset medium", "-crf 18", "-profile:v high", "-g 60", "-bf 2", "aq-mode=3",
                 "-pix_fmt rgb24", "-r 30", "format=yuv420p", "-color_trc bt709", "-c:a aac", "-b:a 192k",
                 "-use_editlist 0", "+faststart+negative_cts_offsets", f"atrim=start_sample={sv._AAC_PRIMING}"):
        assert must in j, must
    assert "-maxrate" not in cmd, "没给码率上限的老调用方式不封顶（与以前同参数）"
    d = sv._encoder_cmd(types.SimpleNamespace(quality="draft", fw=1080, fh=1920, fps=Fraction(30000, 1001), nfr=90),  # type: ignore[arg-type]
                        Path("/a.wav"), Path("/o.mp4"))
    assert "-crf" in d and d[d.index("-crf") + 1] == "23" and d[d.index("-preset") + 1] == "veryfast"
    assert d[d.index("-r") + 1] == "30000/1001" and d[d.index("-g") + 1] == "60"


# ═══ ⑤ 编码器探测 / 选路 / 回落 ═══════════════════════════════════════════
def test_探测_没有显卡设备_零开销回CPU(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTENT_HWENC", "auto")
    monkeypatch.setattr(venc, "devices", lambda: {"nvidia": False, "wsl_dxg": False, "dri": [], "darwin": False})

    def _boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("没有设备时不许起任何子进程")

    monkeypatch.setattr(subprocess, "run", _boom)
    monkeypatch.setattr(subprocess, "Popen", _boom)
    rep = venc.detect()
    assert rep["family"] == "cpu" and not rep["hw"] and rep["pick"] == {"h264_8": "libx264", "hevc_8": "libx265",
                                                                         "hevc_10": "libx265"}
    assert venc.select("h264", 8, prefer="auto") == "libx264" and venc.select("hevc", 10) == "libx265"
    monkeypatch.setenv("CONTENT_HWENC", "off")
    assert venc.detect()["mode"] == "off"


def _fake_gpu(monkeypatch: pytest.MonkeyPatch, *, name: str = "NVIDIA GeForce RTX 4070", cc_: float = 8.9) -> dict:
    monkeypatch.setenv("CONTENT_HWENC", "auto")
    monkeypatch.setattr(venc, "devices", lambda: {"nvidia": True, "wsl_dxg": False, "dri": [], "darwin": False})
    monkeypatch.setattr(venc, "_gpu_nvidia", lambda: {"vendor": "nvidia", "name": name, "driver": "580.1", "cc": cc_,
                                                      "chip": venc.nvidia_chip(name, cc_)})
    ff = {"version": "ffmpeg version 7.1.5", "major": 7, "minor": 1,
          "encoders": ["h264_nvenc", "hevc_nvenc", "libx264", "libx265"], "nvenc_pix": ["yuv420p", "p010le"]}
    monkeypatch.setattr(venc, "ffmpeg_info", lambda: ff)
    return ff


def test_探测_试编失败或输出不对_回落CPU(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_gpu(monkeypatch)
    calls: list[tuple[str, str, int]] = []

    def _trial(fam: str, codec: str, bd: int, dev: dict, tmp: Path) -> tuple[bool, str]:
        calls.append((fam, codec, bd))
        return (codec == "h264"), "" if codec == "h264" else "No capable devices found"

    monkeypatch.setattr(venc, "_trial", _trial)
    rep = venc.detect()
    assert rep["pick"] == {"h264_8": "h264_nvenc", "hevc_8": "libx265", "hevc_10": "libx265"}
    assert rep["family"] == "nvenc" and rep["trials"]["hevc_10"]["hevc_nvenc"]["ok"] is False
    n = len(calls)
    assert venc.detect()["pick"]["h264_8"] == "h264_nvenc" and len(calls) == n, "同一指纹不重复试编（进程内缓存）"
    venc._MEM.clear()
    assert venc.detect()["pick"]["h264_8"] == "h264_nvenc" and len(calls) == n, "文件缓存命中（重启后也不重试）"
    venc.mark_failed("h264_nvenc", "session limit")
    assert venc.select("h264", 8) == "libx264", "成片中途失败 → 记下，之后直接走 CPU"
    venc._MEM.clear()
    assert venc.detect()["pick"]["h264_8"] == "libx264", "失败标记写进了缓存文件"


def test_试编要回读核对_退出码0但格式不对也判失败(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def _run(cmd: list[str], timeout: float) -> Any:
        if cmd[0] == "ffmpeg":
            Path(cmd[-1]).write_bytes(b"x")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        st = {"codec_name": "hevc", "pix_fmt": "yuv420p", "profile": "Main"}   # 要 10bit，实际给了 8bit
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"streams": [st]}).encode(), b"")

    monkeypatch.setattr(venc, "_run", _run)
    ok, why = venc._trial("nvenc", "hevc", 10, {"dri": []}, tmp_path)
    assert not ok and "mismatch" in why
    ok8, _ = venc._trial("nvenc", "hevc", 8, {"dri": []}, tmp_path)
    assert ok8


def test_N卡按代判断_422与H264十位_登记表含Spark() -> None:
    cases = {("NVIDIA GeForce RTX 4070", 8.9): "nv_ada", ("NVIDIA GeForce RTX 5090", 12.0): "nv_blackwell",
             ("NVIDIA GB10", 12.1): "nv_dgx_spark", ("NVIDIA GeForce RTX 3060", 8.6): "nv_ampere",
             ("Tesla T4", 7.5): "nv_turing", ("NVIDIA RTX PRO 6000 Blackwell", 12.0): "nv_blackwell",
             ("Some Future GPU", 12.0): "nv_blackwell", ("Unknown", None): "nv_unknown"}
    for (name, cc_), want in cases.items():
        assert venc.nvidia_chip(name, cc_) == want, name
    ff7 = {"major": 7, "nvenc_pix": ["yuv420p", "p010le"]}
    ff8 = {"major": 8, "nvenc_pix": ["yuv420p", "p010le", "p210"]}
    assert venc.nvidia_422("nv_blackwell", ff7, "580.1") == "need_stage1", "现镜像 FFmpeg 7.1.5 做不到"
    assert venc.nvidia_422("nv_dgx_spark", ff8, "580.1") == "supported"
    assert venc.nvidia_422("nv_blackwell", ff8, "560.0") == "need_stage1", "驱动 <570"
    assert venc.nvidia_422("nv_ada", ff8, "610") == "unsupported"
    ids = {r["id"]: r for r in venc.CHIPS}
    assert ids["nv_rtx_spark"]["where"] == "client" and ids["apple"]["where"] == "host_macos"
    assert not ids["nv_ada"]["h422"] and ids["nv_blackwell"]["h422"] and ids["nv_dgx_spark"]["h264_10"]


def test_N卡_blackwell_旧FFmpeg_探测结果如实写需要阶段1(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_gpu(monkeypatch, name="NVIDIA GB10", cc_=12.1)
    monkeypatch.setattr(venc, "_trial", lambda *a: (True, ""))
    rep = venc.detect()
    assert rep["nv_422"] == "need_stage1" and any("阶段 1" in n for n in rep["notes"])
    st = venc.status()
    assert st["hw"] and st["chip"].startswith("NVIDIA DGX Spark") and st["nv_422"] == "need_stage1"


def test_各家编码器的码率参数() -> None:
    crf = {"mode": "crf", "quality": "high", "max_mbps": 12.0, "buf_mbps": 24.0}
    x265 = venc.codec_args("libx265", "hevc", 10, "hlg", crf, gop=60)
    j = " ".join(x265)
    assert "-crf 21" in j and "-maxrate 12000k" in j and "-bufsize 24000k" in j and "open-gop=0" in j
    assert "transfer=arib-std-b67" in j and "-profile:v main10" in j
    assert "hdr10=1" in " ".join(venc.codec_args("libx265", "hevc", 10, "pq", crf, gop=60))
    nv = " ".join(venc.codec_args("hevc_nvenc", "hevc", 10, "sdr", crf, gop=60))
    assert "-rc vbr -cq 23 -b:v 0 -maxrate 12000k" in nv and "-profile:v main10" in nv and "-bufsize" not in nv, \
        "NVENC CQ 模式只认 maxrate"
    vbr = " ".join(venc.codec_args("libx264", "h264", 8, "sdr", {"mode": "vbr", "target_mbps": 8, "max_mbps": 12,
                                                                    "buf_mbps": 24}, gop=60))
    assert "-b:v 8000k" in vbr and "-crf" not in vbr
    va = " ".join(venc.codec_args("h264_vaapi", "h264", 8, "sdr", crf, gop=60))
    assert "-rc_mode VBR" in va and "-maxrate 12000k" in va
    assert venc.pix_fmt_for("hevc_nvenc", 10) == "p010le" and venc.needs_upload("hevc_vaapi")
    assert venc.family_of("libx264") == "cpu" and not venc.is_hw("libx265")


@needs_ff
def test_硬件编码中途失败_整段改CPU重做(media: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    failed: list[str] = []
    monkeypatch.setattr(venc, "select", lambda codec, bd, prefer="auto": "h264_vaapi" if prefer == "auto"
                        else venc.SOFTWARE[codec])
    monkeypatch.setattr(venc, "hw_global_args",
                        lambda enc: ["-vaapi_device", "/dev/null/none"] if enc.endswith("_vaapi") else [])
    monkeypatch.setattr(venc, "mark_failed", lambda enc, detail="": failed.append(enc))
    res = sv.render(_spec(media, short_side=240, aspect="9:16", fps=30, encoder="auto"), tmp_path / "o")
    v = _v(_probe(res["mp4"]))
    assert v["codec_name"] == "h264" and res["encodes"]["e0"]["info"]["encoder"] == "libx264"
    assert failed == ["h264_vaapi"]
    assert "硬件编码没有成功，已自动改用 CPU 编码" in res["timeline"]["warnings"]


@needs_ff
def test_本机真有NVENC时实跑一条(media: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTENT_HWENC", "auto")
    rep = venc.detect()
    if rep["pick"].get("h264_8") != "h264_nvenc":
        pytest.skip("本机没有可用的 NVENC")
    res = sv.render(_spec(media, short_side=360, aspect="9:16", fps="29.97", encoder="auto"), tmp_path / "o")
    v = _v(_probe(res["mp4"]))
    assert res["encodes"]["e0"]["info"]["encoder"] == "h264_nvenc"
    small = sv.render(_spec(media, aspect="9:16", fps=30, encoder="auto"), tmp_path / "small")
    assert small["encodes"]["e0"]["info"]["encoder"] == "libx264", "小于 160 的画面直接 CPU（NVENC 有最小尺寸）"
    assert not small["timeline"]["warnings"], "不走一次硬件失败再重来"
    assert v["codec_name"] == "h264" and v["r_frame_rate"] == "30000/1001" and v["pix_fmt"] == "yuv420p"
    assert b"elst" not in Path(res["mp4"]).read_bytes()


# ═══ ⑥ 工程包有理数帧率 ═════════════════════════════════════════════════
@needs_ff
def test_工程包_1001帧率在四种格式里都对(media: Path, tmp_path: Path) -> None:
    spec = _spec(media, aspect="16:9", fps="29.97", music="soft_keys",
                 shots=[{"path": str(media / "white.png"), "kind": "image", "dur": 1.0, "caption": "One"},
                        {"path": str(media / "clip25.mp4"), "kind": "video", "dur": 1.2, "caption": "Two"}])
    res = sv.render(spec, tmp_path / "w")
    tl = res["timeline"]
    assert tl["rate"] == [30000, 1001] and tl["fps"] == 29.97
    zf = zipfile.ZipFile(te.build_package(tl, [], tmp_path / "pkg"))
    otio = json.loads(zf.read("timeline.otio"))
    rates = {m.group(1) for m in re.finditer(r'"rate":\s*([0-9.]+)', zf.read("timeline.otio").decode())}
    assert rates == {str(30000 / 1001)}, rates
    assert otio["metadata"]["content_center"]["rate"] == [30000, 1001]
    fcp7 = zf.read("timeline_fcp7.xml").decode()
    assert "<timebase>30</timebase>" in fcp7 and "<ntsc>TRUE</ntsc>" in fcp7 and "<ntsc>FALSE</ntsc>" not in fcp7
    fx = zf.read("timeline.fcpxml").decode()
    assert 'frameDuration="1001/30000s"' in fx and "FFVideoFormat" in fx and "p2997" in fx
    times = re.findall(r'(?:offset|duration|start)="([^"]+)"', fx)
    assert times
    for t_ in times:
        if t_ == "0s":
            continue
        m = re.fullmatch(r"(\d+)/30000s", t_)
        assert m and int(m.group(1)) % 1001 == 0, t_
    import xml.dom.minidom
    xml.dom.minidom.parseString(fx.split("<!DOCTYPE fcpxml>", 1)[1].encode())
    edl = zf.read("timeline.edl").decode()
    assert "FCM: NON-DROP FRAME" in edl
    tcs = re.findall(r"\d\d:\d\d:\d\d:(\d\d)", edl)
    assert tcs and max(int(x) for x in tcs) < 30
    readme = zf.read("README.txt").decode("utf-8")
    assert "29.97 fps（30000/1001，逐行、非丢帧时间码）" in readme and "29.97 fps (30000/1001, progressive" in readme
    srt = zf.read("subtitles.srt").decode()
    c0 = tl["captions"][0]
    assert te.srt_time(c0["start_frame"] * 1001 / 30000) in srt
    try:
        import opentimelineio as otio_mod  # type: ignore[import-not-found]
    except ImportError:
        return
    t_ = otio_mod.adapters.read_from_string(zf.read("timeline.otio").decode(), "otio_json")
    assert abs(t_.duration().rate - 30000 / 1001) < 1e-9


def test_工程包帧率_23976与5994_以及老时间线整数帧率照旧() -> None:
    for num, tag in ((24000, "2398"), (60000, "5994")):
        r = te.rate_of({"rate": [num, 1001], "fps": round(num / 1001, 3)})
        assert (r.nominal, r.ntsc, r.fcp_tag) == (round(num / 1001), True, tag)
        assert te._fx(10, r) == f"{10 * 1001}/{num}s" and te._rate(r).endswith("<ntsc>TRUE</ntsc></rate>")
    r25 = te.rate_of({"fps": 25})
    assert te._fx(40, r25) == "40/25s" and te._rate(r25) == "<rate><timebase>25</timebase><ntsc>FALSE</ntsc></rate>"
    assert te.rate_of({"rate": [30, 1], "fps": 30}).den == 1
    for bad in ({"rate": [29970, 1000]}, {"fps": 29.97}, {"fps": 23}, {}):
        with pytest.raises(te.PackageError):
            te.rate_of(bad)


# ═══ ⑧ 内容中心接线 ═════════════════════════════════════════════════════
def test_识别结果映射成镜头键_G2夹具() -> None:
    def eff(**axes: Any) -> dict[str, Any]:
        return {"kind": "video", "ok": True, **axes}

    assert cj.effective_shot(None) == {} and cj.effective_shot({"kind": "image", "ok": True}) == {}
    assert cj.effective_shot(eff(color={"value": "hlg", "family": "hdr"})) == {"color": "hlg"}
    assert cj.effective_shot(eff(color={"value": "dolby_vision_pq", "family": "hdr"})) == {"color": "pq"}
    assert cj.effective_shot(eff(color={"value": "dolby_vision", "family": "hdr"})) == {"color": "hlg"}
    assert cj.effective_shot(eff(color={"value": "as_is", "family": "unknown"})) == {"color": "sdr"}
    assert cj.effective_shot(eff(color={"value": "unknown", "family": "unknown"})) == {}, "看不出来 = 老逻辑"
    assert cj.effective_shot(eff(color={"value": "slog3_sgamut3cine", "family": "log", "label": "S-Log3 · S-Gamut3.Cine"})) \
        == {"log": True, "log_label": "S-Log3 · S-Gamut3.Cine"}, "Log 阶段 0 原样出（有 LUT 才套）"
    assert cj.effective_shot(eff(speed={"value": "slowmo", "to_fps": "30/1", "factor": 4.0})) == \
        {"speed": 0.25, "conform_to": "30/1"}
    assert cj.effective_shot(eff(speed={"value": "already"})) == {"speed": 1.0}
    assert cj.effective_shot(eff(speed={"value": "timelapse"})) == {"speed": 1.0}
    assert cj.effective_shot(eff(speed={"value": "normal"})) == {}
    assert cj.effective_shot(eff(lens={"value": 2.0})) == {"desqueeze": 2.0}
    assert cj.effective_shot(eff(lens={"value": 1.0})) == {}
    assert cj.effective_shot(eff(vfr={"value": True})) == {"vfr": True}


async def test_软导入_没有素材识别模块走老逻辑(monkeypatch: pytest.MonkeyPatch) -> None:
    def _missing(name: str) -> Any:
        raise ImportError(name)

    monkeypatch.setattr(cj, "_mod", _missing)
    assert await cj.effective_media(7, {"id": 1, "media": []}) == {}
    fake = types.ModuleType("media_library")

    async def _eff(eid: int, draft: dict[str, Any]) -> dict[str, Any]:
        return {"m_1": {"kind": "video", "ok": True}, "bad": "x"}

    fake.effective_for = _eff  # type: ignore[attr-defined]
    monkeypatch.setattr(cj, "_mod", lambda name: fake)
    assert await cj.effective_media(7, {"id": 1}) == {"m_1": {"kind": "video", "ok": True}}

    async def _err(eid: int, draft: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("表读不到")

    fake.effective_for = _err  # type: ignore[attr-defined]
    assert await cj.effective_media(7, {"id": 1}) == {}
    src = (ROOT / "poc_pharma/shared/content_jobs.py").read_text(encoding="utf-8")
    assert '["probe"]["detect"]' not in src and "probe_hints" not in src, "不直接读原始识别"


def _png_file(p: Path, color: tuple[int, int, int] = (200, 120, 60)) -> None:
    Image.new("RGB", (240, 320), color).save(p)


async def _draft_with(media_items: list[tuple[str, str, Path]], **kw: Any) -> dict[str, Any]:
    d = await cc._new(EMP, **kw)
    items = []
    for mid, kind, src in media_items:
        name = f"{mid}{src.suffix}"
        shutil.copy(src, cs.media_dir(7, d["id"]) / name)
        items.append({"id": mid, "kind": kind, "name": name, "rel_path": cs.rel_path(7, d["id"], name),
                      "sha256": f"s{mid}", "size": 1})
    return await cs.update(7, d["id"], {}, media=items)


async def test_规格规整_新键只存非默认_LUT要真文件(mem: cc.MemBackend, tmp_path: Path) -> None:
    img = tmp_path / "a.png"
    _png_file(img)
    d = await _draft_with([("m_00000000000a", "image", img)])
    s = cj.normalize_spec({}, d)
    assert s["aspect"] == "9:16" and s["fps"] == "auto" and not ({"res", "codec", "hdr", "rate", "lut"} & set(s))
    s2 = cj.normalize_spec({"aspect": "17:9", "fps": "23.976", "res": "2160p", "codec": "hevc",
                            "shots": [{"media_id": "m_00000000000a", "rotate": 90, "speed": 0.5, "log": True}]}, d)
    assert (s2["aspect"], s2["fps"], s2["res"], s2["codec"]) == ("17:9", "23.976", "2160p", "hevc")
    assert s2["shots"] == [{"media_id": "m_00000000000a", "rotate": 90, "speed": 0.5, "log": True}]
    assert cj.normalize_spec({"aspect": "source"}, d)["aspect"] == "source"
    src = cj.normalize_spec({"frame_mode": "source", "source_fit": "scope_crop"}, d)
    assert src["aspect"] == "2.39:1" and src["frame_mode"] == "source"
    old = {**d, "video": {"spec": {"aspect": "9:16", "fps": 30}}}
    assert cj.normalize_spec({}, old)["fps"] == 30, "老草稿存的整数帧率照旧（规格指纹不变）"
    for bad in ({"aspect": "5:7"}, {"fps": 29.5}, {"res": "8k"}, {"lut": {"name": "lut_000000000000.cube"}}):
        with pytest.raises(cs.ContentError):
            cj.normalize_spec(bad, d)
    info = vl.save(cs.media_dir(7, d["id"]), _cube(2, (1.0, 0.0, 0.0)), "红.cube")
    s3 = cj.normalize_spec({"lut": {"name": info["name"], "label": "红.cube"}, "lut_scope": "all"}, d)
    assert s3["lut"]["sha256"] == info["sha256"] and s3["lut_scope"] == "all"
    assert info["name"] in cs.referenced_files({**d, "video": {"spec": s3}})


async def test_LUT上传端点(mem: cc.MemBackend) -> None:
    from fastapi import HTTPException, UploadFile
    d = await cc._with_image()
    up = UploadFile(file=io.BytesIO(_cube(2, (0.0, 1.0, 0.0))), filename="../../绿.cube")
    r = await content_api.upload_lut(d["id"], up, user=EMP)
    assert vl.NAME_RE.match(r["lut"]["name"]) and r["lut"]["label"] == "绿.cube"
    assert (cs.media_dir(7, d["id"]) / r["lut"]["name"]).is_file()
    with pytest.raises(HTTPException) as ei:
        await content_api.upload_lut(d["id"], UploadFile(file=io.BytesIO(b"<svg/>"), filename="x.cube"), user=EMP)
    assert ei.value.status_code == 400 and ei.value.detail == "这不是 .cube 格式的 LUT 文件"


async def test_成片排队_识别结果与LUT进成片规格(mem: cc.MemBackend, tmp_path: Path,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    vid = tmp_path / "v.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    d = await _draft_with([("m_00000000000a", "video", vid), ("m_00000000000b", "video", vid)],
                          channels=["tiktok", "douyin"])
    info = vl.save(cs.media_dir(7, d["id"]), _cube(2, (1.0, 0.0, 0.0)))

    async def _eff(eid: Any, draft: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {"m_00000000000a": {"kind": "video", "ok": True, "color": {"value": "slog3", "family": "log"},
                                   "speed": {"value": "slowmo", "to_fps": "30/1", "factor": 4.0},
                                   "lens": {"value": 1.33}},
                "m_00000000000b": {"kind": "video", "ok": True, "color": {"value": "hlg", "family": "hdr"},
                                   "speed": {"value": "already"}}}

    monkeypatch.setattr(cj, "effective_media", _eff)
    spec = cj.normalize_spec({"lut": {"name": info["name"]}, "res": "2160p"}, d)
    cur = {**d, "video": {"spec": spec}}
    rspec, _s, _u = await cj._render_spec(cur)
    a, b = rspec["shots"]
    assert a["speed"] == 0.25 and a["desqueeze"] == 1.33 and a["lut"].endswith(info["name"]), "Log 素材才套 LUT"
    assert b["speed"] == 1.0 and b["color"] == "hlg" and "lut" not in b
    assert rspec["end_card"] is None, "选了 TikTok 的成片默认不加片尾卡（10-18 规则不变）"
    assert rspec["fps"] == "auto" and rspec["fps_min"] == 23.0 and rspec["encoder"] == "cpu"
    assert [e["short_side"] for e in rspec["encodes"]] == [1080, 2160] and rspec["short_side"] == 2160
    assert rspec["variant_map"] == {"tiktok": "e0", "douyin": "e1"}
    off = {**d, "video": {"spec": {**spec, "conform": "off"}}}
    assert "speed" not in (await cj._render_spec(off))[0]["shots"][0], "慢动作关了就不慢放"
    v = content_api.video_outputs_view(cur, await _eff(7, cur))
    assert v["hints"]["log"] == ["m_00000000000a"] and v["hints"]["hdr"] == ["m_00000000000b"]
    assert v["hints"]["hfr"] == ["m_00000000000a"] and v["hints"]["anamorphic"] == ["m_00000000000a"]
    assert v["plan"]["per_platform"] == {"tiktok": "e0", "douyin": "e1"}


@needs_ff
async def test_成片后按平台存各自那一版_指纹登记视图素材包都认(mem: cc.MemBackend, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    real = cj._call_render

    def _small(spec: dict[str, Any], workdir: Any, progress: Any, stop: Any = None) -> dict[str, Any]:
        def ev(x: int) -> int:
            return max(120, int(round(x / 9 / 2)) * 2)
        s2 = {**spec, "quality": "draft", "short_side": ev(int(spec["short_side"])),
              "encodes": [{**e, "short_side": ev(int(e["short_side"]))} for e in spec["encodes"]]}
        return real(s2, workdir, progress, stop)

    monkeypatch.setattr(cj, "_call_render", _small)
    img = tmp_path / "a.png"
    _png_file(img)
    d = await _draft_with([("m_00000000000a", "image", img)], channels=["instagram", "douyin"])
    await cj.queue_render(7, d["id"], {"res": "2160p", "music": "none"})
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    cur = mem.rows[d["id"]]
    v = cur["video"]
    assert v["render"]["state"] == "done", v["render"]
    var = v["variants"]
    assert set(var) == {"instagram", "douyin"} and var["instagram"]["mp4_sha256"] != var["douyin"]["mp4_sha256"]
    assert (var["instagram"]["w"], var["instagram"]["h"]) == (120, 214)
    assert (var["douyin"]["w"], var["douyin"]["h"]) == (240, 426)
    assert var["instagram"]["mp4"] == v["mp4"], "主版本 = 第一路"
    for x in var.values():
        assert (cs.media_dir(7, d["id"]) / x["mp4"].rsplit("/", 1)[-1]).is_file()
        assert x["mp4"].rsplit("/", 1)[-1] in cs.referenced_files(cur)
    assert v["out"]["w"] == 120 and v["out"]["codec"] == "h264" and v["mp4_size"] > 0
    assert cj.video_for(cur, "douyin")["w"] == 240 and cj.video_for(cur, "facebook")["mp4"] == v["mp4"]
    from poc_pharma.channels import publish_meta as pm
    ig, dy = pm.media_items(cur, "instagram")[0], pm.media_items(cur, "douyin")[0]
    assert (ig["w"], ig["h"], ig["sha256"]) == (120, 214, var["instagram"]["mp4_sha256"]), "真成片：适配器拿到本平台那一版"
    assert (dy["w"], dy["h"], dy["sha256"]) == (240, 426, var["douyin"]["mp4_sha256"])
    h1 = cs.content_hash(cur)
    assert h1 != cs.content_hash({**cur, "video": {**v, "variants": None}}), "各平台那一版也锁进内容指纹"
    from poc_pharma.shared import publish_guard as pg
    assert not pg.video_stale(cur)
    view = content_api.view(cur, EMP)
    assert [x["platform"] for x in view["video"]["variants"]] == ["instagram", "douyin"]
    assert view["video"]["variants"][1]["url"].endswith(var["douyin"]["mp4"].rsplit("/", 1)[-1])
    mem.rows[d["id"]]["status"] = "approved"
    zp = await cj.build_share_pack(mem.rows[d["id"]])
    names = zipfile.ZipFile(zp).namelist()
    assert "video.mp4" in names and "video_douyin.mp4" in names, "手动平台抖音拿到自己那一版"
    # 同一规格的平台合用一个文件 → 不存 variants（内容指纹与以前一样）
    d2 = await _draft_with([("m_00000000000a", "image", img)], channels=["instagram", "facebook"])
    await cj.queue_render(7, d2["id"], {"music": "none"})
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    v2 = mem.rows[d2["id"]]["video"]
    assert v2["render"]["state"] == "done" and v2["variants"] is None


def test_超时预算按工作量放宽() -> None:
    base = {"shots": [{"dur": 180.0}], "fps": "auto", "short_side": 1080, "encodes": [{"hdr": "sdr"}]}
    assert cj.render_budget_s(base) == cj.RENDER_TIMEOUT_S
    assert cj.render_budget_s({**base, "shots": [{"dur": 10.0}]}) == cj.RENDER_TIMEOUT_S
    k4 = cj.render_budget_s({**base, "short_side": 2160, "fps": "60"})
    assert k4 == cj.RENDER_TIMEOUT_S * 6, "4K60 放宽到上限 6 倍"
    hdr = cj.render_budget_s({**base, "shots": [{"dur": 90.0}], "encodes": [{"hdr": "hlg"}]})
    assert hdr == cj.RENDER_TIMEOUT_S


def test_界面接线静态锁() -> None:
    cc_src = (SRC / "ContentCenter.tsx").read_text(encoding="utf-8")
    rs = (SRC / "RenderSpec.tsx").read_text(encoding="utf-8")
    assert "<RenderSpecPanel " in cc_src and "outToBody(out)" in cc_src and "v.variants" in cc_src
    assert '[["platform", t("按平台")], ["source", t("按原片")]]' in rs
    for k in ("原比例", "去挤压后", "2.39:1 加黑边", "2.39:1 裁切", "高级设置", "分辨率", "帧率", "编码", "位深",
              "码率", "出片方式", "变形镜头倍率", "慢动作", "上传 LUT（.cube）"):
        assert f't("{k}")' in rs, k
    assert 'from "./videoPresets.gen"' in (SRC / "videoPlan.ts").read_text(encoding="utf-8")
    assert "export async function contentUploadLut" in (SRC / "api.ts").read_text(encoding="utf-8")
    assert 'accept=".cube"' in rs


def test_不拼shell_不碰价格红线() -> None:
    for f in ("short_video.py", "video_encoders.py", "video_presets.py", "video_color.py", "video_lut.py",
              "timeline_export.py"):
        s = (ROOT / "poc_pharma/shared" / f).read_text(encoding="utf-8")
        assert "shell=True" not in s and "os.system" not in s and "os.popen" not in s, f
    assert "rx_filter" not in (ROOT / "poc_pharma/shared/video_presets.py").read_text(encoding="utf-8")


def test_无GPU_main容器_探测入口只看文件系统() -> None:
    src = (ROOT / "poc_pharma/shared/video_encoders.py").read_text(encoding="utf-8")
    a = src.index("def detect(")
    body = src[a:src.index("    with _LOCK:", a)]
    assert "_any_device(dev)" in body and "subprocess" not in body and "_run(" not in body
    assert os.environ.get("CONTENT_HWENC") == "off"


# ═══ 上传那一组（G1）放开的容器：素材条目带 demuxer 就直接用（只认白名单）；要先转码的原片跳过 ═══════════
@pytest.fixture(scope="module")
def g1_media(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not HAVE_FF:
        pytest.skip("需要 ffmpeg/ffprobe")
    d = tmp_path_factory.mktemp("g1_media")
    src = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=1.5"]
    _ff(*src, "-c:v", "mpeg2video", "-f", "mxf", str(d / "a.mxf"))
    _ff(*src, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-f", "mpegts", "-mpegts_m2ts_mode", "1", str(d / "a.m2ts"))
    _ff(*src, "-c:v", "mpeg2video", "-f", "vob", str(d / "a.vob"))
    _ff(*src, "-c:v", "wmv2", "-f", "asf", str(d / "a.wmv"))
    _ff(*src, "-c:v", "flv", "-f", "flv", str(d / "a.flv"))
    tone = ["-f", "lavfi", "-i", "sine=frequency=440:duration=2"]
    _ff(*tone, "-f", "aiff", str(d / "m.aiff"))
    _ff(*tone, "-c:a", "pcm_s16be", "-f", "caf", str(d / "m.caf"))
    _ff(*tone, "-c:a", "ac3", "-f", "ac3", str(d / "m.ac3"))
    _ff(*tone, "-c:a", "wmav2", "-f", "asf", str(d / "m.wma"))
    _ff(*tone, "-f", "wav", "-rf64", "always", str(d / "m_rf64.wav"))
    # 32 位浮点、峰值约 2.0（超过 0 dBFS）：先转 16 位定点会削波
    _ff("-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-af", "volume=16", "-c:a", "pcm_f32le",
        str(d / "hot_f32.wav"))
    (d / "fake.m2ts").write_text("#EXTM3U\nconcat:/etc/passwd\n")
    return d


def test_容器判型_白名单与文件头() -> None:
    assert sv._hinted("mxf", sv.VIDEO_DEMUXERS) == "mxf" and sv._hinted("M2TS", sv.VIDEO_DEMUXERS) == "mpegts"
    assert sv._hinted("vob", sv.VIDEO_DEMUXERS) == "mpeg" and sv._hinted("wmv", sv.VIDEO_DEMUXERS) == "asf"
    for bad in ("hls", "concat", "lavfi", "image2", "rtsp", "", None, 3):
        assert sv._hinted(bad, sv.VIDEO_DEMUXERS) is None and sv._hinted(bad, sv.AUDIO_DEMUXERS) is None, bad
    assert sv._hinted("rf64", sv.AUDIO_DEMUXERS) == "wav" and sv._hinted("aif", sv.AUDIO_DEMUXERS) == "aiff"


@pytest.mark.parametrize("name,hdr", [
    ("amr", b"#!AMR\n" + b"\x00" * 40), ("dts", b"\x7f\xfe\x80\x01" + b"\x00" * 40),
    ("aiff", b"FORM\x00\x00\x00\x10AIFFCOMM" + b"\x00" * 30), ("caf", b"caff\x00\x01" + b"\x00" * 40),
    ("wav", b"BW64\x00\x00\x00\x00WAVE" + b"\x00" * 40), ("ac3", b"\x0b\x77\x00\x00\x00\x40" + b"\x00" * 40),
    ("eac3", b"\x0b\x77\x00\x00\x00\x80" + b"\x00" * 40),
    ("asf", bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c") + b"\x00" * 40)])
def test_配乐文件头判型(tmp_path: Path, name: str, hdr: bytes) -> None:
    p = tmp_path / "x.bin"
    p.write_bytes(hdr)
    assert sv._sniff_audio(p) == name


@needs_ff
@pytest.mark.parametrize("fname,demux", [("a.mxf", "mxf"), ("a.m2ts", "mpegts"), ("a.vob", "mpeg"), ("a.wmv", "asf"),
                                         ("a.flv", "flv")])
def test_新容器视频_带或不带demuxer都能成片(g1_media: Path, tmp_path: Path, fname: str, demux: str) -> None:
    p = g1_media / fname
    assert sv._sniff_video(p) == demux, "没有 demuxer 字段的旧素材：按文件头也认得"
    for hint in (demux, None, "hls"):
        res = sv.render({"short_side": 120, "quality": "draft", "music": None, "end_card": None, "aspect": "4:3",
                         "fps": "auto", "shots": [{"path": str(p), "kind": "video", "dur": 1.0, "demuxer": hint}]},
                        tmp_path / f"o{hint}")
        v = _v(_probe(res["mp4"]))
        assert (v["width"], v["height"]) == (160, 120) and v["r_frame_rate"] == "25/1", (fname, hint)


@needs_ff
def test_伪装的播放列表_给了demuxer也只认白名单(g1_media: Path, tmp_path: Path) -> None:
    for hint in ("hls", "concat", None):
        with pytest.raises(sv.SpecError, match="视频格式不支持"):
            sv.render({"short_side": 120, "quality": "draft", "music": None,
                       "shots": [{"path": str(g1_media / "fake.m2ts"), "kind": "video", "demuxer": hint}]},
                      tmp_path / "bad")


@needs_ff
@pytest.mark.parametrize("fname,demux", [("m.aiff", "aiff"), ("m.caf", "caf"), ("m.ac3", "ac3"), ("m.wma", "asf"),
                                         ("m_rf64.wav", "wav")])
def test_新格式配乐都能成片(media: Path, g1_media: Path, tmp_path: Path, fname: str, demux: str) -> None:
    assert sv._sniff_audio(g1_media / fname) == demux
    res = sv.render(_spec(media, aspect="1:1", fps=30, music=str(g1_media / fname), music_demuxer=demux),
                    tmp_path / "o")
    a = next(s for s in _probe(res["mp4"])["streams"] if s["codec_type"] == "audio")
    assert a["codec_name"] == "aac" and res["timeline"]["audio"]["loudness_lufs"] is not None


@needs_ff
def test_32位浮点配乐_先归一再转定点_不削波(media: Path, g1_media: Path, tmp_path: Path) -> None:
    res = sv.render(_spec(media, aspect="1:1", fps=30, music=str(g1_media / "hot_f32.wav"),
                          shots=[{"path": str(media / "white.png"), "kind": "image", "dur": 2.0, "motion": "none"}]),
                    tmp_path / "o")
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", res["mp4"], "-vn", "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
                       capture_output=True, check=True)
    a = np.frombuffer(p.stdout, np.float32)[24000:72000]          # 避开淡入淡出
    crest = float(np.abs(a).max() / np.sqrt(np.mean(a * a)))
    assert crest > 1.33, ("正弦波峰均比约 1.41；先转 16 位会削成方波（约 1.1）", crest)
    assert float(np.abs(a).max()) < 0.95


async def test_内容中心_镜头与配乐带上demuxer_原片跳过(mem: cc.MemBackend, tmp_path: Path) -> None:
    vid = tmp_path / "v.mxf"
    vid.write_bytes(b"\x06\x0e\x2b\x34" + b"\x00" * 64)
    snd = tmp_path / "s.aiff"
    snd.write_bytes(b"FORM\x00\x00\x00\x10AIFF" + b"\x00" * 40)
    raw = tmp_path / "r.braw"
    raw.write_bytes(b"\x00" * 64)
    d = await _draft_with([("m_00000000000a", "video", vid), ("m_00000000000b", "audio", snd),
                           ("m_00000000000c", "transcode", raw)])
    media = mem.rows[d["id"]]["media"]
    media[0]["demuxer"], media[1]["demuxer"] = "mxf", "aiff"
    media[2]["label"] = "A001.braw"
    media[2]["transcode"] = {"key": "braw", "label": "Blackmagic RAW", "guide": "用 DaVinci 导出 ProRes 或 H.264"}
    cur = mem.rows[d["id"]]
    spec = cj.normalize_spec({"music": "media:m_00000000000b"}, cur)
    rspec, _s, _u = await cj._render_spec({**cur, "video": {"spec": spec}})
    assert [s["demuxer"] for s in rspec["shots"]] == ["mxf"] and rspec["music_demuxer"] == "aiff"
    assert rspec["skipped"] == ["A001.braw"], "要先转码的原片跳过、记下名字"
    only_raw = {**cur, "media": [media[2]], "video": {"spec": {}}}
    with pytest.raises(cs.ContentError) as ei:
        await cj._render_spec(only_raw)
    assert str(ei.value) == cj.TRANSCODE_ONLY
    mem.rows[d["id"]]["media"] = [media[2]]
    with pytest.raises(cs.ContentError) as ei2:
        await cj.queue_render(7, d["id"])
    assert str(ei2.value) == cj.TRANSCODE_ONLY
    old = {**cur, "media": [{k: v for k, v in media[0].items() if k != "demuxer"}], "video": {"spec": {}}}
    assert "demuxer" not in (await cj._render_spec(old))[0]["shots"][0], "旧素材没有 demuxer 字段 → 原逻辑"


# ═══════════════ ⑨ 发布适配器拿本平台那一版（content_jobs.video_for 唯一口径）═══════════════
# 每个平台：(文件指纹, 宽, 高)。主版本 4:3 横版 1440×1080；YouTube 4K 一版；企业微信客户朋友圈 720p 一版；
# 其余平台用主版本。老算法按「三种比例查表」会把 4:3 当成竖版（Facebook 走 Reels、YouTube 判 Shorts）。
_VAR = {"main": ("a1" * 32, 1440, 1080), "youtube": ("b2" * 32, 2880, 2160), "wecom_moments": ("c3" * 32, 960, 720)}
_AUTO_ADAPTERS = {"publish_meta": "run.platform", "publish_tiktok": "PLATFORM", "publish_youtube": "PLATFORM",
                  "publish_bilibili": "PLATFORM", "publish_kuaishou": "PLATFORM", "publish_wechat_mp": "PLATFORM",
                  "publish_wecom_moments": "PLATFORM"}


async def _variant_draft(channels: list[str], *, aspect: str = "4:3", dur: float = 60.0,
                         with_out: bool = True) -> dict[str, Any]:
    d = await cc._new(EMP, kind="video", channels=channels)
    did = int(d["id"])
    ddir = cs.media_dir(7, did)
    files: dict[str, tuple[str, int, int, int]] = {}
    for key, (sha, w, h) in _VAR.items():
        name = f"video_{sha[:10]}.mp4"
        raw = b"\x00\x00\x00\x18ftypmp42" + key.encode() * (w // 10)
        (ddir / name).write_bytes(raw)
        files[key] = (cs.rel_path(7, did, name), w, h, len(raw))
    main_rel, mw, mh, msize = files["main"]
    out = {"w": mw, "h": mh, "fps": "30/1", "codec": "h264", "bit_depth": 8, "hdr": "sdr", "aspect": aspect}
    variants: dict[str, Any] = {}
    for ch in channels:
        key = ch if ch in files else "main"
        rel, w, h, size = files[key]
        variants[ch] = {**out, "mp4": rel, "mp4_sha256": _VAR[key][0], "mp4_size": size, "w": w, "h": h}
    spec = {"aspect": aspect}
    video: dict[str, Any] = {"mp4": main_rel, "mp4_sha256": _VAR["main"][0], "mp4_size": msize, "duration": dur,
                             "spec": spec, "rendered_spec": cs.spec_hash(spec)}
    if with_out:
        video.update(out=out, variants=variants if len({v["mp4_sha256"] for v in variants.values()}) > 1 else None)
    row = copy.deepcopy(mem_row(d))
    row["video"] = video
    return row


def mem_row(d: dict[str, Any]) -> dict[str, Any]:
    return cs._backend.rows[int(d["id"])]   # type: ignore[attr-defined]


async def test_每个平台拿到自己那一版_真实宽高_大小_指纹(mem: cc.MemBackend) -> None:
    from poc_pharma.channels import publish_meta as pm
    from poc_pharma.channels import publish_youtube as pyt
    from poc_pharma.shared import platform_rules as pr
    chans = list(cs.CHANNELS)
    d = await _variant_draft(chans)
    for ch in chans:
        key = ch if ch in _VAR else "main"
        sha, w, h = _VAR[key]
        it = pm.media_items(d, ch)
        assert len(it) == 1 and it[0]["name"] == f"video_{sha[:10]}.mp4", ch
        assert (it[0]["w"], it[0]["h"], it[0]["sha256"]) == (w, h, sha), ch
        f = pr.facts(d, ch)["videos"][0]
        assert (f["w"], f["h"], f["size"]) == (w, h, it[0]["path"].stat().st_size), ch
        assert cj.video_for(d, ch)["mp4_sha256"] == sha
    # 幂等指纹按本平台那一版：只换 YouTube 那一版 → YouTube 的键变、Facebook 的不变
    d2 = copy.deepcopy(d)
    d2["video"]["variants"]["youtube"]["mp4_sha256"] = "d4" * 32
    assert pm.platform_fingerprint(d2, "youtube") != pm.platform_fingerprint(d, "youtube")
    assert pm.platform_fingerprint(d2, "facebook") == pm.platform_fingerprint(d, "facebook")
    # 没分版本（老草稿 / 全平台同一版）：取主版本（指纹与以前逐字节相同）
    plain = {**d, "video": {**d["video"], "variants": None}}
    assert cj.video_for(plain, "youtube")["mp4_sha256"] == _VAR["main"][0]
    # YouTube Shorts：4:3 横版 ≤3 分钟不是 Shorts；同一条若 YouTube 那一版是竖的才是
    assert not pyt.likely_shorts(d)
    d3 = copy.deepcopy(d)
    d3["video"]["variants"]["youtube"].update(w=1080, h=1920)
    assert pyt.likely_shorts(d3)
    assert not pyt.likely_shorts({**d3, "video": {**d3["video"], "duration": 181.0}}), "超过 3 分钟不是 Shorts"
    # 手机素材包：每个勾选平台自己那一版（几家同一版只放一份·主版本 = video.mp4）
    mem_row(d).update(video=copy.deepcopy(d["video"]), status="approved")
    names = zipfile.ZipFile(await cj.build_share_pack(mem_row(d))).namelist()
    assert {"video.mp4", "video_youtube.mp4", "video_wecom_moments.mp4"} <= set(names)
    assert not any(n.startswith("video_douyin") for n in names), "抖音用主版本 = video.mp4，不重复放"


@pytest.mark.parametrize("aspect,vertical", [("4:3", False), ("2.39:1", False), ("17:9", False), ("3:2", False),
                                             ("1:1", False), ("9:16", True), ("4:5", True), ("3:4", True)])
async def test_规则表与适配器不再三种比例查表_老成片按规格画幅(mem: cc.MemBackend, aspect: str, vertical: bool) -> None:
    from poc_pharma.channels import publish_meta as pm
    from poc_pharma.shared import platform_rules as pr
    d = await _variant_draft(["facebook", "youtube"], aspect=aspect, with_out=False)
    vf = cj.video_for(d, "facebook")
    ratio = vp.ratio_of(aspect)
    assert ratio is not None
    w, h = vp.frame_size(ratio, 1080)
    assert (vf["w"], vf["h"], vf["dims"]) == (w, h, "spec"), "10-20 之前的老成片：按规格画幅在 1080 档算"
    it = pm.media_items(d, "facebook")[0]
    assert (it["h"] > it["w"]) is vertical, aspect
    f = pr.facts(d, "youtube")["videos"][0]
    assert (f["h"] > f["w"]) is vertical
    src = (ROOT / "poc_pharma/shared/platform_rules.py").read_text(encoding="utf-8")
    assert "_ASPECT_WH" not in src and '"9:16": (9, 16), "16:9": (16, 9)' not in src
    assert '"9:16": (9, 16), "16:9": (16, 9)' not in (ROOT / "poc_pharma/channels/publish_meta.py").read_text(
        encoding="utf-8")
    # 画幅「按原片」又没记宽高：不猜横竖（判定跳过这一项）
    src_d = await _variant_draft(["facebook"], aspect="source", with_out=False)
    assert "w" not in cj.video_for(src_d, "facebook")
    assert pm.media_items(src_d, "facebook")[0]["w"] is None


def test_适配器只从本平台那一版取成片_静态锁() -> None:
    import ast
    chan = ROOT / "poc_pharma/channels"
    for mod, arg in _AUTO_ADAPTERS.items():
        src = (chan / f"{mod}.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and getattr(n.func, "attr", getattr(n.func, "id", "")) == "media_items"]
        assert calls, mod
        for c in calls:
            assert len(c.args) == 2 and ast.unparse(c.args[1]) == arg, (mod, ast.unparse(c))
        # 判定事实一律带平台（取本平台那一版的宽高 / 大小）
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "facts":
                assert len(n.args) == 2, (mod, ast.unparse(n))
            if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "facts_from_items":
                assert len(n.args) == 3, (mod, ast.unparse(n))
        # 不许绕开 video_for 直接拿 video.mp4 当要发的文件
        assert not re.search(r'safe_file\([^)]*\b(?:v|video)(?:\[|\.get\()["\']mp4', src), mod
    pm_src = (chan / "publish_meta.py").read_text(encoding="utf-8")
    body = pm_src.split("def media_items(", 1)[1].split("\ndef ", 1)[0]
    assert "video_for(draft, platform)" in body
    fp = pm_src.split("def platform_fingerprint(", 1)[1].split("\ndef ", 1)[0]
    assert "video_for(draft, platform)" in fp
    rules = (ROOT / "poc_pharma/shared/platform_rules.py").read_text(encoding="utf-8")
    assert "video_for(dict(draft), platform)" in rules
    assert "evaluate(key, facts(draft, key))" in rules and "evaluate(key, facts(draft))" not in rules
