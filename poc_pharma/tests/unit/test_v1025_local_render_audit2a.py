"""a 锁（本机出片·服务器侧）：
E-01 请求体上限中间件放行分片回传 / 代理上传（走 main.app 真中间件）·B-01 应用端交回的字幕只过发布安全闸不入库、字幕与
封面由服务器按规格重做、终版没参照预览时成片状态明说·E-03 旧领单 / 旧任务号写不进新派单（render_mark 任务号条件）·E-04
分片回传续租约·E-23 交卷核对期间续租标「归位中」不改派·C 规格建不出来又要扣分 → 标失败不悄悄交服务器·A-1 代理收尾少一
片暂存留着回缺哪几片续传。

应用端用假客户端模拟（不改 Electron）；数据库用内存假后端；要 ffmpeg 的用例标 needs_ff。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import io
import json
import re
import shutil
from collections.abc import AsyncIterator
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from poc_pharma import dashboard_api, local_render_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import local_media as lm
from poc_pharma.shared import local_render as lr
from poc_pharma.shared import short_video as sv
from poc_pharma.shared.timeline_export import format_srt
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_local_render as base
from poc_pharma.tests.unit import test_v1020_local_render_media as lmt
from poc_pharma.tests.unit import test_v1020_local_render_verify as vf

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")
mem = cc.mem
env = base.env
EMP = cc.EMP
rnd = base.rnd
ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
MB = 1024 * 1024
JOB_URL = "/api/local-render/drafts/12/jobs/rj_" + "a" * 20
PROXY_URL = "/api/content/drafts/12/local-media/m_" + "b" * 12


@pytest.fixture(autouse=True)
def _cpu(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """与 test_v1020_local_render_verify 同一套：CPU 出片、低清预览 240。"""
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    monkeypatch.setattr(cj, "PREVIEW_SHORT", 240)


@pytest.fixture(scope="module")
def pics(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("lr2a_pics")
    out = {}
    for k in ("a", "b", "c"):
        vf._img(d / f"{k}.png", k)
        out[k] = d / f"{k}.png"
    return out


@pytest.fixture(scope="module")
def clips(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """原片 + 合规代理（与 test_v1020_local_render_media 同款·真 ffmpeg 造）。"""
    if not HAVE_FF:
        pytest.skip("需要 ffmpeg/ffprobe")
    d = tmp_path_factory.mktemp("lr2a_clips")
    for name, size in (("orig", "1280x720"), ("proxy", "640x360")):
        lmt._ff("-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration=3", "-f", "lavfi", "-i", "sine=duration=3",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-movflags", "+faststart",
                str(d / f"{name}.mp4"))
    return {p.stem: p for p in d.glob("*.mp4")}


async def _stream(b: bytes) -> AsyncIterator[bytes]:
    yield b


async def _get(did: int) -> dict[str, Any]:
    d = await cs.get(7, did)
    assert d is not None
    return d


async def _dispatched(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, agents: int = 1) -> tuple[list[dict[str, Any]],
                                                                                                        dict[str, Any]]:
    """n 台电脑 + 一条终版派到其中一台（服务器有全部原片）。返回 (电脑列表, 草稿行)。"""
    base.fake_server_render(monkeypatch)
    ags = [await base.new_agent(EMP, f"电脑{i}") for i in range(agents)]
    d = await base.img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await base.claim_and_run(cc_mem_of(env))
    assert rnd(row)["where"] == "desktop"
    return ags, row


def cc_mem_of(env: dict[str, Any]) -> cc.MemBackend:
    return env["agents"].mem


def _holder(ags: list[dict[str, Any]], row: dict[str, Any]) -> dict[str, Any]:
    return next(a for a in ags if a["agent_id"] == rnd(row)["agent"])


def _online(env: dict[str, Any], ags: list[dict[str, Any]]) -> None:
    """这些电脑此刻都在线（心跳刚到）——拨过时钟后不至于被当离线。"""
    for a in ags:
        env["agents"].rows[a["agent_id"]]["seen_at"] = env["clock"][0]


# ══ E-01 请求体上限中间件 ═══════════════════════════════════════════════════
def test_e01_真中间件_分片回传与代理上传放行到91MB_其余路径仍2MB() -> None:
    from poc_pharma.main import app
    c = TestClient(app)
    big = [f"{JOB_URL}/out/enc_e0.mp4/0", f"{JOB_URL}/out/enc_h265_10.mp4/7", f"{JOB_URL}/out/cover.jpg/0",
           f"{JOB_URL}/out/subs.srt/1", f"{PROXY_URL}/proxy/0", f"{PROXY_URL}/proxy/12",
           "/api/content/drafts/12/uploads/u_" + "a" * 24 + "/chunks/0"]
    for p in big:
        for cl in (2 * MB + 1, 32 * MB, 91 * MB):          # 2MB+1 = 原来被全局上限拦死的边界；32MB = 真实每片；91MB = 上限
            r = c.post(p, headers={"content-length": str(cl)}, content=b"")
            assert r.status_code != 413, (p, cl, r.status_code, r.text)
        r = c.post(p, headers={"content-length": str(91 * MB + 1)}, content=b"")
        assert r.status_code == 413, (p, r.status_code)
    small = [f"{JOB_URL}/out/enc_e0.mp4", f"{JOB_URL}/out/evil.bin/0", f"{JOB_URL}/out/enc_e0.mp4/x",
             "/api/local-render/drafts/12/jobs/rj_short/out/enc_e0.mp4/0", f"{JOB_URL}/complete", f"{JOB_URL}/accept",
             f"{PROXY_URL}/proxy", f"{PROXY_URL}/proxy/complete", f"{PROXY_URL}/thumb", "/api/content/drafts/12/local-media",
             "/api/local-render/agents"]
    for p in small:
        r = c.post(p, headers={"content-length": str(2 * MB + 1)}, content=b"")
        assert r.status_code == 413, (p, r.status_code)


async def test_e01_中间件函数_边界逐字节() -> None:
    import poc_pharma.main as m

    class _Req:
        method = "POST"
        headers: dict[str, str] = {}
        url = type("U", (), {"path": ""})()

    async def _next(_req: Any) -> str:
        return "passed"

    for p in (f"{JOB_URL}/out/enc_e0.mp4/0", f"{PROXY_URL}/proxy/3"):
        _Req.url = type("U", (), {"path": p})()
        _Req.headers = {"content-length": str(m._MAX_CONTENT_CHUNK_BYTES)}
        assert await m._limit_body_size(_Req(), _next) == "passed", p
        _Req.headers = {"content-length": str(m._MAX_CONTENT_CHUNK_BYTES + 1)}
        assert (await m._limit_body_size(_Req(), _next)).status_code == 413, p
    assert m._MAX_CONTENT_CHUNK_BYTES == 91 * MB and lr.CHUNK_MAX == 90 * MB
    src = (ROOT / "poc_pharma/main.py").read_text(encoding="utf-8")
    assert "_LOCAL_RENDER_CHUNK_PATH" in src and "_LOCAL_PROXY_CHUNK_PATH" in src


# ══ B-01 字幕 / 封面 ════════════════════════════════════════════════════════
@pytest.fixture
def rx_names(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _names() -> set[str]:
        return {"管制品X"}

    from poc_pharma.shared import kb_tool
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)


LINES = [["第一行字幕", "第二行字幕"], ["第三行字幕"]]


async def _lines_draft(pics: dict[str, Path]) -> dict[str, Any]:
    shots = [{"media_id": "m_000000000001", "dur": 1.6, "lines": LINES[0]},
             {"media_id": "m_000000000002", "dur": 1.6, "lines": LINES[1]}]
    return await vf._draft(pics, shots=shots)


@needs_ff
async def test_b01_应用端交回含受管制品价格的字幕_整份拒收_记skip_成片不入库(env: dict[str, Any], mem: cc.MemBackend,
                                                                pics: dict[str, Path], tmp_path: Path,
                                                                rx_names: None) -> None:
    a = await base.new_agent(EMP, "改过的应用端")
    await _lines_draft(pics)
    row = await vf._dispatch(mem)
    job, payload = await vf._take(a, row)
    files = vf._agent_render(payload, vf._refs(row, pics), tmp_path / "agent")
    bad = tmp_path / "subs.srt"
    bad.write_text("1\n00:00:00,350 --> 00:00:01,480\n管制品X 现价 ¥99 一盒 到店即买\n", encoding="utf-8")
    files["subs.srt"] = bad
    await vf._upload(a["agent"], row["id"], job, files)
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(a["agent"], row["id"], job, {})
    assert ei.value.status == 422 and str(ei.value) == lr.MSG["srt_rejected"]
    d = await _get(row["id"])
    r = d["video"]["render"]
    assert not d["video"].get("mp4") and not d["video"].get("srt"), "成片 / 字幕都不入库"
    assert a["agent"]["agent_id"] in r["skip"] and r["state"] == "running", "这台不再接这条，重新找归宿"
    assert not (lr.staging_root() / "7" / job).exists()
    for f in (cs.media_dir(7, row["id"])).iterdir():
        assert "管制品X" not in (f.read_text(encoding="utf-8", errors="ignore") if f.suffix == ".srt" else "")


async def test_b01_字幕解析与安全闸_只调规则不调审查员(rx_names: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = "1\n00:00:00,350 --> 00:00:01,480\n第一行\n第二行\n\n2\n00:00:01,500 --> 00:00:03,000\n管制品X 特惠 RM120\n\n"
    assert lr.srt_texts(raw) == ["第一行\n第二行", "管制品X 特惠 RM120"]
    assert lr.srt_texts("随便一行\n没有时间码") == ["随便一行\n没有时间码"], "不是标准 SRT 也照查"
    called: list[str] = []
    from poc_pharma.shared import publish_guard as pg

    async def _rv(q: str, r: str) -> str:
        called.append(q)
        return r

    monkeypatch.setattr(pg, "_reviewer_call", _rv)
    p = tmp_path / "s.srt"
    p.write_text(raw, encoding="utf-8")
    assert not await lr.srt_passes_guard(p, {"lang": "zh", "channels": ["douyin"], "eid": 7})
    p.write_text("1\n00:00:00,000 --> 00:00:01,000\n今天天气不错\n", encoding="utf-8")
    assert await lr.srt_passes_guard(p, {"lang": "zh", "channels": ["douyin"], "eid": 7})
    assert called == [], "只看确定性规则，不花审查员那一次调用"
    p.write_bytes(b"\xff\xfe\x00bad")
    assert not await lr.srt_passes_guard(p, {"lang": "zh"}), "读不了 = 不收（失败从严）"


@needs_ff
async def test_b01_字幕由服务器按规格生成_与应用端成片引擎逐字节同口径_封面服务器抽帧不收应用端JPEG(
        env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path], tmp_path: Path) -> None:
    a = await base.new_agent(EMP, "小陈的笔记本")
    await _lines_draft(pics)
    row = await vf._dispatch(mem)
    job, payload = await vf._take(a, row)
    assert [s.get("lines") for s in payload["spec"]["shots"]] == LINES
    files = vf._agent_render(payload, vf._refs(row, pics), tmp_path / "agent")
    engine_srt = files["subs.srt"].read_text(encoding="utf-8")     # 同一个成片引擎出的字幕（假应用端 = 老实的应用端）
    assert "第一行字幕" in engine_srt and "第三行字幕" in engine_srt
    poison = io.BytesIO()
    Image.new("RGB", (720, 720), (255, 0, 0)).save(poison, "JPEG")   # 应用端交一张画了别的东西的封面
    (tmp_path / "cover.jpg").write_bytes(poison.getvalue())
    files["cover.jpg"] = tmp_path / "cover.jpg"
    await vf._upload(a["agent"], row["id"], job, files)
    out = await lr.complete(a["agent"], row["id"], job, {"encoder": "h264_nvenc"})
    assert out == {"ok": True, "verify": "none"}
    d = await _get(row["id"])
    v = d["video"]
    assert v["render"]["state"] == "done" and v["render"]["desktop_unverified"] is True and v["render"]["verify"] == "none"
    assert "completing" not in v["render"]
    srt_p = cs.safe_file(7, row["id"], str(v["srt"]).rsplit("/", 1)[-1], d)
    assert srt_p is not None
    server_srt = srt_p.read_text(encoding="utf-8")
    assert server_srt == engine_srt, "服务器按规格生成的字幕 = 成片引擎烧进画面的那份（同一套时间轴）"
    rspec, _s, _p = await lr.build_job(d)
    assert server_srt == format_srt(lr.caption_timeline(rspec, lr.plan_fps(rspec, v["out"])))
    cover_p = cs.safe_file(7, row["id"], str(v["cover"]).rsplit("/", 1)[-1], d)
    assert cover_p is not None and cover_p.read_bytes() != poison.getvalue(), "不收应用端的封面"
    with Image.open(cover_p) as im:
        assert im.format == "JPEG" and im.size == (720, 720) and "exif" not in im.info
        px = im.convert("RGB").resize((1, 1)).getpixel((0, 0))
    assert not (px[0] > 200 and px[1] < 40 and px[2] < 40), "封面是从核对过的成片里抽的帧，不是应用端那张红图"
    assert v["cover_sha256"] == hashlib.sha256(cover_p.read_bytes()).hexdigest()
    from poc_pharma.shared import publish_guard
    assert not publish_guard.video_stale(d)
    assert lr.public_render(v["render"])["desktop_unverified"] is True, "界面看得到这个标记"


@needs_ff
async def test_b01_应用端不交字幕封面_服务器照样出_没有字幕的规格字幕为空(env: dict[str, Any], mem: cc.MemBackend,
                                                                pics: dict[str, Path], tmp_path: Path) -> None:
    a = await base.new_agent(EMP)
    await vf._draft(pics)                                    # 没有任何字幕
    row = await vf._dispatch(mem)
    job, payload = await vf._take(a, row)
    files = vf._agent_render(payload, vf._refs(row, pics), tmp_path / "agent")
    files = {k: p for k, p in files.items() if k.startswith("enc_")}
    await vf._upload(a["agent"], row["id"], job, files)
    await lr.complete(a["agent"], row["id"], job, {})
    v = (await _get(row["id"]))["video"]
    assert v["render"]["state"] == "done" and v["srt"] is None and v["cover"], "封面服务器自己抽；没字幕就没有字幕文件"


def _png(p: Path, color: tuple[int, int, int]) -> Path:
    Image.new("RGB", (640, 480), color).save(p)
    return p


@pytest.mark.parametrize("case", ["lines", "caption", "captions", "clamp"])
def test_b01_字幕时间轴与成片引擎_plan逐条一致(case: str, tmp_path: Path) -> None:
    a_, b_ = _png(tmp_path / "a.png", (10, 20, 30)), _png(tmp_path / "b.png", (200, 100, 0))
    if case == "lines":
        spec: dict[str, Any] = {"fps": 25, "aspect": "9:16", "short_side": 720,
                                "shots": [{"path": str(a_), "kind": "image", "dur": 2.4, "lines": ["一", "二", "三"]},
                                          {"path": str(b_), "kind": "image", "dur": 3.0, "lines": [" 四 "]}],
                                "end_card": {"title": "品牌", "subtitle": "", "dur": 3.0}}
    elif case == "caption":
        spec = {"fps": "29.97", "aspect": "1:1", "shots": [{"path": str(a_), "kind": "image", "dur": 1.6, "caption": "旧字幕"},
                                                          {"path": str(b_), "kind": "image", "dur": 1.6, "caption": " 第二个 \n\n换行 "}]}
    elif case == "captions":
        spec = {"fps": 30, "aspect": "16:9", "shots": [{"path": str(a_), "kind": "image", "dur": 4.0, "lines": ["不该出现"]}],
                "captions": [{"start": 0.2, "end": 1.0, "text": "显式一"}, {"start": 0.9, "end": 2.5, "text": "显式二"},
                             {"start": 2.5, "end": 2.55, "text": "太短"}, {"start": 3.0, "end": 9.0, "text": "超尾"}]}
    else:
        spec = {"fps": 24, "aspect": "9:16", "shots": [{"path": str(a_), "kind": "image", "dur": 25.0, "lines": ["长镜头"]},
                                                      {"path": str(b_), "kind": "image", "dur": 0.4, "lines": ["短镜头"]}]}
    plan = sv._plan(spec)
    want = format_srt([{"start": plan.secs(c.start), "end": plan.secs(c.end), "text": c.text} for c in plan.caps])
    fps = lr.plan_fps(spec)
    assert fps == plan.fps
    assert format_srt(lr.caption_timeline(spec, fps)) == want, case
    if case == "captions":
        assert "不该出现" not in want and "太短" not in want and "显式二" in want


def test_b01_帧率模式服务器定不了时用核对回读的帧率() -> None:
    assert lr.plan_fps({"fps": "source"}, {"fps": "30000/1001"}) == Fraction(30000, 1001)
    assert lr.plan_fps({"fps": "auto"}, {}) == Fraction(30)
    assert lr.plan_fps({"fps": "29.97"}, {"fps": "25/1"}) == Fraction(30000, 1001), "规格里有具体帧率就按规格"
    assert lr.cover_time({"shots": [{"dur": 1.6}, {"dur": 3}]}) == 0.8 and lr.cover_time({}) == 0.0


def test_b01_前端老板预览确认页提示_三语_文案无禁词() -> None:
    tsx = (SRC / "ContentCenter.tsx").read_text(encoding="utf-8")
    msg = lr.MSG["desktop_unverified"]
    assert f't("{msg}")' in tsx and 'render?.desktop_unverified' in tsx and 'desktop_unverified?: boolean' in tsx
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        dic = (SRC / name).read_text(encoding="utf-8")
        for s in (msg, lr.MSG["srt_rejected"]):
            assert f'"{s}":' in dic, (name, s)
    assert "completing" not in lr._PRIVATE_RENDER_KEYS and "verify" not in lr._PRIVATE_RENDER_KEYS
    assert "desktop_unverified" not in lr._PRIVATE_RENDER_KEYS


# ══ E-03 任务号条件 ═════════════════════════════════════════════════════════
async def test_e03_render_mark_任务号条件_SQL与白名单(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = cc._SqlConn()

    @contextlib.asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield conn

    import poc_pharma.db.db_client as dbc
    monkeypatch.setattr(dbc, "get_connection", _gc)
    monkeypatch.setattr(cs, "_DDL_DONE", True)
    be = cs._PgBackend()
    await be.render_mark(7, 1, "r1", "t0", {"progress": 50}, expect={"job": "rj_x"})
    sql = conn.sql[-1]
    assert "AND COALESCE(video->'render'->>'job', '') = $6" in sql and sql.rstrip().endswith("RETURNING id")
    await be.render_mark(7, 1, "r1", "t0", {"progress": 50})
    assert "'job'" not in conn.sql[-1], "不带 expect = SQL 逐字节同以前"
    with pytest.raises(ValueError):
        await be.render_mark(7, 1, "r1", "t0", {"progress": 50}, expect={"state'; DROP TABLE x; --": "x"})
    assert cs.render_expect_items({"job": None, "agent": "ra_1"}) == [("job", ""), ("agent", "ra_1")]
    assert cs.RENDER_EXPECT_KEYS == frozenset({"job", "agent", "where"})


async def test_e03_探针1时序_旧领单写不进新派单_不再多等11分钟(env: dict[str, Any], mem: cc.MemBackend,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    ags, row = await _dispatched(env, monkeypatch, agents=2)
    first = _holder(ags, row)
    job1 = rnd(row)["job"]
    snap = await lr.job_for(first["agent"], row["id"], job1)      # A 过了 job_for，还没写
    env["clock"][0] += lr.ACCEPT_S + 1
    _online(env, ags)
    await lr.reap_once()                                            # 领单超时 → 派给 B（新任务号·accepted_at=None）
    r2 = rnd(await _get(row["id"]))
    assert r2["where"] == "desktop" and r2["agent"] != first["agent_id"] and r2["job"] != job1 and r2["accepted_at"] is None
    t = lr.now_s()
    assert not await lr._mark(snap, {"accepted_at": int(t), "lease_until": int(t + lr.LEASE_S)}, same_job=True), \
        "回放 A 的领单写入：任务号对不上，落空"
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.accept(first["agent"], row["id"], job1)
    assert ei.value.status == 409
    with pytest.raises(lr.LocalRenderError):
        await lr.job_beat(first["agent"], row["id"], job1, 0.5)
    r3 = rnd(await _get(row["id"]))
    assert r3["accepted_at"] is None and r3["job"] == r2["job"] and r3.get("lease_until") is None, "B 的派单干干净净"
    env["clock"][0] += lr.LEASE_S + 1
    _online(env, ags)
    await lr.reap_once()                                            # B 也没领：按「领单超时」换人，不是「断开等同一台 600 秒」
    r4 = rnd(await _get(row["id"]))
    assert r4.get("wait_reason") != "offline", r4
    assert r4["where"] == "wait" and r4["wait_reason"] == "confirm", "两台都没领 → 问员工要不要服务器出（hosted）"


async def test_e03_旧任务号的成片归位被拒_终版与预览(env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch,
                                              tmp_path: Path) -> None:
    ags, row = await _dispatched(env, monkeypatch, agents=2)
    first = _holder(ags, row)
    snap = await lr.job_for(first["agent"], row["id"], rnd(row)["job"])
    env["clock"][0] += lr.ACCEPT_S + 1
    _online(env, ags)
    await lr.reap_once()                                            # 改派给 B
    assert rnd(await _get(row["id"]))["job"] != rnd(snap)["job"]
    work = tmp_path / "w"
    work.mkdir()
    (work / "video.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    rspec, spec_store, _p = await lr.build_job(snap)
    res = {"mp4": str(work / "video.mp4"), "duration": 3.0, "encodes": {}}
    assert await cj._install_outputs(snap, res, work, rspec, spec_store, {**rnd(snap), "verify": "none"}) is False
    assert not (await _get(row["id"]))["video"].get("mp4") and (work / "video.mp4").is_file(), "产物不动、库里不动"
    assert await cj._install_preview(snap, res, work, {**rnd(snap), "mode": "preview"}, {}, where="desktop") is False
    assert not (await _get(row["id"]))["video"].get("preview")
    r = rnd(await _get(row["id"]))
    assert r["state"] == "running" and r["where"] == "desktop", "B 的派单没被影响"


# ══ E-04 分片回传续租约 ═════════════════════════════════════════════════════
async def test_e04_每传成一片续一次租约_上传几分钟不另发心跳也不算断开(env: dict[str, Any], mem: cc.MemBackend,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    ags, row = await _dispatched(env, monkeypatch)
    a = ags[0]["agent"]
    job = rnd(row)["job"]
    await lr.accept(a, row["id"], job)
    lease0 = rnd(await _get(row["id"]))["lease_until"]
    monkeypatch.setattr(lr, "CHUNK_MAX", 1024)
    env["clock"][0] += lr.LEASE_S - 5
    st = await lr.out_start(a, row["id"], job, "enc_e0.mp4", 3000, "0" * 64)
    assert st["chunks"] == 3
    r = rnd(await _get(row["id"]))
    assert r["lease_until"] == int(env["clock"][0] + lr.LEASE_S) > lease0, "开始回传也算一次心跳"
    for i in range(3):
        env["clock"][0] += lr.LEASE_S - 5                           # 每片之间都快到租约了
        await lr.out_put(a, row["id"], job, "enc_e0.mp4", i, _stream(b"x" * (1024 if i < 2 else 952)))
        await lr.reap_once()
        r = rnd(await _get(row["id"]))
        assert r["where"] == "desktop" and r["job"] == job and r["lease_until"] == int(env["clock"][0] + lr.LEASE_S), i
    assert r["beat_at"] == int(env["clock"][0])
    # 对照：不传片、不心跳，过了租约就按断开处理（原规则不变）
    env["clock"][0] += lr.LEASE_S + 1
    await lr.reap_once()
    r = rnd(await _get(row["id"]))
    assert r["where"] == "wait" and r["wait_reason"] == "offline"
    with pytest.raises(lr.LocalRenderError):
        await lr.out_put(a, row["id"], job, "enc_e0.mp4", 0, _stream(b"x" * 1024))


async def test_e04_没领单直接回传_视同领单_只写同一个任务号(env: dict[str, Any], mem: cc.MemBackend,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    ags, row = await _dispatched(env, monkeypatch)
    a = ags[0]["agent"]
    job = rnd(row)["job"]
    assert rnd(row)["accepted_at"] is None
    await lr.out_start(a, row["id"], job, "enc_e0.mp4", 10, "0" * 64)
    r = rnd(await _get(row["id"]))
    assert r["accepted_at"] == int(env["clock"][0]) and r["lease_until"] == int(env["clock"][0] + lr.LEASE_S)
    src = inspect.getsource(lr._renew)
    assert "same_job=True" in src and "max(" in src, "续租带任务号条件、只延长不缩短"


# ══ E-23 交卷核对期间 ═══════════════════════════════════════════════════════
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


async def _uploaded(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, agents: int = 1
                    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], str]:
    ags, row = await _dispatched(env, monkeypatch, agents=agents)
    a = _holder(ags, row)["agent"]
    job = rnd(row)["job"]
    await lr.accept(a, row["id"], job)
    await lr.out_start(a, row["id"], job, "enc_e0.mp4", len(FAKE_MP4), hashlib.sha256(FAKE_MP4).hexdigest())
    await lr.out_put(a, row["id"], job, "enc_e0.mp4", 0, _stream(FAKE_MP4))

    def fake_check(p: Path, g: dict[str, Any], e: dict[str, Any], dur_want: float) -> dict[str, Any]:
        return {"w": 720, "h": 720, "fps": "25/1", "codec": "h264", "profile": "", "pix_fmt": "yuv420p", "bit_depth": 8,
                "color_transfer": "", "color_primaries": "", "bit_rate": 0, "size": p.stat().st_size, "duration": dur_want}

    monkeypatch.setattr(lr, "check_file", fake_check)
    monkeypatch.setattr(lr, "server_cover", lambda *a: None)       # 假 mp4 抽不出帧
    return ags, row, a, job


async def test_e23_交卷核对期间_租约续到十分钟标归位中_收回循环不改派_完成后标记清掉(
        env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    ags, row, a, job = await _uploaded(env, monkeypatch, agents=2)
    mem.rows[row["id"]]["video"]["render"]["accepted_at"] = int(env["clock"][0] - lr.JOB_MAX_S - 1)   # 早该按「卡死」改派
    seen: dict[str, Any] = {}

    async def fake_visual(d: dict[str, Any], final: Path, rspec: dict[str, Any]) -> str:
        r = rnd(await _get(row["id"]))
        seen["completing"], seen["lease"] = r.get("completing"), r.get("lease_until")
        env["clock"][0] += lr.LEASE_S + 1                            # 核对比普通租约还久
        await lr.reap_once()
        seen["after"] = rnd(await _get(row["id"]))
        return "none"

    monkeypatch.setattr(lr, "_visual_check", fake_visual)
    t0 = env["clock"][0]
    out = await lr.complete(a, row["id"], job, {})
    assert out == {"ok": True, "verify": "none"}
    assert seen["completing"] is True and seen["lease"] >= int(t0 + max(lr.LEASE_S, lr.COMPLETE_LEASE_S))
    assert seen["after"]["where"] == "desktop" and seen["after"]["job"] == job and seen["after"]["completing"] is True, \
        "核对期间不按「卡死」改派、也不按断开处理"
    r = rnd(await _get(row["id"]))
    assert r["state"] == "done" and "completing" not in r and r["desktop_unverified"] is True
    assert lr.COMPLETE_LEASE_S == 600


async def test_e23_核对不过改派给别的电脑_新派单不带归位中标记(env: dict[str, Any], mem: cc.MemBackend,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    ags, row, a, job = await _uploaded(env, monkeypatch, agents=2)

    async def bad_visual(d: dict[str, Any], final: Path, rspec: dict[str, Any]) -> str:
        assert rnd(await _get(row["id"]))["completing"] is True
        raise lr.LocalRenderError(lr.MSG["visual_mismatch"], 422)

    monkeypatch.setattr(lr, "_visual_check", bad_visual)
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(a, row["id"], job, {})
    assert ei.value.status == 422
    r = rnd(await _get(row["id"]))
    assert r["where"] == "desktop" and r["job"] != job and r["agent"] != a["agent_id"]
    assert r.get("completing") is None and r["accepted_at"] is None and r["lease_until"] is None


async def test_e23_归位中但续过的租约也过了_按断开处理_不留永远归位中(env: dict[str, Any], mem: cc.MemBackend,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    ags, row, a, job = await _uploaded(env, monkeypatch)
    rd = mem.rows[row["id"]]["video"]["render"]
    rd["completing"] = True
    rd["lease_until"] = int(env["clock"][0] + lr.COMPLETE_LEASE_S)
    env["clock"][0] += lr.COMPLETE_LEASE_S + 1                      # 核对线程跟着 main 一起没了
    await lr.reap_once()
    r = rnd(await _get(row["id"]))
    assert r["where"] == "wait" and r["wait_reason"] == "offline" and r.get("completing") is None


async def test_e23_交卷核对前一刻任务被改派_归位中写不进去_整份不收(env: dict[str, Any], mem: cc.MemBackend,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    ags, row, a, job = await _uploaded(env, monkeypatch, agents=2)
    snap = await lr.job_for(a, row["id"], job)

    async def swap(d: dict[str, Any]) -> bool:        # job_for 过了之后、标「归位中」之前，任务被改派（新任务号）
        mem.rows[row["id"]]["video"]["render"]["job"] = "rj_" + "f" * 20
        return True

    monkeypatch.setattr(lr, "_still_same", swap)
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(a, row["id"], job, {})
    assert ei.value.status == 409 and str(ei.value) == lr.MSG["job_gone"]
    assert not (lr.staging_root() / "7" / job).exists(), "这份交卷的暂存清掉"
    assert not await lr._mark(snap, {"completing": True}, same_job=True)
    assert mem.rows[row["id"]]["video"]["render"].get("completing") is None, "没把「归位中」写进别人的派单"


# ══ C 规格建不出来又要扣分 ═══════════════════════════════════════════════
async def test_c4_规格建不出来又要扣分_标失败_不悄悄交服务器_私有化照旧(env: dict[str, Any], mem: cc.MemBackend,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    base.fake_server_render(monkeypatch, seen)
    a = await base.new_agent(EMP)
    d = await base.img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await base.claim_and_run(mem)
    assert rnd(row)["where"] == "desktop"

    async def boom(draft: dict[str, Any], *, eff: Any = None) -> Any:
        raise cs.ContentError("素材没了")

    real_build = lr.build_job
    monkeypatch.setattr(lr, "build_job", boom)
    kicks0, deducted0 = len(env["kicks"]), list(env["ledger"].deducted)
    assert await lr._reconsider(await _get(row["id"]), exclude=[a["agent_id"]]) == "failed"
    r = rnd(await _get(row["id"]))
    assert r["state"] == "failed" and r["error"] == lr.MSG["job_changed"] and r.get("target") != "server"
    assert len(env["kicks"]) == kicks0 and await mem.claim_render(cj._claim_stamp()) is None, "没叫成片循环、队列里没活"
    assert env["ledger"].deducted == deducted0 and seen == [], "一分没扣、服务器一帧没出"
    # 私有化（不扣分）：零变化——照旧直接交服务器
    monkeypatch.setattr(lr, "build_job", real_build)
    b = await base.new_agent(EMP)
    d2 = await base.img_draft(EMP)
    await cj.queue_render(7, d2["id"], {"res": "720p", "end_card": None})
    row2 = await base.claim_and_run(mem)
    assert rnd(row2)["where"] == "desktop"
    monkeypatch.setattr(lr, "build_job", boom)
    monkeypatch.setenv("FF_MULTI_TENANT", "0")
    kicks1 = len(env["kicks"])
    assert await lr._reconsider(await _get(row2["id"]), exclude=[b["agent_id"]]) == "server"
    r2 = rnd(await _get(row2["id"]))
    assert r2["state"] == "queued" and r2["target"] == "server" and len(env["kicks"]) == kicks1 + 1


# ══ A-1 代理收尾少一片 ═════════════════════════════════════════════════════
@needs_ff
async def test_a1_代理收尾少一片_暂存留着_回缺哪几片_续传后归位(env: dict[str, Any], mem: cc.MemBackend,
                                                     clips: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    a, d, mid = await lmt._setup(clips)
    raw = clips["proxy"].read_bytes()
    monkeypatch.setattr(lr, "CHUNK_MAX", 16 * 1024)
    st = await lm.proxy_start(7, d, mid, a["agent"], len(raw), hashlib.sha256(raw).hexdigest())
    ch, n = int(st["chunk"]), int(st["chunks"])
    assert n >= 3
    for i in range(n):
        if i == 1:
            continue
        await lm.proxy_put(7, d, mid, a["agent"], i, _stream(raw[i * ch:(i + 1) * ch]))
    pdir = lm._pdir(7, mid)
    with pytest.raises(lm.ProxyIncomplete) as ei:
        await lm.proxy_complete(7, await _get(d["id"]), mid, a["agent"])
    assert ei.value.status == 409 and str(ei.value) == lr.MSG["not_complete"]
    assert ei.value.body() == {"detail": lr.MSG["not_complete"], "missing": [1], "received": n - 1, "chunks": n}
    assert (pdir / "proxy.mp4.part").is_file() and lr._read_meta(pdir, "proxy.mp4"), "暂存一个字节都没动"
    m0 = next(x for x in (await _get(d["id"]))["media"] if x["id"] == mid)
    assert not (m0.get("local") or {}).get("proxy_at")
    await lm.proxy_put(7, d, mid, a["agent"], 1, _stream(raw[ch:2 * ch]))      # 只补缺的那一片
    view = await lm.proxy_complete(7, await _get(d["id"]), mid, a["agent"])
    assert view["proxy"] is True and not pdir.exists()
    m = next(x for x in (await _get(d["id"]))["media"] if x["id"] == mid)
    pp = lm.proxy_path(7, d["id"], m)
    assert pp is not None and pp.read_bytes() == raw
    # 对照：整文件指纹对不上 → 半截文件删掉、目录清掉（原口径）
    st = await lm.proxy_start(7, d, mid, a["agent"], len(raw), "f" * 64)
    for i in range(int(st["chunks"])):
        await lm.proxy_put(7, d, mid, a["agent"], i, _stream(raw[i * ch:(i + 1) * ch]))
    with pytest.raises(cs.ContentError) as ei2:
        await lm.proxy_complete(7, await _get(d["id"]), mid, a["agent"])
    assert not isinstance(ei2.value, lm.ProxyIncomplete) and str(ei2.value) == lr.MSG["bad_file"] and not pdir.exists()


@needs_ff
def test_a1_端点_409带缺哪几片_续传成功(env: dict[str, Any], mem: cc.MemBackend, clips: dict[str, Path],
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()
    app.include_router(local_render_api.router)

    async def _user() -> dict[str, Any]:
        return EMP

    app.dependency_overrides[dashboard_api.current_user] = _user
    c = TestClient(app)
    loop = asyncio.new_event_loop()
    try:
        a, d, mid = loop.run_until_complete(lmt._setup(clips))
    finally:
        loop.close()
    hd = {"X-Agent-Id": a["agent_id"], "X-Agent-Key": a["key"]}
    raw = clips["proxy"].read_bytes()
    monkeypatch.setattr(lr, "CHUNK_MAX", 16 * 1024)
    url = f"/api/content/drafts/{d['id']}/local-media/{mid}/proxy"
    st = c.post(url, json={"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}, headers=hd).json()
    ch, n = int(st["chunk"]), int(st["chunks"])
    for i in range(n):
        if i in (0, 2):
            continue
        assert c.post(f"{url}/{i}", content=raw[i * ch:(i + 1) * ch], headers=hd).status_code == 200
    r = c.post(f"{url}/complete", headers=hd)
    assert r.status_code == 409 and r.json() == {"detail": lr.MSG["not_complete"], "missing": [0, 2], "received": n - 2,
                                                 "chunks": n}
    for i in (0, 2):
        assert c.post(f"{url}/{i}", content=raw[i * ch:(i + 1) * ch], headers=hd).status_code == 200
    r = c.post(f"{url}/complete", headers=hd)
    assert r.status_code == 200 and r.json()["local"]["proxy"] is True


def test_a1_代理与终版回传同口径_源码锁() -> None:
    src = inspect.getsource(lm.proxy_complete)
    assert "ProxyIncomplete" in src and "exc.status == 409" in src
    assert "finally" not in src, "不再无条件清目录"
    api = (ROOT / "poc_pharma/local_render_api.py").read_text(encoding="utf-8")
    assert "except lm.ProxyIncomplete as exc:" in api and "exc.body()" in api
    assert json.loads(json.dumps(lm.ProxyIncomplete("x", [1, 2], 3, 5).body())) == {"detail": "x", "missing": [1, 2],
                                                                                  "received": 3, "chunks": 5}
    assert re.search(r"def srt_texts", inspect.getsource(lr)) is not None


# ══ G 路 Y1：首派时登记过电脑但没有合格的在线 → 交服务器前先问 ═══════
async def _queue(user: dict[str, Any] = EMP) -> dict[str, Any]:
    d = await base.img_draft(user)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    return d


async def test_y1_登记过电脑但全离线_停在等确认_不扣分_服务器不出(env: dict[str, Any], mem: cc.MemBackend,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    base.fake_server_render(monkeypatch, seen)
    a = await base.new_agent(EMP, "小陈的笔记本")
    env["agents"].rows[a["agent_id"]]["seen_at"] = env["clock"][0] - lr.ONLINE_S - 1     # 登记过、此刻离线
    d = await _queue()
    row = await base.claim_and_run(mem)
    r = rnd(row)
    assert r["state"] == "running" and r["where"] == "wait" and r["wait_reason"] == "confirm"
    assert r["confirm_why"] == "no_agent" and r["confirm_wait"] is False and r["est_points"] >= 1
    assert seen == [] and env["ledger"].deducted == [], "没确认：服务器一帧没出、一分没扣"
    assert len(env["notes"]) == 1
    text, src, eid = env["notes"][0]
    assert src == "content_pub" and eid == 7
    assert text == lr.MSG["confirm_notify_no_agent"].replace("{x}", d["title"]).replace("{n}", str(r["est_points"]))
    # 不理它：收回循环跑很多轮也不交服务器；到最长等待按「一直没有可用电脑」标失败
    for _ in range(60):
        env["clock"][0] += lr.WAIT_MAX_S / 50
        await lr.reap_once()
        if rnd(await _get(row["id"]))["state"] != "running":
            break
    r = rnd(await _get(row["id"]))
    assert r["state"] == "failed" and r["error"] == lr.MSG["confirm_timeout_no_agent"]
    assert seen == [] and env["ledger"].deducted == [] and await mem.claim_render(cj._claim_stamp()) is None
    assert len(env["notes"]) == 1, "只通知一次"


async def test_y1_零登记的纯网页客户_直接服务器出片_不问(env: dict[str, Any], mem: cc.MemBackend,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    base.fake_server_render(monkeypatch, seen)
    await _queue()
    row = await base.claim_and_run(mem)
    assert rnd(row)["state"] == "done" and "where" not in rnd(row) and len(seen) == 1
    assert [x[2] for x in env["ledger"].deducted] == ["compute_render"] and env["notes"] == []
    # 注销了唯一一台 = 又是纯网页客户：照旧直接出
    a = await base.new_agent(EMP, "临时电脑")
    await lr.revoke(a["agent"])
    assert not await lr.registered_any(7)
    await _queue()
    row = await base.claim_and_run(mem)
    assert rnd(row)["state"] == "done" and len(seen) == 2


async def test_y1_等确认期间电脑上线_自动接单_确认服务器则照常扣分(env: dict[str, Any], mem: cc.MemBackend,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    base.fake_server_render(monkeypatch, seen)
    a = await base.new_agent(EMP, "小陈的笔记本")
    env["agents"].rows[a["agent_id"]]["seen_at"] = 0.0
    await _queue()
    row = await base.claim_and_run(mem)
    assert rnd(row)["wait_reason"] == "confirm" and rnd(row)["confirm_why"] == "no_agent"
    assert (await lr.confirm_server(7, row["id"], "wait", by="小陈"))["next"] == "wait"       # 「我去开电脑」
    assert rnd(await _get(row["id"]))["confirm_wait"] is True
    env["agents"].rows[a["agent_id"]]["seen_at"] = env["clock"][0]                            # 打开了应用端
    await lr.reap_once()
    r = rnd(await _get(row["id"]))
    assert r["where"] == "desktop" and r["agent"] == a["agent_id"] and env["ledger"].deducted == []
    # 另一条：直接确认用服务器 → 交服务器、出完照常扣分
    env["agents"].rows[a["agent_id"]]["seen_at"] = 0.0
    await _queue()
    row2 = await base.claim_and_run(mem)
    assert rnd(row2)["wait_reason"] == "confirm"
    assert (await lr.confirm_server(7, row2["id"], "server", by="小陈"))["next"] == "server"
    row2 = await base.claim_and_run(mem)
    assert rnd(row2)["state"] == "done" and len(seen) == 1
    assert [x[2:] for x in env["ledger"].deducted] == [("compute_render", "视频出片")]


async def test_y1_私有化或总开关关_不扣分_照旧直接服务器出(env: dict[str, Any], mem: cc.MemBackend,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    base.fake_server_render(monkeypatch, seen)
    a = await base.new_agent(EMP, "小陈的笔记本")
    env["agents"].rows[a["agent_id"]]["seen_at"] = 0.0
    monkeypatch.setenv("COMPUTE_BILLING", "0")                                                # hosted 但总开关关
    await _queue()
    row = await base.claim_and_run(mem)
    assert rnd(row)["state"] == "done" and len(seen) == 1 and env["ledger"].deducted == [] and env["notes"] == []
    monkeypatch.delenv("COMPUTE_BILLING")
    monkeypatch.setenv("FF_MULTI_TENANT", "0")                                                # 私有化
    await _queue()
    row = await base.claim_and_run(mem)
    assert rnd(row)["state"] == "done" and len(seen) == 2 and env["ledger"].state_calls == 0


def test_y1_前端复用确认按钮_三语齐全() -> None:
    tsx = (SRC / "ContentCenter.tsx").read_text(encoding="utf-8")
    assert 'confirm_why === "no_agent"' in tsx and 't("我去开电脑")' in tsx
    assert f'tf("{lr.MSG["confirm_ask_no_agent"]}"' in tsx and f'tf("{lr.MSG["confirm_waiting_no_agent"]}"' in tsx
    for name in ("i18n_en.ts", "i18n_ms.ts"):
        dic = (SRC / name).read_text(encoding="utf-8")
        for s in ("我去开电脑", "好的，打开 Lucia 应用端后会自动接着出片", lr.MSG["confirm_ask_no_agent"],
                  lr.MSG["confirm_waiting_no_agent"], lr.MSG["confirm_notify_no_agent"], lr.MSG["confirm_timeout_no_agent"]):
            assert f'"{s}":' in dic, (name, s)
