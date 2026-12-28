"""PyAV 版本钉死锁。

faster-whisper 1.1.0 的 decode_audio 调 av.open(..., metadata_errors="ignore")；PyAV 19 删掉了这个参数 → 镜像（构建时
浮动装到 av 19.0.1）全部语音/视频转写 TypeError。requirements.txt 必须显式钉 av，且与 faster-whisper 版本兼容。
"""
import re
from pathlib import Path

REQ = Path(__file__).resolve().parents[3] / "requirements.txt"


def _pin(name: str) -> str | None:
    for line in REQ.read_text(encoding="utf-8").splitlines():
        m = re.match(rf"^{re.escape(name)}==([0-9][^\s#]*)", line.strip())
        if m:
            return m.group(1)
    return None


def test_av_is_pinned_below_19_while_faster_whisper_1_1():
    fw = _pin("faster-whisper")
    av = _pin("av")
    assert av is not None, "requirements.txt 必须钉死 av（浮动会装到删了 metadata_errors 的版本）"
    if fw and fw.startswith("1.1."):
        assert int(av.split(".")[0]) < 19, f"faster-whisper {fw} 与 av {av} 不兼容（metadata_errors 已删）"
