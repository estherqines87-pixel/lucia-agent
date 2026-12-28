"""短视频成片（shared/short_video.py）行为锁。

用 ffmpeg lavfi 现做的小图/小视频当素材、180 像素短边的测试档出片（每条几秒），锁住：
① 产物齐全（mp4/srt/cover/music.wav/end_card.png/timeline.json）、画幅/帧率/帧数/时长/编码/色彩标记对；
② 时间线首尾相接、0.4 秒居中溶解、首镜淡入末镜淡出、视频入点、照片缓推参数；
③ SRT 与时间线字幕逐条一致；字幕排版（底部 18% 安全区以上、不出界、避头尾、按词断英文、双语分隔符处断行）；
④ 缓推平滑：取景窗等比缩小、逐帧比例恒定、无跳变；
⑤ 配乐 soft_keys 每个切点起音偏差 ≤ 1 帧（成片解码后实测）、响度约 -16 LUFS；用户音乐/静音轨两种也能出片；
⑥ 安全：只认绝对路径+存在的文件、伪装成视频的播放列表拒收、不拼 shell、不出现浏览器自动化库；
⑦ 失败不毁旧成片、不留临时目录；进度回调单调到 1。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from poc_pharma.shared import short_video as sv

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                reason="需要 ffmpeg/ffprobe")

FPS = 30


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *args], check=True)


def _probe(path: str, count: bool = False) -> dict:
    cmd = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json"]
    if count:
        cmd.insert(3, "-count_frames")
    return json.loads(subprocess.run([*cmd, path], capture_output=True, check=True).stdout)


def _audio_mono(path: str) -> np.ndarray:
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "48000",
                        "-f", "f32le", "-"], capture_output=True, check=True)
    return np.frombuffer(p.stdout, np.float32)


def _onset(env_ms: np.ndarray, t: float) -> float | None:
    """半起势点：切点附近第一次越过「前 60~20ms 底噪 + 一半升幅」的毫秒。"""
    c = int(round(t * 1000))
    base = env_ms[max(0, c - 60): c - 20].mean()
    peak = env_ms[c - 20: c + 60].max()
    thr = base + 0.5 * (peak - base)
    for i in range(c - 50, c + 60):
        if env_ms[i] > thr:
            return i / 1000.0
    return None


def _env_ms(a: np.ndarray) -> np.ndarray:
    a = np.abs(a)
    return a[: len(a) // 48 * 48].reshape(-1, 48).max(axis=1)


def _cjk() -> bool:
    return sv._font_chain().has_cjk()


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("sv_media")
    _ff("-f", "lavfi", "-i", "testsrc2=size=480x320:rate=1", "-frames:v", "1", str(d / "land.jpg"))
    Image.new("RGBA", (200, 360), (220, 80, 60, 160)).save(d / "port.png")
    _ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=3", "-f", "lavfi", "-i",
        "sine=frequency=330:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-shortest", str(d / "clip.mp4"))
    _ff("-f", "lavfi", "-i", "sine=frequency=220:duration=2", "-ac", "2", "-ar", "44100",
        str(d / "song.wav"))
    (d / "fake.mp4").write_text("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\nconcat:/etc/passwd\n")
    return d


@pytest.fixture(scope="module")
def rendered(media, tmp_path_factory):
    cap1 = "第一镜：新品上市，限时体验" if _cjk() else "First shot: new arrival"
    spec = {
        "aspect": "9:16", "fps": FPS, "short_side": 180, "quality": "draft", "lang": "zh",
        "title": "Cover title", "music": "soft_keys",
        "shots": [
            {"path": str(media / "land.jpg"), "kind": "image", "dur": 1.4, "caption": cap1,
             "focus": [0.6, 0.4]},
            {"path": str(media / "clip.mp4"), "kind": "video", "dur": 1.5, "start": 0.5,
             "caption": "Second shot"},
            {"path": str(media / "port.png"), "kind": "image", "dur": 1.2},
        ],
        "end_card": {"title": "Brand", "subtitle": "Tagline here", "dur": 1.6},
    }
    wd = tmp_path_factory.mktemp("sv_out")
    prog: list[float] = []
    res = sv.render(spec, wd, progress=prog.append)
    return res, spec, wd, prog


N_FRAMES = 42 + 45 + 36 + 48      # 1.4/1.5/1.2/1.6 秒 @30fps


# ---------------------------------------------------------------- ① 产物
def test_outputs_exist_in_workdir(rendered):
    res, _, wd, _ = rendered
    for key in ("mp4", "srt", "cover"):
        p = Path(res[key])
        assert p.is_file() and p.parent == Path(wd).resolve()
    for name in ("music.wav", "end_card.png", "timeline.json"):
        assert (Path(wd) / name).is_file()
    assert res["duration"] == pytest.approx(N_FRAMES / FPS)
    assert not [p for p in Path(wd).iterdir() if p.name.startswith(".render_")]   # 临时目录已清


def test_video_stream_props(rendered):
    res = rendered[0]
    info = _probe(res["mp4"], count=True)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (v["width"], v["height"]) == (180, 320)
    assert v["r_frame_rate"] == "30/1"
    assert v["codec_name"] == "h264" and v["pix_fmt"] == "yuv420p"
    assert v.get("color_space") == "bt709" and v.get("color_transfer") == "bt709"
    assert v.get("color_primaries") == "bt709"
    assert int(v["nb_read_frames"]) == N_FRAMES
    assert a["codec_name"] == "aac" and int(a["sample_rate"]) == 48000 and a["channels"] == 2
    assert float(info["format"]["duration"]) == pytest.approx(N_FRAMES / FPS, abs=0.06)


def test_cover_jpeg(rendered):
    with Image.open(rendered[0]["cover"]) as im:
        assert im.format == "JPEG" and im.size == (180, 320)


def test_progress_monotonic(rendered):
    prog = rendered[3]
    assert prog and prog[-1] == 1.0 and prog == sorted(prog)


# ---------------------------------------------------------------- ② 时间线
def test_timeline_shape(rendered):
    res = rendered[0]
    tl = res["timeline"]
    assert tl == json.loads((Path(rendered[2]) / "timeline.json").read_text(encoding="utf-8"))
    assert (tl["fps"], tl["width"], tl["height"], tl["aspect"]) == (30, 180, 320, "9:16")
    assert tl["duration_frames"] == N_FRAMES and tl["start_timecode"] == "00:00:00:00"
    assert tl["transition"] == {"type": "cross_dissolve", "frames": 12, "align": "center"}
    clips = tl["clips"]
    assert [c["kind"] for c in clips] == ["image", "video", "image", "end_card"]
    pos = 0
    for i, c in enumerate(clips):
        assert c["record_in_frame"] == pos
        assert c["source_out_frame"] - c["source_in_frame"] == c["record_out_frame"] - c["record_in_frame"]
        assert c["handle_head_frames"] == (0 if i == 0 else 6)
        assert c["handle_tail_frames"] == (0 if i == len(clips) - 1 else 6)
        assert Path(c["source"]).is_absolute() and Path(c["source"]).is_file()
        pos = c["record_out_frame"]
    assert pos == N_FRAMES
    assert clips[0]["transition_in"]["type"] == "fade_from_black"
    assert clips[-1]["transition_out"]["type"] == "fade_to_black"
    assert clips[1]["transition_in"] == {"type": "cross_dissolve", "frames": 12}
    # 视频入点 0.5 秒 = 15 帧；可见段从 head(6) 之后算
    assert clips[1]["source_in_frame"] == 15 + 6 and clips[1]["source_frames"] == 90
    m = clips[0]["motion"]
    assert m["type"] == "push_in" and m["zoom_to"] > m["zoom_from"] == 1.0
    assert all(0.0 <= v <= 1.0 for v in m["box_from"] + m["box_to"])
    assert tl["audio"]["kind"] == "soft_keys"
    assert tl["audio"]["onset_frames"] == [0, 42, 87, 123]
    assert tl["end_card"]["title"] == "Brand" and Path(tl["end_card"]["image"]).is_file()


def test_srt_matches_timeline(rendered):
    res = rendered[0]
    tl = res["timeline"]
    text = Path(res["srt"]).read_text(encoding="utf-8")
    blocks = [b for b in text.strip().split("\n\n") if b.strip()]
    assert len(blocks) == len(tl["captions"]) == 2
    for b, c in zip(blocks, tl["captions"], strict=True):
        lines = b.split("\n")
        assert lines[0] == str(c["index"])
        m = re.fullmatch(r"(\d\d):(\d\d):(\d\d),(\d{3}) --> (\d\d):(\d\d):(\d\d),(\d{3})", lines[1])
        assert m
        h1, m1, s1, ms1, h2, m2, s2, ms2 = map(int, m.groups())
        assert (h1 * 3600 + m1 * 60 + s1) * 1000 + ms1 == round(c["start_frame"] / FPS * 1000)
        assert (h2 * 3600 + m2 * 60 + s2) * 1000 + ms2 == round(c["end_frame"] / FPS * 1000)
        assert "\n".join(lines[2:]) == c["text"]
    # 自动排的字幕：第一条在淡入后出现，且都在本镜切点前结束（不跨溶解中点）
    c0, c1 = tl["captions"]
    assert c0["start_frame"] == round(0.35 * FPS) and c0["end_frame"] <= 42
    assert c1["start_frame"] >= 42 and c1["end_frame"] <= 87


# ---------------------------------------------------------------- ③ 字幕排版
def test_caption_layout_safe_area():
    ts = sv._TextSetter(sv._font_chain(), "en")
    long = ("This caption is deliberately long so that it has to wrap across several lines "
            "and still stay inside the safe area of a vertical video frame")
    warnings: list[str] = []
    for text in ("Short", long):
        img, x, y = sv._caption_image(text, ts, 1080, 1920, "9:16", warnings)
        assert x >= 0 and x + img.width <= 1080 and y >= 0
        bbox = img.getchannel("A").getbbox()
        assert bbox is not None
        assert y + bbox[3] <= 1920 * (1 - 0.18)                 # 底部平台 UI 区以上
        assert bbox[2] - bbox[0] <= 1080 * 0.74 + 1080 * 0.08     # 字幕宽受安全宽度约束（含底边距）
    img, x, y = sv._caption_image("Wide video caption", ts, 1920, 1080, "16:9", warnings)
    assert y + img.getchannel("A").getbbox()[3] <= 1080 * (1 - 0.08)


def test_wrap_kinsoku_and_words():
    def width(s: str) -> float:
        return float(len(s) * 10)

    lines = sv._wrap("这是一个很长的句子，用来测试中文断行规则是否正确。还有更多更多的文字内容在这里", 100, width)
    assert len(lines) > 1
    assert all(not line.startswith(("，", "。", "、", "！", "？")) for line in lines)
    words = "Hello wonderful world of video editing tools"
    lines = sv._wrap(words, 120, width)
    assert " ".join(lines) == words                       # 英文按词断，不拆词
    assert all(width(line) <= 120 for line in lines)
    lines = sv._wrap("Every detail handled with care · 每个细节都有人接住", 330, width)
    assert lines == ["Every detail handled with care", "每个细节都有人接住"]
    # 行长匀称：两行时不出现「一整行 + 孤字」
    lines = sv._wrap("一二三四五六七八九十一", 100, width)
    assert len(lines) == 2 and abs(len(lines[0]) - len(lines[1])) <= 1


def test_font_chain():
    chain = sv._font_chain()
    assert sv._CJK_FONTS[0] == "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf"  # 镜像里的中文字体
    assert chain.pick("A", False) is not None
    if chain.has_cjk():
        assert chain.pick("中", True) == chain.cjk_index
    ts = sv._TextSetter(chain, "zh")
    assert ts.width("Hello", 40) > 0
    # 全角逗号句号：字形画在字框正中的字体（镜像里的 Droid）往左挪，其余字不挪；只挪字形不改字宽
    if chain.has_cjk():
        f = chain.font(chain.cjk_index, 60)
        assert sv._TextSetter._punct_shift(f, "中", f.getlength("中")) == 0.0
        shift = sv._TextSetter._punct_shift(f, "，", f.getlength("，"))
        left, right = sv._ink_lr(f, "，")
        assert 0.0 <= shift and (left + right) / 2 - shift <= f.getlength("，") * 0.5


# ---------------------------------------------------------------- ④ 缓推平滑
def test_kenburns_smooth(media):
    seg = sv._Seg(index=0, kind="image", path=media / "land.jpg", dur=60, rec_in=0, rec_out=60,
                  focus=(0.7, 0.3))
    seg.src_w, seg.src_h = 480, 320
    src = sv._PhotoSource(seg, 180, 320)
    src.load()
    boxes = np.array([src.box(k) for k in range(seg.length)])
    iw, ih = src._im.size
    w = boxes[:, 2] - boxes[:, 0]
    assert (boxes[:, 0] >= -1e-6).all() and (boxes[:, 2] <= iw + 1e-6).all()
    assert (boxes[:, 1] >= -1e-6).all() and (boxes[:, 3] <= ih + 1e-6).all()
    assert (np.diff(w) < 0).all()                           # 推近：取景窗逐帧变小
    ratio = w[1:] / w[:-1]
    assert np.abs(np.diff(ratio)).max() < 2e-3              # 缩放速度连续变化、无跳变
    for col in range(4):
        assert np.abs(np.diff(boxes[:, col], 2)).max() < 0.05   # 位置二阶差分极小=不抖
    a, b = src.frame(0), src.frame(1)
    assert a.shape == (320, 180, 3) and 0 < np.abs(a.astype(int) - b.astype(int)).mean() < 8


# ---------------------------------------------------------------- ⑤ 配乐
def test_music_onsets_on_cuts(rendered):
    res = rendered[0]
    env = _env_ms(_audio_mono(res["mp4"]))
    for f in res["timeline"]["audio"]["onset_frames"][1:]:
        t = f / FPS
        o = _onset(env, t)
        assert o is not None and abs(o - t) <= 1 / FPS, (t, o)


def test_music_loudness(rendered):
    res = rendered[0]
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", res["mp4"], "-af", "ebur128",
                        "-f", "null", "-"], capture_output=True)
    integ = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", p.stderr.decode())[-1])
    assert abs(integ - sv.LOUDNESS_TARGET) <= 1.5
    assert abs(res["timeline"]["audio"]["loudness_lufs"] - sv.LOUDNESS_TARGET) <= 1.0


def test_synth_is_ours_and_aligned():
    y = sv._synth_soft_keys([0.0, 1.0, 2.0], 3.0)
    assert y.shape == (3 * sv.SR, 2) and np.abs(y).max() <= 10 ** (-3 / 20) + 1e-6
    env = _env_ms(y.mean(axis=1))
    for t in (1.0, 2.0):
        assert abs(_onset(env, t) - t) <= 0.005          # 合成层面起音误差 ≤ 5 毫秒


def test_user_music_and_16x9(media, tmp_path):
    spec = {"aspect": "16:9", "short_side": 180, "quality": "draft", "music": str(media / "song.wav"),
            "shots": [{"path": str(media / "land.jpg"), "kind": "image", "dur": 1.5}]}
    res = sv.render(spec, tmp_path)
    info = _probe(res["mp4"])
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (320, 180)
    assert any(s["codec_type"] == "audio" for s in info["streams"])
    tl = res["timeline"]
    assert tl["audio"]["kind"] == "file" and tl["audio"]["onset_frames"] == []
    assert tl["end_card"] is None and not (tmp_path / "end_card.png").exists()
    assert tl["clips"][0]["transition_out"]["type"] == "fade_to_black"


def test_music_none_square(media, tmp_path):
    spec = {"aspect": "1:1", "short_side": 120, "quality": "draft", "music": None,
            "shots": [{"path": str(media / "port.png"), "kind": "image", "dur": 1.2}]}
    res = sv.render(spec, tmp_path)
    v = next(s for s in _probe(res["mp4"])["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (120, 120)
    assert np.abs(_audio_mono(res["mp4"])).max() < 1e-3       # 静音轨
    assert res["timeline"]["audio"]["kind"] == "none"


def test_edge_inputs(tmp_path):
    """HLG（iPhone 默认 HDR）、带旋转元数据的竖拍、16 位灰度 PNG、CMYK JPEG 都能出片且方向/亮度对。"""
    _ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=50:duration=2", "-c:v", "libx264",
        "-pix_fmt", "yuv420p10le", "-color_trc", "arib-std-b67", "-color_primaries", "bt2020",
        "-colorspace", "bt2020nc", str(tmp_path / "hlg.mp4"))
    _ff("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=2", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", str(tmp_path / "plain.mp4"))
    _ff("-display_rotation", "90", "-i", str(tmp_path / "plain.mp4"), "-c", "copy", str(tmp_path / "rot.mov"))
    Image.new("I;16", (300, 200), 30000).save(tmp_path / "g16.png")
    Image.new("CMYK", (300, 200), (10, 80, 30, 5)).save(tmp_path / "cmyk.jpg")
    assert sv._probe_video(tmp_path / "rot.mov", "mov")["w"] == 240
    assert sv._open_image(tmp_path / "g16.png").getpixel((5, 5)) == (117, 117, 117)
    assert sv._open_image(tmp_path / "cmyk.jpg").mode == "RGB"
    spec = {"short_side": 120, "quality": "draft", "music": None,
            "shots": [{"path": str(tmp_path / "hlg.mp4"), "kind": "video", "dur": 1.0},
                      {"path": str(tmp_path / "rot.mov"), "kind": "video", "dur": 1.0},
                      {"path": str(tmp_path / "g16.png"), "kind": "image", "dur": 1.0}]}
    res = sv.render(spec, tmp_path / "out")
    dims = [(c["source_width"], c["source_height"]) for c in res["timeline"]["clips"]]
    assert dims == [(320, 240), (240, 320), (300, 200)]
    assert int(_probe(res["mp4"], count=True)["streams"][0]["nb_read_frames"]) == 90


# ---------------------------------------------------------------- ⑥ 安全
def test_spec_validation(media, tmp_path):
    good = {"path": str(media / "land.jpg"), "kind": "image", "dur": 1.5}
    bad_specs = [
        {"shots": []},
        {"shots": [{**good, "path": "land.jpg"}]},                       # 相对路径
        {"shots": [{**good, "path": str(media / "nope.jpg")}]},          # 不存在
        {"shots": [{**good, "kind": "audio"}]},
        {"shots": [good], "aspect": "5:1"},                             # 3 合法；比 4:1 还宽的不收
        {"shots": [good], "short_side": 181},
        {"shots": [good], "fps": 29.5},                                 # 29.97 合法；不在预设里的不收
        {"shots": [{"path": str(media / "fake.mp4"), "kind": "video", "dur": 2}]},   # 播放列表伪装
        {"shots": [{"path": str(media / "fake.mp4"), "kind": "image", "dur": 2}]},
        {"shots": [good], "music": "song.wav"},
        {"shots": [{**good, "focus": "center"}]},
    ]
    for spec in bad_specs:
        with pytest.raises(sv.SpecError):
            sv.render(spec, tmp_path)


def test_failure_keeps_previous_outputs(rendered):
    res, _, wd, _ = rendered
    before = Path(res["mp4"]).stat().st_mtime_ns
    with pytest.raises(sv.SpecError):
        sv.render({"shots": [{"path": "/definitely/not/here.jpg", "kind": "image"}]}, wd)
    assert Path(res["mp4"]).stat().st_mtime_ns == before
    assert not [p for p in Path(wd).iterdir() if p.name.startswith(".render_")]


def test_no_shell_no_browser_automation():
    for mod in ("short_video.py", "timeline_export.py"):
        src = (Path(sv.__file__).parent / mod).read_text(encoding="utf-8")
        assert "shell=True" not in src and "os.system" not in src and "os.popen" not in src
        low = src.lower()
        assert "playwright" not in low and "selenium" not in low and "puppeteer" not in low


def test_取景窗不越界_极端尺寸与小分辨率(tmp_path: Path) -> None:
    """真联调抓到：预缩后的图比取景窗小一两个像素 → 起点算成负数 → Pillow 报 box offset can't be negative。"""
    sizes = [(320, 480), (100, 900), (2000, 300), (161, 287)]
    for k, sz in enumerate(sizes):
        Image.new("RGB", sz, (80 + k * 30, 90, 120)).save(tmp_path / f"{k}.png")
    for ss, asp in ((120, "9:16"), (160, "16:9"), (160, "1:1")):
        spec = {"aspect": asp, "fps": 24, "short_side": ss, "quality": "draft", "music": None, "lang": "zh",
                "shots": [{"path": str(tmp_path / f"{k}.png"), "kind": "image", "dur": 1.0, "focus": [0.1, 0.9]}
                          for k in range(len(sizes))], "end_card": None}
        r = sv.render(spec, tmp_path / f"o{ss}{asp.replace(':', '')}")
        assert Path(r["mp4"]).is_file()
