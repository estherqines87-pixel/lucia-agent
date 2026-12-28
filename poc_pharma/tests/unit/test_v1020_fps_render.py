"""各种帧率·真出片锁（本机 ffmpeg 现场合成小样片、ffprobe 回读·不下载任何样片）。

① 每个新预设帧率（12/15/20/47.952/95.904/100/119.88/120）出一条：r_frame_rate = avg_frame_rate = 有理数原值、帧数、时长；
   同一条再导剪辑工程包：OTIO rate、FCP7 timebase + ntsc、FCPXML frameDuration 且所有时间是它的整数倍、EDL（超过 100 帧不出）、
   README 帧率行；时间码一律非丢帧；
② 自定义 18 / 18000/1001（14000/1001 约分后照样对）；
③ 一次合成多路不同帧率：整除降帧（119.88 → 59.94 / 29.97）逐帧对齐（第 k 帧 = 原版第 2k / 4k 帧）、每帧重复（12 → 24 / 60）；
④ 编码器与 level：libx264 4K 119.88 = Level 6.0、4K 240 = 6.1；libx265 4K 119.88 = Level 5.2（156）；本机有 NVENC 时同样核；
⑤ 内容中心整条链：119.88 + TikTok → 成片原版 119.88（主版本 / 工程包）+ TikTok 那一版 59.94（variants 存下来·指纹锁住）。
"""
from __future__ import annotations

import json
import re
import subprocess
import zipfile
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import short_video as sv
from poc_pharma.shared import timeline_export as te
from poc_pharma.shared import video_encoders as venc
from poc_pharma.shared import video_presets as vp
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_render as r20
from poc_pharma.tests.unit.test_v1020_render import (
    _draft_with,
    _png_file,
    _probe,
    _spec,
    _v,
    _yplane,
    needs_ff,
)

mem = cc.mem
media = r20.media                 # 现场合成的样片（模块级 fixture）
_cpu_only = r20._cpu_only         # 真出片默认只用 CPU（自动套用）
NEW_KEYS = ("12", "15", "20", "47.952", "95.904", "100", "119.88", "120")


def _rates(path: str | Path) -> tuple[str, str, int, float]:
    r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                        "stream=r_frame_rate,avg_frame_rate,nb_read_frames:format=duration", "-of", "json", str(path)],
                       capture_output=True, check=True)
    j = json.loads(r.stdout)
    s = j["streams"][0]
    return s["r_frame_rate"], s["avg_frame_rate"], int(s["nb_read_frames"]), float(j["format"]["duration"])


def _frac(s: str) -> Fraction:
    a, b = s.split("/")
    return Fraction(int(a), int(b))


def _check_package(tl: dict[str, Any], zf: zipfile.ZipFile, num: int, den: int) -> None:
    """工程包四种格式 + README 的帧率 / 时间码都按 num/den 写。"""
    fr = Fraction(num, den)
    nominal = round(num / den)
    names = set(zf.namelist())
    otio_txt = zf.read("timeline.otio").decode()
    rates = {float(m.group(1)) for m in re.finditer(r'"rate":\s*([0-9.]+)', otio_txt)}
    assert rates == {num / den}, rates
    assert json.loads(otio_txt)["metadata"]["content_center"]["rate"] == [num, den]
    fcp7 = zf.read("timeline_fcp7.xml").decode()
    assert f"<timebase>{nominal}</timebase>" in fcp7
    assert (f"<ntsc>{'TRUE' if den == 1001 else 'FALSE'}</ntsc>" in fcp7
            and f"<ntsc>{'FALSE' if den == 1001 else 'TRUE'}</ntsc>" not in fcp7)
    fx = zf.read("timeline.fcpxml").decode()
    assert f'frameDuration="{den}/{num}s"' in fx and 'tcFormat="NDF"' in fx
    for t_ in re.findall(r'(?:offset|duration|start)="([^"]+)"', fx):
        if t_ == "0s":
            continue
        m = re.fullmatch(r"(\d+)/(\d+)s", t_)
        assert m, t_
        frames = Fraction(int(m.group(1)), int(m.group(2))) * fr
        assert frames.denominator == 1, f"{t_} 不是整帧"
    import xml.dom.minidom
    xml.dom.minidom.parseString(fx.split("<!DOCTYPE fcpxml>", 1)[1].encode())
    readme = zf.read("README.txt").decode("utf-8")
    label = str(num) if den == 1 else f"{num / den:.3f}".rstrip("0").rstrip(".")
    assert f"帧率：{label} fps（" in readme and "非丢帧时间码" in readme
    if den == 1001:
        assert f"{num}/{den}，逐行" in readme
    if nominal <= 100:
        edl = zf.read("timeline.edl").decode()
        assert "FCM: NON-DROP FRAME" in edl and ";" not in re.sub(r"\*.*", "", edl)
        ffs = [int(x) for x in re.findall(r"\d\d:\d\d:\d\d:(\d\d)\b", edl)]
        assert ffs and max(ffs) < nominal, "帧号不超过整数帧率"
    else:
        assert "timeline.edl" not in names and "没有 EDL：CMX3600 的帧号只有两位" in readme
        assert "No EDL: CMX3600 frame numbers have only two digits" in readme
    srt = zf.read("subtitles.srt").decode()
    if tl.get("captions"):
        c0 = tl["captions"][0]
        assert te.srt_time(float(c0["start_frame"] * Fraction(den, num))) in srt
    try:
        import opentimelineio as otio_mod  # type: ignore[import-not-found]
    except ImportError:
        return
    t_ = otio_mod.adapters.read_from_string(otio_txt, "otio_json")
    assert abs(t_.duration().rate - num / den) < 1e-9


# ═══ ① 每个新预设帧率 + 工程包 ═══════════════════════════════════════════════
@needs_ff
@pytest.mark.parametrize("key", NEW_KEYS)
def test_新帧率真出片_有理数原样写入_工程包时间码对得上(media: Path, tmp_path: Path, key: str) -> None:
    num, den = vp.FPS[key]
    spec = _spec(media, aspect="16:9", fps=key,
                 shots=[{"path": str(media / "white.png"), "kind": "image", "dur": 1.0, "caption": "One"},
                        {"path": str(media / "clip25.mp4"), "kind": "video", "dur": 1.0, "caption": "Two"}])
    res = sv.render(spec, tmp_path / "o")
    r, a, n, dur = _rates(res["mp4"])
    total = res["timeline"]["duration_frames"]
    assert _frac(r) == Fraction(num, den) == _frac(a), (r, a)
    if den == 1001:
        assert r == f"{num}/1001", "1001 分母原样写进文件"
    assert n == total and dur == pytest.approx(total * den / num, abs=0.05)
    tl = res["timeline"]
    assert tl["rate"] == [num, den] and tl["fps_label"] == key
    zf = zipfile.ZipFile(te.build_package(tl, [], tmp_path / "pkg"))
    _check_package(tl, zf, num, den)


# ═══ ② 自定义帧率 ══════════════════════════════════════════════════════════
@needs_ff
@pytest.mark.parametrize("fps,num,den", [(18, 18, 1), ("18000/1001", 18000, 1001), ("14000/1001", 14000, 1001),
                                         ("23.98", 24000, 1001), (72, 72, 1)])
def test_自定义帧率真出片(media: Path, tmp_path: Path, fps: Any, num: int, den: int) -> None:
    res = sv.render(_spec(media, aspect="1:1", fps=fps), tmp_path / "o")
    r, a, n, _dur = _rates(res["mp4"])
    assert _frac(r) == Fraction(num, den) == _frac(a)
    assert res["timeline"]["rate"] == [num, den], "工程包按 1001 制式写（约分过的也还原）"
    _check_package(res["timeline"], zipfile.ZipFile(te.build_package(res["timeline"], [], tmp_path / "pkg")), num, den)


# ═══ ③ 一次合成多路不同帧率 ══════════════════════════════════════════════════
@needs_ff
def test_一次合成多路帧率_整除降帧逐帧对齐_每帧重复(media: Path, tmp_path: Path) -> None:
    shot = [{"path": str(media / "hfr120.mp4"), "kind": "video", "dur": 2.0, "motion": "none"}]   # 亮度 = 帧号
    enc = {"codec": "h264", "bit_depth": 8, "hdr": "sdr"}
    res = sv.render(_spec(media, aspect="1:1", fps="119.88", conform="off", shots=shot, short_side=120, quality="final",
                          encodes=[{**enc, "name": "e0"}, {**enc, "name": "e1", "fps": "59.94"},
                                   {**enc, "name": "e2", "fps": "29.97"}]), tmp_path / "hi")
    got = {k: _rates(x["mp4"]) for k, x in res["encodes"].items()}
    total = res["timeline"]["duration_frames"]
    assert got["e0"][:3] == ("120000/1001", "120000/1001", total)
    assert got["e1"][:3] == ("60000/1001", "60000/1001", total // 2)
    assert got["e2"][:3] == ("30000/1001", "30000/1001", total // 4)
    assert len({round(g[3], 2) for g in got.values()}) == 1, "几路时长一样"
    assert res["encodes"]["e1"]["info"]["fps"] == "60000/1001", "成片记录里记的是这一路自己的帧率"
    # 避开首尾淡入淡出：原版第 72/92/112/132 帧 ↔ 59.94 版第 36/46/56/66 帧 ↔ 29.97 版第 18/23/28/33 帧
    y0 = [float(_yplane(res["encodes"]["e0"]["mp4"], i, 120, 120).mean()) for i in (72, 92, 112, 132)]
    y1 = [float(_yplane(res["encodes"]["e1"]["mp4"], i, 120, 120).mean()) for i in (36, 46, 56, 66)]
    y2 = [float(_yplane(res["encodes"]["e2"]["mp4"], i, 120, 120).mean()) for i in (18, 23, 28, 33)]
    for a, b, c in zip(y0, y1, y2, strict=True):     # 第 k 帧 = 原版第 2k / 4k 帧（整除降帧·不插帧）
        assert abs(a - b) < 2.0 and abs(a - c) < 2.0, (y0, y1, y2)
    assert y0[1] - y0[0] > 10, "样本每帧亮度都在变（对齐才有意义）"
    lo = sv.render(_spec(media, aspect="1:1", fps=12, conform="off", shots=shot, short_side=120, quality="final",
                         encodes=[{**enc, "name": "e0"}, {**enc, "name": "e1", "fps": "24"},
                                  {**enc, "name": "e2", "fps": 60}]), tmp_path / "lo")
    gl = {k: _rates(x["mp4"]) for k, x in lo["encodes"].items()}
    t2 = lo["timeline"]["duration_frames"]
    assert gl["e0"][:3] == ("12/1", "12/1", t2) and gl["e1"][:3] == ("24/1", "24/1", t2 * 2)
    assert gl["e2"][:3] == ("60/1", "60/1", t2 * 5)
    a0 = float(_yplane(lo["encodes"]["e1"]["mp4"], 16, 120, 120).mean())
    a1 = float(_yplane(lo["encodes"]["e1"]["mp4"], 17, 120, 120).mean())
    m8 = float(_yplane(lo["encodes"]["e0"]["mp4"], 8, 120, 120).mean())
    n9 = float(_yplane(lo["encodes"]["e0"]["mp4"], 9, 120, 120).mean())
    assert abs(a0 - a1) < 2.0 and abs(a0 - m8) < 2.0, "每帧重复：第 16、17 帧都是原版第 8 帧"
    assert n9 - m8 > 5, "原版相邻两帧不一样（重复才看得出来）"
    with pytest.raises(sv.SpecError):
        sv.render(_spec(media, fps=30, encodes=[{**enc, "name": "e0", "fps": "12.5"}]), tmp_path / "bad")


# ═══ ④ 编码器与 level ═════════════════════════════════════════════════════
def _level(encoder: str, codec: str, w: int, h: int, fps: str, tmp: Path) -> tuple[int, str]:
    out = tmp / f"lv_{encoder}_{w}_{fps.replace('/', '_')}.mp4"
    fr = vp.fps_fraction(vp.parse_fps(fps))
    rate = {"mode": "crf", "quality": "high", "max_mbps": 60.0, "buf_mbps": 120.0}
    args = venc.codec_args(encoder, codec, 8, "sdr", rate, gop=round(fr * 2), draft=True, threads=2)
    pix = venc.pix_fmt_for(encoder, 8)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *venc.hw_global_args(encoder),
           "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={fr.numerator}/{fr.denominator}", "-frames:v", "8",
           "-vf", f"format={pix}" + (",hwupload" if venc.needs_upload(encoder) else ""), *args, str(out)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=300)
    s = _v(_probe(out))
    out.unlink(missing_ok=True)
    return int(s["level"]), str(s["r_frame_rate"])


@needs_ff
def test_编码器level_4K高帧率按标准自动选级(tmp_path: Path) -> None:
    # ITU-T H.264 表 A-1：4K（32,400 宏块）×119.88 = 3,884,112 宏块/秒 > Level 5.2 的 2,073,600 → Level 6.0；×240 → 6.1
    assert _level("libx264", "h264", 3840, 2160, "119.88", tmp_path) == (60, "120000/1001")
    assert _level("libx264", "h264", 3840, 2160, "240", tmp_path) == (61, "240/1")
    assert _level("libx264", "h264", 1920, 1080, "240", tmp_path)[0] <= 52, "1080p240 仍在 5.2 以内"
    # HEVC：4K 119.88 = 5.2（level_idc 156）；4K 240 = 6.1（183）
    assert _level("libx265", "hevc", 3840, 2160, "119.88", tmp_path) == (156, "120000/1001")
    assert _level("libx265", "hevc", 3840, 2160, "240", tmp_path) == (183, "240/1")


@needs_ff
def test_本机有NVENC时_高帧率与低帧率真跑(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                  media: Path) -> None:
    monkeypatch.setenv("CONTENT_HWENC", "auto")
    rep = venc.detect()
    if rep["pick"].get("h264_8") != "h264_nvenc":
        pytest.skip("本机没有可用的 NVENC")
    assert _level("h264_nvenc", "h264", 3840, 2160, "119.88", tmp_path) == (60, "120000/1001")
    assert _level("hevc_nvenc", "hevc", 3840, 2160, "119.88", tmp_path) == (156, "120000/1001")
    enc = {"codec": "h264", "bit_depth": 8, "hdr": "sdr"}
    res = sv.render(_spec(media, short_side=360, aspect="16:9", fps="119.88", encoder="auto",
                          encodes=[{**enc, "name": "e0"}, {**enc, "name": "e1", "fps": "59.94"}]), tmp_path / "nv")
    assert res["encodes"]["e0"]["info"]["encoder"] == "h264_nvenc" and not res["timeline"]["warnings"]
    assert _rates(res["encodes"]["e0"]["mp4"])[:2] == ("120000/1001", "120000/1001")
    assert _rates(res["encodes"]["e1"]["mp4"])[:2] == ("60000/1001", "60000/1001")
    low = sv.render(_spec(media, short_side=360, aspect="16:9", fps=12, encoder="auto"), tmp_path / "nv12")
    assert _rates(low["mp4"])[:2] == ("12/1", "12/1") and low["encodes"]["e0"]["info"]["encoder"] == "h264_nvenc"


# ═══ ⑤ 内容中心整条链 ══════════════════════════════════════════════════════
@needs_ff
async def test_内容中心_11988发TikTok_原版11988加TikTok那一版5994_指纹锁住(mem: cc.MemBackend, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    real = cj._call_render

    def _small(spec: dict[str, Any], workdir: Any, progress: Any, stop: Any = None) -> dict[str, Any]:
        s2 = {**spec, "quality": "draft", "short_side": 120,
              "encodes": [{**e, "short_side": 120} for e in spec["encodes"]]}
        return real(s2, workdir, progress, stop)

    monkeypatch.setattr(cj, "_call_render", _small)
    img = tmp_path / "a.png"
    _png_file(img)
    d = await _draft_with([("m_00000000000a", "image", img)], channels=["tiktok"])
    await cj.queue_render(7, d["id"], {"fps": "119.88", "music": "none"})
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    cur = mem.rows[d["id"]]
    v = cur["video"]
    assert v["render"]["state"] == "done", v["render"]
    assert v["spec"]["fps"] == "119.88" and v["out"]["fps"] == "120000/1001", "主版本 = 成片原版 119.88"
    var = v["variants"]
    assert set(var) == {"tiktok"} and var["tiktok"]["fps"] == "60000/1001", "只勾一个平台也存它自己那一版"
    assert var["tiktok"]["mp4_sha256"] != v["mp4_sha256"]
    assert _rates(cs.media_dir(7, d["id"]) / var["tiktok"]["mp4"].rsplit("/", 1)[-1])[:2] == ("60000/1001",
                                                                                              "60000/1001")
    assert cj.video_for(cur, "tiktok")["fps"] == "60000/1001" and cj.video_for(cur, "youtube")["fps"] == "120000/1001"
    h = cs.content_hash(cur)
    assert h != cs.content_hash({**cur, "video": {**v, "variants": None}}), "TikTok 那一版锁进内容指纹"
    from poc_pharma.shared import platform_rules as pr
    assert next(r for r in pr.evaluate("tiktok", pr.facts(cur, "tiktok")) if r["type"] == "video_fps")["ok"]
    later = {**cur, "channels": ["tiktok", "instagram"]}      # 成片后才勾的 Instagram 拿到主版本 119.88 → 发布要求拦
    assert not next(r for r in pr.evaluate("instagram", pr.facts(later, "instagram")) if r["type"] == "video_fps")["ok"]
    tl = json.loads((cs.media_dir(7, d["id"]) / v["timeline"].rsplit("/", 1)[-1]).read_text(encoding="utf-8"))
    assert tl["rate"] == [120000, 1001], "工程包按成片原版 119.88"
