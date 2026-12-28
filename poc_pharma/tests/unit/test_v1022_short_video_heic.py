"""成片读图片的格式列表（GPL 隔离组顺带查出）：列表里曾写 "MPO"，Pillow 12 没有这个读取器 →排在后面的 HEIF 永远轮不到，
HEIC 照片进成片一直报「图片打不开」。"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from poc_pharma.shared import short_video


def test_image_formats_all_registered():
    short_video._heif_ready()
    Image.init()
    missing = [f for f in short_video._IMAGE_FORMATS if f not in Image.OPEN]
    assert not missing, f"Image.open(formats=...) 遇到没登记的格式会直接 KeyError，后面的格式全被跳过：{missing}"


def test_jpeg_still_opens_via_jpeg_reader(tmp_path: Path):
    p = tmp_path / "a.jpg"
    Image.new("RGB", (40, 30), (200, 10, 10)).save(p, format="JPEG")
    assert short_video._image_size(p) == (40, 30)
    with short_video._open_image(p, need=(20, 15)) as im:
        assert im.mode == "RGB"


def _make_heic(path: Path) -> bool:
    """另起进程用 pillow_heif 造样片（本测试进程只用我们自己的 HEIF 插件，不加载 pillow_heif）。"""
    code = ("import sys,pillow_heif;from PIL import Image;pillow_heif.register_heif_opener();"
            "Image.new('RGB',(96,64),(10,120,200)).save(sys.argv[1],format='HEIF')")
    r = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, timeout=60, check=False)
    return r.returncode == 0 and path.exists()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="需要媒体环境")
def test_heic_photo_usable_in_render(tmp_path: Path):
    p = tmp_path / "IMG_0001.HEIC"
    if not _make_heic(p):
        pytest.skip("本环境没装 pillow_heif，造不了样片")
    if not short_video._heif_ready():
        pytest.skip("媒体解码助手不可用")
    assert short_video._image_size(p) == (96, 64)
    with short_video._open_image(p) as im:
        assert im.size == (96, 64) and im.mode == "RGB"
