"""第 1 条：接 ExifTool 读厂商私有元数据（独立进程·Artistic License·未修改）——行为锁。

覆盖：
① 规则（纯函数）：夹具 = 本机 ExifTool 13.25 对合成文件（tests/unit/exiftool_samples.py）跑 `-n -j -G1:4` 的真实输出原样摘录
  （去掉了 SourceFile）。R2 机型（Sony NRT XML / Nikon NCTG / Canon IFD0 / Panasonic PANA / GoPro GPMF / DJI ©mdl）、
  R7 Sony S-Log、R8 Canon Log、R9 Panasonic V-Log、R13 Nikon 仍待确认、R15 / R17 / R18 Sony 采集 vs 记录帧率；
  官方文档里查不到的 R10 / R11（DJI D-Log / D-Log M）、R20（Canon 变形倍率）不出结论。
② 并入契约：只升不降；「都是待确认」时只换依据；机型并入改 camera 块并重算 signature；读不出画面的视频 RAW 只补机型。
③ 子进程：没有 exiftool 静默跳过；超时杀进程并收尸；假 exiftool 端到端（看实际收到的参数 + JSON 走通 probe_path）；坏输出当没读到。
④ 静态锁：只读参数、-config "" 第一个、不用 -ee、不用任何写文件 / 跑 Perl 表达式的参数、绝对路径、不经 shell。
⑤ 真 ExifTool（机器上有才跑；本机用 LUCIA_TEST_EXIFTOOL 指到解包的 Debian 13.25）：合成文件端到端。
⑥ 交付：Dockerfile 只给 agents 镜像装 Debian 包（kbvision 不装）、第三方声明含 ExifTool、PROBE_VERSION=2、
  出厂 import 闸 / mypy 渐进闸收编、规则说明有英 / 马译文。
没有任何真机样片——真机要逐条回归（见汇报清单）。
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import media_exiftool as mx
from poc_pharma.shared import media_probe as mp
from poc_pharma.tests.unit import exiftool_samples as es

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="本机没有 ffmpeg/ffprobe")
REAL_ET = os.environ.get("LUCIA_TEST_EXIFTOOL") or shutil.which("exiftool") or ""
needs_et = pytest.mark.skipif(not (REAL_ET and HAVE_FF), reason="本机没有 exiftool（或 ffmpeg）")

# ── 夹具：ExifTool 13.25 真实输出（合成文件·`-config "" -n -j -G1:4 -q -m -api largefilesupport=1` + WANT_TAGS）──
ET_SONY_SQ = {
    "XML:LastUpdate": "2026:10:01 16:30:00+08:00", "XML:DurationValue": 12, "XML:VideoFormatVideoRecPortPort": "DIRECT",
    "XML:VideoFormatVideoFrameVideoCodec": "AVC_3840_2160_HP@L51", "XML:VideoFormatVideoFrameCaptureFps": "119.88p",
    "XML:VideoFormatVideoFrameFormatFps": "23.98p", "XML:VideoFormatVideoLayoutPixel": 3840,
    "XML:VideoFormatVideoLayoutNumOfVerticalLine": 2160, "XML:VideoFormatVideoLayoutAspectRatio": "16:9",
    "XML:DeviceManufacturer": "Sony", "XML:DeviceModelName": "ILME-FX3", "XML:DeviceSerialNo": 1234567,
    "XML:AcquisitionRecordGroupName": "CameraUnitMetadataSet",
    "XML:AcquisitionRecordGroupItemName": "CaptureGammaEquation", "XML:AcquisitionRecordGroupItemValue": "s-log3-cine",
    "XML:Copy1:AcquisitionRecordGroupItemName": "CaptureColorPrimaries",
    "XML:Copy1:AcquisitionRecordGroupItemValue": "s-gamut3-cine",
    "XML:Copy2:AcquisitionRecordGroupItemName": "CodingEquations", "XML:Copy2:AcquisitionRecordGroupItemValue": "rec709",
    "ExifTool:ExifToolVersion": 13.25}
ET_NIKON = {"Nikon:Make": "NIKON", "Nikon:Model": "NIKON Z 8", "Nikon:Software": "Ver.01.00",
            "ExifTool:ExifToolVersion": 13.25}
ET_CANON = {"IFD0:Make": "Canon", "IFD0:Model": "Canon EOS R5m2", "Canon:CanonLogVersion": 3, "Canon:ColorSpace2": 2,
            "ExifTool:ExifToolVersion": 13.25}
ET_PANA = {"IFD0:Make": "Panasonic", "Panasonic:Copy1:Model": "DC-S5M2", "IFD0:Model": "DC-S5M2",
           "Panasonic:PhotoStyle": 17, "ExifTool:ExifToolVersion": 13.25}
ET_GOPRO = {"GoPro:Model": "HERO12 Black", "ExifTool:ExifToolVersion": 13.25}
ET_DJI = {"UserData:Model": "FC8284", "ExifTool:ExifToolVersion": 13.25}      # QuickTime UserData "©mdl"（实跑同形）


def _sony(**items: str) -> dict[str, Any]:
    """换 Sony XML 里 CaptureGammaEquation / CaptureColorPrimaries / 帧率（其余照 ET_SONY_SQ）。"""
    d = copy.deepcopy(ET_SONY_SQ)
    if "gamma" in items:
        d["XML:AcquisitionRecordGroupItemValue"] = items["gamma"]
    if "prim" in items:
        d["XML:Copy1:AcquisitionRecordGroupItemValue"] = items["prim"]
    if "cap" in items:
        d["XML:VideoFormatVideoFrameCaptureFps"] = items["cap"]
    if "fmt" in items:
        d["XML:VideoFormatVideoFrameFormatFps"] = items["fmt"]
    return d


def _ff(fps: str = "24000/1001", *, depth10: bool = True, audio: bool = False, brand: str = "XAVC",
        **fmt_tags: str) -> dict[str, Any]:
    """ffprobe JSON 夹具：一段没有任何机型字段的视频（ffprobe 只能看出 10bit / 帧率；主品牌 XAVC → R1b 推 Sony）。"""
    st = {"codec_type": "video", "codec_name": "hevc" if depth10 else "h264", "profile": "Main 10" if depth10 else "High",
          "pix_fmt": "yuv420p10le" if depth10 else "yuv420p", "width": 3840, "height": 2160, "sample_aspect_ratio": "1:1",
          "r_frame_rate": fps, "avg_frame_rate": fps, "color_primaries": "bt709", "color_transfer": "bt709",
          "codec_tag_string": "hvc1" if depth10 else "avc1"}
    streams: list[dict[str, Any]] = [st]
    if audio:
        streams.append({"codec_type": "audio", "codec_name": "pcm_s16le", "sample_rate": "48000", "channels": 2})
    return {"format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "5.0",
                       "tags": {"major_brand": brand, **fmt_tags}}, "streams": streams}


def _merged(ff: dict[str, Any], et: dict[str, Any], label: str = "C0001.MP4") -> dict[str, Any]:
    p = mp.analyze(ff, label=label)
    changed = mp._merge_vendor(p, mx.interpret(et, p))
    mp._vendor_done(p, changed)
    return p


# ══ ① 规则 ════════════════════════════════════════════════════════════════
def test_R2_R7_R17_Sony_NRT_XML_机型_SLog3_机内慢动作() -> None:
    p = _merged(_ff(), ET_SONY_SQ)
    d = p["detect"]
    assert (d["camera"]["value"], d["camera"]["conf"], d["camera"]["rule"]) == ("sony", "high", "R2")
    assert p["camera"]["model"] == "ILME-FX3" and p["camera"]["model_label"] == "FX3"
    assert (d["color"]["value"], d["color"]["conf"], d["color"]["rule"]) == ("slog3_sgamut3cine", "high", "R7")
    assert (d["speed"]["value"], d["speed"]["conf"], d["speed"]["rule"]) == ("already", "high", "R17")
    assert "captureFps=119.88p" in d["speed"]["evidence"] and "formatFps=23.98p" in d["speed"]["evidence"]
    assert p["needs_confirm"] == []
    eff = mp.resolve(p)
    assert eff["label"].startswith("Sony FX3 · S-Log3") and eff["label"].endswith("· 机内已变速")
    assert "ILME-FX3" in p["signature_text"]


def test_R7_Sony各种伽马与色域() -> None:
    cases = [({"gamma": "s-log3", "prim": "s-gamut3"}, ("slog3_sgamut3", "high")),
             ({"gamma": "s-log3-cine", "prim": "s-gamut3-cine"}, ("slog3_sgamut3cine", "high")),
             ({"gamma": "s-log3", "prim": ""}, ("slog3_sgamut3", "medium")),
             ({"gamma": "s-log2", "prim": "s-gamut"}, ("slog2", "high")),
             ({"gamma": "hlg2", "prim": "rec2020"}, ("hlg", "high")),
             ({"gamma": "s-cinetone", "prim": "rec709"}, ("sdr", "medium")),
             ({"gamma": "rec709", "prim": "rec709"}, ("sdr", "medium"))]
    for items, want in cases:
        c = mx.interpret(_sony(**items), mp.analyze(_ff()))["color"]
        assert (c["value"], c["conf"], c["rule"]) == (*want, "R7"), items
        assert c["family"] == mp.color_family(c["value"])
    assert "color" not in mx.interpret(_sony(gamma="something-new"), mp.analyze(_ff()))   # 不认识的写法不猜


def test_R15_R18_Sony帧率_相等高帧率要慢放_快动作不变速_有音轨不下结论() -> None:
    hfr = _merged(_ff("120000/1001"), _sony(cap="119.88p", fmt="119.88p"))["detect"]["speed"]
    assert (hfr["value"], hfr["conf"], hfr["rule"], hfr["to_fps"]) == ("slowmo", "high", "R15", "30000/1001")
    assert mp.analyze(_ff("120000/1001"))["detect"]["speed"]["conf"] == "medium"        # 没 ExifTool 时只有中置信
    quick = _merged(_ff(), _sony(cap="1p", fmt="23.98p"))["detect"]["speed"]
    assert (quick["value"], quick["conf"], quick["rule"]) == ("timelapse", "high", "R18")
    # S&Q 不录声音：采集≠记录却有音轨 → 不下结论（保持 ffprobe 的结果）
    with_sound = _merged(_ff(audio=True), ET_SONY_SQ)["detect"]["speed"]
    assert (with_sound["value"], with_sound["rule"]) == ("normal", "N1")
    # 隔行：59.94i = 29.97 帧
    assert mx._fps_of("59.94i") == pytest.approx(29.97) and mx._fps_of("23.98p") == pytest.approx(23.98)
    assert mx._fps_of("") is None and mx._fps_of("fast") is None


def test_R8_Canon_Log版本_ColorSpace2只作依据_CLogV2中置信() -> None:
    p = _merged(_ff(), ET_CANON)
    c = p["detect"]["color"]
    assert (c["value"], c["conf"], c["rule"], c["family"]) == ("clog3", "high", "R8", "log")
    assert "CanonLogVersion=3" in c["evidence"] and "ColorSpace2=CinemaGamut" in c["evidence"]
    assert (p["camera"]["brand"], p["camera"]["model_label"]) == ("canon", "EOS R5 Mark II")
    for ver, want in ((1, ("clog", "high")), (2, ("clog2", "medium")), (0, ("sdr", "medium"))):
        got = mx.interpret({**ET_CANON, "Canon:CanonLogVersion": ver}, mp.analyze(_ff()))["color"]
        assert (got["value"], got["conf"]) == want, ver
    assert "color" not in mx.interpret({**ET_CANON, "Canon:CanonLogVersion": 9}, mp.analyze(_ff()))


def test_R9_Panasonic_PhotoStyle17是VLog_普通风格中置信() -> None:
    p = _merged(_ff(), ET_PANA)
    assert (p["detect"]["color"]["value"], p["detect"]["color"]["rule"]) == ("vlog", "R9")
    assert (p["camera"]["brand"], p["camera"]["model"]) == ("panasonic", "DC-S5M2")
    for st in (12, 8, 9, 18):
        c = mx.interpret({**ET_PANA, "Panasonic:PhotoStyle": st}, mp.analyze(_ff()))["color"]
        assert (c["value"], c["conf"]) == ("sdr", "medium"), st
    assert "color" not in mx.interpret({**ET_PANA, "Panasonic:PhotoStyle": 0}, mp.analyze(_ff()))   # Auto 不猜
    # Cinelike D 本来就偏灰：私有块明写了是普通风格 → 缩略图灰平（R14）不再把它改回「待确认」
    cd = _merged(_ff(), {**ET_PANA, "Panasonic:PhotoStyle": 8})
    mp.apply_flat_hint(cd, 0.2)
    assert (cd["detect"]["color"]["value"], cd["detect"]["color"]["rule"]) == ("sdr", "R9")
    plain = mp.analyze(_ff(depth10=False, brand="mp42"), label="clip.mp4")
    mp.apply_flat_hint(plain, 0.2)
    assert plain["detect"]["color"]["rule"] == "R14"                         # 没有私有块的照旧


def test_R13_Nikon读到机型_色彩仍待确认_只换依据() -> None:
    p = _merged(_ff(), ET_NIKON)
    assert (p["camera"]["brand"], p["camera"]["model_label"]) == ("nikon", "Z 8")
    c = p["detect"]["color"]
    assert (c["value"], c["conf"], c["rule"], c["suspect"]) == ("unknown", "low", "R13", "nlog")
    assert "color" in p["needs_confirm"]                     # 没有可靠的 N-Log 标记 → 仍让人点一次
    # 8bit Nikon：ffprobe 已判普通（中置信）→ R13 不出来改它
    p8 = _merged(_ff(depth10=False, brand="qt  "), ET_NIKON, label="DSC_0001.MOV")
    assert (p8["detect"]["color"]["value"], p8["detect"]["color"]["rule"]) == ("sdr", "S1")


def test_R2_GoPro与DJI型号_DJI只有型号时沿用文件推出的品牌() -> None:
    g = _merged(_ff(), ET_GOPRO)
    assert (g["camera"]["brand"], g["camera"]["model"], g["detect"]["camera"]["rule"]) == ("gopro", "HERO12 Black", "R2")
    # DJI '©mdl' 只有型号：文件里有 djmd 轨（R1b 推出 DJI·中置信）→ R2 高置信补上型号
    ff = _ff()
    ff["streams"].append({"codec_type": "data", "codec_tag_string": "djmd"})
    d = _merged(ff, ET_DJI)
    assert (d["camera"]["brand"], d["camera"]["model"], d["detect"]["camera"]["conf"]) == ("dji", "FC8284", "high")
    # 推不出品牌（没有任何线索）/ 推出的是别家（XAVC → Sony）→ 只有型号的 UserData 不下结论
    for b in ("mp42", "XAVC"):
        n = _merged(_ff(brand=b), ET_DJI, label="clip.mp4")
        assert n["detect"]["camera"]["rule"] != "R2" and n["camera"]["model"] == "", b


def test_没查到的规则不出结论_R10_R11_R20() -> None:
    """DJI D-Log / D-Log M（dvtm ColorMode）与 Canon 变形倍率（cndm）在 ExifTool 官方文档里都没有 → 不识别、不猜。"""
    ff = _ff()
    ff["streams"].append({"codec_type": "data", "codec_tag_string": "djmd"})
    d = _merged(ff, ET_DJI)
    assert d["detect"]["color"]["value"] == "unknown" and "color" in d["needs_confirm"]
    c = _merged(_ff(), ET_CANON)
    assert c["detect"]["lens"]["rule"] in ("K1", "R21") and "lens" not in mx.interpret(ET_CANON, mp.analyze(_ff()))
    src = (ROOT / "poc_pharma/shared/media_exiftool.py").read_text(encoding="utf-8")
    for tag in ("ColorMode", "AnamorphicSqueezeRatio", "Sony_rtmd_0x3210", "Sony_rtmd_0x8106", "MovieToneMap"):
        assert f'"{tag}"' not in src and f"-{tag}" not in src, tag     # 只在注释里说明为什么不用


# ══ ② 并入契约 ═══════════════════════════════════════════════════════════
def test_只升不降_高置信的标准字段结论不被私有块改() -> None:
    ff = _ff(**{"make": "Sony", "model": "ILME-FX30"})
    ff["streams"][0]["color_transfer"] = "arib-std-b67"
    p = _merged(ff, _sony(gamma="rec709"))
    assert (p["detect"]["color"]["value"], p["detect"]["color"]["rule"]) == ("hlg", "R4")       # VUI 高置信 HLG 不动
    assert (p["camera"]["model"], p["detect"]["camera"]["rule"]) == ("ILME-FX30", "R1")         # 标准字段机型不动
    # 同置信、但现有结论不是「待确认」：不换
    q = mp.analyze(_ff(depth10=False, brand="mp42"))
    before = copy.deepcopy(q["detect"]["color"])
    assert (before["value"], before["rule"]) == ("sdr", "S1")
    mp._merge_vendor(q, {"color": mp._det("unknown", before["conf"], "R13", "x")})
    assert q["detect"]["color"] == before


def test_机型并入_改camera块_重算签名_视频RAW只补机型() -> None:
    p = mp.analyze(_ff(), label="C0001.MP4")
    sig0 = p["signature"]
    assert p["camera"]["model"] == "" and p["detect"]["camera"]["rule"] == "R1b"
    changed = mp._merge_vendor(p, mx.interpret(ET_SONY_SQ, p))
    mp._vendor_done(p, changed)
    assert changed and p["signature"] != sig0 and "|sony|ILME-FX3|" in p["signature_text"]
    raw = mp.partial_raw(Path("/nonexistent"), "unreadable", "A001.CRM", "crm", "crm")
    extra = mx.interpret({**ET_CANON}, raw)
    assert set(extra) == {"camera"}                               # 读不出画面：不给色彩 / 帧率
    mp._vendor_done(raw, mp._merge_vendor(raw, extra))
    assert (raw["camera"]["model"], raw["signature"], raw["partial"]) == ("Canon EOS R5m2", "", True)
    assert mp.resolve(raw)["camera"]["model_label"] == "EOS R5 Mark II"


def test_同步旧接口照旧_异步读取器只在识别循环里跑(tmp_path: Path) -> None:
    async def _areader(path: Path, probe: dict[str, Any]) -> dict[str, Any]:
        return {"color": mp._det("vlog", "high", "R9", "x")}

    p = mp.analyze(_ff())
    mp.register_vendor_reader(_areader)
    try:
        mp._apply_vendor(tmp_path / "x.mp4", p)                   # 同步入口跳过 async 读取器（不留未 await 的协程）
        assert p["detect"]["color"]["value"] == "unknown"
        asyncio.run(mp._apply_vendor_async(tmp_path / "x.mp4", p))
        assert p["detect"]["color"]["value"] == "vlog" and "color" not in p["needs_confirm"]
    finally:
        mp._VENDOR_READERS.remove(_areader)


# ══ ③ 子进程 ═════════════════════════════════════════════════════════════
def _fake_et(tmp_path: Path, body: str) -> Path:
    exe = tmp_path / "bin" / "exiftool"
    exe.parent.mkdir(exist_ok=True)
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(0o755)
    return exe


async def test_没有exiftool_静默跳过(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mx, "EXIFTOOL", "exiftool-not-installed-here")
    p = mp.analyze(_ff())
    assert mx.available() is False and await mx.read(tmp_path / "x.mp4", p) is None and "vendor" not in p


async def test_超时杀掉exiftool进程_不留孤儿(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pidf = tmp_path / "pid"
    exe = _fake_et(tmp_path, f"echo $$ > {pidf}\nexec sleep 30\n")
    monkeypatch.setattr(mx, "EXIFTOOL", str(exe))
    monkeypatch.setattr(mx, "TIMEOUT_S", 0.6)
    monkeypatch.setenv("MEDIA_PROBE_NICE", "0")
    t0 = time.monotonic()
    assert await mx.read(tmp_path / "x.mp4", mp.analyze(_ff())) is None
    assert time.monotonic() - t0 < 8
    pid = int(pidf.read_text().strip())
    await asyncio.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_坏输出与报错_当没读到(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEDIA_PROBE_NICE", "0")
    for body in ("echo 'not json'\n", "echo '[]'\n", "echo '[{\"ExifTool:Error\": \"File format error\"}]'\nexit 1\n",
                 "head -c 5000000 /dev/zero\n"):
        monkeypatch.setattr(mx, "EXIFTOOL", str(_fake_et(tmp_path, body)))
        assert await mx.read(tmp_path / "x.mp4", mp.analyze(_ff())) is None, body
    assert await mx.read(tmp_path / "x.jpg", {"kind": "image"}) is None          # 只看视频


@needs_ff
async def test_假exiftool端到端_参数只读_结论进probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    argsf, fx = tmp_path / "args", tmp_path / "out.json"
    fx.write_text(json.dumps([{"SourceFile": "x", **ET_SONY_SQ}]))
    exe = _fake_et(tmp_path, f"printf '%s\\n' \"$@\" > {argsf}\ncat {fx}\n")
    monkeypatch.setattr(mx, "EXIFTOOL", str(exe))
    monkeypatch.setenv("MEDIA_PROBE_NICE", "0")
    media = tmp_path / "C0001.MP4"
    media.write_bytes(es.base(tmp_path / "a", fps="24"))
    p = await mp.probe_path(media, label="C0001.MP4")
    assert p["ok"] and p["vendor"] == {"tool": "exiftool", "version": "13.25"}
    assert (p["detect"]["color"]["value"], p["detect"]["speed"]["value"], p["camera"]["model"]) == \
        ("slog3_sgamut3cine", "already", "ILME-FX3")
    got = argsf.read_text().split("\n")[:-1]
    assert got == [*mx.READ_ARGS, *mx.WANT_TAGS, os.path.abspath(str(media))]


# ══ ④ 静态锁 ═════════════════════════════════════════════════════════════
_WRITE_OR_EXEC = ("-o", "-out", "-w", "-W", "-tagsfromfile", "-overwrite_original", "-overwrite_original_in_place",
                  "-delete_original", "-restore_original", "-geotag", "-geosync", "-@", "-srcfile", "-if", "-p", "-printformat",
                  "-ee", "-extractembedded", "-u", "-use", "-csv", "-execute", "-stay_open", "-efile", "-plot", "-k")


def test_参数只读_config空串第一个_不用ee_绝对路径(tmp_path: Path) -> None:
    cmd = mx.command(Path("rel/x.mp4"), "/usr/bin/exiftool")
    i = cmd.index("/usr/bin/exiftool")
    assert cmd[i + 1:i + 3] == ["-config", ""], "-config 必须是第一个参数（关掉 .ExifTool_config·配置文件里能写 Perl）"
    args = cmd[i + 1:]
    assert args[-1] == os.path.abspath("rel/x.mp4") and args[-1].startswith("/")
    for a in args[:-1]:
        low = a.lower()
        assert low not in _WRITE_OR_EXEC and not re.match(r"^-ee\d*$", low), a
        assert "=" not in a or a == "largefilesupport=1", a                 # -TAG=VALUE 一律是写入
        assert not a.startswith(("-filter", "-api filter", ">")), a
    assert "-api" in args and args[args.index("-api") + 1] == "largefilesupport=1"
    for t in mx.WANT_TAGS:
        assert re.fullmatch(r"-[A-Za-z0-9]+(:[A-Za-z0-9]+)?", t), t        # 只点名标签（没有 <、=、$ 表达式）
    src = (ROOT / "poc_pharma/shared/media_exiftool.py").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    code = code.split('"""', 2)[2]                                          # 去掉模块文档
    assert "subprocess" not in code and "os.system" not in code and "shell=True" not in code
    assert "mp.run_capped(" in code and "mp._nice()" in code                # 和 ffprobe 同一套：超时杀进程收尸 + nice


# ══ ⑤ 真 ExifTool（本机有才跑）═════════════════════════════════════════════
@needs_et
async def test_真ExifTool_合成厂商私有块端到端(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mx, "EXIFTOOL", REAL_ET)
    b24 = es.base(tmp_path / "a", fps="24")
    cases = {
        "sony_sq.mp4": (es.sony(b24, cap="119.88p", fmt="23.98p"), ("sony", "ILME-FX3", "slog3_sgamut3cine", "already")),
        "sony_hfr.mp4": (es.sony(es.base(tmp_path / "b", fps="120"), cap="120p", fmt="120p", gamma="s-log3",
                                 prim="s-gamut3"), ("sony", "ILME-FX3", "slog3_sgamut3", "slowmo")),
        "nikon.mov": (es.nikon(es.base(tmp_path / "c", fps="24", ext="mov")), ("nikon", "NIKON Z 8", None, None)),
        "canon.mp4": (es.canon(b24), ("canon", "Canon EOS R5m2", "clog3", None)),
        "canon_off.mp4": (es.canon(b24, "Canon EOS R6m3", clog=0, space=0), ("canon", "Canon EOS R6m3", "sdr", None)),
        "pana.mp4": (es.panasonic(b24), ("panasonic", "DC-S5M2", "vlog", None)),
        "gopro.mp4": (es.gopro(b24), ("gopro", "HERO12 Black", None, None)),
    }
    for name, (data, (brand, model, color, speed)) in cases.items():
        f = tmp_path / name
        f.write_bytes(data)
        p = await mp.probe_path(f, label=name)
        assert p["ok"] and p.get("vendor", {}).get("tool") == "exiftool", name
        assert (p["camera"]["brand"], p["camera"]["model"], p["detect"]["camera"]["rule"]) == (brand, model, "R2"), name
        if color:
            assert p["detect"]["color"]["value"] == color, (name, p["detect"]["color"])
        if speed:
            assert p["detect"]["speed"]["value"] == speed and p["detect"]["speed"]["conf"] == "high", name
    assert f.read_bytes() == es.gopro(b24), "ExifTool 只读：文件一个字节都不变"


# ══ ⑥ 交付 ═══════════════════════════════════════════════════════════════
def test_镜像_只给agents装Debian包_kbvision不装() -> None:
    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    rt = df[df.index("FROM ${PY_BASE} AS rtdeps"):df.index("FROM rtdeps AS app_code")]
    app = df[df.index("FROM rtdeps AS app_code"):df.index("COPY --from=builder /build/poc_pharma/")]
    assert "exiftool" not in rt, "rtdeps 是两个镜像共用的：装在这里 kbvision 也会带上"
    assert "apt-get install -y --no-install-recommends libimage-exiftool-perl" in app
    assert "exiftool -ver" in app and "rm -rf /var/lib/apt/lists/*" in app
    kbv = df[df.index("FROM kbvision_deps AS kbvision"):df.index("FROM app_code AS runtime")]
    assert "COPY --from=app_code /app /app" in kbv and "exiftool" not in kbv     # kbvision 只拷 /app
