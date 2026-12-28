"""剪辑工程包导出（shared/timeline_export.py）行为锁。

锁住：zip 清单齐全（media/ + otio + fcp7 xml + fcpxml + edl + srt + reference.mp4 + README）；包里所有文本
不出现服务器绝对路径；OTIO JSON 用官方 schema 名、时长/切点/源区间与时间线一致、target_url 相对且在包里；
FCP7 XML（xmeml 5）/FCPXML 1.9 良构且结构对；EDL 是 CMX3600 行格式、溶解写成标准 D 事件、带 FROM CLIP NAME；
SRT 时间格式；README 中英双语写明规格与各软件导入方式；空档/重名/非法输入的处理。
装了 opentimelineio（及 fcp/cmx 插件）时再用官方读取器读回核对（没装自动跳过，基本断言照样跑）。
"""
from __future__ import annotations

import json
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from poc_pharma.shared import timeline_export as te

TEXT_FILES = ("timeline.otio", "timeline_fcp7.xml", "timeline.fcpxml", "timeline.edl", "subtitles.srt",
              "README.txt")


@pytest.fixture(scope="module")
def pkg(tmp_path_factory):
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("需要 ffmpeg")
    from poc_pharma.shared import short_video as sv
    d = tmp_path_factory.mktemp("te_src")
    Image.new("RGB", (400, 300), (90, 140, 200)).save(d / "照片 一.jpg")
    Image.new("RGB", (300, 500), (200, 140, 90)).save(d / "b.png")
    import subprocess
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x240:rate=30:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(d / "clip.mp4")], check=True)
    spec = {"aspect": "9:16", "short_side": 120, "quality": "draft", "music": "soft_keys",
            "shots": [{"path": str(d / "照片 一.jpg"), "kind": "image", "dur": 1.2, "caption": "One"},
                      {"path": str(d / "clip.mp4"), "kind": "video", "dur": 1.3, "start": 0.3,
                       "caption": "Two"},
                      {"path": str(d / "b.png"), "kind": "image", "dur": 1.1}],
            "end_card": {"title": "Brand", "subtitle": "Line"}}
    wd = tmp_path_factory.mktemp("te_work")
    res = sv.render(spec, wd)
    extra = d / "unused.jpg"
    Image.new("RGB", (64, 64)).save(extra)
    out = tmp_path_factory.mktemp("te_pkg")
    z = te.build_package(res["timeline"], [str(extra)], out)
    zf = zipfile.ZipFile(z)
    texts = {n: zf.read(n).decode("utf-8") for n in TEXT_FILES}
    return {"zip": z, "zf": zf, "names": set(zf.namelist()), "texts": texts, "tl": res["timeline"],
            "dirs": [str(d), str(wd), str(out)]}


def test_zip_manifest(pkg):
    names = pkg["names"]
    assert Path(pkg["zip"]).name == te.PACKAGE_NAME
    for n in (*TEXT_FILES, "reference.mp4", "media/end_card.png", "media/music.wav"):
        assert n in names, n
    media = sorted(n for n in names if n.startswith("media/"))
    assert media == ["media/01_image.jpg", "media/02_clip.mp4", "media/03_b.png", "media/04_unused.jpg",
                     "media/end_card.png", "media/music.wav"]
    assert all(n.isascii() and not n.startswith("/") and ".." not in n for n in names)
    assert pkg["zf"].testzip() is None


def test_no_absolute_paths(pkg):
    for name, text in pkg["texts"].items():
        for bad in ("/home/", "/tmp/", "/app/", "/root/", "/usr/", "file://", "C:\\", *pkg["dirs"]):
            assert bad not in text, (name, bad)


def test_otio_json(pkg):
    doc = json.loads(pkg["texts"]["timeline.otio"])
    tl = pkg["tl"]
    fps, nfr = tl["fps"], tl["duration_frames"]
    assert doc["OTIO_SCHEMA"] == "Timeline.1"
    assert doc["global_start_time"] == {"OTIO_SCHEMA": "RationalTime.1", "rate": float(fps), "value": 0.0}
    stack = doc["tracks"]
    assert stack["OTIO_SCHEMA"] == "Stack.1"
    v1, a1 = stack["children"]
    assert (v1["OTIO_SCHEMA"], v1["kind"], a1["kind"]) == ("Track.1", "Video", "Audio")
    kinds = [c["OTIO_SCHEMA"] for c in v1["children"]]
    assert kinds == ["Clip.2", "Transition.1"] * 3 + ["Clip.2"]
    clips = [c for c in v1["children"] if c["OTIO_SCHEMA"] == "Clip.2"]
    assert sum(c["source_range"]["duration"]["value"] for c in clips) == nfr
    for c, e in zip(clips, tl["clips"], strict=True):
        sr = c["source_range"]
        assert sr["OTIO_SCHEMA"] == "TimeRange.1" and sr["start_time"]["OTIO_SCHEMA"] == "RationalTime.1"
        assert sr["start_time"]["value"] == e["source_in_frame"]
        ref = c["media_references"]["DEFAULT_MEDIA"]
        assert ref["OTIO_SCHEMA"] == "ExternalReference.1"
        assert ref["target_url"].startswith("media/") and ref["target_url"] in pkg["names"]
        assert c["active_media_reference_key"] == "DEFAULT_MEDIA"
    for t in (c for c in v1["children"] if c["OTIO_SCHEMA"] == "Transition.1"):
        assert t["transition_type"] == "SMPTE_Dissolve"
        assert t["in_offset"]["value"] + t["out_offset"]["value"] == tl["transition"]["frames"]
    music = a1["children"][0]
    assert music["source_range"]["duration"]["value"] == nfr
    assert music["media_references"]["DEFAULT_MEDIA"]["target_url"] == "media/music.wav"


def test_fcp7_xml(pkg):
    text = pkg["texts"]["timeline_fcp7.xml"]
    assert "<!DOCTYPE xmeml>" in text
    root = ET.fromstring(text.split("<!DOCTYPE xmeml>", 1)[1])
    assert root.tag == "xmeml" and root.get("version") == "5"
    seq = root.find("sequence")
    tl = pkg["tl"]
    assert int(seq.findtext("duration")) == tl["duration_frames"]
    assert seq.findtext("rate/timebase") == str(tl["fps"]) and seq.findtext("rate/ntsc") == "FALSE"
    assert seq.findtext("timecode/string") == "00:00:00:00"
    sc = seq.find("media/video/format/samplecharacteristics")
    assert (int(sc.findtext("width")), int(sc.findtext("height"))) == (tl["width"], tl["height"])
    track = seq.find("media/video/track")
    items = list(track.findall("clipitem"))
    assert len(items) == len(tl["clips"]) and len(track.findall("transitionitem")) == len(tl["clips"]) - 1
    for it in items:
        url = it.findtext("file/pathurl")
        assert url.startswith("media/") and url in pkg["names"]
    assert items[0].findtext("start") == "0" and items[-1].findtext("end") == str(tl["duration_frames"])
    assert seq.find("media/audio/track/clipitem/file/pathurl").text == "media/music.wav"


def test_fcpxml(pkg):
    text = pkg["texts"]["timeline.fcpxml"]
    root = ET.fromstring(text.split("<!DOCTYPE fcpxml>", 1)[1])
    assert root.tag == "fcpxml" and root.get("version") == "1.9"
    tl = pkg["tl"]
    seq = root.find("library/event/project/sequence")
    assert seq.get("duration") == f"{tl['duration_frames']}/{tl['fps']}s" and seq.get("tcStart") == "0s"
    spine = list(seq.find("spine"))
    assert [e.tag for e in spine] == ["clip", "transition", "asset-clip", "transition", "clip",
                                     "transition", "clip"]
    for rep in root.iter("media-rep"):
        assert rep.get("src") in pkg["names"]
    assert spine[0].find("asset-clip").get("lane") == "-1"            # 配乐挂在第一段下面
    fmt = root.find("resources/format")
    assert (fmt.get("width"), fmt.get("height"), fmt.get("frameDuration")) == (
        str(tl["width"]), str(tl["height"]), f"1/{tl['fps']}s")


def test_edl(pkg):
    text = pkg["texts"]["timeline.edl"]
    assert "\r\n" in text
    lines = text.split("\r\n")
    assert lines[0].startswith("TITLE: ") and lines[1] == "FCM: NON-DROP FRAME"
    tc = r"\d\d:\d\d:\d\d:\d\d"
    ev = re.compile(rf"^(\d{{3}})  AX       V     (C        |D (\d{{3}})    )({tc}) ({tc}) ({tc}) ({tc})$")
    events = [ev.match(line) for line in lines if line[:3].isdigit()]
    assert events and all(events)
    tl = pkg["tl"]
    assert sum(1 for m in events if m.group(3)) == len(tl["clips"]) - 1
    assert all(int(m.group(3)) == tl["transition"]["frames"] for m in events if m.group(3))
    assert events[-1].group(7) == te.frames_to_tc(tl["duration_frames"], tl["fps"])
    assert events[0].group(6) == "00:00:00:00"
    assert sum(1 for line in lines if line.startswith("* FROM CLIP NAME:  ")) == len(tl["clips"])
    assert any(line.startswith("* TO CLIP NAME:  ") for line in lines)
    assert text.isascii()


def test_srt_and_readme(pkg):
    srt = pkg["texts"]["subtitles.srt"]
    assert re.fullmatch(r"(\d+\n\d\d:\d\d:\d\d,\d{3} --> \d\d:\d\d:\d\d,\d{3}\n[^\n]+\n\n?)+", srt)
    assert srt.count("-->") == len(pkg["tl"]["captions"]) == 2
    readme = pkg["texts"]["README.txt"]
    assert readme.startswith("\ufeff") and "\r\n" in readme
    tl = pkg["tl"]
    for must in ("00:00:00:00", f"{tl['fps']} fps", f"{tl['width']} × {tl['height']}",
                 "File → Import → Timeline", "File -> Import -> Timeline", "剪映", "CapCut",
                 "subtitles.srt", "官方限制", "official limitation", "timeline.otio", "timeline_fcp7.xml"):
        assert must in readme, must


def test_official_otio_readback(pkg, tmp_path):
    otio = pytest.importorskip("opentimelineio")
    pkg["zf"].extractall(tmp_path)
    tl = pkg["tl"]
    fps, nfr = tl["fps"], tl["duration_frames"]
    t = otio.adapters.read_from_file(str(tmp_path / "timeline.otio"))
    v = t.tracks[0]
    assert v.duration().rescaled_to(fps).value == nfr
    clips = [c for c in v if isinstance(c, otio.schema.Clip)]
    assert [round(c.range_in_parent().start_time.value) for c in clips] == [
        c["record_in_frame"] for c in tl["clips"]]
    names = otio.adapters.available_adapter_names()
    if "fcp_xml" in names:
        t7 = otio.adapters.read_from_file(str(tmp_path / "timeline_fcp7.xml"), adapter_name="fcp_xml")
        assert t7.tracks[0].duration().rescaled_to(fps).value == nfr
    if "cmx_3600" in names:
        te_ = otio.adapters.read_from_file(str(tmp_path / "timeline.edl"), adapter_name="cmx_3600", rate=fps)
        assert te_.tracks[0].duration().rescaled_to(fps).value == nfr


# ---------------------------------------------------------------- 手搭时间线：空档/重名/非法输入
def _synthetic(tmp_path: Path) -> dict:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    Image.new("RGB", (64, 64)).save(tmp_path / "a" / "IMG.jpg")
    Image.new("RGB", (64, 64)).save(tmp_path / "b" / "IMG.jpg")
    (tmp_path / "ref.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")

    def clip(i, src, ri, ro, tin, tout):
        return {"index": i, "name": "IMG.jpg", "kind": "image", "source": str(src), "source_width": 64,
                "source_height": 64, "source_in_frame": 0, "source_out_frame": ro - ri,
                "handle_head_frames": 0, "handle_tail_frames": 0, "record_in_frame": ri,
                "record_out_frame": ro, "transition_in": tin, "transition_out": tout}

    return {"fps": 25, "width": 1080, "height": 1920, "aspect": "9:16", "duration_frames": 100,
            "name": "测试 Timeline", "transition": {"frames": 10},
            "clips": [clip(0, tmp_path / "a" / "IMG.jpg", 0, 40, None, None),
                      clip(1, tmp_path / "b" / "IMG.jpg", 60, 100, None, None)],
            "captions": [{"start": 0.5, "end": 1.5, "text": "你好\n\nworld"}],
            "audio": {"kind": "none"}, "outputs": {"mp4": str(tmp_path / "ref.mp4")}}


def test_gap_and_duplicate_names(tmp_path):
    tl = _synthetic(tmp_path)
    z = te.build_package(tl, [], tmp_path / "out")
    zf = zipfile.ZipFile(z)
    names = set(zf.namelist())
    assert {"media/01_IMG.jpg", "media/02_IMG.jpg"} <= names and "media/music.wav" not in names
    doc = json.loads(zf.read("timeline.otio"))
    v1 = doc["tracks"]["children"]
    assert len(v1) == 1                                            # 没有配乐就没有音频轨
    assert [c["OTIO_SCHEMA"] for c in v1[0]["children"]] == ["Clip.2", "Gap.1", "Clip.2"]
    assert v1[0]["children"][1]["source_range"]["duration"]["value"] == 20
    edl = zf.read("timeline.edl").decode()
    assert "00:00:02:10 00:00:04:00" in edl                        # 第二段从 60 帧开始（25fps）
    fcpx = zf.read("timeline.fcpxml").decode()
    assert '<gap name="Gap" offset="40/25s" duration="20/25s"/>' in fcpx
    assert "<transition" not in fcpx
    srt = zf.read("subtitles.srt").decode()
    assert srt == "1\n00:00:00,500 --> 00:00:01,500\n你好\nworld\n"
    assert "TITLE: Timeline" in edl


def test_invalid_timelines(tmp_path):
    base = _synthetic(tmp_path)
    bad = json.loads(json.dumps(base))
    bad["clips"][1]["record_in_frame"] = 30                         # 重叠
    bad["clips"][1]["source_out_frame"] = 70
    with pytest.raises(te.PackageError):
        te.build_package(bad, [], tmp_path / "o1")
    bad = json.loads(json.dumps(base))
    bad["clips"][0]["source"] = "a/IMG.jpg"                         # 相对路径
    with pytest.raises(te.PackageError):
        te.build_package(bad, [], tmp_path / "o2")
    bad = json.loads(json.dumps(base))
    bad["outputs"]["mp4"] = str(tmp_path / "missing.mp4")
    with pytest.raises(te.PackageError):
        te.build_package(bad, [], tmp_path / "o3")
    with pytest.raises(te.PackageError):
        te.build_package(base, ["relative.jpg"], tmp_path / "o4")
    bad = json.loads(json.dumps(base))
    bad["fps"] = 29.97
    with pytest.raises(te.PackageError):
        te.build_package(bad, [], tmp_path / "o5")
    assert not list((tmp_path / "o1").glob(".pkg_*")) if (tmp_path / "o1").exists() else True


def test_time_helpers():
    assert te.srt_time(3661.5) == "01:01:01,500"
    assert te.srt_time(-1) == "00:00:00,000"
    assert te.frames_to_tc(30 * 61 + 5, 30) == "00:01:01:05"
    assert te.frames_to_tc(25 * 3600, 25) == "01:00:00:00"
    assert te.format_srt([{"start": 0, "end": 1, "text": " "}, {"start": 1, "end": 0.5, "text": "x"},
                          {"start": 2, "end": 3, "text": "ok"}]) == "1\n00:00:02,000 --> 00:00:03,000\nok\n"
