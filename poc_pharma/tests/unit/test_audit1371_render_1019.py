"""成片与素材组（审计→修→打包）行为锁。

R2  成片超时后工作线程停不下来、进度回调把「失败」改回「成片中」→ 草稿卡死到 main 重启、下一条连锁超时：
    叫停事件传进成片模块（逐帧看·杀 ffmpeg）+ 等旧线程真停下再放下一条 + 进度/结果只写回「本次」认领（SQL 带条件）。
Y10 素材与成片读改写丢更新（多标签页/Aria 同时增删、删素材跨过成片完成、_adopt_media 无条件写）：
    content_store.edit_media 按 updated_at 乐观锁 + 冲突重读重算；成片结果写库也带 updated_at 条件。
Y11 素材被删后导出剪辑工程包 500（PackageError 继承 ValueError 漏网）→ 「素材有变动，请重新成片后再导出」。
G16 规格类错误保留人话（文件名换成上传时的名字·不露路径）；G17 ffprobe 超时杀进程；G18 磁盘残留清扫。
内存：x264/解码线程封顶（CONTENT_RENDER_THREADS·默认 2）。素材包/工程包硬闸、手动渠道出包前复查、工程包 README 补马来语。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import types
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from PIL import Image

from poc_pharma import content_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import publish_approval as pa
from poc_pharma.shared import publish_guard as pg
from poc_pharma.tests.unit import test_content_center_1018 as cc

# 复用的夹具（内存草稿库·假审批单·零真网络）
mem = cc.mem
tickets = cc.tickets
notes = cc.notes
marks = cc.marks
client = cc.client
EMP, BOSS = cc.EMP, cc.BOSS
ROOT = Path(__file__).resolve().parents[3]
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _fake_sv(monkeypatch: pytest.MonkeyPatch, render: Any) -> types.ModuleType:
    """换上一个假成片模块（render 由测试给）。"""
    sv = types.ModuleType("poc_pharma.shared.short_video")
    sv.render = render  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.short_video", sv)
    import poc_pharma.shared as shared_pkg
    monkeypatch.setattr(shared_pkg, "short_video", sv, raising=False)
    return sv


def _png(path: Path, color: tuple[int, int, int] = (180, 60, 60), size: tuple[int, int] = (320, 480)) -> None:
    Image.new("RGB", size, color).save(path)


async def _with_real_images(n: int = 2, *, labels: tuple[str, ...] = ()) -> dict[str, Any]:
    d = await cc._new(EMP, body="新品保温杯，冬天出门暖手。")
    items = []
    for k in range(n):
        name = f"m_00000000000{k}.png"
        _png(cs.media_dir(7, d["id"]) / name, ((180, 60, 60), (60, 120, 180), (90, 160, 90))[k % 3])
        items.append({"id": f"m_00000000000{k}", "kind": "image", "name": name,
                      "rel_path": cs.rel_path(7, d["id"], name), "sha256": f"s{k}", "size": 1,
                      "label": labels[k] if k < len(labels) else ""})
    return await cs.update(7, d["id"], {}, media=items)


class _RacyBackend(cc.MemBackend):
    """在某一次写入「之前」插入别人的一次改动（模拟读与写之间被抢先）：hooks=[(字段名, 异步函数)]。"""

    def __init__(self) -> None:
        super().__init__()
        self.hooks: list[tuple[str, Any]] = []
        self.writes: list[str] = []

    async def update(self, eid, draft_id, fields, **kw):  # noqa: ANN001, ANN003, ANN201
        if self.hooks and self.hooks[0][0] in fields:
            _f, fn = self.hooks.pop(0)
            await fn()
        out = await super().update(eid, draft_id, fields, **kw)
        self.writes.append(("ok:" if out is not None else "conflict:") + ",".join(sorted(fields)))
        return out


@pytest.fixture
def racy(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> _RacyBackend:
    b = _RacyBackend()
    monkeypatch.setattr(cs, "_backend", b)
    return b


# ═══ R2 成片超时：叫停 + 只写回本次 ═══════════════════════════════════════
async def test_R2_超时后旧线程还在回调进度_状态停在失败不被改回成片中_旧线程退出后才放下一条(
        mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    """原场景：CONTENT_RENDER_TIMEOUT_S 到点 → wait_for 取消不了线程 → _progress 每 3 秒无条件写 state=running。
    这里用最坏的成片模块（不认 stop、超时后照样跑一秒、不停回调进度）复现。"""
    monkeypatch.setattr(cj, "RENDER_TIMEOUT_S", 0.3)
    monkeypatch.setattr(cj, "STOP_GRACE_S", 5.0)
    monkeypatch.setattr(cj, "PROGRESS_EVERY_S", 0.0)
    exited = threading.Event()
    calls: list[float] = []

    def _stubborn(spec: dict, workdir: str, progress: Any = None) -> dict:
        t0 = time.monotonic()
        while time.monotonic() - t0 < 1.0:
            progress(0.5)
            calls.append(time.monotonic() - t0)
            time.sleep(0.01)
        exited.set()
        raise RuntimeError("late")

    _fake_sv(monkeypatch, _stubborn)
    d = await cc._with_image()
    await cj.queue_render(7, d["id"])
    claimed = await mem.claim_render(cj._claim_stamp())
    assert claimed["video"]["render"]["run"], "认领时带本次的随机号"
    await cj._run_render(claimed)
    assert exited.is_set(), "超时后等旧线程真退出才返回（名额不再被旧线程占着、下一条不连锁超时）"
    assert max(calls) > 0.5, "旧线程确实在超时之后还在回调进度"
    r = mem.rows[d["id"]]["video"]["render"]
    assert r["state"] == "failed" and r["error"] == "成片超时，请减少素材或缩短时长后重试", r
    await asyncio.sleep(0.2)          # 让已排进事件循环的写入都跑完
    assert mem.rows[d["id"]]["video"]["render"]["state"] == "failed", "失败不会被改回成片中"
    assert not (cs.media_dir(7, d["id"]) / "_render").exists(), "超时也不留 _render/"
    assert (7, d["id"]) not in cj._RUNNING


async def test_R2_进度与结果只写回本次认领_换了run号或已不在成片中一律写不进(mem: cc.MemBackend) -> None:
    d = await cc._with_image()
    await cj.queue_render(7, d["id"])
    claimed = await mem.claim_render(cj._claim_stamp())
    r = claimed["video"]["render"]
    before = mem.rows[d["id"]]["updated_at"]
    assert await cs.render_mark(7, d["id"], r["run"], r["started_at"], {"progress": 42})
    assert mem.rows[d["id"]]["video"]["render"]["progress"] == 42
    assert mem.rows[d["id"]]["updated_at"] == before, "进度不动 updated_at（不让改素材的人撞乐观锁）"
    assert not await cs.render_mark(7, d["id"], "别的run", r["started_at"], {"progress": 50})
    assert not await cs.render_mark(7, d["id"], r["run"], "2000-01-01T00:00:00+00:00", {"progress": 50})
    assert await cs.render_mark(7, d["id"], r["run"], r["started_at"], {"state": "failed", "error": "x"}, touch=True)
    assert mem.rows[d["id"]]["updated_at"] > before
    assert not await cs.render_mark(7, d["id"], r["run"], r["started_at"], {"state": "running", "progress": 60}), \
        "已失败的不会再被改回成片中"
    assert mem.rows[d["id"]]["video"]["render"]["state"] == "failed"


async def test_R2_真库SQL_进度写入带本次条件且不动updated_at_结果写入才动(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = cc._SqlConn()

    @contextlib.asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield conn

    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _gc)
    monkeypatch.setattr(cs, "_DDL_DONE", True)
    be = cs._PgBackend()
    await be.render_mark(7, 1, "r1", "2026-10-19T00:00:00+00:00", {"progress": 50})
    sql = conn.sql[-1]
    for must in ("id=$1 AND eid=$2", "video->'render'->>'state' = 'running'", "video->'render'->>'run'",
                 "video->'render'->>'started_at'"):
        assert must in sql, must
    assert "updated_at" not in sql, "进度不是内容改动"
    await be.render_mark(7, 1, "r1", "x", {"state": "failed"}, touch=True)
    assert "updated_at=now()" in conn.sql[-1]
    await be.update(7, 1, {"media": []}, expect_updated_at=datetime.now(UTC))
    assert "AND updated_at = $" in conn.sql[-1], "素材整份替换带乐观锁"


@pytest.mark.skipif(not HAVE_FFMPEG, reason="需要 ffmpeg/ffprobe")
def test_R2_真成片_叫停后下一帧就停_ffmpeg子进程全部杀掉_名额立刻放出_编解码限线程(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import short_video as sv
    procs: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    class _Rec(real_popen):  # type: ignore[misc, valid-type]
        def __init__(self, *a: Any, **k: Any) -> None:
            super().__init__(*a, **k)
            procs.append(self)

    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x240:rate=25:duration=4", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(tmp_path / "clip.mp4")], check=True)
    _png(tmp_path / "a.png")
    monkeypatch.setattr(subprocess, "Popen", _Rec)       # 素材做好之后才开始记成片起的子进程
    monkeypatch.setenv("CONTENT_RENDER_THREADS", "1")
    spec = {"aspect": "9:16", "fps": 24, "short_side": 120, "quality": "draft", "music": "soft_keys",
            "shots": [{"path": str(tmp_path / "clip.mp4"), "kind": "video", "dur": 3.5},
                      {"path": str(tmp_path / "a.png"), "kind": "image", "dur": 4},
                      {"path": str(tmp_path / "a.png"), "kind": "image", "dur": 4}], "end_card": None}
    stop = threading.Event()
    seen: list[float] = []

    def _prog(v: float) -> None:
        seen.append(v)
        if v >= 0.2:
            stop.set()          # 编码进行到一部分时叫停（模拟超时）

    wd = tmp_path / "wd"
    with pytest.raises(sv.RenderError) as ei:
        sv.render(spec, wd, progress=_prog, stop=stop)
    assert str(ei.value) == "成片已取消" and max(seen) < 0.5, seen
    assert procs and all(p.poll() is not None for p in procs), "编码器/解码器一个不留"
    enc = [p for p in procs if "libx264" in p.args]
    dec = [p for p in procs if "pipe:1" in p.args]
    assert enc and enc[0].args[enc[0].args.index("-threads") + 1] == "1", "x264 线程封顶"
    assert dec and dec[0].args[dec[0].args.index("-threads") + 1] == "1", "解码线程也封顶"
    assert sv._RENDER_SLOT.acquire(blocking=False), "名额已放出"
    sv._RENDER_SLOT.release()
    assert not list(wd.glob(".render_*")), "临时目录清掉"
    # 名额被别人占着时，排队中的那条被叫停也立刻退出（不再干等）
    assert sv._RENDER_SLOT.acquire(blocking=False)
    try:
        t0 = time.monotonic()
        with pytest.raises(sv.RenderError):
            sv.render(spec, wd, stop=stop)
        assert time.monotonic() - t0 < 3
    finally:
        sv._RENDER_SLOT.release()
    # ffmpeg 小活（响度测量等）也看 stop：被叫停就杀进程
    ev = threading.Event()
    sv._TL.stop = ev
    try:
        threading.Timer(0.3, ev.set).start()
        t0 = time.monotonic()
        with pytest.raises(sv.RenderError, match="成片已取消"):
            sv._run(["sleep", "30"], 60, "测试")
        assert time.monotonic() - t0 < 5 and procs[-1].poll() is not None
    finally:
        sv._TL.stop = None


def test_内存护栏_编码线程默认2_env可调() -> None:
    from poc_pharma.shared import short_video as sv
    plan = types.SimpleNamespace(quality="final", fw=1080, fh=1920, fps=30, nfr=90)
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("CONTENT_RENDER_THREADS", raising=False)
        cmd = sv._encoder_cmd(plan, Path("/a.wav"), Path("/o.mp4"))  # type: ignore[arg-type]
        assert cmd[cmd.index("-threads") + 1] == "2" and cmd[cmd.index("-filter_threads") + 1] == "2"
        assert cmd.index("-filter_threads") < cmd.index("-i"), "全局选项放在输入前"
        mp.setenv("CONTENT_RENDER_THREADS", "3")
        assert sv._encoder_cmd(plan, Path("/a.wav"), Path("/o.mp4"))[cmd.index("-threads") + 1] == "3"  # type: ignore[arg-type]
        mp.setenv("CONTENT_RENDER_THREADS", "abc")
        assert sv._threads() == 2


# ═══ Y10 素材与成片读改写不丢更新 ════════════════════════════════════════
def test_Y10_同时上传与删除_删掉的素材不复活_不指向已删文件(racy: _RacyBackend, client: tuple) -> None:
    c, _who = client
    did = c.post("/api/content/drafts", json={"title": "图文"}).json()["id"]
    first = c.post(f"/api/content/drafts/{did}/media", files={"file": ("a.png", cc.PNG, "image/png")}).json()["media"]
    x_file = cs.media_dir(7, did) / first["name"]
    assert x_file.is_file()

    async def _other_tab_deletes_x() -> None:   # 上传读完清单、写之前，另一个标签页把 X 删掉了
        await content_api.delete_media(did, first["id"], user=EMP)

    racy.hooks.append(("media", _other_tab_deletes_x))
    r = c.post(f"/api/content/drafts/{did}/media", files={"file": ("b.png", cc.PNG, "image/png")})
    assert r.status_code == 200, r.text
    ids = [m["id"] for m in racy.rows[did]["media"]]
    assert first["id"] not in ids and ids == [r.json()["media"]["id"]], "已删的素材没有复活"
    assert not x_file.exists()
    assert any(w.startswith("conflict:") for w in racy.writes), "第一次写撞上乐观锁、重读重算后才写进"


async def test_Y10_删素材跨过成片完成_新成片不被旧快照覆盖_作废的产物不留孤儿_正在做的成片叫停(
        racy: _RacyBackend) -> None:
    d = await _with_real_images(2)
    did = d["id"]
    row = racy.rows[did]
    row["kind"] = "video"
    row["video"] = {"spec": {"aspect": "9:16", "shots": [{"media_id": "m_000000000000"},
                                                         {"media_id": "m_000000000001"}]},
                    "render": {"state": "running", "run": "r1", "started_at": "t"}}
    ddir = cs.media_dir(7, did)
    new_mp4 = ddir / "video_0123456789.mp4"
    stop = threading.Event()
    cj._RUNNING[(7, did)] = stop

    async def _render_finishes() -> None:     # 删除读完、写之前，成片恰好完成落库
        new_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        await racy.update(7, did, {"video": {"mp4": f"7/{did}/{new_mp4.name}", "mp4_sha256": "0123456789" * 6,
                                             "render": {"state": "done", "run": "r1"}}}, merge_video=True)

    racy.hooks.append(("media", _render_finishes))
    try:
        out = await content_api.delete_media(did, "m_000000000000", user=EMP)
    finally:
        cj._RUNNING.pop((7, did), None)
    v = racy.rows[did]["video"]
    assert v["mp4"] is None and v["render"] == {}, "按现读的那份作废成片（不是拿旧快照回写·render 不会停在成片中）"
    assert v["spec"]["shots"] == [{"media_id": "m_000000000001"}]
    assert not new_mp4.exists(), "被这次删除作废的新成片文件不留孤儿"
    assert not (ddir / "m_000000000000.png").exists() and (ddir / "m_000000000001.png").is_file()
    assert stop.is_set(), "正在做的成片随之作废 → 叫停"
    assert out["draft"]["video"]["mp4_url"] is None


async def test_Y10_成片完成写库前素材被删_新产物作废_库里保持删除后的样子(
        racy: _RacyBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    cc._fake_modules(monkeypatch, package=False)
    d = await _with_real_images(2)
    did = d["id"]
    await cj.queue_render(7, did, {"shots": [{"media_id": "m_000000000000"}, {"media_id": "m_000000000001"}]})
    claimed = await racy.claim_render(cj._claim_stamp())

    async def _delete_meanwhile() -> None:
        await content_api.delete_media(did, "m_000000000000", user=EMP)

    racy.hooks.append(("video", _delete_meanwhile))   # 成片读完现状、写库之前，员工删了镜头素材
    await cj._run_render(claimed)
    v = racy.rows[did]["video"]
    assert v.get("mp4") is None and v["render"] == {}, v
    assert v["spec"]["shots"] == [{"media_id": "m_000000000001"}], "规格不被成片的旧规格盖回去"
    assert not list(cs.media_dir(7, did).glob("video_*")), "没写进库的新产物不留在盘上"


async def test_Y10_成片前拷素材不覆盖排队期间刚上传的(mem: cc.MemBackend) -> None:
    src = await _with_real_images(1)
    b = await cc._new(EMP, title="用旧素材做视频")
    m0 = {**src["media"][0], "adopt_from": src["id"]}
    b = await cs.update(7, b["id"], {}, media=[m0])
    stale = await cs.get(7, b["id"])                        # 成片认领时拿到的那份
    _png(cs.media_dir(7, b["id"]) / "m_00000000000f.png")
    new = {"id": "m_00000000000f", "kind": "image", "name": "m_00000000000f.png",
           "rel_path": cs.rel_path(7, b["id"], "m_00000000000f.png"), "sha256": "f", "size": 1}
    await cs.update(7, b["id"], {}, media=[*stale["media"], new])   # 排队期间员工又传了一张
    out = await cj._adopt_media(stale)
    ids = [m["id"] for m in mem.rows[b["id"]]["media"]]
    assert ids == ["m_000000000000", "m_00000000000f"], "刚上传的那张没被旧清单盖掉"
    assert out["media"][0]["rel_path"] == cs.rel_path(7, b["id"], "m_000000000000.png")
    assert (cs.media_dir(7, b["id"]) / "m_000000000000.png").is_file()
    assert "adopt_from" not in out["media"][0]


async def test_Y10_按旧版本整份替换素材或排成片_一律拒绝(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    d = await _with_real_images(2)
    old_ts = d["updated_at"]
    await cs.update(7, d["id"], {"title": "别人改了标题"})
    with pytest.raises(cs.InvalidTransitionError):      # 重排素材（按旧版本算的）
        await cs.update(7, d["id"], {}, media=list(reversed(d["media"])), expect_updated_at=old_ts)
    assert [m["id"] for m in mem.rows[d["id"]]["media"]] == ["m_000000000000", "m_000000000001"]
    stale = await cs.get(7, d["id"])
    await cs.update(7, d["id"], {"title": "又改了一次"})

    async def _stale_get(eid: Any, did: Any) -> dict[str, Any]:
        return dict(stale)

    monkeypatch.setattr(cs, "get", _stale_get)
    with pytest.raises(cs.InvalidTransitionError):      # 排成片：规格按旧版本算的
        await cj.queue_render(7, d["id"])
    assert not (mem.rows[d["id"]].get("video") or {}).get("render")


# ═══ Y11 素材被删后导出工程包 ════════════════════════════════════════════
@pytest.mark.skipif(not HAVE_FFMPEG, reason="需要 ffmpeg/ffprobe")
async def test_Y11_成片后删了素材再导出工程包_人话不是500_不留临时目录(
        mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import short_video
    real = short_video.render

    def _small(spec: dict, workdir: str, **kw: Any) -> dict:
        return real({**spec, "short_side": 120, "quality": "draft", "fps": 24}, workdir, **kw)

    monkeypatch.setattr(short_video, "render", _small)
    d = await _with_real_images(2)
    mem.rows[d["id"]]["status"] = "ready"
    await content_api.render_draft(d["id"], content_api.RenderBody(aspect="9:16", music="none"), user=EMP)
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    assert mem.rows[d["id"]]["video"]["render"]["state"] == "done"
    await content_api.delete_media(d["id"], "m_000000000000", user=EMP)   # 自动镜头：成片保留，但素材已删
    with pytest.raises(HTTPException) as ei:
        await content_api.download_package(d["id"], user=EMP)
    assert ei.value.status_code == 400 and ei.value.detail == "素材有变动，请重新成片后再导出"
    assert not (cs.media_dir(7, d["id"]) / "_pkg").exists()
    await content_api.delete_media(d["id"], "m_000000000001", user=EMP)   # 素材全删光也一样是这句
    with pytest.raises(cs.ContentError, match="素材有变动，请重新成片后再导出"):
        await cj.build_package(mem.rows[d["id"]])


async def test_Y11_导出模块的PackageError与中途文件消失_都转成人话(
        mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import timeline_export as te
    cc._fake_modules(monkeypatch, package=False)
    d = await _with_real_images(1)
    await cj.queue_render(7, d["id"])
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    for boom in (te.PackageError("第 1 个片段的素材不存在：m_000000000000.png"), FileNotFoundError("/srv/x")):
        def _raise(*a: Any, _b: Exception = boom) -> str:
            raise _b
        monkeypatch.setattr(te, "build_package", _raise)
        with pytest.raises(cs.ContentError) as ei:
            await cj.build_package(mem.rows[d["id"]])
        assert str(ei.value) == "素材有变动，请重新成片后再导出" and "/" not in str(ei.value)


# ═══ G16 成片失败的人话 ════════════════════════════════════════════════
def test_G16_规格错误保留人话_文件名换成上传时的名字_技术细节一律通用话() -> None:
    d = {"media": [{"name": "m_00000000000a.png", "label": "门店照片.png"}, {"name": "m_00000000000b.mp4"}]}
    t = cj.spec_error_text
    assert t("图片打不开（请用 JPG/PNG/WebP/HEIC）：m_00000000000a.png", d) == "图片打不开（请用 JPG/PNG/WebP/HEIC）：门店照片.png"
    assert t("视频读不出来：m_00000000000b.mp4", d) == "视频读不出来：未命名素材"
    assert t("图片像素太多，请压缩后再传：evil_/etc/passwd", d) == "图片像素太多，请压缩后再传：未命名素材", "不在素材表的名字绝不回显"
    assert t("第 2 个镜头的素材不存在：m_00000000000a.png", d) == "有素材文件找不到了，请重新上传"
    assert t("镜头最多 30 个", d) == "镜头最多 30 个"
    assert t("成片总长不能超过 180 秒", d) == "成片总长不能超过 180 秒"
    for tech in ("short_side 必须是 120~2160 之间的偶数", "第 1 个镜头的 focus 必须是 [x, y]",
                 "第 1 个镜头的类型只能是 image 或 video", "第 1 个镜头的素材必须是绝对路径", "片尾时长必须是数字",
                 "规格必须是对象", "完全没见过的新错误"):
        assert t(tech, d) == "成片失败，请稍后重试", tech


def test_G16_人话模板与成片模块的原句逐字对得上() -> None:
    src = (ROOT / "poc_pharma/shared/short_video.py").read_text(encoding="utf-8")
    for tpl in cj._SPEC_HUMAN:
        head = tpl.split("{")[0]
        assert head in src, tpl
    for raw in cj._RENDER_HUMAN:
        assert f'"{raw}"' in src, raw


async def test_G16_真成片_图片坏了_失败原因说清是哪张_处理错误按表给人话(
        mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    if not HAVE_FFMPEG:
        pytest.skip("需要 ffmpeg")
    from poc_pharma.shared import short_video as sv
    d = await cc._with_image()       # PNG 头 + 全零 = 坏图
    mem.rows[d["id"]]["media"][0]["label"] = "门店照片.png"
    await cj.queue_render(7, d["id"])
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    r = mem.rows[d["id"]]["video"]["render"]
    assert r["state"] == "failed" and r["error"] == "图片打不开（请用 JPG/PNG/WebP/HEIC）：门店照片.png", r
    for raw, want in (("视频素材解码失败", "有视频素材读不出来，请换一个视频文件后重新成片"),
                      ("视频编码失败", "成片失败，请稍后重试")):
        def _boom(spec: dict, workdir: Any, progress: Any = None, stop: Any = None, _r: str = raw) -> dict:
            raise sv.RenderError(_r, "/srv/secret/path.log")
        monkeypatch.setattr(cj, "_call_render", _boom)
        await cj.queue_render(7, d["id"])
        await cj._run_render(await mem.claim_render(cj._claim_stamp()))
        r = mem.rows[d["id"]]["video"]["render"]
        assert r["error"] == want and "/srv" not in r["error"], (raw, r)


# ═══ G17 / G18 ═══════════════════════════════════════════════════════
async def test_G17_ffprobe超时_杀掉进程不留孤儿(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cj, "PROBE_TIMEOUT_S", 0.3)
    real = asyncio.create_subprocess_exec
    got: list[Any] = []

    async def _slow(*_a: Any, **kw: Any) -> Any:
        p = await real("sleep", "30", stdout=kw.get("stdout"), stderr=kw.get("stderr"))
        got.append(p)
        return p

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _slow)
    t0 = time.monotonic()
    assert await cj._probe(tmp_path / "x.mp4", "video") == (None, None, None)
    assert time.monotonic() - t0 < 6
    assert got and got[0].returncode is not None, "超时的 ffprobe 已被杀掉"


async def test_G18_残留清扫_只清服务端临时件_客户素材与成片不碰_发布中的转码图不碰(
        mem: cc.MemBackend) -> None:
    a, b, c3 = (await cc._new(), await cc._new(), await cc._new())
    mem.rows[c3["id"]]["results"] = {"publishing": True}
    old = time.time() - 3 * 24 * 3600
    da, db, dc = (cs.media_dir(7, x["id"]) for x in (a, b, c3))
    junk = [da / "_render", da / "_pkg", da / ".share_ab12cd34.zip", da / "pub_0123456789_ig.jpg"]
    keep = [da / "m_000000000001.png", da / "video_0123456789.mp4", da / "share_pack.zip",
            db / "_render", dc / "pub_0123456789_tt.jpg", da / "_render_not_ours"]
    for p in junk + keep:
        if p.suffix:
            p.write_bytes(b"x")
        else:
            p.mkdir()
            (p / "f").write_bytes(b"x")
    for p in junk + keep:
        if p.parent == db:
            continue                    # b 的 _render 是新的
        os.utime(p, (old, old))
    orphan = cs.content_root() / "7" / "999"
    orphan.mkdir()
    (orphan / ".share_ffffffff.zip").write_bytes(b"x")
    os.utime(orphan / ".share_ffffffff.zip", (old, old))
    cj._RUNNING[(7, a["id"])] = threading.Event()
    try:
        n1 = await cj.sweep_residue()
        assert (da / "_render").exists() and (da / "_pkg").exists(), "本进程正在成片的草稿：临时目录不碰"
    finally:
        cj._RUNNING.pop((7, a["id"]), None)
    n2 = await cj.sweep_residue()
    assert n1 + n2 == 5 and n2 == 2, (n1, n2)
    for p in junk:
        assert not p.exists(), p
    for p in keep:
        assert p.exists(), p
    assert not (orphan / ".share_ffffffff.zip").exists() and orphan.is_dir(), "孤儿目录只清临时件、不整删"


async def test_G18_清旧成片时连带清掉没登记的发布转码图(mem: cc.MemBackend) -> None:
    d = await cc._new()
    ddir = cs.media_dir(7, d["id"])
    for n in ("pub_0123456789_ig.jpg", "pub_abcdefabcd_tt.jpg", "m_000000000001.png"):
        (ddir / n).write_bytes(b"x")
    row = {**mem.rows[d["id"]], "results": {"pub_files": ["pub_abcdefabcd_tt.jpg"]},
           "media": [{"name": "m_000000000001.png"}]}
    cj._cleanup_outputs(ddir, row)
    assert not (ddir / "pub_0123456789_ig.jpg").exists()
    assert (ddir / "pub_abcdefabcd_tt.jpg").exists() and (ddir / "m_000000000001.png").exists()


async def test_G18_成片期间草稿被删_目录不会被重新建出来_失败也不留_render(
        mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    d = await cc._with_image()
    did = d["id"]

    def _deleted_midway(spec: dict, workdir: str) -> dict:
        mem.rows.pop(did)                                   # 员工这时把草稿删了（连目录）
        shutil.rmtree(cs.media_dir(7, did, create=False), ignore_errors=True)
        w = Path(workdir)
        w.mkdir(parents=True, exist_ok=True)                # 真成片模块会这样把目录重新建出来
        (w / "out.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
        return {"mp4": "out.mp4", "timeline": {"fps": 30}}

    _fake_sv(monkeypatch, _deleted_midway)
    await cj.queue_render(7, did)
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    assert not cs.media_dir(7, did, create=False).exists(), "已删草稿的目录不再被建出来"

    d2 = await cc._with_image()

    def _fails(spec: dict, workdir: str) -> dict:
        (Path(workdir) / "half.mp4").write_bytes(b"x")
        raise RuntimeError("boom")

    _fake_sv(monkeypatch, _fails)
    await cj.queue_render(7, d2["id"])
    await cj._run_render(await mem.claim_render(cj._claim_stamp()))
    assert mem.rows[d2["id"]]["video"]["render"]["state"] == "failed"
    assert not (cs.media_dir(7, d2["id"]) / "_render").exists(), "失败也清掉 _render/"
    assert (cs.media_dir(7, d2["id"]) / "m_00000000000a.png").is_file()


# ═══ 素材包 / 工程包硬闸 + 手动渠道出包前复查 ═══════════════════════════
async def _approved_manual(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch, body: str) -> dict[str, Any]:
    from poc_pharma.shared import kb_tool
    monkeypatch.setattr(kb_tool, "_rx_names_cache", {"某品"})
    d = await cc._new(body=body)                          # 抖音 + 小红书 = 只有手动渠道
    res = await pa.submit(EMP, d["id"])
    assert res.get("ok"), res
    await pa._run(cc._row(100, mem.rows[d["id"]]), approved=True, by="王老板")
    assert mem.rows[d["id"]]["status"] == "approved"
    return mem.rows[d["id"]]


async def test_手动渠道_出素材包前重跑确定性规则_名单变了就拒_不调审查员(
        mem: cc.MemBackend, tickets: list, notes: list, marks: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_tool
    row = await _approved_manual(mem, monkeypatch, "秋季新品 特价 ¥25，欢迎来店。")
    assert (await cj.build_share_pack(dict(row))).is_file(), "批准时规则照旧：素材包照出"
    called: list[str] = []

    async def _rv(q: str, r: str) -> str:
        called.append(q)
        return r

    monkeypatch.setattr(pg, "_reviewer_call", _rv)
    monkeypatch.setattr(kb_tool, "_rx_names_cache", None)       # 批准后受管制品名单读不到了 → 任何价格从严拦
    with pytest.raises(cs.InvalidTransitionError, match="发布前复查没有通过"):
        await cj.build_share_pack(dict(row))
    with pytest.raises(HTTPException) as ei:
        await content_api.download_share_pack(row["id"], user=EMP)
    assert ei.value.status_code == 409 and ei.value.detail == content_api.MSG["guard_failed"]
    assert called == [], "出包前复查不调审查员（不扣积分）"


async def test_手动渠道_审查员不可用不算拦_成片和设置对不上算拦(
        mem: cc.MemBackend, tickets: list, notes: list, marks: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    row = await _approved_manual(mem, monkeypatch, "秋季新品到店，欢迎来看看。")
    monkeypatch.setenv("FF_OUTPUT_REVIEWER", "0")
    assert (await cj.build_share_pack(dict(row))).is_file()
    stale = {**row, "kind": "video", "video": {"spec": {"aspect": "9:16"}, "mp4": "7/1/video_0123456789.mp4",
                                               "rendered_spec": "旧的"}}
    with pytest.raises(cs.InvalidTransitionError):
        await cj.build_share_pack(stale)


async def test_文件端点_素材包也过闸_复查没过或状态不对就404(
        mem: cc.MemBackend, tickets: list, notes: list, marks: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    row = await _approved_manual(mem, monkeypatch, "秋季新品到店，欢迎来看看。")
    did = row["id"]
    assert mem.rows[did]["results"].get("share_pack"), "批准时已出过素材包并登记"
    resp = await content_api.draft_file(did, "share_pack.zip", user=EMP)
    assert Path(resp.path).name == "share_pack.zip"
    mem.rows[did]["results"]["channels"]["douyin"] = {"state": "failed", "kind": "guard_blocked"}
    with pytest.raises(HTTPException) as ei:
        await content_api.draft_file(did, "share_pack.zip", user=EMP)
    assert ei.value.status_code == 404, "复查没过：任何状态都不给已登记的素材包"
    mem.rows[did]["results"]["channels"]["douyin"] = {"state": "manual"}
    mem.rows[did]["status"] = "draft"
    with pytest.raises(HTTPException) as ei:
        await content_api.draft_file(did, "share_pack.zip", user=EMP)
    assert ei.value.status_code == 404, "改回草稿后旧素材包也拿不到"


async def test_工程包_复查没过就拒_文件端点同样拒(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    d = await cc._with_image()
    did = d["id"]
    ddir = cs.media_dir(7, did)
    (ddir / "package.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    mem.rows[did]["video"] = {"mp4": f"7/{did}/video_0123456789.mp4", "timeline": f"7/{did}/timeline_0123456789.json",
                              "package": f"7/{did}/package.zip", "package_for": "x", "mp4_sha256": "x"}
    assert (await content_api.draft_file(did, "package.zip", user=EMP)).status_code == 200
    mem.rows[did]["results"] = {"channels": {"facebook": {"state": "failed", "kind": "guard_blocked"}}}
    with pytest.raises(HTTPException) as ei:
        await content_api.download_package(did, user=EMP)
    assert ei.value.status_code == 409 and ei.value.detail == content_api.MSG["guard_failed"]
    with pytest.raises(HTTPException) as ei:
        await content_api.draft_file(did, "package.zip", user=EMP)
    assert ei.value.status_code == 404


# ═══ 工程包 README 三语 ════════════════════════════════════════════════
def test_工程包README补马来语_与手机素材包同样三语(tmp_path: Path) -> None:
    from poc_pharma.shared import timeline_export as te
    from poc_pharma.tests.unit.test_timeline_export_1018 import _synthetic
    tl = _synthetic(tmp_path)
    z = zipfile.ZipFile(te.build_package(tl, [], tmp_path / "out"))
    readme = z.read("README.txt").decode("utf-8")
    assert readme.startswith("﻿") and "\r\n" in readme
    for must in ("【剪辑工程包 · 说明】", "[Edit Package - Read Me]", "[Pakej Suntingan - Baca Saya]",
                 "Nyahzip", "File -> Import -> Timeline", "subtitles.srt", "had rasmi", "1080 x 1920",
                 "25 fps", "00:00:00:00", "Rujukan suntingan kasar"):
        assert must in readme, must
    assert readme.count("=" * 60) == 2
    tl2 = {**tl, "outputs": {}}
    readme2 = zipfile.ZipFile(te.build_package(tl2, [], tmp_path / "out2")).read("README.txt").decode("utf-8")
    for line in ("粗剪参考片", "Rough-cut reference", "Rujukan suntingan kasar"):
        assert line not in readme2, ("没有参考片时三段的清单里都不列它", line)
    assert "[Cara menyiar]" in cj._README, "手机素材包本来就是三语（对照基准）"


# ═══ 新界面文字三语 ════════════════════════════════════════════════════
def test_新界面文字都有英文和马来语_不重复登记() -> None:
    want = [*cj._SPEC_HUMAN, *set(cj._RENDER_HUMAN.values()), cj._UNNAMED, "素材有变动，请重新成片后再导出",
            "有素材文件找不到了，请重新上传", "成片失败，请稍后重试"]
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        src = (ROOT / "frontend/src" / name).read_text(encoding="utf-8")
        keys = cc._ui_keys(name)
        for s in want:
            assert s in keys, (name, s)
            assert src.count(json.dumps(s, ensure_ascii=False) + ":") == 1, (name, "重复键", s)
        for s in want:      # 句型的占位符译文里也要有
            for ph in re.findall(r"\{\w+\}", s):
                line = next(ln for ln in src.splitlines() if ln.strip().startswith(json.dumps(s, ensure_ascii=False)))
                assert line.count(ph) == 2, (name, s)
