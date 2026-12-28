"""（时间索引那半·价格红线）+ （建索引挪出知识库串行队列）。

复现：讲话分段各自 rx_scrub——「管制甲片这款我们主推」「出厂价八十八，也就是 88 元一盒」分在两段时，第二段的价格抹不到。
复现：capture（逐段重转写 + 最多 180 帧认字·最长 3600 秒）在 kb_media._sem() 里、落库回执之前——资料要多等一倍才查得到，
后面排队的资料也跟着拖。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import kb_media
from poc_pharma.shared import media_time_index as mti

RX = "管制甲片"


@pytest.fixture()
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    st: dict[str, Any] = {"names": {RX}}

    async def _n() -> Any:
        return st["names"]

    monkeypatch.setattr(mti, "_restricted_names", _n, raising=False)
    return st


# ── 整体判定后逐段抹 ──────────────────────────────────────────────────
async def test_name_and_price_in_different_segments(names: dict[str, Any]) -> None:
    segs = [{"s": 0, "e": 15, "t": f"{RX}这款我们主推"}, {"s": 15, "e": 30, "t": "出厂价也就是 88 元一盒"},
            {"s": 30, "e": 45, "t": "零售 ¥128"}]
    n = await mti.guard_segments(segs, "培训.mp4")
    assert n == 2 and "88" not in segs[1]["t"] and "128" not in segs[2]["t"] and RX in segs[0]["t"]


async def test_name_only_in_source_name(names: dict[str, Any]) -> None:
    segs = [{"s": 0, "e": 15, "t": "出厂 66 一盒"}]
    await mti.guard_segments(segs, f"{RX}培训.mp4")
    assert "66" not in segs[0]["t"]


async def test_names_unavailable_strict(names: dict[str, Any]) -> None:
    names["names"] = None
    segs = [{"s": 0, "e": 15, "t": "普通乙 5 元"}]
    await mti.guard_segments(segs)
    assert "5" not in segs[0]["t"]


async def test_plain_segments_untouched(names: dict[str, Any]) -> None:
    segs = [{"s": 0, "e": 15, "t": "第 3 步 普通乙 5 元"}]
    assert await mti.guard_segments(segs) == 0 and segs[0]["t"] == "第 3 步 普通乙 5 元"


async def test_capture_applies_whole_guard(names: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
                                           tmp_path: Path) -> None:
    from poc_pharma.shared import hosting, media_understand, video_ingest
    f = tmp_path / "会.mp3"
    f.write_bytes(b"x")

    async def _speech(path: Any, *, purpose: str, **k: Any) -> Any:
        return {"ok": True}, [{"s": 0, "e": 15, "t": f"{RX}这款"}, {"s": 15, "e": 30, "t": "出厂 88 一盒"}]

    monkeypatch.setattr(media_understand, "speech", _speech)
    monkeypatch.setattr(video_ingest, "_probe_duration", lambda p: 30.0)
    monkeypatch.setattr(hosting, "is_hosted", lambda: False)
    monkeypatch.setattr(mti, "flag_on", lambda eid=None: True)
    idx = await mti.capture("会.mp3", str(f))
    assert idx is not None and "88" not in idx["speech"][1]["t"]


# ── 挪出串行队列 ─────────────────────────────────────────────────────────
@pytest.fixture()
def ingest(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    from poc_pharma.shared import hosting
    from poc_pharma.shared import knowledge_base as kb
    st: dict[str, Any] = {"order": [], "stored": [], "release": asyncio.Event(), "sem_free_at_capture": None}
    monkeypatch.setattr(kb_media, "_spill_dir", lambda: str(tmp_path))
    monkeypatch.setattr(hosting, "is_hosted", lambda: False)
    monkeypatch.setattr(mti, "flag_on", lambda eid=None: True)

    async def _m2t(name: str, path: str, **k: Any) -> tuple[str, list[str]]:
        return "正文", []

    async def _ingest(*a: Any, **k: Any) -> dict[str, Any]:
        st["order"].append("ingest")
        return {"chunks": 1}

    async def _record(scope: str, name: str, ok: bool, note: str, chunks: int = 0) -> None:
        st["order"].append(("record", ok))

    async def _noop(*a: Any, **k: Any) -> None:
        return None

    async def _capture(name: str, path: str, *, eid: Any = None, timeout_s: Any = None) -> Any:
        st["order"].append("capture")
        st["sem_free_at_capture"] = not kb_media._sem().locked()
        st["file_at_capture"] = Path(path).exists()
        await asyncio.wait_for(st["release"].wait(), timeout=3)   # 防反跑时卡死
        return {"kind": "audio", "duration_s": 1.0, "speech": [{"s": 0, "e": 1, "t": "x"}], "screen": []}

    async def _store(scope: str, name: str, idx: Any) -> None:
        st["stored"].append((scope, name))

    async def _exists(scope: str, name: str) -> bool:
        return st.get("exists", True)

    monkeypatch.setattr(kb_media, "media_to_text_path", _m2t)
    monkeypatch.setattr(kb, "ingest_document_whole", _ingest)
    monkeypatch.setattr(kb_media, "record_result", _record)
    monkeypatch.setattr(kb_media, "_mark_pending", _noop)
    monkeypatch.setattr(kb_media, "_mark_started", _noop)
    monkeypatch.setattr(kb_media, "_unmark_pending", _noop)
    monkeypatch.setattr(mti, "capture", _capture)
    monkeypatch.setattr(mti, "store", _store)
    monkeypatch.setattr(mti, "source_exists", _exists, raising=False)
    monkeypatch.setenv("KB_MEDIA_INDEX_YIELD_S", "0")
    return st


async def test_ingest_finishes_before_index(ingest: dict[str, Any], tmp_path: Path) -> None:
    r = await kb_media.transcribe_and_ingest("internal", "会.mp3", b"AUDIO")
    assert r["ok"] is True, "入库回执不等建索引"
    assert ingest["order"][:2] == ["ingest", ("record", True)]
    await asyncio.sleep(0)
    for _ in range(20):
        if "capture" in ingest["order"]:
            break
        await asyncio.sleep(0.01)
    assert ingest["order"][-1] == "capture" and ingest["sem_free_at_capture"] is True, "建索引不占知识库转写队列"
    assert ingest["file_at_capture"] is True, "暂存文件留给补建任务"
    ingest["release"].set()
    await asyncio.gather(*list(mti._LATER), return_exceptions=True)
    assert ingest["stored"] == [("internal", "会.mp3")]
    assert [f for f in tmp_path.iterdir() if f.name.startswith("kbm_")] == [], "补建任务用完删掉暂存文件"


async def test_deleted_source_not_stored(ingest: dict[str, Any], tmp_path: Path) -> None:
    ingest["exists"] = False
    ingest["release"].set()
    await kb_media.transcribe_and_ingest("internal", "会.mp3", b"AUDIO")
    await asyncio.gather(*list(mti._LATER), return_exceptions=True)
    assert ingest["stored"] == [] and [f for f in tmp_path.iterdir() if f.name.startswith("kbm_")] == []


async def test_not_media_or_off_file_removed_immediately(ingest: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
                                                         tmp_path: Path) -> None:
    monkeypatch.setattr(mti, "flag_on", lambda eid=None: False)
    await kb_media.transcribe_and_ingest("internal", "会.mp3", b"AUDIO")
    assert "capture" not in ingest["order"] and not mti._LATER
    assert [f for f in tmp_path.iterdir() if f.name.startswith("kbm_")] == []
