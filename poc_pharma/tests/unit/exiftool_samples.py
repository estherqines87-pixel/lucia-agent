"""合成「带厂商私有块」的小视频（只给 test_v1020_exiftool 用·没有任何真机样片）。

做法：ffmpeg 合成一段几帧的小 MP4/MOV（moov 在 mdat 之后·往 moov 末尾加子盒不会挪动媒体数据偏移），再按 ExifTool 源码里
各家私有块的结构手工拼盒：
- Sony：文件末尾顶层 meta 盒（hdlr = 'nrtm'）里的 'xml ' 盒 = NonRealTimeMeta XML（字段名与取值照论坛示例）；
- Nikon：moov/udta/NCDT/NCTG 记录（tag u32 + EXIF 格式码 u16 + 个数 u16 + 值）；
- Canon：moov/uuid（85c0b687-820f-11e0-8111-f4ce462b6a48）里的 CMT1（IFD0 Make/Model）+ CMT3（Canon MakerNote·0x4026 LogInfo）；
- Panasonic：moov/udta/PANA（4 字节起型号 + 0x10 起内嵌 EXIF·MakerNote 里 0x0089 PhotoStyle）；
- GoPro：moov/udta/GPMF（DEVC → MINF 型号）；DJI：moov/udta/'©mdl'。
真机文件的盒结构、取值细节可能不同——这些只用来验证「ExifTool 标签名 → 规则」这条链，不能代替真机样片。
"""
from __future__ import annotations

import struct
import subprocess
from pathlib import Path

SONY_XML = """<?xml version="1.0" encoding="UTF-8"?>
<NonRealTimeMeta xmlns="urn:schemas-professionalDisc:nonRealTimeMeta:ver.2.00" lastUpdate="2026-10-01T16:30:00+08:00">
 <Duration value="12"/>
 <VideoFormat>
  <VideoRecPort port="DIRECT"/>
  <VideoFrame videoCodec="AVC_3840_2160_HP@L51" captureFps="{cap}" formatFps="{fmt}"/>
  <VideoLayout pixel="3840" numOfVerticalLine="2160" aspectRatio="16:9"/>
 </VideoFormat>
 <Device manufacturer="Sony" modelName="{model}" serialNo="1234567"/>
 <AcquisitionRecord>
  <Group name="CameraUnitMetadataSet">
   <Item name="CaptureGammaEquation" value="{gamma}"/>
   <Item name="CaptureColorPrimaries" value="{prim}"/>
   <Item name="CodingEquations" value="rec709"/>
  </Group>
 </AcquisitionRecord>
</NonRealTimeMeta>
"""
CANON_UUID = b"\x85\xc0\xb6\x87\x82\x0f\x11\xe0\x81\x11\xf4\xce\x46\x2b\x6a\x48"


def box(t: bytes, body: bytes) -> bytes:
    return struct.pack(">I", 8 + len(body)) + t + body


def full(t: bytes, body: bytes) -> bytes:
    return box(t, b"\x00\x00\x00\x00" + body)


def base(path: Path, *, fps: str = "24", audio: bool = False, ext: str = "mp4") -> bytes:
    """ffmpeg 合成 0.3 秒 64x36 的小片（默认无音轨·S&Q 不录声音）。"""
    out = path.with_suffix(f".base.{ext}")
    args = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=64x36:rate={fps}"]
    if audio:
        args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-c:a", "aac", "-shortest"]
    args += ["-t", "0.3", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)]
    subprocess.run(args, check=True, capture_output=True, timeout=120)
    data = out.read_bytes()
    out.unlink()
    return data


def _top(data: bytes) -> list[tuple[int, int, bytes]]:
    out, i = [], 0
    while i + 8 <= len(data):
        n = struct.unpack(">I", data[i:i + 4])[0]
        out.append((i, n, data[i + 4:i + 8]))
        if n < 8:
            break
        i += n
    return out


def add_to_moov(data: bytes, child: bytes) -> bytes:
    boxes = _top(data)
    kinds = [k for _, _, k in boxes]
    assert b"moov" in kinds and kinds.index(b"moov") > kinds.index(b"mdat"), "moov 必须在 mdat 之后"
    off, n, _ = next(b for b in boxes if b[2] == b"moov")
    moov = data[off:off + n]
    new = struct.pack(">I", n + len(child)) + moov[4:] + child
    return data[:off] + new + data[off + n:]


def sony(data: bytes, *, cap: str, fmt: str, model: str = "ILME-FX3", gamma: str = "s-log3-cine",
         prim: str = "s-gamut3-cine") -> bytes:
    xml = SONY_XML.format(cap=cap, fmt=fmt, model=model, gamma=gamma, prim=prim).encode()
    hdlr = full(b"hdlr", b"\x00" * 4 + b"nrtm" + b"\x00" * 12 + b"\x00")
    return data + full(b"meta", hdlr + full(b"xml ", xml))


def nikon(data: bytes, model: str = "NIKON Z 8") -> bytes:
    def rec(tag: int, s: str) -> bytes:
        b = s.encode() + b"\x00"
        return struct.pack(">IHH", tag, 2, len(b)) + b
    nctg = rec(0x01, "NIKON") + rec(0x02, model) + rec(0x03, "Ver.01.00")
    return add_to_moov(data, box(b"udta", box(b"NCDT", box(b"NCTG", nctg))))


def _tiff(entries: list[tuple[int, int, int, bytes]]) -> bytes:
    n = len(entries)
    data_off = 8 + 2 + 12 * n + 4
    ifd, blob = struct.pack("<H", n), b""
    for tag, typ, cnt, raw in entries:
        if len(raw) <= 4:
            ifd += struct.pack("<HHI", tag, typ, cnt) + raw.ljust(4, b"\x00")
        else:
            ifd += struct.pack("<HHII", tag, typ, cnt, data_off + len(blob))
            blob += raw + (b"\x00" if len(raw) % 2 else b"")
    return b"II*\x00" + struct.pack("<I", 8) + ifd + b"\x00\x00\x00\x00" + blob


def canon(data: bytes, model: str = "Canon EOS R5m2", *, clog: int = 3, space: int = 2) -> bytes:
    mk, md = b"Canon\x00", model.encode() + b"\x00"
    cmt1 = _tiff([(0x010F, 2, len(mk), mk), (0x0110, 2, len(md), md)])
    vals = [0] * 12
    vals[0], vals[9], vals[11] = 12 * 4, space, clog       # 字节数（Canon::Validate 核对）
    cmt3 = _tiff([(0x4026, 9, 12, struct.pack("<12i", *vals))])
    return add_to_moov(data, box(b"uuid", CANON_UUID + box(b"CMT1", cmt1) + box(b"CMT3", cmt3)))


def panasonic(data: bytes, model: str = "DC-S5M2", style: int = 17) -> bytes:
    mn = (b"Panasonic\x00\x00\x00" + struct.pack("<H", 1) + struct.pack("<HHI", 0x0089, 3, 1)
          + struct.pack("<H", style) + b"\x00\x00" + b"\x00\x00\x00\x00")
    mk, md = b"Panasonic\x00", model.encode() + b"\x00"
    off_mk = 8 + 2 + 12 * 3 + 4
    off_md = off_mk + len(mk) + len(mk) % 2
    off_exif = off_md + len(md) + len(md) % 2
    off_mn = off_exif + 2 + 12 + 4
    t = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 3)
    t += struct.pack("<HHII", 0x010F, 2, len(mk), off_mk) + struct.pack("<HHII", 0x0110, 2, len(md), off_md)
    t += struct.pack("<HHII", 0x8769, 4, 1, off_exif) + b"\x00\x00\x00\x00"
    t += mk + b"\x00" * (len(mk) % 2) + md + b"\x00" * (len(md) % 2)
    t += struct.pack("<H", 1) + struct.pack("<HHII", 0x927C, 7, len(mn), off_mn) + b"\x00\x00\x00\x00" + mn
    app1 = b"Exif\x00\x00" + t
    jpg = b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9"
    pana = b"\x00\x02\x00\x00" + model.encode().ljust(12, b"\x00") + jpg
    return add_to_moov(data, box(b"udta", box(b"PANA", pana)))


def gopro(data: bytes, model: str = "HERO12 Black") -> bytes:
    d = model.encode()
    klv = b"MINF" + b"c" + bytes([1]) + struct.pack(">H", len(d)) + d + b"\x00" * ((4 - len(d) % 4) % 4)
    devc = b"DEVC" + b"\x00" + bytes([1]) + struct.pack(">H", len(klv)) + klv
    return add_to_moov(data, box(b"udta", box(b"GPMF", devc)))
