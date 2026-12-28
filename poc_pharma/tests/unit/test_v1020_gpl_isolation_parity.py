"""媒体解码搬进独立进程后，结果与原来在服务进程里直接用 pillow_heif / PyAV 逐个相同（GPL 隔离）。

对照方式：测试进程里直接用原插件 / 原实现算「旧」结果，再走新路径（解码在助手进程）算「新」结果，逐像素 / 逐字节比。
- HEIC：原插件类 pillow_heif.HeifImageFile vs 新插件类 media_worker.heif.HeifImageFile——尺寸 / 模式 / 帧数 / MIME /
  info（EXIF·XMP·ICC·方向复位·original_orientation）/ 每帧像素 / 回访 / draft 取内嵌缩略图 / 坏文件与截断文件的异常类别；
  再加上 media_reader 三个出口（open_image / to_jpeg / model_image）新旧同结果；
- 音频：faster_whisper.decode_audio（进程内 PyAV）vs client.decode_audio（助手进程）——float32 数组逐字节；
  asr._run_whisper 交给模型的波形与原来逐字节相同；
- 头像短视频：原 _video_frames_pyav 实现（测试里留一份原样拷贝）vs 新实现——每帧像素逐个相同、拒绝规则同样的人话；
- faster-whisper 在服务进程里加载后 av 不在 sys.modules；它若想自己解码文件会立刻报错（不悄悄加载 PyAV）。
"""
from __future__ import annotations

import io
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.media_worker import client, heif

pillow_heif = pytest.importorskip("pillow_heif")
from PIL import Image, ImageFile  # noqa: E402

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _pool():
    client.reset_for_tests()
    yield
    client.reset_for_tests()


def _photo(w: int, h: int, seed: int, mode: str = "RGB") -> Image.Image:
    import random
    r = random.Random(seed)
    im = Image.effect_noise((w, h), 50).convert("RGB")
    px = im.load()
    for _ in range(200):
        x, y = r.randrange(w), r.randrange(h)
        px[x, y] = (r.randrange(256), r.randrange(256), r.randrange(256))
    if mode == "RGBA":
        im.putalpha(Image.linear_gradient("L").resize((w, h)))
    elif mode == "L":
        im = im.convert("L")
    return im


def _exif(orient: int) -> bytes:
    e = Image.Exif()
    e[0x0112] = orient
    e[0x010F] = "LuciaTest"
    return e.tobytes()


@pytest.fixture(scope="module")
def heics() -> dict[str, bytes]:
    pillow_heif.register_heif_opener()
    out: dict[str, bytes] = {}

    def save(name: str, im: Image.Image, **kw: Any) -> None:
        b = io.BytesIO()
        im.save(b, format="HEIF", **kw)
        out[name] = b.getvalue()

    save("rgb", _photo(320, 200, 1), quality=85)
    save("rgba", _photo(200, 150, 2, "RGBA"), quality=80)
    save("gray", _photo(150, 100, 3, "L"), quality=80)
    save("orient6", _photo(300, 180, 4), exif=_exif(6), quality=85)
    xmp = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           b'<rdf:Description xmlns:tiff="http://ns.adobe.com/tiff/1.0/" tiff:Orientation="8"/></rdf:RDF></x:xmpmeta>')
    save("xmp8", _photo(240, 160, 5), xmp=xmp, quality=85)
    b = io.BytesIO()
    _photo(160, 120, 6).save(b, format="HEIF", save_all=True, primary_index=1, quality=80,
                             append_images=[_photo(320, 180, 7), _photo(100, 250, 8)])
    out["multi"] = b.getvalue()
    fr = [_photo(180, 120, 11), _photo(120, 90, 12)]
    for f in fr:
        f.info["exif"] = _exif(6)
    b = io.BytesIO()
    fr[0].save(b, format="HEIF", save_all=True, append_images=fr[1:], quality=80)
    out["multi_orient"] = b.getvalue()
    save("thumbs", _photo(1200, 900, 9), thumbnails=[96, 400], quality=80)
    hf = pillow_heif.HeifFile()
    import numpy as np
    a = (np.frombuffer(_photo(256, 160, 10).tobytes(), dtype=np.uint8).astype(np.uint16) * 257)
    hf.add_frombytes("RGB;16", (256, 160), a.tobytes())
    b = io.BytesIO()
    hf.save(b, quality=90)
    out["10bit"] = b.getvalue()
    return out


def _canon(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _canon(x) for k, x in v.items() if k != "depth_images"}
    if isinstance(v, (list, tuple)):
        return [_canon(x) for x in v]
    return v


def _snapshot(cls: Any, raw: bytes) -> dict[str, Any]:
    im = cls(io.BytesIO(raw))
    snap: dict[str, Any] = {"format": im.format, "mode": im.mode, "size": im.size, "n": im.n_frames,
                            "anim": im.is_animated, "mime": im.get_format_mimetype(), "tell": im.tell(),
                            "info": _canon(im.info), "depth": len(im.info.get("depth_images") or []),
                            "exif": dict(im.getexif()), "frames": []}
    p0 = im.tell()
    for i in range(im.n_frames):
        im.seek(i)
        snap["frames"].append((i, im.mode, im.size, _canon(im.info), im.tobytes()))
    im.seek(p0)
    snap["revisit"] = _canon(im.info)
    return snap


@pytest.mark.parametrize("name", ["rgb", "rgba", "gray", "orient6", "xmp8", "multi", "multi_orient", "thumbs", "10bit"])
def test_HEIC_新旧插件逐项相同(heics: dict[str, bytes], name: str) -> None:
    heif.register_heif_opener()
    old = _snapshot(pillow_heif.HeifImageFile, heics[name])
    new = _snapshot(heif.HeifImageFile, heics[name])
    assert new == old
    if name == "orient6":
        assert old["info"]["original_orientation"] == 6 and old["exif"][0x0112] == 1
        assert old["revisit"]["original_orientation"] == 6             # 单帧：seek 到当前帧不重新取 info
    if name == "multi_orient":
        assert old["info"]["original_orientation"] == 6
        assert old["revisit"]["original_orientation"] is None          # 原插件跳走再回来：同一个 info 再复位一次 → None
    if name == "multi":
        assert old["n"] == 3 and old["tell"] == 1


def test_HEIC_draft取内嵌缩略图新旧相同(heics: dict[str, bytes]) -> None:
    for size in ((96, 72), (300, 200), (2000, 2000)):
        o = pillow_heif.HeifImageFile(io.BytesIO(heics["thumbs"]))
        n = heif.HeifImageFile(io.BytesIO(heics["thumbs"]))
        assert n.draft(None, size) == o.draft(None, size)
        o.load()
        n.load()
        assert (n.mode, n.size, n.tobytes()) == (o.mode, o.size, o.tobytes())
    o = pillow_heif.HeifImageFile(io.BytesIO(heics["thumbs"]))
    n = heif.HeifImageFile(io.BytesIO(heics["thumbs"]))
    o.thumbnail((150, 150))
    n.thumbnail((150, 150))
    assert n.size == o.size and n.tobytes() == o.tobytes()


def test_HEIC_坏文件与截断文件_异常类别相同(heics: dict[str, bytes]) -> None:
    junk = heics["rgb"][:32] + b"\x00" * 500
    for cls in (pillow_heif.HeifImageFile, heif.HeifImageFile):
        with pytest.raises(SyntaxError):
            cls(io.BytesIO(junk))
    half = heics["rgb"][: len(heics["rgb"]) // 2]
    errs = []
    for cls in (pillow_heif.HeifImageFile, heif.HeifImageFile):
        try:
            im = cls(io.BytesIO(half))
            im.load()
            errs.append(("ok", im.tobytes()))
        except Exception as e:  # noqa: BLE001
            errs.append((type(e).__mro__[1].__name__ if type(e).__module__ != "builtins" else type(e).__name__, ""))
    assert errs[0] == errs[1]
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    try:
        res = []
        for cls in (pillow_heif.HeifImageFile, heif.HeifImageFile):
            try:
                im = cls(io.BytesIO(half))
                im.load()
                res.append(("ok", im.size, im.tobytes()))
            except Exception as e:  # noqa: BLE001
                res.append(("err", type(e).__name__, b""))
        assert res[0] == res[1]
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = False


@pytest.mark.parametrize("name", ["rgb", "orient6", "multi", "rgba"])
def test_media_reader三个出口新旧相同(heics: dict[str, bytes], name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import media_reader as mr
    raw = heics[name]

    def outs() -> tuple[Any, ...]:
        im = mr.open_image("IMG_0001.HEIC", raw)
        return (im.mode, im.size, im.tobytes(), mr.to_jpeg("IMG_0001.HEIC", raw, 160),
                mr.model_image("IMG_0001.HEIC", raw, max_bytes=5 << 20, max_dim=1568))

    monkeypatch.setattr(mr, "_register_heif", lambda: pillow_heif.register_heif_opener())
    old = outs()
    monkeypatch.undo()
    new = outs()
    assert new == old
    assert Image.registered_extensions()[".heic"] == "HEIF"


def test_HEIC_没装pillow_heif时与原来一样报ImportError(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "available", lambda lib: False)
    with pytest.raises(ImportError):
        heif.register_heif_opener()
    from poc_pharma.shared import avatar_media
    with pytest.raises(avatar_media.AvatarError, match="仅支持"):
        avatar_media.process(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64)


# ═══════════════ 音频（PyAV 解码 / 重采样）═══════════════
def _ff() -> str:
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("没有 ffmpeg 造测试音频")
    return ff


@pytest.fixture(scope="module")
def audios(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("没有 ffmpeg")
    d = tmp_path_factory.mktemp("aud")
    spec = {"wav16k": ["-ar", "16000", "-ac", "1"], "stereo44k.mp3": ["-ar", "44100", "-ac", "2", "-c:a", "libmp3lame"],
            "stereo48k.m4a": ["-ar", "48000", "-ac", "2", "-c:a", "aac"], "ulaw8k.wav": ["-ar", "8000", "-ac", "1",
                                                                                     "-c:a", "pcm_mulaw"]}
    out = {}
    for name, args in spec.items():
        fn = d / (name if "." in name else name + ".wav")
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=310:duration=3", "-f", "lavfi",
                        "-i", "anoisesrc=d=3:c=pink:a=0.1", "-filter_complex", "[0][1]amix=inputs=2", *args, str(fn)],
                       check=True)
        out[name] = str(fn)
    return out


def test_音频解码重采样新旧逐字节相同(audios: dict[str, str]) -> None:
    fw_audio = pytest.importorskip("faster_whisper.audio")
    for path in audios.values():
        old = fw_audio.decode_audio(path, sampling_rate=16000)
        new = client.decode_audio(path, sampling_rate=16000)
        assert new.dtype == old.dtype and new.tobytes() == old.tobytes()
        ol, orr = fw_audio.decode_audio(path, sampling_rate=16000, split_stereo=True)
        nl, nr = client.decode_audio(path, sampling_rate=16000, split_stereo=True)
        assert nl.tobytes() == ol.tobytes() and nr.tobytes() == orr.tobytes()


def test_转写交给模型的波形与原来逐字节相同(audios: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    fw_audio = pytest.importorskip("faster_whisper.audio")
    from poc_pharma.shared import asr
    seen: list[Any] = []

    class _Seg:
        text = "好"

    class _Fake:
        def transcribe(self, audio: Any, **kw: Any) -> tuple[list[Any], None]:
            seen.append(audio)
            return [_Seg()], None

    monkeypatch.setattr(asr, "_get_model", lambda: _Fake())
    assert asr._run_whisper(audios["wav16k"]) == "好"
    assert seen[0].tobytes() == fw_audio.decode_audio(audios["wav16k"]).tobytes()


def test_坏音频按原来的异常类别往上抛(tmp_path: Path) -> None:
    pytest.importorskip("av")
    from poc_pharma.shared import asr
    bad = tmp_path / "x.mp3"
    bad.write_bytes(b"\x00garbage" * 300)
    with pytest.raises(ValueError):            # 原来是 av.error.InvalidDataError（ValueError 的子类）
        asr._decode_16k(str(bad))


# ═══════════════ 头像短视频（PyAV 取帧）═══════════════
def _old_video_frames_pyav(data: bytes) -> tuple[list[Any], list[int]]:
    """改造前 avatar_media._video_frames_pyav 的原样拷贝（进程内 PyAV）——只用于对照。"""
    import av

    from poc_pharma.shared.avatar_media import (
        VIDEO_FPS,
        VIDEO_MAX_SEC,
        VIDEO_REJECT_SEC,
        AvatarError,
        _check_pixels,
    )
    frames: list[Any] = []
    with av.open(io.BytesIO(data)) as container:
        streams = [s for s in container.streams if s.type == "video"]
        if not streams:
            raise AvatarError("视频里没有画面，请换一段视频")
        st = streams[0]
        dur = None
        if st.duration is not None and st.time_base is not None:
            dur = float(st.duration * st.time_base)
        elif container.duration:
            dur = container.duration / 1_000_000
        if dur is not None and dur > VIDEO_REJECT_SEC:
            raise AvatarError("视频太长了，请上传 3 秒以内的短视频")
        rot = 0
        try:
            rot = int(str(st.metadata.get("rotate", "0")) or 0)
        except Exception:  # noqa: BLE001
            rot = 0
        next_t = 0.0
        for frame in container.decode(st):
            t = float(frame.time or 0.0)
            if t > VIDEO_MAX_SEC:
                break
            if t + 1e-6 < next_t:
                continue
            next_t += 1.0 / VIDEO_FPS
            _check_pixels((frame.width, frame.height))
            img = frame.to_image()
            r0 = getattr(frame, "rotation", None)
            angle = int(r0) if isinstance(r0, (int, float)) and r0 else rot
            if angle:
                img = img.rotate(-angle, expand=True)
            frames.append(img)
            if len(frames) >= int(VIDEO_MAX_SEC * VIDEO_FPS) + 1:
                break
    return frames, [int(1000 / VIDEO_FPS)] * len(frames)


@pytest.fixture(scope="module")
def videos(tmp_path_factory: pytest.TempPathFactory) -> dict[str, bytes]:
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("没有 ffmpeg")
    d = tmp_path_factory.mktemp("vid")
    cmds = {
        "5s.mp4": ["-f", "lavfi", "-i", "testsrc=size=320x180:rate=25", "-t", "5", "-pix_fmt", "yuv420p"],
        "2s30.mp4": ["-f", "lavfi", "-i", "testsrc2=size=240x160:rate=30", "-t", "2", "-pix_fmt", "yuv420p"],
        "long.mp4": ["-f", "lavfi", "-i", "testsrc=size=160x90:rate=10", "-t", "20", "-pix_fmt", "yuv420p"],
        "audio.mp4": ["-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "aac"],
    }
    out = {}
    for name, args in cmds.items():
        subprocess.run([ff, "-v", "error", "-y", *args, str(d / name)], check=True)
        out[name] = (d / name).read_bytes()
    try:
        subprocess.run([ff, "-v", "error", "-y", "-display_rotation", "90", "-i", str(d / "2s30.mp4"), "-c", "copy",
                        str(d / "rot.mp4")], check=True)
        out["rot.mp4"] = (d / "rot.mp4").read_bytes()
    except subprocess.CalledProcessError:
        pass
    return out


def test_头像短视频取帧新旧逐像素相同(videos: dict[str, bytes]) -> None:
    pytest.importorskip("av")
    from poc_pharma.shared import avatar_media
    for name in ("5s.mp4", "2s30.mp4", "rot.mp4"):
        if name not in videos:
            continue
        of, od = _old_video_frames_pyav(videos[name])
        nf, nd = avatar_media._video_frames_pyav(videos[name])
        assert od == nd and len(of) == len(nf) > 1, name
        for a, b in zip(of, nf, strict=True):
            assert (a.mode, a.size, a.tobytes()) == (b.mode, b.size, b.tobytes()), name
        assert avatar_media.process(videos[name]).frames == len(nf)


def test_头像短视频拒绝规则人话不变(videos: dict[str, bytes]) -> None:
    pytest.importorskip("av")
    from poc_pharma.shared import avatar_media
    for name, msg in (("long.mp4", "视频太长"), ("audio.mp4", "没有画面")):
        with pytest.raises(avatar_media.AvatarError, match=msg):
            _old_video_frames_pyav(videos[name])
        with pytest.raises(avatar_media.AvatarError, match=msg):
            avatar_media._video_frames_pyav(videos[name])


def test_助手拉不起来_头像视频退回ffmpeg取帧(videos: dict[str, bytes], monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("av")
    from poc_pharma.shared import avatar_media

    def boom(*_a: Any, **_k: Any) -> Any:
        raise client.WorkerUnavailableError("spawn_failed")
    monkeypatch.setattr(client, "video_frames", boom)
    frames, _ = avatar_media._video_frames_pyav(videos["2s30.mp4"])
    assert len(frames) > 1


# ═══════════════ faster-whisper：服务进程里加载但不带 PyAV ═══════════════
_FW_PROBE = r'''
import sys
sys.path.insert(0, sys.argv[1])
from poc_pharma.media_worker import fw_import
WM = fw_import.whisper_model_class()
vad = fw_import.load("faster_whisper.vad")
import faster_whisper.audio as fa
ok = ["av" not in sys.modules, type(fa.av).__name__ == "_NoAv", hasattr(vad, "get_speech_timestamps"), WM.__name__]
try:
    fa.decode_audio("/nonexistent.wav")
    ok.append("decoded?!")
except fw_import.PyAVIsolatedError:
    ok.append("isolated")
print("FW", ok)
'''


def test_faster_whisper加载后进程里没有av() -> None:
    pytest.importorskip("faster_whisper")
    p = subprocess.run([sys.executable, "-c", _FW_PROBE, str(REPO)], capture_output=True, text=True, timeout=180)
    assert "FW [True, True, True, 'WhisperModel', 'isolated']" in p.stdout, p.stdout + p.stderr
