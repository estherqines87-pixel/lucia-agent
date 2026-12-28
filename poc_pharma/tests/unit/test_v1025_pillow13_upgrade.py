# ruff: noqa: N802
"""依赖漏洞修复（CI pip-audit：pillow 12.3.0 37 条 / pypdf 6.21.1 3 条；本机复查又冒出 brotli / certifi）的锁。

① 防降级：出厂清单、CI 清单、哈希锁里这几个包都不低于修复版本（pillow 13 是大版本，回退=37 条漏洞全回来）；
   fastembed 0.9.0 写死 pillow<13 → 必须 ≥0.9.1（否则镜像构建末尾的 pip check 直接失败）；
   pillow_heif ≥1.8.1（自带 libheif 1.23.6·修 1.23.5/1.23.6 的高危·pip-audit 看不见轮子里的库）。
② Pillow 13 删掉 / 改成报错的接口，生产代码一处都不许用（新代码写进来当场红）：
   Image.fromarray 用 mode 改数据类型（13 起 ValueError）只许 L / RGB / RGBA（我们只喂 uint8）；
   Image.get_child_images / Image._show / ExifTags.IFD.Makernote / ImageCmsProfile.product_name·product_info /
   JpegImageFile.load_djpeg / ImageQt.align8to32。
③ 行为：16 位 / 32 位灰度（TIFF / PNG）进统一读取层按 1/256 缩回 8 位而不是削成全白；32 位整型图不会被拿去存 PNG
   （Pillow 13 起 I 模式存 PNG 直接报错，原来是悄悄截断）——读取层先转 L 再编码。
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path

import pytest
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import pin_requirements as pr  # noqa: E402

FLOORS = {"pillow": "13.0.0", "pypdf": "7.2.0", "filelock": "4.3.0", "pillow-heif": "1.8.1", "fastembed": "0.9.1",
          "brotli": "1.2.1", "certifi": "2026.10.19"}


def _pins(rel: str, lock: bool = False) -> dict[str, str]:
    path = ROOT / rel
    got = pr.parse_lock(path) if lock else pr.parse_pins(path, allow_includes=True)
    return {pr.canonicalize_name(p.name.split("[")[0]): p.version for p in got}


@pytest.mark.parametrize("rel,lock", [("requirements.txt", False), ("deps/runtime.lock", True),
                                      ("poc_pharma/requirements.txt", False)])
def test_防降级_安全修复版本(rel: str, lock: bool) -> None:
    pins = _pins(rel, lock)
    for name, floor in FLOORS.items():
        if name not in pins:
            assert rel == "poc_pharma/requirements.txt", f"{rel} 里没有 {name}"
            continue
        assert Version(pins[name]) >= Version(floor), f"{rel}：{name}=={pins[name]} 低于修复版本 {floor}"


def test_CI清单里的图片与PDF库与出厂同版() -> None:
    ci, rt = _pins("poc_pharma/requirements.txt"), _pins("requirements.txt")
    for n in ("pillow", "pillow-heif", "pypdf", "pypdfium2"):
        assert ci[n] == rt[n], f"{n}：CI {ci[n]} ≠ 出厂 {rt[n]}"


_PROD = [p for p in (ROOT / "poc_pharma").rglob("*.py") if "/tests/" not in p.as_posix()] + \
    sorted((ROOT / "scripts").glob("*.py"))
_REMOVED = [
    (re.compile(r"\.get_child_images\("), "get_child_images 13 起只在 ImageFile 上"),
    (re.compile(r"\bImage\._show\b"), "Image._show 已删（用 ImageShow.show）"),
    (re.compile(r"IFD\.Makernote\b"), "ExifTags.IFD.Makernote 已删（用 MakerNote）"),
    (re.compile(r"ImageCmsProfile\b.*\.(product_name|product_info)\b"), "ImageCmsProfile.product_* 已删"),
    (re.compile(r"\bload_djpeg\b"), "load_djpeg 已弃用（14 删）"),
    (re.compile(r"\balign8to32\b"), "ImageQt.align8to32 已弃用"),
]


def test_生产代码不用Pillow13删掉的接口() -> None:
    bad = []
    for p in _PROD:
        if p.name == Path(__file__).name:
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        for pat, why in _REMOVED:
            for m in pat.finditer(txt):
                bad.append(f"{p.relative_to(ROOT)}:{txt.count(chr(10), 0, m.start()) + 1} {why}")
    assert bad == [], bad


def test_fromarray只用不改数据类型的mode() -> None:
    """13 起 `Image.fromarray(arr, mode)` 的 mode 与数组类型不符直接 ValueError（12.x 只是警告）。"""
    pat = re.compile(r"fromarray\((?P<args>[^\n]*)")
    bad = []
    for p in _PROD:
        txt = p.read_text(encoding="utf-8", errors="replace")
        for m in pat.finditer(txt):
            modes = re.findall(r"""(?:,\s*|mode\s*=\s*)["']([A-Za-z0-9;]+)["']\s*\)""", m.group("args"))
            for md in modes:
                if md not in ("L", "RGB", "RGBA"):
                    bad.append(f"{p.relative_to(ROOT)}：fromarray(..., {md!r})")
    assert bad == [], f"新增的 fromarray mode 要先确认数组类型匹配（Pillow 13 会报错）：{bad}"


def _tiff(arr: object, mode: str | None = None) -> bytes:
    from PIL import Image
    im = Image.fromarray(arr) if mode is None else Image.frombytes(mode, arr.shape[::-1], arr.tobytes())  # type: ignore[attr-defined]
    buf = io.BytesIO()
    im.save(buf, format="TIFF")
    return buf.getvalue()


def test_16位与32位灰度读成8位_不削成全白() -> None:
    np = pytest.importorskip("numpy")
    from poc_pharma.shared import media_reader
    g16 = np.full((20, 30), 51200, dtype=np.uint16)          # 51200/256 = 200
    g16[:, :10] = 1024                                        # 1024/256 = 4
    for name, raw in (("a.tif", _tiff(g16)), ("b.tif", _tiff(g16.astype(">u2"), "I;16B")),
                      ("c.tif", _tiff(g16.astype(np.int32)))):
        im = media_reader.open_image(name, raw)
        assert im.mode == "L", name
        lo, hi = im.getextrema()        # 削成全白时两块都是 255（拉对比也拉不开）；按 1/256 缩回则一暗一亮
        assert lo < 64 and hi > 192, f"{name}：16 位灰度被削成全白（{lo}..{hi}）"
        jpg = media_reader.to_jpeg(name, raw)
        assert jpg[:3] == b"\xff\xd8\xff"
        frames = media_reader.image_frames(name, raw)
        assert frames and frames[0][:3] == b"\xff\xd8\xff"


def test_32位整型图不会被拿去存PNG() -> None:
    """Pillow 13：I 模式存 PNG 直接 OSError（原来悄悄截到 16 位）——给看图模型的 PNG 一律先转 RGB。"""
    np = pytest.importorskip("numpy")
    from PIL import Image

    from poc_pharma.shared import kb_vision
    raw = _tiff(np.arange(600, dtype=np.int32).reshape(20, 30) * 90)
    png = kb_vision._to_png(raw)
    with Image.open(io.BytesIO(png)) as im:
        assert im.format == "PNG" and im.mode == "RGB"


def _anim(fmt: str, durs: list[int]) -> bytes:
    from PIL import Image, ImageDraw
    frames = []
    for i in range(len(durs)):
        im = Image.new("RGBA", (96, 96), (255, 255, 255, 255))
        ImageDraw.Draw(im).rectangle([10 + i * 15, 10, 40 + i * 15, 60], fill=(200, 30 * i, 50, 255))
        frames.append(im if fmt == "WEBP" else im.convert("P", palette=Image.Palette.ADAPTIVE))
    buf = io.BytesIO()
    frames[0].save(buf, fmt, save_all=True, append_images=frames[1:], duration=durs, loop=0)
    return buf.getvalue()


@pytest.mark.parametrize("fmt", ["WEBP", "GIF"])
def test_动态头像逐帧时长跟源文件一致(fmt: str) -> None:
    """Pillow 13 起动态 WebP 的 duration 只有 load() 之后才在 info 里（seek 会清掉上一帧的值）。
    原来在 load 前读：WebP 读到的是**上一帧**的时长（首帧 100 兜底）；13 上全读成 100 兜底。现改成先解码再读——
    两个版本上都正确。GIF 的时长 seek 时就有，前后一致（回归守卫）。"""
    from PIL import Image, ImageSequence

    from poc_pharma.shared import avatar_media
    durs = [100, 150, 200, 250]
    av = avatar_media.process(_anim(fmt, durs))
    assert av.animated
    out = Image.open(io.BytesIO(av.data))
    got = []
    for fr in ImageSequence.Iterator(out):
        fr.load()
        got.append(int(fr.info.get("duration") or 0))
    assert got == durs, got
