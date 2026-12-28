"""专业视频 后半：素材代理文件（shared/media_proxy）。

锁住：
① 阈值：显示短边 ≥ 2160（4K 及以上）/ 视频码率 ≥ 100 Mbps / 只有渲染容器能解的编码 → 要代理；其余不要；
② 规格：H.264 8bit 4:2:0 MP4·短边 540~720（原片一半）·帧率与时间戳原样（逐帧对齐）·转正·每秒一个关键帧·不带元数据（GPS 等）；
③ 草稿预览用代理、终版 / 工程包回原片；代理不写库、不进内容指纹、不改预览指纹；
④ 磁盘不够不生成；成片 / 剪辑预览时让路（做一半当场停、删半截文件）；删素材时代理一起删、孤儿定时清；
⑤ 素材库：代理状态 + 播放地址（带鉴权）；取帧优先用代理。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import content_api, media_library_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_probe as mp
from poc_pharma.shared import media_proxy as mpx
from poc_pharma.shared import render_remote as rr
from poc_pharma.shared import video_encoders as venc
from poc_pharma.tests.unit import render_container_fixture as rcf
from poc_pharma.tests.unit import test_content_center_1018 as cc

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")
needs_rc = pytest.mark.skipif(not rcf.IMAGE, reason="设 LUCIA_TEST_RENDER_IMAGE 才跑真渲染容器")
mem = cc.mem
EMP = cc.EMP
SHA = "ab" * 32


@pytest.fixture(autouse=True)
def _iso(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    monkeypatch.delenv("LUCIA_RENDER_SOCK", raising=False)
    venc._MEM.clear()
    rr._INFO.update(at=0.0, path="", val=None)
    rr._CAPS.update(key="", val=None)
    mpx._FAILS.clear()
    yield
    venc._MEM.clear()
    mpx._FAILS.clear()


def _probe(w: int, h: int, *, br: int | None = None, fps: float = 30.0, dur: float = 4.0,
           color: dict[str, str] | None = None) -> dict[str, Any]:
    return {"v": mp.PROBE_VERSION, "ok": True, "kind": "video",
            "container": {"duration": dur, "bit_rate": br}, "video": {
                "codec": "hevc", "width": w, "height": h, "display_width": w, "display_height": h, "bit_rate": br,
                "fps": {"num": int(fps * 1000), "den": 1000, "value": fps, "label": f"{fps:g}"},
                "color": color or {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709", "range": "tv"}}}


def _item(probe: dict[str, Any] | None, **kw: Any) -> dict[str, Any]:
    it: dict[str, Any] = {"id": "m_00000000000a", "kind": "video", "name": "m_00000000000a.mp4", "sha256": SHA}
    if probe is not None:
        it["probe"] = probe
    it.update(kw)
    return it


# ═══ ① 阈值 ════════════════════════════════════════════════════════════
def test_阈值_4K以上_高码率_只有渲染容器能解() -> None:
    assert (mpx.MIN_SHORT, mpx.MIN_MBPS) == (2160, 100.0)
    assert mpx.needs_proxy(_item(_probe(3840, 2160, br=45_000_000))) == "resolution"
    assert mpx.needs_proxy(_item(_probe(2160, 3840))) == "resolution", "竖拍 4K 按短边"
    assert mpx.needs_proxy(_item(_probe(4096, 2160))) == "resolution"
    assert mpx.needs_proxy(_item(_probe(1920, 1080, br=150_000_000))) == "bitrate", "相机 4:2:2 / 帧内 / ProRes"
    assert mpx.needs_proxy(_item(_probe(1920, 1080, br=40_000_000))) == "", "手机 1080p 普通码率不要代理"
    assert mpx.needs_proxy(_item(_probe(2560, 1440, br=99_000_000))) == ""
    assert mpx.needs_proxy(_item(_probe(1920, 1080), engine="render")) == "engine"
    p = _probe(1920, 1080)
    p["video"]["bit_rate"] = None
    p["container"]["bit_rate"] = 220_000_000
    assert mpx.needs_proxy(_item(p)) == "bitrate", "流上没写码率的按容器码率"
    for bad in (_item(None), _item({**_probe(3840, 2160), "ok": False}), _item(_probe(3840, 2160), kind="image"),
                _item(_probe(3840, 2160), kind="transcode"), _item(_probe(3840, 2160), sha256="")):
        assert mpx.needs_proxy(bad) == ""


# ═══ ② 规格 ════════════════════════════════════════════════════════════
def test_代理短边_原片一半_夹在540到720() -> None:
    for (w, h), want in (((3840, 2160), 720), ((7680, 4320), 720), ((2160, 3840), 720), ((2560, 1440), 720),
                         ((1920, 1080), 540), ((1280, 720), 540), ((640, 360), 360)):
        assert mpx.proxy_short(_item(_probe(w, h))) == want, (w, h)


def test_代理命令_逐帧对齐_不带元数据_只读本地文件() -> None:
    m = _item(_probe(3840, 2160, fps=29.97, color={"primaries": "bt2020", "transfer": "arib-std-b67",
                                                    "matrix": "bt2020nc", "range": "tv"}))
    args = venc.codec_args("libx264", "h264", 8, "sdr", {"mode": "crf", "crf": 23, "max_mbps": 4.0, "buf_mbps": 8.0},
                           gop=30, draft=True, threads=2, preset="veryfast")
    cmd = mpx.proxy_cmd(Path("/c/7/1/m_00000000000a.mov"), Path("/c/7/1/.proxy_x.mp4"), m, "libx264", args, [],
                        nice=["nice", "-n", "10"])
    s = " ".join(cmd)
    assert cmd[:3] == ["nice", "-n", "10"] and cmd[3] == "ffmpeg"
    assert "-protocol_whitelist file -i file:/c/7/1/m_00000000000a.mov" in s
    assert "-fps_mode passthrough" in s and "-map_metadata -1" in s and "-map_chapters -1" in s
    assert "scale='if(gte(iw,ih),-2,720)':'if(gte(iw,ih),720,-2)'" in s and "format=yuv420p" in s
    assert "-crf 23" in s and "-maxrate 4000k" in s and "-bufsize 8000k" in s and "-g 30" in s and "-preset veryfast" in s
    assert "-color_primaries bt2020 -color_trc arib-std-b67 -colorspace bt2020nc -color_range tv" in s, "色彩标记原样"
    assert "-c:a aac -b:a 128k -ac 2" in s and "+faststart" in s and cmd[-1].endswith(".proxy_x.mp4")
    remote = mpx.proxy_cmd(Path("/c/a.mov"), Path("/c/b.mp4"), m, "libx264", args, [], nice=None)
    assert remote[0] == "ffmpeg", "渲染容器里不带 nice（代理只认 ffmpeg / ffprobe）"
    from poc_pharma.shared import render_agent as ra
    assert ra.validate(remote, ["/c"])[1:] == remote[1:], "作业代理放行"


# ═══ ② 真生成（本机）════════════════════════════════════════════════════
def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *args], check=True)


def _frames(path: Path, *extra: str) -> list[float]:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", *extra, "-show_entries", "frame=pts_time",
                        "-of", "json", str(path)], capture_output=True, check=True)
    return [round(float(f["pts_time"]), 6) for f in json.loads(r.stdout).get("frames") or []]


def _pts(path: Path) -> list[float]:
    return _frames(path)


def _keyframes(path: Path) -> list[float]:
    return _frames(path, "-skip_frame", "nokey")


async def _video_draft(src: Path, *, sha: str = SHA, extra: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    d = await cc._new(EMP, kind="video")
    name = f"m_00000000000a{src.suffix}"
    shutil.copy(src, cs.media_dir(7, d["id"]) / name)
    probe = await mp.probe_path(cs.media_dir(7, d["id"]) / name, label="A001.mov")
    m = {"id": "m_00000000000a", "kind": "video", "name": name, "rel_path": cs.rel_path(7, d["id"], name),
         "sha256": sha, "size": 1, "label": "A001.mov", "dur": 4.0, "probe": probe, **(extra or {})}
    d = await cs.update(7, d["id"], {}, media=[m])
    return d, m


@needs_ff
async def test_真生成_规格对_逐帧对齐_转正_没有元数据(mem: cc.MemBackend, tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    base, src = tmp_path / "base.mov", tmp_path / "A001.mov"
    _ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30000/1001:d=3", "-f", "lavfi", "-i", "sine=f=440:d=3",
        "-c:v", "libx264", "-pix_fmt", "yuv422p10le", "-profile:v", "high422", "-c:a", "pcm_s24le",
        "-metadata", "location=+31.2304+121.4737/", "-metadata", "creation_time=2026-10-01T08:00:00Z", str(base))
    _ff("-display_rotation:v:0", "90", "-i", str(base), "-c", "copy", str(src))     # 竖拍：带旋转矩阵（手机常见）
    monkeypatch.setattr(mpx, "MIN_SHORT", 700)
    d, m = await _video_draft(src)
    assert mpx.needs_proxy(m) == "resolution"
    assert mpx.state_of(7, d["id"], m)["state"] == "pending"
    t0 = time.monotonic()
    assert await mpx.make_proxy(7, d["id"], m) == "ok"
    dt = time.monotonic() - t0
    px = mpx.ready_path(7, d["id"], m)
    assert px is not None and px.name == f"proxy_{SHA[:16]}.mp4"
    assert not [f for f in px.parent.iterdir() if f.name.startswith(".proxy_")], "临时文件不留"
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(px)],
                                     capture_output=True, check=True).stdout)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (v["codec_name"], v["pix_fmt"], v["profile"]) == ("h264", "yuv420p", "High")
    assert (v["width"], v["height"]) == (540, 960), "竖拍转正后 720×1280 → 短边 540（原片一半夹在 540~720）"
    assert not any("rotation" in sd for sd in v.get("side_data_list") or []), "旋转已烧进画面"
    assert v["r_frame_rate"] == "30000/1001" and a["codec_name"] == "aac" and a["channels"] == 2
    tags = {**(info["format"].get("tags") or {}), **(v.get("tags") or {})}
    assert not {"location", "location-eng", "com.apple.quicktime.location.ISO6709", "creation_time"} & set(tags), tags
    assert _pts(px) == _pts(src), "每一帧的时间戳与原片相同（入点 / 时长换算不变）"
    ks = _keyframes(px)
    assert all(b - a <= 1.01 for a, b in zip(ks, ks[1:], strict=False)) and len(ks) >= 3, ("每秒一个关键帧", ks)
    assert mpx.state_of(7, d["id"], m)["state"] == "ready"
    assert await mpx.make_proxy(7, d["id"], m) == "exists"
    assert dt < 60


# ═══ ④ 磁盘 / 让路 ═════════════════════════════════════════════════════════
@needs_ff
async def test_磁盘不够不生成(mem: cc.MemBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "A001.mp4"
    _ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src))
    monkeypatch.setattr(mpx, "MIN_SHORT", 700)
    d, m = await _video_draft(src)
    from poc_pharma.shared import content_upload as cu
    monkeypatch.setattr(cu, "disk_status", lambda eid=None: {"available": 1000, "quota_left": None})
    assert await mpx.make_proxy(7, d["id"], m) == "no_space" and mpx.ready_path(7, d["id"], m) is None
    monkeypatch.setattr(cu, "disk_status", lambda eid=None: {"available": None, "quota_left": None})
    assert await mpx.make_proxy(7, d["id"], m) == "no_space", "判不了余量：宁可不做"
    monkeypatch.setattr(cu, "disk_status", lambda eid=None: {"available": 10**12, "quota_left": 10})
    assert await mpx.make_proxy(7, d["id"], m) == "no_space", "企业素材配额不够也不做"

    class _B:
        async def candidates(self, limit: int) -> list[dict[str, Any]]:
            return [{"eid": 7, "draft_id": int(d["id"]), "media": m}]

    monkeypatch.setattr(mpx, "_backend", _B())
    assert await mpx.run_once() == 0
    st = mpx.state_of(7, d["id"], m)
    assert st["state"] == "no_space" and st["label"] == mpx.STATE_LABELS["no_space"]
    assert list(cs.media_dir(7, d["id"]).glob("*proxy*")) == []


@needs_ff
async def test_成片时让路_当场停_删半截(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    out = tmp_path / "x.mp4"
    flag = {"busy": False}
    monkeypatch.setattr(mpx, "busy", lambda: flag["busy"])
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-re", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=30",
           "-c:v", "libx264", str(out)]
    task = asyncio.create_task(mpx._run_local(cmd, 120))
    await asyncio.sleep(1.5)
    flag["busy"] = True
    t0 = time.monotonic()
    assert await task == "yielded" and time.monotonic() - t0 < 5, "一秒内看一次：让路不拖"

    async def _yield(cmd: list[str], timeout: float) -> str:
        return "yielded"

    src = tmp_path / "A001.mp4"
    _ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src))
    monkeypatch.setattr(mpx, "MIN_SHORT", 700)
    monkeypatch.setattr(mpx, "_run_local", _yield)
    d = tmp_path / "content" / "7" / "1"
    d.mkdir(parents=True)
    monkeypatch.setenv("CONTENT_MEDIA_DIR", str(tmp_path / "content"))
    shutil.copy(src, d / "m_00000000000a.mp4")
    m = {"id": "m_00000000000a", "kind": "video", "name": "m_00000000000a.mp4", "rel_path": "7/1/m_00000000000a.mp4",
         "sha256": SHA, "probe": await mp.probe_path(d / "m_00000000000a.mp4")}
    from poc_pharma.shared import content_upload as cu
    monkeypatch.setattr(cu, "disk_status", lambda eid=None: {"available": 10**12, "quota_left": None})
    assert await mpx.make_proxy(7, 1, m) == "yielded"
    assert sorted(f.name for f in d.iterdir()) == ["m_00000000000a.mp4"], "让路：半截文件删掉、没有代理"


# ═══ ③ 预览用代理、终版回原片、指纹不变 ══════════════════════════════════════
async def _fake_draft(with_proxy: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    d = await cc._new(EMP, kind="video")
    did = int(d["id"])
    (cs.media_dir(7, did) / "m_00000000000a.mov").write_bytes(b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 64)
    m = {"id": "m_00000000000a", "kind": "video", "name": "m_00000000000a.mov", "sha256": SHA, "size": 1,
         "rel_path": cs.rel_path(7, did, "m_00000000000a.mov"), "label": "A001.mov", "dur": 4.0, "demuxer": "mov",
         "engine": "render", "probe": _probe(3840, 2160)}
    d = await cs.update(7, did, {}, media=[m])
    if with_proxy:
        (cs.media_dir(7, did) / mpx.name_for(SHA)).write_bytes(b"proxy")
    return d, m


async def test_预览用代理_终版回原片_指纹与预览指纹不变(mem: cc.MemBackend) -> None:
    d, m = await _fake_draft(with_proxy=False)
    h0, k0 = cs.content_hash(d), cj.render_key(d)
    r0, _s, _u = await cj._render_spec(d, proxies=True)
    assert r0["shots"][0]["path"].endswith("m_00000000000a.mov") and "proxied" not in r0, "还没有代理：预览也用原片"
    assert r0["shots"][0]["engine"] == "render"
    (cs.media_dir(7, d["id"]) / mpx.name_for(SHA)).write_bytes(b"proxy")
    d2 = await cs.get(7, d["id"])
    assert cs.content_hash(d2) == h0 and cj.render_key(d2) == k0, "代理不写库：内容指纹、预览指纹都不变"
    assert d2.get("updated_at") == d.get("updated_at")
    rp, _s2, _u2 = await cj._render_spec(d2, proxies=True)
    shot = rp["shots"][0]
    assert shot["path"].endswith(mpx.name_for(SHA)) and shot["demuxer"] == "mov" and "engine" not in shot
    assert rp["proxied"] == 1, "预览：用代理（H.264 本机也能解·不再要求渲染容器）"
    rf, _s3, used = await cj._render_spec(d2)
    assert rf["shots"][0]["path"].endswith("m_00000000000a.mov") and rf["shots"][0]["engine"] == "render"
    assert "proxied" not in rf and [p.name for p in used] == ["m_00000000000a.mov"], "终版 / 工程包：原片"


async def test_成片队列_预览走代理_终版走原片(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    d, _m = await _fake_draft(with_proxy=True)
    seen: list[dict[str, Any]] = []

    def _fake(rspec: dict[str, Any], workdir: Path, progress: Any, stop: Any = None) -> dict[str, Any]:
        seen.append(rspec)
        (workdir / "video.mp4").write_bytes(b"preview-bytes")
        return {"mp4": str(workdir / "video.mp4"), "duration": 4.0}

    monkeypatch.setattr(cj, "_call_render_all", _fake)
    await cj.queue_exact(await cs.get(7, d["id"]), "preview")
    claimed = await mem.claim_render(cj._claim_stamp())
    assert claimed is not None
    await cj._run_render(claimed)
    pv = (await cs.get(7, d["id"]))["video"]["preview"]
    assert seen[0]["shots"][0]["path"].endswith(mpx.name_for(SHA)) and pv["proxied"] == 1 and pv["mp4"]
    await cj.queue_exact(await cs.get(7, d["id"]), "final")
    claimed = await mem.claim_render(cj._claim_stamp())
    assert claimed is not None
    await cj._run_render(claimed)
    assert seen[1]["shots"][0]["path"].endswith("m_00000000000a.mov") and "proxied" not in seen[1]


# ═══ ④ 删素材 / 孤儿 ═════════════════════════════════════════════════════
async def test_删素材时代理一起删_同一文件还有别的条目就留(mem: cc.MemBackend) -> None:
    d = await cc._new(EMP, kind="video")
    did = int(d["id"])
    a, b = "aa" * 32, "bb" * 32
    items = []
    for mid, sha in (("m_00000000000a", a), ("m_00000000000b", b), ("m_00000000000c", a)):
        (cs.media_dir(7, did) / f"{mid}.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
        items.append({"id": mid, "kind": "video", "name": f"{mid}.mp4", "rel_path": cs.rel_path(7, did, f"{mid}.mp4"),
                      "sha256": sha, "size": 1})
        (cs.media_dir(7, did) / mpx.name_for(sha)).write_bytes(b"p")
    await cs.update(7, did, {}, media=items)
    await content_api.delete_media(did, "m_00000000000b", user=EMP)
    assert not (cs.media_dir(7, did) / mpx.name_for(b)).exists(), "素材删了：它的代理一起删"
    assert (cs.media_dir(7, did) / mpx.name_for(a)).exists()
    await content_api.delete_media(did, "m_00000000000a", user=EMP)
    assert (cs.media_dir(7, did) / mpx.name_for(a)).exists(), "同一文件的另一个素材条目还在：代理留着"
    await content_api.delete_media(did, "m_00000000000c", user=EMP)
    assert not (cs.media_dir(7, did) / mpx.name_for(a)).exists()


async def test_孤儿代理与半截文件定时清(mem: cc.MemBackend) -> None:
    d, _m = await _fake_draft(with_proxy=True)
    ddir = cs.media_dir(7, d["id"])
    orphan = ddir / mpx.name_for("cd" * 32)
    half = ddir / ".proxy_dead.mp4"
    for f in (orphan, half):
        f.write_bytes(b"x")
    old = time.time() - 7200
    import os
    for f in (orphan, half, ddir / mpx.name_for(SHA)):
        os.utime(f, (old, old))
    assert await mpx.sweep() == 2
    assert not orphan.exists() and not half.exists() and (ddir / mpx.name_for(SHA)).exists()


# ═══ ⑤ 素材库 ════════════════════════════════════════════════════════════
async def test_素材库_代理状态与播放地址_取帧优先用代理(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma.shared import media_library as ml
    d, m = await _fake_draft(with_proxy=False)
    ch = ml.Choices([])
    it = ml.item_view(d, m, ch)
    assert it["proxy"] == {"state": "pending", "label": mpx.STATE_LABELS["pending"], "reason": "engine", "url": None}
    with pytest.raises(HTTPException) as ei:
        await media_library_api.media_proxy_file(d["id"], "m_00000000000a", user=EMP)
    assert ei.value.status_code == 404
    (cs.media_dir(7, d["id"]) / mpx.name_for(SHA)).write_bytes(b"proxy")
    it2 = ml.item_view(d, m, ch)
    assert it2["proxy"]["state"] == "ready"
    assert it2["proxy"]["url"] == f"/api/content/drafts/{d['id']}/media/m_00000000000a/proxy"
    r = await media_library_api.media_proxy_file(d["id"], "m_00000000000a", user=EMP)
    assert r.media_type == "video/mp4" and str(r.path).endswith(mpx.name_for(SHA))
    with pytest.raises(HTTPException):
        await media_library_api.media_proxy_file(d["id"], "m_00000000000a", user=cc.EMP2)
    small = {**m, "sha256": "ee" * 32, "probe": _probe(1920, 1080, br=20_000_000), "engine": None}
    assert ml.item_view(d, small, ch)["proxy"] is None, "不需要代理的素材：素材库不显示代理这一项"
    seen: list[Path] = []

    async def _grab(path: Path, t: float, probe: dict[str, Any], side: int = 640) -> bytes:
        seen.append(path)
        return b"\xff\xd8jpeg"

    from poc_pharma.shared import media_understand as mu
    monkeypatch.setattr(mu, "grab_frame", _grab)
    await media_library_api.media_frame(d["id"], "m_00000000000a", t=1.0, user=EMP)
    assert seen[-1].name == mpx.name_for(SHA)


# ═══ 真渲染容器（opt-in·LUCIA_TEST_RENDER_IMAGE）══════════════════════════════
@needs_rc
@needs_ff
async def test_真容器_渲染容器在就交给它生成_不在就本机(mem: cc.MemBackend, tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    c = rcf.start()
    try:
        monkeypatch.setenv("LUCIA_RENDER_SOCK", str(c.sock))
        monkeypatch.setenv("CONTENT_MEDIA_DIR", str(c.content))
        monkeypatch.setattr(mpx, "MIN_SHORT", 700)
        src = tmp_path / "A001.mp4"
        _ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src))
        d, m = await _video_draft(src)
        plan = mpx._plan_engine(m)
        assert plan is not None and plan[0] == "remote" and plan[1] == "libx264"
        assert await mpx.make_proxy(7, d["id"], m) == "ok"
        px = mpx.ready_path(7, d["id"], m)
        assert px is not None and _pts(px) == _pts(src)
        m2 = {**m, "engine": "render"}
        assert mpx._plan_engine(m2) is not None
        c.stop()
        rr._INFO.update(at=0.0, path="", val=None)
        assert mpx._plan_engine(m2) is None, "只有渲染容器能解的素材：渲染容器不在就不生成（等它回来）"
        p3 = mpx._plan_engine(m)
        assert p3 is not None and p3[0] == "local"
    finally:
        c.stop()
