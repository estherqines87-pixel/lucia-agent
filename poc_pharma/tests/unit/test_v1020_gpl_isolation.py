"""GPL 隔离防回潮锁。

pillow-heif（轮子带 x265）与 PyAV（轮子带的 FFmpeg 启用了 x264 / x265）只允许在独立的媒体解码助手进程里加载：
① 静态：扫 poc_pharma 下服务进程会 import 的全部模块（不含 tests），只有 media_worker/worker.py 可以 import 它们；
   faster_whisper 只能经 media_worker/fw_import.py 加载（它的包初始化会顺带 import av）；
② 运行时：全新进程里 import main、各同事、内容中心、识别容器等模块，再真跑一遍 HEIC 解码 / 音频解码 / 头像短视频 /
   faster-whisper 加载与 VAD——sys.modules 与 /proc/self/maps 里都不能出现它们（只在助手进程里）；
③ worker.py 不能被 import（只能作为独立进程运行）。
"""
from __future__ import annotations

import ast
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
PKG = REPO / "poc_pharma"
WORKER = PKG / "media_worker" / "worker.py"
FW_IMPORT = PKG / "media_worker" / "fw_import.py"
GPL = ("av", "pillow_heif", "_pillow_heif")


def _service_files() -> list[Path]:
    return sorted(p for p in PKG.rglob("*.py")
                  if "tests" not in p.relative_to(PKG).parts and "__pycache__" not in p.parts)


def _imports(path: Path) -> list[tuple[int, str]]:
    """文件里所有导入的顶层模块名（import / from-import / importlib.import_module("x") / __import__("x")）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.append((node.lineno, node.module))
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                and isinstance(node.args[0].value, str):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if name in ("import_module", "__import__"):
                out.append((node.lineno, node.args[0].value))
    return out


def _top(mod: str) -> str:
    return mod.split(".")[0]


def test_只有助手进程那个文件import两个GPL零件() -> None:
    bad = []
    for p in _service_files():
        if p == WORKER:
            continue
        for line, mod in _imports(p):
            if _top(mod) in GPL:
                bad.append(f"{p.relative_to(REPO)}:{line} {mod}")
    assert not bad, "服务进程代码 import 了 GPL 零件（只能在 media_worker/worker.py 里）：\n" + "\n".join(bad)


def test_faster_whisper只能经fw_import加载() -> None:
    bad = []
    for p in _service_files():
        if p == FW_IMPORT:
            continue
        for line, mod in _imports(p):
            if _top(mod) == "faster_whisper":
                bad.append(f"{p.relative_to(REPO)}:{line} {mod}")
    assert not bad, "faster_whisper 的包初始化会 import av——请经 media_worker.fw_import 加载：\n" + "\n".join(bad)


def test_扫描器本身认得出来() -> None:
    """反证：worker.py 里确实 import 了两个零件（扫描器不是空转）；fw_import 里确实导入 faster_whisper。"""
    w = {_top(m) for _, m in _imports(WORKER)}
    assert {"av", "pillow_heif"} <= w
    assert "faster_whisper" in {_top(m) for _, m in _imports(FW_IMPORT)}
    sample = PKG / "media_worker" / "client.py"
    assert not {_top(m) for _, m in _imports(sample)} & set(GPL)


def test_助手文件不能被import() -> None:
    with pytest.raises(ImportError, match="独立进程"):
        __import__("poc_pharma.media_worker.worker")
    assert "poc_pharma.media_worker.worker" not in sys.modules


def test_助手只按路径加载同目录的标准库模块() -> None:
    """worker.py 不 import poc_pharma 包里的任何东西（它以 python -I 跑，sys.path 里也没有仓库目录）。"""
    mods = {m for _, m in _imports(WORKER)}
    assert not [m for m in mods if _top(m) == "poc_pharma"]
    for name in ("wire.py", "sandbox.py"):
        dep = {_top(m) for _, m in _imports(PKG / "media_worker" / name)}
        assert dep <= {"__future__", "base64", "json", "os", "struct", "typing", "threading", "ctypes", "platform",
                       "resource"}, (name, dep)


# ═══════════════ 运行时：全新进程里真跑一遍，GPL 零件不进本进程 ═══════════════
_PROBE = r'''
import importlib, io, json, os, sys
sys.path.insert(0, sys.argv[1])
os.environ.setdefault("APP_ENV", "dev")
heic_path, wav_path, mp4_path = sys.argv[2], sys.argv[3], sys.argv[4]
out = {"import_errors": [], "did": []}
mods = ["poc_pharma.main", "poc_pharma.dashboard_api",
        "poc_pharma.agents.sales.tool_runner", "poc_pharma.agents.client.tool_runner",
        "poc_pharma.agents.cockpit.tool_runner", "poc_pharma.shared.short_video", "poc_pharma.shared.content_jobs",
        "poc_pharma.channels.publish_meta", "poc_pharma.channels.publish_tiktok", "poc_pharma.shared.media_probe",
        "poc_pharma.shared.media_reader", "poc_pharma.shared.avatar_media", "poc_pharma.shared.asr",
        "poc_pharma.shared.resume_formats", "poc_pharma.shared.vision_read", "poc_pharma.shared.kb_vision_server",
        "poc_pharma.media_worker.client", "poc_pharma.media_worker.heif", "poc_pharma.media_worker.fw_import"]
for m in mods:
    try:
        importlib.import_module(m)
    except Exception as e:
        out["import_errors"].append(f"{m}: {type(e).__name__}: {e}"[:200])
from poc_pharma.media_worker import guard, client
out["after_import"] = guard.loaded()
from poc_pharma.shared import media_reader, avatar_media, asr, kb_vision_server
if heic_path:
    raw = open(heic_path, "rb").read()
    out["heic_jpeg"] = len(media_reader.to_jpeg("IMG_0001.HEIC", raw)) > 0
    out["did"].append("heic")
if wav_path:
    a = asr._decode_16k(wav_path)
    out["wav_samples"] = int(a.shape[0])
    out["did"].append("audio")
    from poc_pharma.media_worker import fw_import
    if importlib.util.find_spec("faster_whisper") is not None:
        fw_import.whisper_model_class()
        out["vad_chunks"] = len(kb_vision_server.speech_chunks(open(wav_path, "rb").read()))
        out["did"].append("faster_whisper")
if mp4_path:
    av_ = avatar_media.process(open(mp4_path, "rb").read())
    out["avatar_frames"] = av_.frames
    out["did"].append("video")
out["after_use"] = guard.loaded()
out["worker"] = client.selftest().get("gpl_loaded")
print("RESULT " + json.dumps(out, ensure_ascii=False))
'''


@pytest.fixture(scope="module")
def media_samples(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str, str]:
    d = tmp_path_factory.mktemp("gpl_iso")
    heic = ""
    try:
        import pillow_heif
        from PIL import Image
        pillow_heif.register_heif_opener()
        buf = io.BytesIO()
        Image.new("RGB", (96, 64), (10, 120, 200)).save(buf, format="HEIF")
        (d / "a.heic").write_bytes(buf.getvalue())
        heic = str(d / "a.heic")
    except Exception:  # noqa: BLE001 - CI 测试子集没装 pillow_heif
        heic = ""
    wav, mp4 = "", ""
    ff = shutil.which("ffmpeg")
    if ff:
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=300:duration=2", "-ar", "16000",
                        "-ac", "1", str(d / "a.wav")], check=True)
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25", "-t", "2",
                        "-pix_fmt", "yuv420p", str(d / "v.mp4")], check=True)
        wav, mp4 = str(d / "a.wav"), str(d / "v.mp4")
    return heic, wav, mp4


def test_全新进程跑完各路解码_本进程不含GPL零件(media_samples: tuple[str, str, str]) -> None:
    heic, wav, mp4 = media_samples
    import importlib.util
    if importlib.util.find_spec("av") is None:
        mp4 = wav = ""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEDIA_WORKER_")}
    p = subprocess.run([sys.executable, "-c", _PROBE, str(REPO), heic, wav, mp4], capture_output=True, text=True,
                       timeout=600, env=env, cwd=str(REPO))
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("RESULT ")), "")
    assert line, f"探针没跑完：rc={p.returncode}\n{p.stdout[-2000:]}\n{p.stderr[-3000:]}"
    out = json.loads(line[7:])
    assert not out["import_errors"], out["import_errors"]
    assert out["after_import"] == {"modules": [], "libs": []}, out["after_import"]
    assert out["after_use"] == {"modules": [], "libs": []}, out["after_use"]
    if heic:
        assert out["heic_jpeg"] is True and "pillow_heif" in out["worker"]
    if wav:
        assert out["wav_samples"] == 32000 and "av" in out["worker"]
    if mp4:
        assert out["avatar_frames"] >= 2
    assert out["did"], "这台机器上一样解码依赖都没有（至少应有 pillow_heif）"


def test_main启动自检接上了() -> None:
    src = (PKG / "main.py").read_text(encoding="utf-8")
    life = src.split("async def lifespan", 1)[1].split("    yield", 1)[0]
    assert "media_worker import guard" in life and ".report(" in life
    kv = (PKG / "shared" / "kb_vision_server.py").read_text(encoding="utf-8")
    assert "guard.report(\"kbvision\")" in kv


def test_自检能发现进程内加载() -> None:
    """反证：guard 真能看出来（在子进程里 import 一下 pillow_heif 再查）。"""
    import importlib.util
    if importlib.util.find_spec("pillow_heif") is None:
        pytest.skip("没装 pillow_heif")
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import pillow_heif; "
            "from poc_pharma.media_worker import guard; r = guard.loaded(); "
            "print('OK' if r['modules'] and any('pillow_heif' in x or 'libheif' in x for x in r['libs']) else r)")
    p = subprocess.run([sys.executable, "-c", code, str(REPO)], capture_output=True, text=True, timeout=120)
    assert p.stdout.strip().endswith("OK"), p.stdout + p.stderr
