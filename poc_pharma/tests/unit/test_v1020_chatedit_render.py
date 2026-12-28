"""对话剪辑路 A v1·成片引擎真出片锁（本机 ffmpeg 现场合成小样片·不下载任何东西·跑法：flock ~/lucia_work/heavy.lock）。

① 逐切点转场：cut 硬切（切点前后两帧不混）/ fade_black 黑场过渡（切点附近压到黑、两边照常）/ 默认溶解与以前逐帧相同；
② 入点 start：视频从素材第几秒开始用（亮度 = 帧号的样片·切点处那一帧对得上）；
③ 镜头字幕 lines：一行 = 与旧的每镜字幕同一时间段；几行 = 按镜头时长平分依次出现（SRT 回读）；
④ 内容中心真链路：剪辑 → 低清草稿预览（短边 / 编码回读）→ 终版（同一份画面内容）→ 剪辑工程包（含硬切 / 黑场过渡）照样导得出。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import short_video as sv
from poc_pharma.shared import video_edit as ve
from poc_pharma.tests.unit import test_content_center_1018 as cc

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")
mem = cc.mem
EMP = cc.EMP


@pytest.fixture(autouse=True)
def _cpu_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *args], check=True)


def _probe(path: str | Path) -> dict[str, Any]:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                       capture_output=True, check=True)
    return json.loads(r.stdout)


def _luma(path: str | Path, n: int, w: int, h: int) -> float:
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{n})", "-frames:v", "1",
                        "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True)
    a = np.frombuffer(r.stdout, dtype=np.uint8)[: w * h].reshape(h, w)
    return float(a[h // 4: h * 3 // 4, w // 4: w * 3 // 4].mean())


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not HAVE_FF:
        pytest.skip("需要 ffmpeg/ffprobe")
    d = tmp_path_factory.mktemp("chatedit_media")
    Image.new("RGB", (320, 320), (255, 255, 255)).save(d / "white.png")
    Image.new("RGB", (320, 320), (0, 0, 0)).save(d / "black.png")
    # 亮度 = 帧号（25 帧·6 秒·第 N 帧灰度 N）：入点是不是从第几秒开始，看切点那一帧的亮度就知道
    _ff("-f", "lavfi", "-i", "color=black:s=64x64:r=25:d=6,format=gray,geq=lum='N'", "-pix_fmt", "yuv420p",
        "-c:v", "libx264", "-crf", "0", str(d / "ramp.mp4"))
    return d


def _spec(media: Path, shots: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"short_side": 120, "quality": "draft", "music": None, "end_card": None, "lang": "en",
                            "fps": 25, "aspect": "1:1",
                            "shots": [{"path": str(media / s.pop("img")) if "img" in s else s.pop("path"),
                                       "kind": s.pop("kind", "image"), "motion": "none", **s} for s in shots]}
    base.update(kw)
    return base


# ── ① 转场 ──────────────────────────────────────────────────────────────
def test_默认溶解与显式溶解_计划逐帧相同(monkeypatch: pytest.MonkeyPatch) -> None:
    def mk(tr: dict[str, Any]) -> dict[str, Any]:
        return {"short_side": 120, "fps": 25, "aspect": "1:1", "music": None, "end_card": None,
                "shots": [{"path": __file__, "kind": "image", "dur": 1.0}, {"path": __file__, "kind": "image", "dur": 1.0, **tr}]}
    monkeypatch.setattr(sv, "_image_size", lambda p: (320, 320))   # 只比计划、不出片：图片尺寸给固定值
    a, b = sv._plan(mk({})), sv._plan(mk({"transition": "dissolve"}))
    c = sv._plan(mk({"transition": "cut"}))
    sig = lambda p: [(s.rec_in, s.rec_out, s.head, s.tail) for s in p.segs]  # noqa: E731
    assert sig(a) == sig(b) and a.dips == b.dips == [] and a.segs[1].head == a.xf // 2
    assert c.segs[0].tail == 0 and c.segs[1].head == 0, "硬切不重叠"
    with pytest.raises(sv.SpecError):
        sv._plan(mk({"transition": "wipe"}))


@needs_ff
def test_硬切_切点前后不混_溶解会混(media: Path, tmp_path: Path) -> None:
    for tr, mixed in (("cut", False), ("dissolve", True)):
        out = sv.render(_spec(media, [{"img": "white.png", "dur": 1.0}, {"img": "black.png", "dur": 1.0, "transition": tr}]),
                        tmp_path / tr)
        a, b = _luma(out["mp4"], 24, 120, 120), _luma(out["mp4"], 25, 120, 120)
        if mixed:
            assert 40 < a < 220 and 30 < b < 220, (tr, a, b)
        else:
            assert a > 220 and b < 30, (tr, a, b)
        clip = out["timeline"]["clips"][1]
        assert clip["transition_in"]["type"] == ("cut" if tr == "cut" else "cross_dissolve")
        assert clip["handle_head_frames"] == (0 if tr == "cut" else 5)


@needs_ff
def test_黑场过渡_切点压到黑_两边照常(media: Path, tmp_path: Path) -> None:
    out = sv.render(_spec(media, [{"img": "white.png", "dur": 1.0}, {"img": "white.png", "dur": 1.0,
                                                                     "transition": "fade_black"}]), tmp_path / "fb")
    lum = {n: _luma(out["mp4"], n, 120, 120) for n in (12, 16, 24, 25, 33)}
    assert lum[12] > 220 and lum[16] > 220 and lum[33] > 220 and lum[24] < 50 and lum[25] < 50, lum   # 黑场只占切点前后各 8 帧
    tl = out["timeline"]
    assert tl["clips"][0]["transition_out"] == {"type": "fade_to_black", "frames": 8}
    assert tl["clips"][1]["transition_in"] == {"type": "fade_from_black", "frames": 8}
    from poc_pharma.shared import timeline_export as te
    zp = te.build_package(tl, [], str(tmp_path / "pkg"))
    with zipfile.ZipFile(zp) as z:
        otio = json.loads(z.read([n for n in z.namelist() if n.endswith(".otio")][0]))
    kinds = [c["OTIO_SCHEMA"] for c in otio["tracks"]["children"][0]["children"]]
    assert "Transition.1" not in kinds, "黑场过渡在工程包里按硬切导出（剪辑软件里自己加）"


# ── ② 入点 ──────────────────────────────────────────────────────────────
@needs_ff
def test_入点_视频从素材第几秒开始用(media: Path, tmp_path: Path) -> None:
    out = sv.render(_spec(media, [{"img": "white.png", "dur": 1.0},
                                  {"path": str(media / "ramp.mp4"), "kind": "video", "dur": 1.0, "start": 2.0,
                                   "transition": "cut"}]), tmp_path / "in")
    y = _luma(out["mp4"], 25, 120, 120)
    assert abs(y - (16 + 50 * 219 / 255)) < 6 or abs(y - 50) < 6, y   # 第 2 秒 = 第 50 帧（限幅 / 全幅两种读法都认）
    clip = out["timeline"]["clips"][1]
    assert clip["source_in_frame"] == 50 and clip["source_out_frame"] == 75


# ── ③ 字幕 lines ────────────────────────────────────────────────────────
@needs_ff
def test_镜头字幕_一行与旧每镜字幕同时段_几行依次出现(media: Path, tmp_path: Path) -> None:
    a = sv.render(_spec(media, [{"img": "white.png", "dur": 3.0, "caption": "Hello there"}]), tmp_path / "a")
    b = sv.render(_spec(media, [{"img": "white.png", "dur": 3.0, "lines": ["Hello there"]}]), tmp_path / "b")
    assert a["timeline"]["captions"] == b["timeline"]["captions"], "一行 lines = 旧的每镜字幕（逐帧同时段）"
    c = sv.render(_spec(media, [{"img": "white.png", "dur": 3.0, "lines": ["First line", "Second line"]}]), tmp_path / "c")
    caps = c["timeline"]["captions"]
    assert [x["text"] for x in caps] == ["First line", "Second line"]
    assert caps[0]["start_frame"] == round(0.35 * 25) and caps[1]["end_frame"] == 75 - round(0.12 * 25)
    assert 0 < caps[1]["start_frame"] - caps[0]["end_frame"] <= 2, "依次出现、中间只空一两帧"
    srt = Path(c["srt"]).read_text(encoding="utf-8")
    assert "First line" in srt and "Second line" in srt and srt.count("-->") == 2


# ── ④ 内容中心真链路 ──────────────────────────────────────────────────────
@needs_ff
async def test_真链路_剪辑_草稿预览_终版_工程包(media: Path, mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cj, "PREVIEW_SHORT", 120)
    d = await cc._new(EMP, kind="video", body="", lang="en")
    did = int(d["id"])
    ddir = cs.media_dir(7, did)
    shutil.copy(media / "white.png", ddir / "m_00000000000a.png")
    shutil.copy(media / "ramp.mp4", ddir / "m_00000000000b.mp4")
    items = [{"id": "m_00000000000a", "kind": "image", "name": "m_00000000000a.png", "label": "white.png",
              "rel_path": cs.rel_path(7, did, "m_00000000000a.png"), "sha256": "a", "size": 1},
             {"id": "m_00000000000b", "kind": "video", "name": "m_00000000000b.mp4", "label": "ramp.mp4", "dur": 6.0,
              "demuxer": "mov", "rel_path": cs.rel_path(7, did, "m_00000000000b.mp4"), "sha256": "b", "size": 1}]
    await cs.update(7, did, {}, media=items)
    res = await ve.edit(EMP, 7, did, [
        {"op": "set_duration", "shot": 1, "seconds": 1}, {"op": "set_in_out", "shot": 2, "in_sec": 2, "out_sec": 3.5},
        {"op": "set_transition", "shot": 2, "transition": "cut"}, {"op": "set_caption", "shot": 2, "text": "Look\nAgain"},
        {"op": "set_aspect", "aspect": "1:1"}, {"op": "set_output", "res": "720p"},
        {"op": "set_format", "format": {"end_card": None, "music": "none"}}], preview=True)
    assert res["changed"] and res["preview_queued"]
    claimed = await mem.claim_render(cj._claim_stamp())
    await cj._run_render(claimed)
    row = await cs.get(7, did)
    pv = row["video"]["preview"]
    assert pv and cj.preview_fresh(row), row["video"].get("render")
    pinfo = _probe(ddir / pv["mp4"].rsplit("/", 1)[-1])
    v = next(s for s in pinfo["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"], v["codec_name"]) == (120, 120, "h264"), "草稿预览 = 低清一路 H.264"
    assert abs(float(pinfo["format"]["duration"]) - 2.5) < 0.15
    await ve.render(EMP, 7, did, "final", res["rev"])
    claimed = await mem.claim_render(cj._claim_stamp())
    await cj._run_render(claimed)
    row = await cs.get(7, did)
    assert row["video"]["render"]["state"] == "done", row["video"]["render"]
    finfo = _probe(ddir / row["video"]["mp4"].rsplit("/", 1)[-1])
    fv = next(s for s in finfo["streams"] if s["codec_type"] == "video")
    assert (fv["width"], fv["height"]) == (720, 720) and abs(float(finfo["format"]["duration"]) - 2.5) < 0.15
    y = _luma(ddir / row["video"]["mp4"].rsplit("/", 1)[-1], 30, 720, 720)   # 帧率「自动」= 30（只有图片和 25 帧素材时取 25？见下）
    assert abs(y - (16 + 50 * 219 / 255)) < 8 or abs(y - 50) < 8, y
    pkg = await cj.build_package(row)
    with zipfile.ZipFile(pkg) as z:
        names = z.namelist()
    assert any(n.endswith(".otio") for n in names) and any(n.endswith(".srt") for n in names)
