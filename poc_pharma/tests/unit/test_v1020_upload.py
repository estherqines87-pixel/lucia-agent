"""专业视频全做·G1「素材进来」（「全做可以不？」）——行为锁。

覆盖：
① 上传闸判型（按文件头·扩展名只辅助）：MXF / MPEG-TS / AVCHD M2TS / MPEG-PS / AVI / MKV、索尼 XAVC·佳能 CAEP 主品牌、照片 RAW、
   视频 RAW 与私有格式（BRAW/R3D/N-RAW/CRM/ARRIRAW/CinemaDNG/全景原片）、各类音频；可执行/网页/脚本任何扩展名都不收。
② ffprobe 判「可用 / 需要转码」与按格式的具体做法（不许直接拒收说不支持）。
③ 分片断点续传协议：乱序 / 重传 / 断点接着传 / 缺片 / 整文件 sha256 不符 / 逐片校验 / 多一个字节都不要 / 超额 / 过期清理 / 越权 / 磁盘与配额。
④ 照片 RAW 冲 JPEG（原文件保留·删除连带）。
⑤ 服务器 / NAS 文件夹导入：防路径穿越与符号链接逃逸、只列素材、多租户不开放。
⑥ 前端 / 桌面端 / 编排静态锁 + node 对拍（增量 SHA-256、续传引擎）。
全部用合成的最小文件头样本（不下载样片·不建镜像）。
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import content_api, content_upload_api, dashboard_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import content_upload as cu
from poc_pharma.shared import media_sniff as ms
from poc_pharma.tests.unit import test_content_center_1018 as cc_t

ROOT = Path(__file__).resolve().parents[3]
FE = ROOT / "frontend"
mem = cc_t.mem
EMP, EMP2, BOSS, OTHER = cc_t.EMP, cc_t.EMP2, cc_t.BOSS, cc_t.OTHER


# ── 合成文件头 ────────────────────────────────────────────────────────────
def _ftyp(major: bytes, *compat: bytes) -> bytes:
    body = major + b"\x00\x00\x00\x00" + b"".join(compat)
    return struct.pack(">I", 8 + len(body)) + b"ftyp" + body


def _tiff(make: str | None = None, *, dng: bool = False, cdng: bool = False, extra: bytes = b"") -> bytes:
    """小端 TIFF：IFD0 带 Make / DNGVersion / CinemaDNG FrameRate（可选），后面可接任意数据（如内嵌预览 JPEG）。"""
    entries: list[tuple[int, int, int, bytes]] = []
    data_off = 8 + 2 + 12 * 4 + 4
    blob = b""
    if make is not None:
        mb = make.encode() + b"\x00"
        entries.append((0x010F, 2, len(mb), struct.pack("<I", data_off + len(blob))))
        blob += mb
    if dng:
        entries.append((0xC612, 1, 4, b"\x01\x04\x00\x00"))
    if cdng:
        entries.append((0xC764, 10, 1, struct.pack("<I", data_off + len(blob))))
        blob += struct.pack("<II", 24000, 1001)
    ifd = struct.pack("<H", len(entries)) + b"".join(struct.pack("<HHI", t, ty, c) + v for t, ty, c, v in entries)
    ifd += b"\x00" * (12 * (4 - len(entries))) + b"\x00\x00\x00\x00"
    return b"II*\x00" + struct.pack("<I", 8) + ifd + blob + extra


def _mxf(run_in: int = 0) -> bytes:
    return b"\x00" * run_in + bytes.fromhex("060e2b34020501010d01020101020400") + b"\x83\x00\x00\x58" + b"\x00" * 120


def _ts(stride: int, start: int) -> bytes:
    b = bytearray(stride * 6)
    for k in range(6):
        b[start + k * stride] = 0x47
    return bytes(b)


def _jpeg(w: int = 64, h: int = 48) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (120, 160, 200)).save(buf, format="JPEG")
    return buf.getvalue()


MP4 = _ftyp(b"isom", b"isom", b"mp42") + b"\x00\x00\x00\x08free" + bytes(range(256)) * 8
SAMPLES: list[tuple[bytes, str, str, str, str]] = [   # (头, 文件名, kind, ext, family)
    (_ftyp(b"XAVC", b"XAVC", b"mp42"), "C0047.MP4", "video", "mp4", "video"),
    (_ftyp(b"CAEP", b"CAEP", b"mp42"), "MVI_0001.MP4", "video", "mp4", "video"),
    (_ftyp(b"zzzz", b"isom", b"avc1"), "x.mp4", "video", "mp4", "video"),      # 认不得的主品牌看兼容品牌
    (_ftyp(b"qt  "), "A001.MOV", "video", "mov", "video"),
    (b"\x00\x00\x00\x08wide\x00\x00\x00\x08mdat", "old.mov", "video", "mov", "video"),
    (_mxf(), "C0001.MXF", "video", "mxf", "video"),
    (_mxf(run_in=64), "XFAVC.MXF", "video", "mxf", "video"),
    (_ts(188, 0), "rec.ts", "video", "ts", "video"),
    (_ts(192, 4), "00001.MTS", "video", "mts", "video"),
    (_ts(192, 4), "00001.m2ts", "video", "m2ts", "video"),
    (b"\x00\x00\x01\xba\x44\x00\x04\x00", "MOV001.MOD", "video", "mpg", "video"),
    (b"RIFF\x00\x00\x00\x00AVI LIST", "clip.avi", "video", "avi", "video"),
    (b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x88matroska", "a.mkv", "video", "mkv", "video"),
    (b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x84webm", "a.webm", "video", "webm", "video"),
    (bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c") + b"\x00" * 8, "a.wmv", "video", "wmv", "video"),
    (b"FLV\x01\x05\x00\x00\x00\x09", "a.flv", "video", "flv", "video"),
    # 照片 RAW
    (b"II*\x00\x10\x00\x00\x00CR\x02\x00\x00\x00\x00\x00", "IMG_1.CR2", "image", "cr2", "photo_raw"),
    (_ftyp(b"crx ", b"crx ", b"isom"), "IMG_2.CR3", "image", "cr3", "photo_raw"),
    (_tiff("NIKON CORPORATION"), "DSC_1.NEF", "image", "nef", "photo_raw"),
    (_tiff("SONY"), "DSC_2.ARW", "image", "arw", "photo_raw"),
    (_tiff("PENTAX"), "a.PEF", "image", "pef", "photo_raw"),
    (_tiff("Apple", dng=True), "IMG_3.DNG", "image", "dng", "photo_raw"),
    (_tiff(), "z.nrw", "image", "nrw", "photo_raw"),                             # 头里没 Make：扩展名分
    (b"IIRO\x08\x00\x00\x00", "P1.ORF", "image", "orf", "photo_raw"),
    (b"IIU\x00\x08\x00\x00\x00", "P1.RW2", "image", "rw2", "photo_raw"),
    (b"FUJIFILMCCD-RAW 0201FF383501", "X.RAF", "image", "raf", "photo_raw"),
    (b"FOVb\x00\x00\x00\x00", "S.X3F", "image", "x3f", "photo_raw"),
    (_tiff(), "scan.tif", "image", "tif", "raster"),
    (b"8BPS\x00\x01", "a.psd", "image", "psd", "raster"),
    (b"\x76\x2f\x31\x01\x02\x00\x00\x00", "a.exr", "image", "exr", "raster"),
    (b"SDPX\x00\x00\x20\x00", "a.dpx", "image", "dpx", "raster"),
    (b"\x00\x00\x00\x0cJXL \r\n\x87\n", "a.jxl", "image", "jxl", "raster"),
    (b"BM\x46\x00\x00\x00\x00\x00\x00\x00\x36\x00\x00\x00\x28\x00\x00\x00", "a.bmp", "image", "bmp", "raster"),
    # 视频 RAW / 私有格式
    (b"\x00\x00\x00\x14RED2\x00\x00\x00\x00", "A001.R3D", "video", "r3d", "video_raw"),
    (_ftyp(b"qt  "), "A001_C014.braw", "video", "braw", "video_raw"),
    (_ftyp(b"crx ", b"crx "), "A001.CRM", "video", "crm", "video_raw"),
    (b"ARRI\x12\x34\x56\x78", "A001.ari", "video", "ari", "video_raw"),
    (_tiff("Blackmagic", dng=True, cdng=True), "A001_000001.dng", "video", "dng", "video_raw"),
    (_ftyp(b"isom", b"isom"), "VID_1.insv", "video", "insv", "video_raw"),
    (_ftyp(b"isom", b"isom"), "CAM_1.OSV", "video", "osv", "video_raw"),
    (_ftyp(b"mp41", b"mp41"), "GS01.360", "video", "360", "video_raw"),
    (b"\x13\x37\x00\x01" + b"\x00\x9f" * 40, "DSC_0001.NEV", "video", "nev", "video_raw"),
    # 音频
    (b"RIFF\x00\x00\x00\x00WAVEfmt ", "a.wav", "audio", "wav", "audio"),
    (b"RF64\xff\xff\xff\xffWAVEds64", "long.wav", "audio", "wav", "audio"),
    (b"BW64\xff\xff\xff\xffWAVEds64", "atmos.wav", "audio", "wav", "audio"),
    (b"FORM\x00\x00\x00\x00AIFF", "a.aif", "audio", "aif", "audio"),
    (b"caff\x00\x01\x00\x00", "a.caf", "audio", "caf", "audio"),
    (b"\x0b\x77\x00\x00", "a.ac3", "audio", "ac3", "audio"),
    (b"\x7f\xfe\x80\x01\x00", "a.dts", "audio", "dts", "audio"),
    (b"#!AMR\n\x00\x00", "a.amr", "audio", "amr", "audio"),
    (bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c") + b"\x00" * 8, "a.wma", "audio", "wma", "audio"),
    (b"fLaC\x00\x00\x00\x22", "a.flac", "audio", "flac", "audio"),
    (b"ID3\x04\x00", "a.mp3", "audio", "mp3", "audio"),
    (_ftyp(b"M4A ", b"M4A "), "a.m4a", "audio", "m4a", "audio"),
]


# ═══ ① 判型 ═════════════════════════════════════════════════════════════
@pytest.mark.parametrize(("head", "name", "kind", "ext", "family"), SAMPLES)
def test_判型_相机容器主品牌RAW音频全收(head: bytes, name: str, kind: str, ext: str, family: str) -> None:
    det = ms.classify(head, name)
    assert det is not None, name
    assert (det["kind"], det["ext"], det["family"]) == (kind, ext, family), (name, det)
    assert ext in cj.MIME_BY_EXT, f"{ext} 收得下却不在 MIME_BY_EXT（读文件时会给错类型）"
    if family == "photo_raw":
        assert det["derive"], "照片 RAW 要冲 JPEG 给成片用"
    if family == "video_raw":
        assert det["transcode"] in ms.GUIDES, name


def test_判型_索尼佳能主品牌原来被拒_现在收() -> None:
    """调研报告〇 L2：XAVC / CAEP 主品牌原来不在白名单 → 索尼/佳能相机 MP4 传不上去。"""
    assert cj.detect_media(_ftyp(b"XAVC")) == ("video", "mp4")
    assert cj.detect_media(_ftyp(b"CAEP")) == ("video", "mp4")
    assert cj.detect_media(_mxf()) == ("video", "mxf")
    assert cj.detect_media(_ts(192, 4), "00000.MTS") == ("video", "mts")
    assert cj.detect_media(b"\x00\x00\x00\x20ftypcrx3") is None                 # 旧锁照旧：认不得的品牌没兼容品牌 → 不收


@pytest.mark.parametrize("name", ["a.braw", "a.nev", "a.crm", "a.r3d", "a.mp4", "a.MXF", "a.NEF", "a.png"])
@pytest.mark.parametrize("head", [b"MZ\x90\x00\x03\x00\x00\x00", b"\x7fELF\x02\x01\x01", b"<html><body>hi</body></html>",
                                  b"<svg xmlns='http://www.w3.org/2000/svg'>", b"#!/bin/sh\nrm -rf /", b"PK\x03\x04\x14\x00",
                                  b"%PDF-1.7\n%", b"hello world, this is plain text not media"])
def test_判型_可执行网页脚本文档_任何扩展名都不收(head: bytes, name: str) -> None:
    assert ms.classify(head, name) is None, (head[:8], name)


def test_判型_只凭扩展名收的私有格式标未核实() -> None:
    det = ms.classify(b"\x13\x37\x00\x01" + b"\x00\x9f" * 40, "DSC_0001.NEV")
    assert det and det["verified"] is False and det["transcode"] == "nraw"
    assert ms.classify(b"\x13\x37\x00\x01" + b"\x00\x9f" * 40, "DSC_0001.bin") is None   # 换个扩展名就不认了


def test_MIME表_私有格式只给下载类型_不出网页类型() -> None:
    for x in ("braw", "r3d", "nev", "crm", "ari", "insv", "osv", "360", "dng", "cr3", "nef", "arw", "psd", "exr", "dpx"):
        assert cj.MIME_BY_EXT[x] == "application/octet-stream", x
    for v in cj.MIME_BY_EXT.values():
        assert "html" not in v and "svg" not in v and "javascript" not in v


# ═══ ② 可用 / 需要转码 ═══════════════════════════════════════════════════
DEC = frozenset({"h264", "hevc", "prores", "dnxhd", "cfhd", "mpeg2video", "aac", "pcm_s24le", "pcm_f32le", "mjpeg"})


def _info(*streams: dict[str, Any], dur: float = 12.0) -> dict[str, Any]:
    return {"streams": list(streams), "format": {"duration": str(dur)}}


def _v(name: str, tag: str = "", **kw: Any) -> dict[str, Any]:
    return {"codec_type": "video", "codec_name": name, "codec_tag_string": tag, "width": 3840, "height": 2160, **kw}


@pytest.mark.parametrize(("det_ext", "info", "kind", "key"), [
    ("mov", _info(_v("none", "aprn")), "transcode", "prores_raw"),
    ("mov", _info(_v("prores_raw", "aprh")), "transcode", "prores_raw"),
    ("mp4", _info(_v("none", "apv1")), "transcode", "apv"),
    ("mp4", _info(_v("none", "craw")), "transcode", "crm"),
    ("mxf", _info(_v("none", "")), "transcode", "mxf_codec"),
    ("mp4", _info(_v("unknown", "zzzz")), "transcode", "video_codec"),
    ("mxf", _info(_v("h264", "", pix_fmt="yuv422p10le", bits_per_raw_sample="10")), "video", ""),
    ("mts", _info(_v("h264")), "video", ""),
    ("mov", _info(_v("prores", "apch"), {"codec_type": "audio", "codec_name": "pcm_s24le"}), "video", ""),
    ("mp4", _info({"codec_type": "audio", "codec_name": "aac"}), "audio", ""),
    ("mp4", _info(_v("mjpeg", disposition={"attached_pic": 1}), {"codec_type": "audio", "codec_name": "aac"}), "audio", ""),
    ("mp4", None, "transcode", "video_codec"),
    ("mxf", None, "transcode", "mxf_codec"),
    ("mp4", "missing", "video", ""),
    ("mp4", "timeout", "video", ""),
])
def test_ffprobe判可用与需要转码(det_ext: str, info: Any, kind: str, key: str) -> None:
    det = {"family": "video", "ext": det_ext, "transcode": ""}
    k, tkey, _s = cu.judge_av(det, info, DEC)
    assert (k, tkey) == (kind, key)


def test_ffprobe_有APV解码器就算可用_音频读不出来标转码() -> None:
    assert cu.judge_av({"family": "video", "ext": "mp4", "transcode": ""}, _info(_v("apv", "apv1")), DEC | {"apv"})[0] == "video"
    assert cu.judge_av({"family": "audio", "ext": "wav", "transcode": ""}, _info({"codec_type": "audio", "codec_name": "pcm_f32le"}),
                       DEC)[0] == "audio"
    assert cu.judge_av({"family": "audio", "ext": "dts", "transcode": ""}, _info({"codec_type": "audio", "codec_name": "dts"}),
                       DEC)[:2] == ("transcode", "audio")


def test_转码说明_按格式给具体做法_不说不支持() -> None:
    video_keys = ("prores_raw", "braw", "r3d", "nraw", "crm", "mxf_codec", "arriraw", "cinemadng", "apv", "video_codec")
    for k in video_keys:
        g = ms.GUIDES[k]
        assert "H.265" in g, k
        assert "暂时" in g or "要先" in g or "不能直接" in g, k
        assert "不支持" not in g, k
    for k in ("prores_raw", "braw", "r3d", "mxf_codec", "arriraw", "cinemadng"):
        assert "ProRes 422 HQ" in ms.GUIDES[k], k
    for k, sw in (("prores_raw", "Final Cut Pro"), ("braw", "DaVinci Resolve"), ("r3d", "REDCINE-X PRO"),
                  ("nraw", "MP4 回放文件"), ("crm", "Cinema RAW Development"), ("mxf_codec", "Sony RAW Viewer"),
                  ("insv", "Insta360 Studio"), ("osv", "DJI Studio"), ("gopro360", "GoPro Player"), ("braw", "代理")):
        assert sw in ms.GUIDES[k], (k, sw)
    assert ms.guide("没有这个")["key"] == "video_codec"
    for k in ("prores_raw", "braw", "r3d", "nraw", "crm", "arriraw", "cinemadng", "apv", "insv", "osv", "gopro360"):
        assert ms.LABELS[k], k


# ═══ ③ 分片断点续传协议 ══════════════════════════════════════════════════
CH = 16 * 1024


async def _probe_ok(path: Path) -> Any:
    ext = path.suffix.lower().lstrip(".")
    if ext in ("mp4", "mov", "mxf", "mts", "m2ts", "avi", "mkv"):
        return _info(_v("h264", pix_fmt="yuv422p10le"))
    if ext in ("wav", "m4a", "mp3"):
        return _info({"codec_type": "audio", "codec_name": "pcm_s24le"})
    return None


@pytest.fixture
def cli(mem: cc_t.MemBackend, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):  # noqa: ANN201
    monkeypatch.setattr(cu, "CHUNK_BYTES", CH)
    monkeypatch.setattr(cu, "probe_streams", _probe_ok)
    monkeypatch.setattr(cu, "decoders", lambda: DEC)
    monkeypatch.delenv("LUCIA_IMPORT_DIR", raising=False)
    who: dict[str, Any] = {"u": EMP}

    async def _user() -> dict[str, Any]:
        return who["u"]

    app = FastAPI()
    app.include_router(content_api.router)
    app.include_router(content_upload_api.router)
    app.dependency_overrides[dashboard_api.current_user] = _user
    with TestClient(app) as c:      # 进上下文：后台核对任务在同一个事件循环里跑完
        yield c, who


def _draft(c: TestClient) -> int:
    r = c.post("/api/content/drafts", json={"title": "大素材", "channels": ["douyin"]})
    assert r.status_code == 200, r.text
    return int(r.json()["id"])


def _body(n: int, head: bytes = MP4) -> bytes:
    return (head + bytes((i * 7 + 3) % 251 for i in range(n)))[:n]


def _put(c: TestClient, did: int, uid: str, i: int, data: bytes, sha: str | None = None) -> Any:
    hdr = {"content-type": "application/octet-stream"}
    if sha is not None:
        hdr["x-chunk-sha256"] = sha
    return c.post(f"/api/content/drafts/{did}/uploads/{uid}/chunks/{i}", content=data, headers=hdr)


def _wait(c: TestClient, did: int, uid: str, until: tuple[str, ...] = ("done", "failed"), secs: float = 8.0) -> dict[str, Any]:
    t0 = time.time()
    while True:
        r = c.get(f"/api/content/drafts/{did}/uploads/{uid}")
        assert r.status_code == 200, r.text
        j = r.json()
        if j["upload"]["state"] in until or time.time() - t0 > secs:
            return j
        time.sleep(0.05)


def test_分片_乱序重传断点续传_整文件校验后入库(cli: tuple) -> None:
    c, _who = cli
    did = _draft(c)
    data = _body(3 * CH + 2000)
    parts = [data[i:i + CH] for i in range(0, len(data), CH)]
    r = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "C0047_FX6.MXF.mp4", "size": len(data), "fp": "fp1"})
    assert r.status_code == 200, r.text
    up = r.json()
    assert re.fullmatch(r"u_[0-9a-f]{24}", up["id"]) and up["n_chunks"] == 4 and up["chunk_size"] == CH
    uid = up["id"]
    assert _put(c, did, uid, 2, parts[2]).status_code == 200                                 # 乱序
    assert _put(c, did, uid, 0, parts[0], hashlib.sha256(parts[0]).hexdigest()).status_code == 200
    assert _put(c, did, uid, 3, parts[3]).status_code == 200
    assert _put(c, did, uid, 0, parts[0]).status_code == 200                                 # 重传同一片：幂等
    # 断网后同一个文件再选一次：同一个指纹 → 认回原来那次，只缺第 1 片
    again = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "C0047_FX6.MXF.mp4", "size": len(data), "fp": "fp1"}).json()
    assert again["id"] == uid and again["received_ranges"] == [[0, 0], [2, 3]]
    r = c.post(f"/api/content/drafts/{did}/uploads/{uid}/complete", json={"sha256": hashlib.sha256(data).hexdigest()})
    assert r.status_code == 409 and r.json()["detail"] == "还有 1 片没传完"
    assert _put(c, did, uid, 1, parts[1]).status_code == 200
    r = c.post(f"/api/content/drafts/{did}/uploads/{uid}/complete", json={"sha256": hashlib.sha256(data).hexdigest()})
    assert r.status_code == 200 and r.json()["upload"]["state"] in ("processing", "done")
    j = _wait(c, did, uid)
    assert j["upload"]["state"] == "done", j
    m = next(x for x in j["draft"]["media"] if x["id"] == j["upload"]["media_id"])
    assert m["kind"] == "video" and m["fmt"] == "mp4" and m["source"] == "web" and m["size"] == len(data)
    assert re.fullmatch(r"m_[0-9a-f]{12}\.mp4", m["name"]) and m["sha256"] == hashlib.sha256(data).hexdigest()
    assert (cs.media_dir(7, did) / m["name"]).read_bytes() == data, "拼好的文件逐字节一致"
    sd = cs.content_root() / "_uploads" / "7" / uid
    assert not (sd / "data.part").exists() and not (sd / "chunks").exists(), "落位后临时片不留"
    assert c.get(m["url"]).content == data


def test_入库条目保留识别组依赖的键(cli: tuple, mem: cc_t.MemBackend) -> None:
    """G2 素材自动识别读 content_drafts.media 里每条的 id/kind/name/rel_path/sha256/label/added_at（协调方）。单请求上传 / 分
    片续传 / 服务器导入都走 finish_item，这里覆盖普通视频、MXF、需要转码的 BRAW、冲印过的照片 RAW。"""
    c, _ = cli
    did = _draft(c)
    for name, data in (("a.mp4", MP4 + b"\x00" * 64), ("C0001.MXF", _mxf() + b"\x00" * 64), ("A.braw", _ftyp(b"qt  ") + b"\x00" * 64),
                       ("DSC.NEF", _tiff("NIKON CORPORATION", extra=b"\x00" * 16 + _jpeg()))):
        assert c.post(f"/api/content/drafts/{did}/media", files={"file": (name, data, "")}).status_code == 200, name
    stored = mem.rows[did]["media"]
    assert [m["kind"] for m in stored] == ["video", "video", "transcode", "image"]
    for m in stored:
        for k in ("id", "kind", "name", "rel_path", "sha256", "label", "added_at"):
            assert m.get(k), (m.get("label"), k)
        assert m["rel_path"] == f"7/{did}/{m['name']}" and (cs.media_dir(7, did) / m["name"]).is_file()
        assert "probe" not in m, "probe 键归素材识别写（形状带版本/重试次数），上传这边不写同名键"


def test_分片_整文件校验不符_失败并删数据(cli: tuple) -> None:
    c, _ = cli
    did = _draft(c)
    data = _body(CH + 10)
    up = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "a.mp4", "size": len(data)}).json()
    for i in range(2):
        assert _put(c, did, up["id"], i, data[i * CH:(i + 1) * CH]).status_code == 200
    assert c.post(f"/api/content/drafts/{did}/uploads/{up['id']}/complete", json={"sha256": "0" * 64}).status_code == 200
    j = _wait(c, did, up["id"])
    assert j["upload"]["state"] == "failed" and j["upload"]["error"] == cu.MSG["sha_mismatch"]
    sd = cs.content_root() / "_uploads" / "7" / up["id"]
    assert not (sd / "data.part").exists()
    assert c.get(f"/api/content/drafts/{did}").json()["media"] == []
    assert list(cs.media_dir(7, did).iterdir()) == [], "没过校验：素材目录一个字节都不留"
    assert c.post(f"/api/content/drafts/{did}/uploads/{up['id']}/complete", json={"sha256": "z"}).status_code == 400


def test_分片_逐片校验与长度_多一个字节都不要(cli: tuple) -> None:
    c, _ = cli
    did = _draft(c)
    data = _body(2 * CH)
    uid = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "a.mp4", "size": len(data)}).json()["id"]
    r = _put(c, did, uid, 0, data[:CH], "f" * 64)
    assert r.status_code == 422 and r.json()["detail"] == cu.MSG["chunk_bad_sha"]
    r = _put(c, did, uid, 1, data[CH:] + b"x")
    assert r.status_code == 422 and r.json()["detail"] == cu.MSG["chunk_long"]
    r = _put(c, did, uid, 1, data[CH:-1])
    assert r.status_code == 422 and r.json()["detail"] == cu.MSG["chunk_short"]
    assert _put(c, did, uid, 2, b"x").status_code == 400                     # 片号越界
    view = c.get(f"/api/content/drafts/{did}/uploads/{uid}").json()["upload"]
    assert view["received_ranges"] == [], "校验/长度不对的片不算收到"


def test_分片_第一片不是素材或超过这类上限_当场失败(cli: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    c, _ = cli
    did = _draft(c)
    html = b"<html><body>" + b"x" * (CH - 12)
    uid = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "a.mp4", "size": CH * 2}).json()["id"]
    r = _put(c, did, uid, 0, html)
    assert r.status_code == 400 and r.json()["detail"] == cu.MSG["not_media"]
    assert _put(c, did, uid, 1, b"\x00" * CH).status_code == 409
    assert c.get(f"/api/content/drafts/{did}/uploads/{uid}").json()["upload"]["state"] == "failed"
    monkeypatch.setattr(cj, "MAX_IMAGE_BYTES", CH)
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * (CH - 8)
    uid2 = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "big.png", "size": CH * 3}).json()["id"]
    r = _put(c, did, uid2, 0, png)
    assert r.status_code == 400 and r.json()["detail"] == cu.MSG["too_big"]


def test_分片_别人的上传一律404_编号不合规也404(cli: tuple) -> None:
    c, who = cli
    did = _draft(c)
    uid = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "a.mp4", "size": 100}).json()["id"]
    who["u"] = EMP2
    assert c.get(f"/api/content/drafts/{did}/uploads/{uid}").status_code == 404          # 看不到别人的草稿
    who["u"] = BOSS                                                                        # 老板看得到草稿，也碰不了员工的上传
    for method, path, kw in (("get", f"/uploads/{uid}", {}), ("delete", f"/uploads/{uid}", {}),
                             ("post", f"/uploads/{uid}/complete", {"json": {"sha256": "0" * 64}}),
                             ("post", f"/uploads/{uid}/chunks/0", {"content": b"x"})):
        assert getattr(c, method)(f"/api/content/drafts/{did}{path}", **kw).status_code == 404, path
    assert c.get(f"/api/content/drafts/{did}/uploads").json()["items"] == []
    who["u"] = EMP
    for bad in ("u_..", "u_xyz", "..%2F..%2Fetc", "u_" + "0" * 23):
        assert c.get(f"/api/content/drafts/{did}/uploads/{bad}").status_code == 404, bad
    who["u"] = OTHER
    assert c.get(f"/api/content/drafts/{did}/uploads/{uid}").status_code == 404


def test_分片_放弃即删_列表只给本人(cli: tuple) -> None:
    c, _ = cli
    did = _draft(c)
    uid = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "a.mp4", "size": 3 * CH, "fp": "z"}).json()["id"]
    assert _put(c, did, uid, 0, _body(CH)).status_code == 200
    items = c.get(f"/api/content/drafts/{did}/uploads").json()["items"]
    assert [x["id"] for x in items] == [uid] and items[0]["received_bytes"] == CH and items[0]["expires_at"]
    assert c.delete(f"/api/content/drafts/{did}/uploads/{uid}").status_code == 200
    assert not (cs.content_root() / "_uploads" / "7" / uid).exists()
    assert c.get(f"/api/content/drafts/{did}/uploads").json()["items"] == []


def test_分片_磁盘与企业配额不够说人话(cli: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    c, _ = cli
    did = _draft(c)
    real = cu.disk_status
    monkeypatch.setattr(cu, "disk_status", lambda eid=None: {**real(eid), "available": 5 * 1024 ** 3})
    r = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "8k.braw", "size": 40 * 1024 ** 3})
    assert r.status_code == 507
    assert r.json()["detail"] == "服务器存储空间不够了：还能放约 5 GB，这个文件有 40 GB。请删掉不用的素材，或请管理员扩容"
    monkeypatch.setattr(cu, "disk_status", lambda eid=None: {**real(eid), "quota_left": 1024 ** 3})
    r = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "a.mp4", "size": 2 * 1024 ** 3})
    assert r.status_code == 507 and r.json()["detail"].startswith("本企业的素材空间不够了：还能放约 1 GB")
    monkeypatch.setattr(cu, "disk_status", real)
    assert c.post(f"/api/content/drafts/{did}/uploads", json={"name": "a.mp4", "size": 0}).status_code == 400
    assert c.post(f"/api/content/drafts/{did}/uploads",
                  json={"name": "a.mp4", "size": cu.max_file_bytes() + 1}).json()["detail"] == cu.MSG["too_big"]


def test_分片_进行中的上传计入预占与素材个数(cli: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    c, _ = cli
    did = _draft(c)
    before = cu.disk_status(7)["pending"]
    c.post(f"/api/content/drafts/{did}/uploads", json={"name": "a.mp4", "size": 10 * 1024 ** 2})
    assert cu.disk_status(7)["pending"] - before >= 10 * 1024 ** 2 - 4096, "两个人同时传大文件不能都以为空间够"
    monkeypatch.setattr(cs, "MAX_MEDIA", 2)
    c.post(f"/api/content/drafts/{did}/uploads", json={"name": "b.mp4", "size": 100})
    r = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "c.mp4", "size": 100})
    assert r.status_code == 400 and r.json()["detail"] == cu.MSG["too_many"]


async def test_过期与失败的分片定时清_新鲜的不动(mem: cc_t.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cu, "CHUNK_BYTES", CH)
    d = await cc_t._new()
    old = await cu.create(7, d, "acct:emp@x", name="old.mp4", size=3 * CH)
    fresh = await cu.create(7, d, "acct:emp@x", name="new.mp4", size=3 * CH)
    gone = await cu.create(7, d, "acct:emp@x", name="bad.mp4", size=3 * CH)
    root = cs.content_root() / "_uploads" / "7"
    sd, meta = cu.load(7, gone["id"])
    cu._fail(sd, meta, "x")
    now = time.time()
    t_old = now - cu.UPLOAD_TTL_S - 60
    for name in (old["id"],):
        m = json.loads((root / name / "meta.json").read_text())
        m["updated_at"] = t_old
        (root / name / "meta.json").write_text(json.dumps(m))
        for p in (root / name / "chunks", root / name / "data.part"):
            os.utime(p, (t_old, t_old))
    assert await cu.sweep_sessions(now) == 1
    assert not (root / old["id"]).exists(), "72 小时没动静的上传整个删"
    assert (root / fresh["id"]).exists()
    assert (root / gone["id"]).exists() and not (root / gone["id"] / "data.part").exists(), "失败的当场删数据、留记录给界面看"
    assert await cu.sweep_sessions(now + cu.DONE_KEEP_S + 120) >= 1
    assert not (root / gone["id"]).exists(), "失败记录过了保留期也删"
    # 内容中心原有的 6 小时残留清扫顺带清它们（不是只靠新代码自己记得调）
    m = json.loads((root / fresh["id"] / "meta.json").read_text())
    m["updated_at"] = t_old
    (root / fresh["id"] / "meta.json").write_text(json.dumps(m))
    for p in (root / fresh["id"] / "chunks", root / fresh["id"] / "data.part"):
        os.utime(p, (t_old, t_old))
    await cj.sweep_residue(now)
    assert not (root / fresh["id"]).exists()


async def test_重启后_处理中的上传自动接着做_落位中断的不留孤儿文件(mem: cc_t.MemBackend,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cu, "CHUNK_BYTES", CH)
    monkeypatch.setattr(cu, "probe_streams", _probe_ok)
    monkeypatch.setattr(cu, "decoders", lambda: DEC)
    d = await cc_t._new()
    me = cs.actor_key(EMP)
    data = _body(CH + 100)
    v = await cu.create(7, d, me, name="a.mp4", size=len(data))
    sd, meta = cu.load(7, v["id"])
    (sd / "data.part").write_bytes(data)
    meta.update(state="processing", client_sha=hashlib.sha256(data).hexdigest(), det=ms.classify(data, "a.mp4"))
    cu._write_meta(sd, meta)                       # 上一代进程收尾到一半就重启了：本进程没有在跑它的任务
    assert v["id"] not in cu._TASKS
    cu.list_for(7, d["id"], me)                    # 界面一来列表就接起来
    await asyncio.wait_for(asyncio.shield(cu._TASKS[v["id"]]), 5)
    assert cu.load(7, v["id"])[1]["state"] == "done"
    assert len((await cs.get(7, d["id"]))["media"]) == 1
    v2 = await cu.create(7, d, me, name="b.mp4", size=len(data))
    sd2, meta2 = cu.load(7, v2["id"])
    (sd2 / "data.part").unlink()
    orphan = cs.media_dir(7, d["id"]) / "m_0123456789ab.mp4"
    orphan.write_bytes(data)
    meta2.update(state="processing", det=ms.classify(data, "b.mp4"), placed=orphan.name)
    cu._write_meta(sd2, meta2)
    cu.kick_orphan(7, sd2, meta2)
    await asyncio.wait_for(asyncio.shield(cu._TASKS[v2["id"]]), 5)
    m2 = cu.load(7, v2["id"])[1]
    assert m2["state"] == "failed" and m2["error"] == cu.MSG["interrupted"]
    assert not orphan.exists(), "已挪进素材目录却没登记进草稿的文件要清掉"


def test_临时片在持久卷素材目录下_不在72小时清理的输出目录(cli: tuple) -> None:
    c, _ = cli
    did = _draft(c)
    uid = c.post(f"/api/content/drafts/{did}/uploads", json={"name": "a.mp4", "size": 100}).json()["id"]
    sd = cs.content_root() / "_uploads" / "7" / uid
    assert (sd / "data.part").exists() and (sd / "meta.json").exists()
    src = (ROOT / "poc_pharma/shared/content_upload.py").read_text(encoding="utf-8")
    assert 'return cs.content_root() / "_uploads"' in src and "output_files" not in src and "writable_output_dir" not in src
    assert "os.replace(data, dest)" in src, "拼好原子改名落位（同一个卷·不再拷一遍）"


def test_每片不超过90MB_环境变量调大也封顶() -> None:
    assert cu.CHUNK_HARD_MAX == 90 * 1024 * 1024 and cu.CHUNK_BYTES <= cu.CHUNK_HARD_MAX
    code = "from poc_pharma.shared import content_upload as cu; print(cu.CHUNK_BYTES)"
    for env, want in (("500", 90), ("1", 5), ("32", 32)):
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=str(ROOT),
                             env={**os.environ, "CONTENT_CHUNK_MB": env, "CONTENT_MEDIA_DIR": "/tmp"}).stdout.strip()
        assert int(out.splitlines()[-1]) == want * 1024 * 1024, (env, out)


async def test_分片路由登记了请求体上限_比一片略大(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.main as m

    class _Req:
        method = "POST"
        headers = {"content-length": str(90 * 1024 * 1024)}
        url = type("U", (), {"path": "/api/content/drafts/12/uploads/u_" + "a" * 24 + "/chunks/7"})()

    async def _next(_req: Any) -> str:
        return "passed"

    assert await m._limit_body_size(_Req(), _next) == "passed"
    _Req.headers = {"content-length": str(92 * 1024 * 1024)}
    assert (await m._limit_body_size(_Req(), _next)).status_code == 413
    for p in ("/api/content/drafts/12/uploads/u_x/chunks/7", "/api/content/drafts/12/uploads/u_" + "a" * 24 + "/chunks/7/x"):
        _Req.url = type("U", (), {"path": p})()
        _Req.headers = {"content-length": "5000000"}
        assert (await m._limit_body_size(_Req(), _next)).status_code == 413, p
    src = (ROOT / "poc_pharma/main.py").read_text(encoding="utf-8")
    assert 'os.getenv("CONTENT_SINGLE_UPLOAD_MB", "300")' in src, "单请求上传不再跟视频单文件上限（512GB）走"
    assert "app.router.routes.extend(content_upload_router.routes)" in src


def test_上限按类型与磁盘_不再写死300MB(cli: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    c, _ = cli
    monkeypatch.setattr(cu, "CHUNK_BYTES", 32 * 1024 * 1024)
    lim = c.get("/api/content/meta").json()["limits"]
    assert lim["file_mb"]["video"] >= 512 * 1024 and lim["file_mb"]["raw_photo"] >= 1024 and lim["file_mb"]["audio"] >= 4096
    assert lim["chunk_mb"] == 32, "有 chunk_mb = 前端知道后端支持分片续传"
    assert lim["video_mb"] == cj.MAX_SINGLE_BYTES // (1024 * 1024), "旧版页面仍按单请求上限拦"
    assert lim["free_mb"] is not None and lim["quota_left_mb"] is None
    assert c.get("/api/content/meta").json()["import"] == {"enabled": False}


# ═══ ④ 照片 RAW 冲 JPEG / 单请求上传新格式 ════════════════════════════════
def test_照片RAW_冲成JPEG给成片_原文件保留可下载_删除连带(cli: tuple) -> None:
    c, _ = cli
    did = _draft(c)
    nef = _tiff("NIKON CORPORATION", extra=b"\x00" * 64 + _jpeg(320, 200) + b"\x00" * 32)
    r = c.post(f"/api/content/drafts/{did}/media", files={"file": ("DSC_0412.NEF", nef, "application/octet-stream")})
    assert r.status_code == 200, r.text
    m = r.json()["media"]
    assert m["kind"] == "image" and re.fullmatch(r"m_[0-9a-f]{12}\.jpg", m["name"]) and m["mime"] == "image/jpeg"
    assert m["fmt"] == "nef" and m["fmt_label"] == "Nikon NEF" and (m["w"], m["h"]) == (320, 200)
    stem = m["name"][:-4]
    assert m["original"]["url"].endswith(f"/files/{stem}.nef") and m["original"]["size"] == len(nef)
    got = c.get(m["original"]["url"])
    assert got.status_code == 200 and got.content == nef and got.headers["content-type"] == "application/octet-stream"
    ddir = cs.media_dir(7, did)
    assert {p.name for p in ddir.iterdir()} == {f"{stem}.nef", f"{stem}.jpg"}
    assert c.delete(f"/api/content/drafts/{did}/media/{m['id']}").status_code == 200
    assert list(ddir.iterdir()) == [], "删素材：原文件和冲印的 JPEG 一起删"


def test_照片RAW_冲不出来_收下标需要转码(cli: tuple) -> None:
    c, _ = cli
    did = _draft(c)
    r = c.post(f"/api/content/drafts/{did}/media", files={"file": ("X.ARW", _tiff("SONY") + b"\x00" * 200, "image/x-sony-arw")})
    assert r.status_code == 200, r.text
    m = r.json()["media"]
    assert m["kind"] == "transcode" and m["transcode"]["key"] == "photo_raw" and m["transcode"]["guide"] == ms.GUIDES["photo_raw"]
    assert m["name"].endswith(".arw")


def test_16位TIFF也冲印成JPEG(cli: tuple) -> None:
    from PIL import Image
    c, _ = cli
    did = _draft(c)
    buf = io.BytesIO()
    Image.new("I;16", (80, 60), 30000).save(buf, format="TIFF")
    m = c.post(f"/api/content/drafts/{did}/media", files={"file": ("scan.tif", buf.getvalue(), "image/tiff")}).json()["media"]
    assert m["kind"] == "image" and m["name"].endswith(".jpg") and m["original"]["fmt"] == "tif" and (m["w"], m["h"]) == (80, 60)


def test_单请求上传_MXF可用_BRAW需要转码_界面拿得到做法(cli: tuple) -> None:
    c, _ = cli
    did = _draft(c)
    m = c.post(f"/api/content/drafts/{did}/media", files={"file": ("C0001.MXF", _mxf() + b"\x00" * 300, "application/mxf")}).json()["media"]
    assert m["kind"] == "video" and m["fmt"] == "mxf" and m["fmt_label"] == "MXF"
    raw = c.post(f"/api/content/drafts/{did}/media", files={"file": ("A001.braw", _ftyp(b"qt  ") + b"\x00" * 300, "")}).json()
    t = raw["media"]
    assert t["kind"] == "transcode" and t["transcode"] == ms.guide("braw") and t["fmt_label"] == "Blackmagic RAW"
    assert t["url"].endswith(".braw")
    d = c.get(f"/api/content/drafts/{did}").json()
    assert {x["kind"] for x in d["media"]} == {"video", "transcode"}
    # 需要转码的素材不进成片（成片只取 image/video）
    rows = [m for m in d["media"] if m["kind"] in ("image", "video")]
    assert [m["fmt"] for m in rows] == ["mxf"], "需要转码的素材不进成片（成片只取 image/video）"


def test_单请求上传_超过单请求上限提示刷新页面分片传(cli: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    c, _ = cli
    did = _draft(c)
    monkeypatch.setattr(cj, "MAX_SINGLE_BYTES", 500)
    r = c.post(f"/api/content/drafts/{did}/media", files={"file": ("a.mp4", _body(2000), "video/mp4")})
    assert r.status_code == 400 and r.json()["detail"] == cu.MSG["single_too_big"]
    assert list(cs.media_dir(7, did).iterdir()) == []


# ═══ ⑤ 服务器 / NAS 文件夹导入 ═════════════════════════════════════════
@pytest.fixture
def nas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "nas"
    (root / "day1").mkdir(parents=True)
    (root / "a.mp4").write_bytes(_body(CH * 2 + 5))
    (root / "day1" / "C0001.MXF").write_bytes(_mxf() + b"\x00" * 500)
    (root / ".hidden.mp4").write_bytes(MP4)
    (root / "notes.txt").write_text("not media")
    outside = tmp_path / "secret.mp4"
    outside.write_bytes(MP4)
    (root / "link_out.mp4").symlink_to(outside)
    (root / "link_in.mp4").symlink_to(root / "a.mp4")
    (root / "dir_out").symlink_to(tmp_path)
    monkeypatch.setenv("LUCIA_IMPORT_DIR", "/mnt/nas/footage")
    monkeypatch.setattr(cu, "IMPORT_MOUNT", str(root))
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    return root


def test_导入_只列目录里的素材_不跟出目录的链接(nas: Path, mem: cc_t.MemBackend) -> None:
    b = cu.browse("")
    assert b["enabled"] and b["path"] == "" and b["parent"] is None
    assert [d["name"] for d in b["dirs"]] == ["day1"]
    names = {f["name"] for f in b["files"]}
    assert names == {"a.mp4", "link_in.mp4"}, names                       # 隐藏文件/非素材/指到目录外的链接都不列
    assert b["hidden"] == 1
    sub = cu.browse("day1")
    assert sub["path"] == "day1" and sub["parent"] == "" and sub["files"][0]["fmt_label"] == "MXF"
    for bad in ("../secret.mp4", "/etc/passwd", "link_out.mp4", "dir_out", "dir_out/secret.mp4", "day1/../../secret.mp4",
                "C:/Windows", "a.mp4\x00.txt"):
        with pytest.raises(cs.ContentError):
            cu._inside(bad)
    assert cu._inside("day1/../a.mp4") == (nas / "a.mp4").resolve()


def test_导入_多租户与没配置时不开放(nas: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert cu.import_root() is not None
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    assert cu.import_root() is None and cu.browse("")["enabled"] is False
    monkeypatch.delenv("FF_MULTI_TENANT")
    monkeypatch.setenv("LUCIA_IMPORT_DIR", "")
    assert cu.import_root() is None
    with pytest.raises(cu.UploadStateError):
        cu._inside("a.mp4")


def test_导入_只给老板和经理_员工403且入口不显示(cli: tuple, nas: Path) -> None:
    """公司文件服务器上是全公司的素材 → 浏览与导入只给老板、经理（员工 403 人话·meta 里不显示入口）。"""
    c, who = cli
    did = _draft(c)                                       # 员工自己的草稿（能看能改）
    assert c.get("/api/content/meta").json()["import"] == {"enabled": False}
    for r in (c.get("/api/content/import/browse", params={"path": ""}),
              c.post(f"/api/content/drafts/{did}/import", json={"paths": ["a.mp4"]}),
              c.post("/api/content/drafts/999999/import", json={"paths": ["a.mp4"]})):   # 先判身份：不暴露草稿在不在
        assert r.status_code == 403 and r.json()["detail"] == content_upload_api.IMPORT_FORBIDDEN, r.text
    assert c.get(f"/api/content/drafts/{did}/uploads").json()["items"] == []          # 一个都没开始拷
    for u in (BOSS, cc_t.MGR):
        who["u"] = u
        assert c.get("/api/content/meta").json()["import"] == {"enabled": True}
        assert c.get("/api/content/import/browse", params={"path": ""}).json()["enabled"] is True
    who["u"] = {**BOSS, "role": "vendor"}
    assert c.get("/api/content/import/browse").status_code == 403


def test_导入_端点拷进素材库后入库_越界的逐个报错(cli: tuple, nas: Path) -> None:
    c, who = cli
    who["u"] = BOSS                                       # 服务器文件夹导入只给老板、经理
    assert c.get("/api/content/meta").json()["import"] == {"enabled": True}
    assert c.get("/api/content/import/browse", params={"path": "day1"}).json()["files"][0]["name"] == "C0001.MXF"
    assert c.get("/api/content/import/browse", params={"path": "../"}).status_code == 400
    did = _draft(c)
    r = c.post(f"/api/content/drafts/{did}/import", json={"paths": ["a.mp4", "../secret.mp4", "link_out.mp4", "notes.txt",
                                                                     "day1/C0001.MXF"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert len(out["sessions"]) == 2 and {e["path"] for e in out["errors"]} == {"secret.mp4", "link_out.mp4", "notes.txt"}
    for s in out["sessions"]:
        assert s["source"] == "import"
        j = _wait(c, did, s["id"])
        assert j["upload"]["state"] == "done", j
    d = c.get(f"/api/content/drafts/{did}").json()
    assert sorted(m["fmt"] for m in d["media"]) == ["mp4", "mxf"] and all(m["source"] == "import" for m in d["media"])
    a = next(m for m in d["media"] if m["fmt"] == "mp4")
    assert c.get(a["url"]).content == (nas / "a.mp4").read_bytes()
    assert (nas / "a.mp4").exists(), "导入只拷贝，绝不动服务器文件夹里的原文件"
    assert c.post(f"/api/content/drafts/{did}/import", json={"paths": []}).status_code == 400


# ═══ ⑥ 前端 / 桌面端 静态锁 ═══════════════════════════════════════════
def _read(rel: str) -> str:
    return (FE / rel).read_text(encoding="utf-8")


def _seg(s: str, a: str, b: str) -> str:
    return s[s.index(a):s.index(b, s.index(a))]


def test_前端_分片引擎纯逻辑_只依赖SHA256_不重试磁盘满与过期() -> None:
    up = _read("src/chunkUpload.ts")
    imports = re.findall(r'^import .*$', up, re.M)
    assert imports == ['import { Sha256 } from "./sha256";'], imports
    rt = re.search(r"export const UP_RETRY_STATUS = \(st: number\): boolean => (.+);", up).group(1)
    assert "507" in rt and "422" in rt and "404" not in rt and "409" not in rt
    api = _read("src/api.ts")
    seg = _seg(api, "export function contentUploadChunk(", "async function _chunkSha(")
    assert '/uploads/${encodeURIComponent(id)}/chunks/${index}' in seg
    assert 'xhr.setRequestHeader("Content-Type", "application/octet-stream")' in seg and '"X-Chunk-Sha256"' in seg
    assert 'xhr.setRequestHeader("X-Session-Token", _token)' in seg
    assert "importBrowse" in api and "/api/content/import/browse" in api


def test_界面与后端新文字都有英文和马来语() -> None:
    en, ms_ = cc_t._ui_keys("i18n_en.ts"), cc_t._ui_keys("i18n_ms.ts")
    labels = [*cu.MSG.values(), cu.TPL_DISK, cu.TPL_QUOTA, cu.TPL_MISSING, *ms.GUIDES.values()]
    card = _seg(_read("src/ContentCenter.tsx"), "// ── 素材：拖放/点选上传", "// ── 成片：画幅")
    for m in re.finditer(r'\bt[f]?\("((?:[^"\\]|\\.)*)"', card):
        k = json.loads(f'"{m.group(1)}"')
        if cc_t._cjk(k):
            labels.append(k)
    labels += cc_t._raised_messages(ROOT / "poc_pharma/shared/content_upload.py")
    labels += cc_t._raised_messages(ROOT / "poc_pharma/content_upload_api.py")
    miss = sorted({s for s in labels if s not in en or s not in ms_})
    assert not miss, "缺译：\n" + "\n".join(miss)
    en_src = _read("src/i18n_en.ts")
    for k in (cu.TPL_DISK, cu.TPL_QUOTA, cu.TPL_MISSING, "「{x}」太大了：{y}最大 {z}", "已传 {x} · 选同一个文件即可接着传"):
        for src in (en_src, _read("src/i18n_ms.ts")):       # 句型：占位符在译文里一个不少
            line = next(ln for ln in src.splitlines() if ln.strip().startswith(json.dumps(k, ensure_ascii=False) + ":"))
            val = json.loads(line.split(": ", 1)[1].rstrip().rstrip(","))
            assert sorted(re.findall(r"\{\w+\}", val)) == sorted(re.findall(r"\{\w+\}", k)), (k, val)
    assert '"服务器存储空间不够了：还能放约 {a}，这个文件有 {b}。' in en_src and "about {a} left, this file is {b}" in en_src


# ═══ node 对拍：增量 SHA-256 与续传引擎 ═══════════════════════════════════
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


@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_node_增量SHA256与hashlib逐位一致_续传引擎乱序断点重试(tmp_path: Path) -> None:
    sha = _read("src/sha256.ts")
    eng = re.sub(r'^import .*$', "", _read("src/chunkUpload.ts"), flags=re.M)
    mod = tmp_path / "up.ts"
    mod.write_text(sha + "\n" + eng + "\n", encoding="utf-8")
    vec = [bytes((i * 31 + 7) & 255 for i in range(n)) for n in (0, 1, 55, 56, 63, 64, 65, 119, 120, 1000, 70001)]
    (tmp_path / "in.json").write_text(json.dumps([v.hex() for v in vec]), encoding="utf-8")
    script = tmp_path / "run.mjs"
    script.write_text(
        f'import * as M from {json.dumps(str(mod))};\nimport fs from "node:fs";\n'
        f'const V = JSON.parse(fs.readFileSync({json.dumps(str(tmp_path / "in.json"))}, "utf8"));\n'
        r'''const hex = (h) => Uint8Array.from(h.match(/../g) || [], (x) => parseInt(x, 16));
const out = { sha: [], runs: {} };
for (const h of V) { const d = hex(h); const s = new M.Sha256(); for (let o = 0; o < d.length; o += 37) s.update(d.subarray(o, o + 37)); out.sha.push([M.sha256Hex(d), s.hex()]); }
// 假服务端：16 字节一片；记收到哪些片；第 2 片第一次回 422（坏片·该重试）；complete 时缺片回 409
function server(size, have = [], opts = {}) {
  const cs = 16, n = Math.ceil(size / cs), got = new Map(have.map((i) => [i, true])), calls = [];
  let tries422 = 0, state = "receiving", wholeSha = "";
  const view = () => ({ id: "u1", size, chunk_size: cs, n_chunks: n, received_ranges: [...got.keys()].sort((a, b) => a - b).map((i) => [i, i]),
    received_bytes: 0, state, progress: size });
  return { calls, get got() { return got; }, get wholeSha() { return wholeSha; }, deps: {
    create: async () => view(), get: async () => ({ upload: view() }),
    chunk: async (id, i, data) => { calls.push(i);
      if (opts.fatal && i === 1) { const e = new Error("x"); e.status = 507; throw e; }
      if (i === 2 && tries422++ === 0) { const e = new Error("x"); e.status = 422; throw e; }
      if (opts.drop === i && !opts.dropped) { opts.dropped = true; return; }
      got.set(i, true); },
    complete: async (id, s) => { if (got.size < n) { const e = new Error("x"); e.status = 409; throw e; } wholeSha = s; state = "done"; return { upload: view() }; },
    sleep: async () => {}, digest: async () => "" } };
}
const data = new Uint8Array(100); for (let i = 0; i < 100; i++) data[i] = (i * 13) & 255;
const src = { name: "a.mp4", size: 100, lastModified: 1, kind: "web", read: async (o, l) => data.slice(o, o + l) };
let sv = server(100);
await M.uploadChunked(src, sv.deps, { concurrency: 3 });
out.runs.fresh = { calls: sv.calls.slice().sort((a, b) => a - b), sha: sv.wholeSha, want: M.sha256Hex(data) };
sv = server(100, [0, 1, 3]);   // 断点：只补缺的片
await M.uploadChunked(src, sv.deps, { existing: { id: "u1" } });
out.runs.resume = { calls: sv.calls.slice().sort((a, b) => a - b), sha: sv.wholeSha };
sv = server(100, [], { drop: 4 });   // 有一片「说收到了其实没落」：收尾 409 → 重读进度补传
await M.uploadChunked(src, sv.deps, {});
out.runs.missing = { done: sv.wholeSha === M.sha256Hex(data), c4: sv.calls.filter((x) => x === 4).length };
sv = server(100, [], { fatal: true });
try { await M.uploadChunked(src, sv.deps, {}); out.runs.fatal = "no-throw"; } catch (e) { out.runs.fatal = e.status; out.runs.fatalCalls = sv.calls.filter((x) => x === 1).length; }
const ac = new AbortController(); ac.abort();
try { await M.uploadChunked(src, server(100).deps, { signal: ac.signal }); out.runs.abort = "no-throw"; } catch (e) { out.runs.abort = e.name; }
out.fp = [M.fileFp("素材 一.MXF", 5, 9), M.fileFp("素材 一.MXF", 5, 9) === M.fileFp("素材 一.MXF", 5, 10)];
console.log(JSON.stringify(out));
''', encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    for (a, b), v in zip(got["sha"], vec, strict=True):
        assert a == b == hashlib.sha256(v).hexdigest()
    fresh = got["runs"]["fresh"]
    assert fresh["sha"] == fresh["want"] == hashlib.sha256(bytes((i * 13) & 255 for i in range(100))).hexdigest()
    assert fresh["calls"] == [0, 1, 2, 2, 3, 4, 5, 6], "第 2 片 422 后重试一次；其余各一次"
    assert got["runs"]["resume"]["calls"] == [2, 2, 4, 5, 6], "断点续传只补缺的片"
    assert got["runs"]["resume"]["sha"] == fresh["want"], "接着传时整文件校验值照样从头算"
    assert got["runs"]["missing"] == {"done": True, "c4": 2}
    assert got["runs"]["fatal"] == 507 and got["runs"]["fatalCalls"] == 1, "磁盘满不重试"
    assert got["runs"]["abort"] == "AbortError"
    assert re.fullmatch(r"[0-9a-f]{32}", got["fp"][0]) and got["fp"][1] is False


def test_后台任务在事件循环里留了引用() -> None:
    """create_task 不留引用会被垃圾回收中途掐掉（Python 文档明写）。"""
    src = (ROOT / "poc_pharma/shared/content_upload.py").read_text(encoding="utf-8")
    assert "_TASKS[sid] = task" in src and "asyncio.create_task(coro)" in src
    assert asyncio.iscoroutinefunction(cu._process) and asyncio.iscoroutinefunction(cu._copy_in)
