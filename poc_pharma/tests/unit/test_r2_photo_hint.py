"""深色截图不判「太暗」让同事叫人重拍；拍照提醒按本企业开关。

复现：① 深色模式的 PNG 截图 / 没有相机信息的图 → photo_quality 判「太暗 / 模糊」，同事在回复里叫用户重拍一张截图；
② 对话中枢调 photo_quality.enabled(None) → 只看全局开关，托管企业老板关了「拍照提醒」也照提。
"""
from __future__ import annotations

import base64
import io
from typing import Any

import pytest

from poc_pharma.shared import photo_quality as pq


def _dark(fmt: str, exif: bool) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (900, 1200), (18, 18, 20))         # 深色模式界面
    d = ImageDraw.Draw(img)
    for row in range(40, 1160, 36):
        d.rectangle([60, row, 600, row + 12], fill=(200, 200, 200))
    buf = io.BytesIO()
    kw: dict[str, Any] = {}
    if exif:
        ex = Image.Exif()
        ex[271], ex[272] = "TestCam", "T1"
        kw["exif"] = ex.tobytes()
    img.save(buf, format=fmt, **kw)
    return buf.getvalue()


def test_dark_png_screenshot_not_dark() -> None:
    assert "dark" not in pq.check_bytes("a.png", _dark("PNG", False))
    assert "dark" not in pq.check_bytes("image", _dark("PNG", False)), "扩展名不对也按文件头认 PNG"
    assert "dark" not in pq.check_bytes("屏幕截图 2026-11-15.jpg", _dark("JPEG", True)), "文件名像截图"
    assert "dark" not in pq.check_bytes("a.jpg", _dark("JPEG", False)), "没有相机信息"


def test_real_dark_photo_still_flagged() -> None:
    assert "dark" in pq.check_bytes("IMG_0001.jpg", _dark("JPEG", True))


def test_chat_blocks_use_media_type() -> None:
    blk = [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.b64encode(_dark("PNG", False)).decode()}}]
    assert pq.notes_for_blocks(blk) == []


def test_dashboard_passes_enterprise(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api
    seen: list[Any] = []
    monkeypatch.setattr(pq, "enabled", lambda eid: seen.append(eid) or False)
    dashboard_api._clean_upload_payload({"content": []}, 42)
    assert seen == [42]


async def test_doc_retake_notes_skip_screenshots(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import doc_fields
    from poc_pharma.shared import doc_vision as dv
    monkeypatch.setattr(pq, "enabled", lambda _e: True)
    shot = dv.open_rgb("截图.png", _dark("PNG", False))
    assert await doc_fields.retake_notes([shot], 1, "截图.png") == []
    photo = dv.open_rgb("IMG_1.jpg", _dark("JPEG", True))
    assert await doc_fields.retake_notes([photo], 1, "IMG_1.jpg") == ["这张照片太暗了，建议到光线充足的地方重拍。"]
