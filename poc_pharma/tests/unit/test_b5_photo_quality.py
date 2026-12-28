"""上传时提醒重拍：模糊 / 太暗 / 反光 / 拍歪（合成样张）+ 三处接线（对话中枢 / 单据识别 / 表格还原）。"""
from __future__ import annotations

import base64
import io
from typing import Any

import pytest

from poc_pharma.shared import photo_quality as pq


def _doc(angle: float = 0.0) -> Any:
    """白底黑字的「文档照片」：一行行横线 + 字块（像打印件）。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (900, 1200), (235, 235, 230))
    d = ImageDraw.Draw(img)
    for row in range(40, 1160, 36):
        x = 60
        while x < 840:
            w = 18 + (x * 7 + row) % 40
            d.rectangle([x, row, x + w, row + 14], fill=(30, 30, 30))
            x += w + 12
    if angle:
        img = img.rotate(angle, expand=False, fillcolor=(235, 235, 230))
    return img


def _cam(img: Any) -> Any:
    """带相机信息（EXIF 厂商 / 型号）——修复R2· 起只对真照片判太暗与模糊。"""
    ex = img.getexif()
    ex[271], ex[272] = "TestCam", "T1"
    return img


def _cam_exif() -> bytes:
    from PIL import Image
    ex = Image.Exif()
    ex[271], ex[272] = "TestCam", "T1"
    return ex.tobytes()


def test_清楚的照片不提醒() -> None:
    assert pq.check(_doc()) == []


def test_模糊() -> None:
    from PIL import ImageFilter
    assert pq.check(_doc().filter(ImageFilter.GaussianBlur(6))) == ["blur"]


def test_太暗() -> None:
    from PIL import ImageEnhance
    assert "dark" in pq.check(ImageEnhance.Brightness(_doc()).enhance(0.18))


def test_反光_一大块过曝白_白纸底不算() -> None:
    from PIL import Image, ImageDraw
    img = _doc()
    ImageDraw.Draw(img).ellipse([300, 400, 640, 700], fill=(255, 255, 255))
    assert "glare" in pq.check(img)
    white = Image.new("RGB", (900, 1200), (255, 255, 255))
    ImageDraw.Draw(white).rectangle([100, 100, 800, 140], fill=(0, 0, 0))
    assert "glare" not in pq.check(white)


def test_拍歪() -> None:
    assert "skew" in pq.check(_doc(14))
    assert "skew" not in pq.check(_doc(3))


def test_提醒文字_与对话中枢提示() -> None:
    assert pq.hint([]) == "" and pq.hint(["blur", "skew"]).startswith("这张照片有点模糊")
    from PIL import ImageFilter
    buf = io.BytesIO()
    _doc().filter(ImageFilter.GaussianBlur(6)).save(buf, format="JPEG", exif=_cam_exif())
    blocks = [{"type": "text", "text": "x"},
              {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                           "data": base64.b64encode(buf.getvalue()).decode()}}]
    notes = pq.notes_for_blocks(blocks)
    assert len(notes) == 1 and "第 1 张图片有点模糊" in notes[0] and "重拍" in notes[0]
    assert pq.notes_for_blocks([{"type": "image", "source": {"data": "!!!"}}]) == []


def test_对话中枢上传_提醒并进给同事的提示_开关关就不提醒(monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import ImageFilter

    from poc_pharma import dashboard_api
    buf = io.BytesIO()
    _doc().filter(ImageFilter.GaussianBlur(6)).save(buf, format="JPEG", exif=_cam_exif())
    body = {"content": [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": base64.b64encode(buf.getvalue()).decode()}}]}
    monkeypatch.setattr(pq, "enabled", lambda _e: True)
    _b, _d, notes = dashboard_api._clean_upload_payload(body)
    assert any("拍照提醒" in n for n in notes)
    monkeypatch.setattr(pq, "enabled", lambda _e: False)
    assert not any("拍照提醒" in n for n in dashboard_api._clean_upload_payload(body)[2])


async def test_单据识别与表格还原_提醒写进说明(monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import ImageFilter

    from poc_pharma.shared import doc_fields
    monkeypatch.setattr(pq, "enabled", lambda _e: True)
    notes = await doc_fields.retake_notes([_cam(_doc().filter(ImageFilter.GaussianBlur(6))), _cam(_doc())], 1)
    assert notes == ["第 1 页照片有点模糊，字可能认不清，建议拿稳手机重拍。"]
    monkeypatch.setattr(pq, "enabled", lambda _e: False)
    assert await doc_fields.retake_notes([_doc().filter(ImageFilter.GaussianBlur(6))], 1) == []
