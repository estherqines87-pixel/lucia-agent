"""音视频入知识库(kb_media·多模态建库)。

锁的契约:格式路由/音频转写成文/视频抽帧+OCR 合成/空产出诚实失败/时长上限/
后台任务走 ingest_document 统一咽喉(注入防护继承)+回执如实。
价格红线正交:本模块只做媒体→文字,不碰价格与合规。重依赖(whisper/ffmpeg/tesseract)全 mock。
"""
from __future__ import annotations

from poc_pharma.shared import kb_media

# ── 格式路由 ──

def test_media_kind_routing():
    assert kb_media.media_kind("会议录音.mp3") == "audio"
    assert kb_media.media_kind("培训.MP4") == "video"
    assert kb_media.media_kind("目录.pdf") == ""
    assert kb_media.is_media("x.wav") and kb_media.is_media("y.mkv")
    assert not kb_media.is_media("z.docx") and not kb_media.is_media("")


# ── 音频 → 文字 ──

async def test_audio_to_text(monkeypatch):
    from poc_pharma.shared import asr, video_ingest

    async def fake_asr(path, **_k):
        return "各位好,今天讲配送流程。"
    monkeypatch.setattr(asr, "transcribe_audio_path", fake_asr)
    monkeypatch.setattr(video_ingest, "_probe_duration", lambda p: 65.0)

    text, notes = await kb_media.media_to_text("晨会录音.mp3", b"fake")
    assert "晨会录音.mp3" in text
    assert "配送流程" in text
    assert "语音内容" in text
    assert "1分05秒" in text


# ── 视频 → 转写 + 画面 OCR ──

async def test_video_to_text_with_ocr(monkeypatch):
    from poc_pharma.shared import ocr as ocr_mod
    from poc_pharma.shared import video_ingest

    async def fake_extract(raw, max_frames=24):
        return [b"f1", b"f2"], "这是培训视频的讲解。", ["已按场景去重抽 2 帧"]
    async def fake_extract_path(path, max_frames=24, **_k):
        return await fake_extract(b"", max_frames)
    monkeypatch.setattr(video_ingest, "extract_video_path", fake_extract_path)
    monkeypatch.setattr(video_ingest, "_probe_duration", lambda p: 120.0)
    monkeypatch.setattr(ocr_mod, "ocr_image_bytes",
                        lambda b: "合作条款第三条" if b == b"f1" else "")

    text, notes = await kb_media.media_to_text("产品培训.mp4", b"fake")
    assert "讲解" in text
    assert "[场景1] 合作条款第三条" in text
    assert "场景2" not in text                      # 空 OCR 帧不进正文
    assert any("2 帧" in n for n in notes)          # 抽帧 note 透传(诚实)


# ── 无语音无画面文字 → 诚实失败 ──

async def test_empty_media_honest_fail(monkeypatch):
    from poc_pharma.shared import video_ingest

    async def fake_extract(raw, max_frames=24):
        return [], "", ["视频抽帧失败或无画面"]
    async def fake_extract_path(path, max_frames=24, **_k):
        return await fake_extract(b"", max_frames)
    monkeypatch.setattr(video_ingest, "extract_video_path", fake_extract_path)
    monkeypatch.setattr(video_ingest, "_probe_duration", lambda p: 30.0)

    text, notes = await kb_media.media_to_text("空视频.mp4", b"fake")
    assert text == ""
    assert any("没有可识别" in n for n in notes)


# ── 时长上限 ──

async def test_duration_cap(monkeypatch):
    """时长默认**不限**（多大的都能传）；配了 KB_MEDIA_MAX_MINUTES 才拦。"""
    from poc_pharma.shared import video_ingest
    monkeypatch.setenv("KB_MEDIA_MAX_MINUTES", "90")
    monkeypatch.setattr(video_ingest, "_probe_duration", lambda p: 100 * 60.0)
    text, notes = await kb_media.media_to_text("超长会议.mp3", b"fake")
    assert text == ""
    assert any("超过" in n and "分钟" in n for n in notes)


def test_no_size_or_duration_cap_by_default(monkeypatch):
    """默认放开：视频多大都能传（内存不随大小涨——上传流式落盘 + 转写走路径版）。"""
    monkeypatch.delenv("KB_MEDIA_MAX_MB", raising=False)
    monkeypatch.delenv("KB_MEDIA_MAX_MINUTES", raising=False)
    assert kb_media.max_bytes() >= 5 * 1024 * 1024 * 1024
    assert kb_media.max_minutes() >= 10 ** 6


def test_transcription_reads_by_path_not_bytes():
    """🔑 大文件的关键：转写链路必须**按路径**走，绝不把整个文件读进内存。"""
    import inspect
    src = inspect.getsource(kb_media.transcribe_and_ingest)
    live = [ln for ln in src.splitlines() if not ln.strip().startswith("#")]
    assert any("media_to_text_path" in ln for ln in live)
    assert not any("_read_and_remove" in ln for ln in live), "又把整包文件读进内存了——大视频会打爆容器"
    from poc_pharma.shared import asr, video_ingest
    assert hasattr(asr, "transcribe_audio_path") and hasattr(video_ingest, "extract_video_path")


def test_upload_streams_media_to_disk():
    """上传端点必须边收边写盘（原来 await f.read() 整包进 RAM）。"""
    import inspect

    import poc_pharma.dashboard_api as api
    src = inspect.getsource(api.kb_upload)
    assert "f.read(4 * 1024 * 1024)" in src and "kb_media.spawn(" in src and "path=_mpath" in src


def test_size_and_minutes_env(monkeypatch):
    monkeypatch.setenv("KB_MEDIA_MAX_MB", "50")
    monkeypatch.setenv("KB_MEDIA_MAX_MINUTES", "30")
    assert kb_media.max_bytes() == 50 * 1024 * 1024
    assert kb_media.max_minutes() == 30


# ── 后台任务:统一咽喉入库 + 回执如实 ──

async def test_transcribe_and_ingest_ok(monkeypatch):
    from poc_pharma.shared import knowledge_base as kb

    calls: dict = {}

    async def fake_m2t(name, path):
        return "【音视频转写资料】x\n== 语音内容 ==\n你好", []
    monkeypatch.setattr(kb_media, "media_to_text_path", fake_m2t)

    async def fake_ingest(chat_id, source_name, text, **kw):
        calls["ingest"] = (chat_id, source_name, text, kw.get("kind"))
        return {"chunks": 3}
    monkeypatch.setattr(kb, "ingest_document_whole", fake_ingest)

    receipts: list = []

    async def fake_record(scope, name, ok, note, chunks=0):
        receipts.append({"scope": scope, "name": name, "ok": ok, "note": note, "chunks": chunks})
    monkeypatch.setattr(kb_media, "record_result", fake_record)

    r = await kb_media.transcribe_and_ingest("internal", "培训.mp4", b"fake")
    assert r["ok"] is True and r["chunks"] == 3
    # 必须走 ingest_document 统一咽喉(注入防护/密级/幂等继承)——不许自己另开入库路
    assert calls["ingest"][0] == "internal" and calls["ingest"][1] == "培训.mp4"
    assert calls["ingest"][3] == "media"
    assert receipts and receipts[0]["ok"] is True and receipts[0]["chunks"] == 3


async def test_transcribe_and_ingest_fail_honest(monkeypatch):
    async def fake_m2t(name, raw):
        return "", ["没有可识别的语音或画面文字"]
    monkeypatch.setattr(kb_media, "media_to_text", fake_m2t)

    receipts: list = []

    async def fake_record(scope, name, ok, note, chunks=0):
        receipts.append({"ok": ok, "note": note})
    monkeypatch.setattr(kb_media, "record_result", fake_record)

    r = await kb_media.transcribe_and_ingest("internal", "空.mp3", b"x")
    assert r["ok"] is False
    assert receipts and receipts[0]["ok"] is False and "没有可识别" in receipts[0]["note"]


async def test_ingest_error_reported(monkeypatch):
    """转写成功但入库炸了 → 回执必须报忧,绝不静默吞。"""
    from poc_pharma.shared import knowledge_base as kb

    async def fake_m2t(name, path):
        return "正文", []
    monkeypatch.setattr(kb_media, "media_to_text_path", fake_m2t)

    async def boom(*a, **kw):
        raise RuntimeError("db down")
    monkeypatch.setattr(kb, "ingest_document_whole", boom)

    receipts: list = []

    async def fake_record(scope, name, ok, note, chunks=0):
        receipts.append({"ok": ok, "note": note})
    monkeypatch.setattr(kb_media, "record_result", fake_record)

    r = await kb_media.transcribe_and_ingest("internal", "a.mp4", b"x")
    assert r["ok"] is False
    assert receipts and receipts[0]["ok"] is False and "入库失败" in receipts[0]["note"]


# ── zip 里的音视频 → 点名引导单独上传 ──

def test_zip_media_member_note():
    import io
    import zipfile

    from poc_pharma.dashboard_api import _expand_zip
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("培训视频.mp4", b"fake")
        zf.writestr("说明.txt", b"ok")
    out, failed = _expand_zip("包.zip", buf.getvalue(), 20 * 1024 * 1024)
    assert any(n == "说明.txt" for n, _ in out)
    assert any(f["name"] == "培训视频.mp4" and "单独" in f["note"] for f in failed)


# ---------- GPU 优先 + CPU 兜底----------


def test_auto_device_picks_gpu_when_available(monkeypatch):
    """WHISPER_DEVICE=auto（compose 默认）+ 有 GPU → 用 GPU。"""
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "_cuda_ok", lambda: True)
    monkeypatch.delenv("WHISPER_COMPUTE", raising=False)
    assert asr._resolve("auto") == ("cuda", "float16")


def test_auto_device_falls_back_to_cpu(monkeypatch):
    """没 GPU → CPU，且 **compute 必须换成 int8**：
    compose 为 GPU 配的 float16 在 CPU 上 ctranslate2 不支持，照搬过去会直接报错。"""
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "_cuda_ok", lambda: False)
    monkeypatch.setenv("WHISPER_COMPUTE", "float16")
    assert asr._resolve("auto") == ("cpu", "int8")


def test_explicit_cuda_still_falls_back(monkeypatch):
    """显式配了 cuda 但这台机器没有 GPU → 照样兜底到 CPU，绝不硬崩。"""
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "_cuda_ok", lambda: False)
    monkeypatch.delenv("WHISPER_COMPUTE", raising=False)
    assert asr._resolve("cuda")[0] == "cpu"


def test_cuda_probe_never_raises(monkeypatch):
    """探测 GPU 本身绝不能把转写搞崩——任何异常一律当没有 GPU。"""
    import builtins

    from poc_pharma.shared import asr
    real = builtins.__import__

    def boom(name, *a, **k):
        if name in ("ctranslate2", "torch"):
            raise RuntimeError("driver blew up")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", boom)
    assert asr._cuda_ok() is False


def test_model_load_failure_falls_back_to_cpu(monkeypatch):
    """GPU 装不上（显存不足/cuDNN 缺/驱动不匹配）→ **自动退回 CPU**，不让整条链路挂掉。"""
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "_MODEL", None)
    monkeypatch.setattr(asr, "_cuda_ok", lambda: True)
    monkeypatch.setenv("WHISPER_DEVICE", "auto")
    tried = []

    def fake_build(size, device, compute):
        tried.append((device, compute))
        if device == "cuda":
            raise RuntimeError("CUDA out of memory")
        return object()
    monkeypatch.setattr(asr, "_build", fake_build)
    m = asr._get_model()
    assert m is not None
    assert [d for d, _ in tried] == ["cuda", "cpu"]
    assert asr.active_device() == "cpu"
    asr._drop_model()


def test_runtime_cuda_error_retries_on_cpu(monkeypatch):
    """GPU 跑一半炸了 → 丢模型、切 CPU 重试一次，这份资料照样转写成功。"""
    from poc_pharma.shared import asr
    asr._drop_model()
    monkeypatch.setenv("WHISPER_DEVICE", "auto")
    monkeypatch.setattr(asr, "_cuda_ok", lambda: True)
    calls = []

    class _GpuModel:
        def transcribe(self, wav, language=None):
            calls.append("gpu")
            raise RuntimeError("CUDA error: device-side assert")

    class _CpuModel:
        def transcribe(self, wav, language=None):
            calls.append("cpu")
            return ([type("S", (), {"text": "转写成功"})()], None)

    def fake_build(size, device, compute):
        return _GpuModel() if device == "cuda" else _CpuModel()
    monkeypatch.setattr(asr, "_build", fake_build)
    monkeypatch.setattr(asr, "_decode_16k", lambda p: [0.0])   # 先经媒体解码助手解成波形（这里不真解）
    assert asr._run_whisper("/tmp/x.wav") == "转写成功"
    assert calls == ["gpu", "cpu"]
    asr._drop_model()


def test_eta_is_device_aware(monkeypatch):
    """耗时预估按实际设备算——有 GPU 别报 CPU 的吓人数字。"""
    from poc_pharma.shared import asr
    monkeypatch.setattr(asr, "_DEVICE", "cuda")
    gpu = kb_media._eta_minutes(7200)
    monkeypatch.setattr(asr, "_DEVICE", "cpu")
    cpu = kb_media._eta_minutes(7200)
    assert gpu < cpu and gpu >= 1
