"""Dashboard 上传摄取层（shared/dashboard_ingest）：任意文件→多模态块+派生文字，永不抛。

钉死：文本类抽正文进 derived（风控看得到）；图片出 base64 image 块+分析指令；
坏文件/不支持格式→诚实 note（绝不喂乱码假装读懂）；生图 dash: 会话守卫（同批修复）。
"""
from __future__ import annotations

import io
from typing import Any
from unittest.mock import AsyncMock

from poc_pharma.shared import dashboard_ingest as di


def _png_bytes() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 60, 40)).save(buf, format="PNG")
    return buf.getvalue()


async def test_文本文件_抽正文进derived():
    item = await di.ingest_upload("备注.txt", "示例连锁药店J要 200 盒维生素C".encode(), "text/plain")
    assert item["kind"] == "file" and item["blocks"] == []
    assert "示例连锁药店J要 200 盒维生素C" in item["derived"]     # 风控/LLM 都看得到正文
    assert item["note"] == ""


async def test_图片_出image块加分析指令():
    item = await di.ingest_upload("产品.png", _png_bytes(), "image/png")
    assert item["kind"] == "image"
    assert item["blocks"][0]["type"] == "image"
    assert item["blocks"][0]["source"]["type"] == "base64"
    assert item["blocks"][1]["type"] == "text"                 # 强制「识别→分析→讲给用户」指令
    assert "图片" in item["derived"]


async def test_坏图片_诚实告知不假装():
    item = await di.ingest_upload("坏图.png", b"not-an-image", "image/png")
    assert item["blocks"] == []
    assert "无法解析" in item["note"]


async def test_不支持格式_诚实告知():
    item = await di.ingest_upload("装机.exe", b"MZ\x90\x00", "application/octet-stream")
    assert item["blocks"] == []
    assert "暂不支持" in item["note"]
    assert "装机.exe" in item["derived"]                        # AI 至少知道用户发了什么


async def test_语音_转写进derived(monkeypatch):
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "transcribe_audio_bytes", AsyncMock(return_value="给宝丰出个报价"))
    item = await di.ingest_upload("留言.mp3", b"fakeaudio", "audio/mpeg")
    assert "给宝丰出个报价" in item["derived"]
    assert item["blocks"] == []


async def test_语音转写失败_诚实note(monkeypatch):
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "transcribe_audio_bytes", AsyncMock(side_effect=RuntimeError("no ffmpeg")))
    item = await di.ingest_upload("留言.wav", b"fakeaudio", "audio/wav")
    assert "没听清" in item["note"]


async def test_视频_帧加转写(monkeypatch):
    from poc_pharma.shared import video_ingest
    monkeypatch.setattr(video_ingest, "extract_video",
                        AsyncMock(return_value=([_png_bytes(), _png_bytes()], "大家好这是演示", [])))
    item = await di.ingest_upload("演示.mp4", b"fakevideo", "video/mp4")
    assert item["kind"] == "video"
    types = [b["type"] for b in item["blocks"]]
    assert types.count("image") == 2 and types[-1] == "text"
    assert "大家好这是演示" in item["derived"]                  # 转写进 derived（风控看得到）


async def test_大文字PDF_抽文字省token(monkeypatch):
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: ("合同正文" * 100, 8))
    item = await di.ingest_upload("合同.pdf", b"%PDF-fake", "application/pdf")
    assert item["blocks"] == []
    assert "合同正文" in item["derived"] and "8页" in item["derived"]


async def test_小PDF_原生document块(monkeypatch):
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: ("", 2))   # 扫描件抽不出文字
    item = await di.ingest_upload("扫描.pdf", b"%PDF-fake", "application/pdf")
    assert item["blocks"][0]["type"] == "document"
    assert item["blocks"][0]["source"]["media_type"] == "application/pdf"


async def test_摄取层永不抛(monkeypatch):
    monkeypatch.setattr(di, "_try_pdf_text", lambda raw: (_ for _ in ()).throw(RuntimeError("boom")))
    item = await di.ingest_upload("炸.pdf", b"%PDF-fake", "application/pdf")
    assert "解析失败" in item["note"]                            # 单文件失败不废整批


# ---------------- 生图 dash: 会话守卫（同批修复的回归钉子）----------------

async def test_生图_dash会话走同步返回image_path(monkeypatch, tmp_path):
    import poc_pharma.agents.sales.capabilities.product_image_gen as pig
    import poc_pharma.agents.sales.capabilities.product_image_to_bitable as pib

    captured: dict[str, Any] = {}
    monkeypatch.setattr(pig, "generate_product_card", lambda data, path: captured.update(data=data))
    monkeypatch.setattr(pig, "knowledge_for_doc", lambda *a, **k: {"indication": "适应症", "selling": "卖点"})
    monkeypatch.setattr(pib, "record_product_image_to_bitable", AsyncMock(return_value={}))
    monkeypatch.setattr(pig, "fetch_product_by_id",
                        AsyncMock(return_value={"product_name": "维生素C片", "spec": "100片"}))
    # 有 gpt-image key，但会话是 dash:（Dashboard）→ 绝不进异步飞书分支（推不回去且不返回 image_path）
    monkeypatch.setattr(pig, "gpt_image_available", lambda: True)
    monkeypatch.setattr(pig, "_gpt_image", lambda *a, **k: {"ok": False})   # 引擎失败→回退本地（确定性）
    res = await pig.generate_product_image("P_OTC", output_dir=tmp_path,
                                           feishu_chat_id="dash:7:3:main")
    assert res.get("status") != "generating_async"
    assert res.get("image_path")                               # 同步返回 → output_files 能打包带回前端
