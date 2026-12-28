"""本机出片·终版核对锁（真出片：本机 ffmpeg + 成片引擎现场出一份当作「应用端产物」·不下载任何东西）。

应用端用假客户端模拟（不改 Electron）：领单 → 按白名单载荷用同一个成片引擎出片 → 分片回传 → 交卷。
核对：内容没变（规格指纹 / render_key / 载荷指纹）→ 文件齐全且整文件 sha256 对 → 每一路 ffprobe 回读（编码 / 位深 / HDR /
帧率 / 宽高 / 有音轨）→ 时长 = 规格算出的时长 → 有服务器出的新鲜预览时逐帧比画面 → 原来那条归位（rendered_spec 等照旧）。
替换成别的视频（时长不对 / 尺寸不对 / 画面换了）一律拒收、这台电脑记进 skip、重新找归宿；成片不入库。
"""
from __future__ import annotations

import copy
import hashlib
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from poc_pharma import dashboard_api, local_render_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import local_render as lr
from poc_pharma.shared import publish_guard
from poc_pharma.shared import short_video as sv
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_local_render as base

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
pytestmark = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")
mem = cc.mem
env = base.env
EMP = cc.EMP
SPEC = {"res": "720p", "aspect": "1:1", "fps": 25, "end_card": None, "music": "none", "auto_captions": False}


@pytest.fixture(autouse=True)
def _cpu(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    monkeypatch.setattr(cj, "PREVIEW_SHORT", 240)


def _img(path: Path, kind: str) -> None:
    im = Image.new("RGB", (480, 480), (0, 0, 0))
    dr = ImageDraw.Draw(im)
    if kind == "a":            # 横向渐变 + 白圆
        for x in range(480):
            dr.line([(x, 0), (x, 479)], fill=(x // 2, 40, 255 - x // 2))
        dr.ellipse([140, 140, 340, 340], fill=(255, 255, 255))
    elif kind == "b":          # 竖条纹
        for i in range(0, 480, 60):
            dr.rectangle([i, 0, i + 29, 479], fill=(240, 220, 30))
    else:                      # 棋盘
        for y in range(0, 480, 80):
            for x in range(0, 480, 80):
                if (x // 80 + y // 80) % 2 == 0:
                    dr.rectangle([x, y, x + 79, y + 79], fill=(250, 250, 250))
    im.save(path)


@pytest.fixture(scope="module")
def pics(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("lr_pics")
    out = {}
    for k in ("a", "b", "c"):
        _img(d / f"{k}.png", k)
        out[k] = d / f"{k}.png"
    return out


async def _draft(pics: dict[str, Path], **spec: Any) -> dict[str, Any]:
    d = await cc._new(EMP, kind="video", body="", lang="en", channels=[])
    did = int(d["id"])
    ddir = cs.media_dir(7, did)
    items = []
    for i, k in enumerate(("a", "b")):
        mid = f"m_{i + 1:012x}"
        shutil.copy(pics[k], ddir / f"{mid}.png")
        items.append({"id": mid, "kind": "image", "name": f"{mid}.png", "label": f"{k}.png",
                      "rel_path": cs.rel_path(7, did, f"{mid}.png"), "sha256": hashlib.sha256(pics[k].read_bytes()).hexdigest(),
                      "size": pics[k].stat().st_size})
    await cs.update(7, did, {}, media=items)
    shots = [{"media_id": "m_000000000001", "dur": 1.6}, {"media_id": "m_000000000002", "dur": 1.6}]
    await cj.queue_render(7, did, {**SPEC, "shots": shots, **spec})
    return await cs.get(7, did)


def _agent_render(payload: dict[str, Any], refs: dict[str, Path], work: Path,
                  tamper: Any = None) -> dict[str, Path]:
    """假应用端：把 media: 引用换成本机文件，按载荷用同一个成片引擎出片（主组 + 另起的合成组）。"""
    spec = copy.deepcopy(payload["spec"])
    if tamper is not None:
        tamper(spec)
    groups = [spec, *spec.pop("also", [])]
    files: dict[str, Path] = {}
    for i, g in enumerate(groups):
        for sh in g["shots"]:
            sh["path"] = str(refs[sh["path"]])
        if isinstance(g.get("music"), str) and g["music"].startswith("media:"):
            g["music"] = str(refs[g["music"]])
        res = sv.render(g, str(work / f"g{i}"))
        for name, e in (res.get("encodes") or {"e0": {"mp4": res["mp4"]}}).items():
            files[f"enc_{name}.mp4"] = Path(e["mp4"])
        if i == 0:
            if res.get("cover"):
                files["cover.jpg"] = Path(res["cover"])
            if res.get("srt") and Path(res["srt"]).stat().st_size > 0:   # 没字幕 = 空 SRT：不传
                files["subs.srt"] = Path(res["srt"])
    return files


async def _stream(b: bytes) -> AsyncIterator[bytes]:
    yield b


async def _upload(a: dict[str, Any], did: int, job: str, files: dict[str, Path]) -> None:
    for name, p in files.items():
        raw = p.read_bytes()
        st = await lr.out_start(a, did, job, name, len(raw), hashlib.sha256(raw).hexdigest())
        ch = int(st["chunk"])
        for i in range(int(st["chunks"])):
            await lr.out_put(a, did, job, name, i, _stream(raw[i * ch:(i + 1) * ch]))


async def _dispatch(mem: cc.MemBackend) -> dict[str, Any]:
    d = await mem.claim_render(cj._claim_stamp())
    await cj._run_render(d)
    return await cs.get(int(d["eid"]), int(d["id"]))


def _refs(d: dict[str, Any], pics: dict[str, Path]) -> dict[str, Path]:
    return {"media:m_000000000001": pics["a"], "media:m_000000000002": pics["b"]}


async def _take(a: dict[str, Any], row: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    r = row["video"]["render"]
    assert r["where"] == "desktop" and r["agent"] == a["agent"]["agent_id"], r
    job = r["job"]
    payload = await lr.job_payload(a["agent"], row["id"], job)
    await lr.accept(a["agent"], row["id"], job)
    return job, payload


# ══ 正常路径 ═══════════════════════════════════════════════════════════════
async def test_终版走员工电脑_核对通过_原来那条归位_不扣分(env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path],
                                                   tmp_path: Path) -> None:
    a = await base.new_agent(EMP, "小陈的笔记本")
    await _draft(pics)
    row = await _dispatch(mem)
    job, payload = await _take(a, row)
    files = _agent_render(payload, _refs(row, pics), tmp_path / "agent")
    await _upload(a["agent"], row["id"], job, files)
    out = await lr.complete(a["agent"], row["id"], job, {"encoder": "h264_nvenc"})
    assert out == {"ok": True, "verify": "none"}
    d = await cs.get(7, row["id"])
    v = d["video"]
    assert v["render"]["state"] == "done" and v["render"]["where"] == "desktop" and v["render"]["agent_label"] == "小陈的笔记本"
    assert v["mp4"] and v["mp4_sha256"] == hashlib.sha256(files["enc_e0.mp4"].read_bytes()).hexdigest()
    assert v["rendered_spec"] == cs.spec_hash(v["spec"]) and not publish_guard.video_stale(d), "发布前安全闸照旧认它"
    assert v["out"]["w"] == 720 and v["out"]["h"] == 720 and v["out"]["encoder"] == "nvenc"
    assert v["timeline"] is None, "应用端的时间线不入库（里面是员工电脑路径）"
    assert cs.safe_file(7, row["id"], v["mp4"].rsplit("/", 1)[-1], d) is not None
    assert env["ledger"].deducted == [], "员工电脑出片不扣积分"
    assert not (lr.staging_root() / "7" / job).exists(), "回传暂存归位后清掉"


async def test_本机成片导出工程包_提示在应用端导出(env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path],
                                                tmp_path: Path) -> None:
    from poc_pharma import content_api
    a = await base.new_agent(EMP)
    await _draft(pics)
    row = await _dispatch(mem)
    job, payload = await _take(a, row)
    await _upload(a["agent"], row["id"], job, _agent_render(payload, _refs(row, pics), tmp_path / "agent"))
    await lr.complete(a["agent"], row["id"], job, {})
    with pytest.raises(Exception) as ei:
        await content_api.download_package(row["id"], user=EMP)
    assert getattr(ei.value, "status_code", 0) == 409 and ei.value.detail == content_api.MSG["package_desktop"]


async def test_草稿预览也能派给电脑_记where_desktop(env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path],
                                               tmp_path: Path) -> None:
    a = await base.new_agent(EMP)
    d = await _draft(pics)
    await mem.update(7, d["id"], {"video": {"render": {}}}, merge_video=True)   # 清掉终版排队，改排预览
    await cj.queue_exact(await cs.get(7, d["id"]), "preview")
    row = await _dispatch(mem)
    job, payload = await _take(a, row)
    assert payload["mode"] == "preview" and payload["spec"]["short_side"] == 240 and payload["spec"]["quality"] == "draft"
    await _upload(a["agent"], row["id"], job, _agent_render(payload, _refs(row, pics), tmp_path / "agent"))
    await lr.complete(a["agent"], row["id"], job, {})
    d2 = await cs.get(7, row["id"])
    pv = d2["video"]["preview"]
    assert pv["where"] == "desktop" and cj.preview_fresh(d2, {}) and not d2["video"].get("mp4"), "预览不是终版"


# ══ 替换成别的视频：一律拒收 ═══════════════════════════════════════════════
async def test_时长不对_拒收_记skip_改由服务器(env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path],
                                            tmp_path: Path) -> None:
    a = await base.new_agent(EMP)
    await _draft(pics)
    row = await _dispatch(mem)
    job, payload = await _take(a, row)

    def longer(spec: dict[str, Any]) -> None:
        spec["shots"][1]["dur"] = 3.0
    await _upload(a["agent"], row["id"], job, _agent_render(payload, _refs(row, pics), tmp_path / "agent", longer))
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(a["agent"], row["id"], job, {})
    assert ei.value.status == 422 and str(ei.value) == lr.MSG["verify_failed"]
    d = await cs.get(7, row["id"])
    r = d["video"]["render"]
    assert not d["video"].get("mp4"), "没通过核对的成片不入库"
    # hosted 改由服务器出片要扣积分 → 先问员工（停在等确认），确认了才交服务器
    assert r["state"] == "running" and r["wait_reason"] == "confirm" and a["agent"]["agent_id"] in r["skip"]
    await lr.confirm_server(7, row["id"], "server")
    r = (await cs.get(7, row["id"]))["video"]["render"]
    assert r["state"] == "queued" and r["target"] == "server" and a["agent"]["agent_id"] in r["skip"]


async def test_尺寸不对_拒收(env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path], tmp_path: Path) -> None:
    a = await base.new_agent(EMP)
    await _draft(pics)
    row = await _dispatch(mem)
    job, payload = await _take(a, row)

    def wide(spec: dict[str, Any]) -> None:
        spec["aspect"] = "16:9"
    await _upload(a["agent"], row["id"], job, _agent_render(payload, _refs(row, pics), tmp_path / "agent", wide))
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(a["agent"], row["id"], job, {})
    assert ei.value.status == 422
    assert not (await cs.get(7, row["id"]))["video"].get("mp4")


async def test_画面换掉_有服务器出的预览作参照_拒收_老实的通过(env: dict[str, Any], mem: cc.MemBackend,
                                                         pics: dict[str, Path], tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    # 先由服务器出一份草稿预览（独立参照·hosted 计费）
    d = await _draft(pics)
    await mem.update(7, d["id"], {"video": {"render": {}}}, merge_video=True)
    monkeypatch.setenv("LOCAL_RENDER", "off")
    await cj.queue_exact(await cs.get(7, d["id"]), "preview")
    await _dispatch(mem)
    d = await cs.get(7, d["id"])
    assert d["video"]["preview"] and "where" not in d["video"]["preview"]
    assert [x[2] for x in env["ledger"].deducted] == ["compute_render"], "服务器出预览 = hosted 计费"
    monkeypatch.setenv("LOCAL_RENDER", "auto")
    a = await base.new_agent(EMP)
    b = await base.new_agent(EMP, "第二台")
    await cj.queue_exact(d, "final")
    row = await _dispatch(mem)
    first = row["video"]["render"]["agent"]
    bad, good = (a, b) if first == a["agent"]["agent_id"] else (b, a)
    job, payload = await _take(bad, row)

    def swap(spec: dict[str, Any]) -> None:   # 时长 / 尺寸 / 编码全对，只是第一个镜头换成别的画面
        spec["shots"][0]["path"] = "media:swap"
    refs = {**_refs(row, pics), "media:swap": pics["c"]}
    await _upload(bad["agent"], row["id"], job, _agent_render(payload, refs, tmp_path / "bad", swap))
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(bad["agent"], row["id"], job, {})
    assert ei.value.status == 422 and str(ei.value) == lr.MSG["visual_mismatch"]
    row = await cs.get(7, row["id"])
    assert row["video"]["render"]["agent"] == good["agent"]["agent_id"], "拒收后改派给另一台合格电脑"
    job2, payload2 = await _take(good, row)
    await _upload(good["agent"], row["id"], job2, _agent_render(payload2, _refs(row, pics), tmp_path / "good"))
    out = await lr.complete(good["agent"], row["id"], job2, {})
    assert out["verify"] == "server", "服务器出的预览 = 独立参照"
    assert (await cs.get(7, row["id"]))["video"]["render"]["state"] == "done"


async def test_整文件指纹不对_拒收_半截文件删掉(env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path],
                                             tmp_path: Path) -> None:
    a = await base.new_agent(EMP)
    await _draft(pics)
    row = await _dispatch(mem)
    job, payload = await _take(a, row)
    files = _agent_render(payload, _refs(row, pics), tmp_path / "agent")
    raw = files["enc_e0.mp4"].read_bytes()
    st = await lr.out_start(a["agent"], row["id"], job, "enc_e0.mp4", len(raw), "f" * 64)   # 申报了别的指纹
    await lr.out_put(a["agent"], row["id"], job, "enc_e0.mp4", 0, _stream(raw[: int(st["chunk"])]))
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(a["agent"], row["id"], job, {})
    assert ei.value.status == 422 and str(ei.value) == lr.MSG["bad_file"]
    assert not list((lr.staging_root() / "7").glob(f"{job}/*.part"))


async def test_分片多一个字节都拒(env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path],
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    a = await base.new_agent(EMP)
    await _draft(pics)
    row = await _dispatch(mem)
    job, _payload = await _take(a, row)
    monkeypatch.setattr(lr, "CHUNK_MAX", 1024)
    st = await lr.out_start(a["agent"], row["id"], job, "enc_e0.mp4", 3000, "0" * 64)
    assert st["chunk"] == 1024 and st["chunks"] == 3
    with pytest.raises(lr.LocalRenderError):
        await lr.out_put(a["agent"], row["id"], job, "enc_e0.mp4", 0, _stream(b"x" * 1025))
    with pytest.raises(lr.LocalRenderError):
        await lr.out_put(a["agent"], row["id"], job, "enc_e0.mp4", 3, _stream(b"x"))
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(a["agent"], row["id"], job, {})
    assert str(ei.value) == lr.MSG["not_complete"]


async def test_交卷前内容改了_拒收_终版失败(env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path],
                                         tmp_path: Path) -> None:
    a = await base.new_agent(EMP)
    await _draft(pics)
    row = await _dispatch(mem)
    job, payload = await _take(a, row)
    await _upload(a["agent"], row["id"], job, _agent_render(payload, _refs(row, pics), tmp_path / "agent"))
    spec = {**row["video"]["spec"], "shots": list(reversed(row["video"]["spec"]["shots"]))}
    await mem.update(7, row["id"], {"video": {"spec": spec}}, merge_video=True)
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(a["agent"], row["id"], job, {})
    assert ei.value.status == 409
    d = await cs.get(7, row["id"])
    assert d["video"]["render"]["state"] == "failed" and not d["video"].get("mp4")


async def test_交卷时已提交审批_与服务器同一句失败_不留永远成片中(env: dict[str, Any], mem: cc.MemBackend,
                                                         pics: dict[str, Path], tmp_path: Path) -> None:
    a = await base.new_agent(EMP)
    await _draft(pics)
    row = await _dispatch(mem)
    job, payload = await _take(a, row)
    await _upload(a["agent"], row["id"], job, _agent_render(payload, _refs(row, pics), tmp_path / "agent"))
    await mem.update(7, row["id"], {"status": "pending"})
    with pytest.raises(lr.LocalRenderError) as ei:
        await lr.complete(a["agent"], row["id"], job, {})
    assert ei.value.status == 409 and str(ei.value) == "成片期间内容有改动，请重新成片"
    d = await cs.get(7, row["id"])
    assert d["video"]["render"]["state"] == "failed" and not d["video"].get("mp4")
    assert not (lr.staging_root() / "7" / job).exists()


# ══ 端点全链路（分片多片·经 HTTP）═══════════════════════════════════════════
def test_端点全链路_登记_领单_多片回传_交卷(env: dict[str, Any], mem: cc.MemBackend, pics: dict[str, Path],
                                       tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    app = FastAPI()
    app.include_router(local_render_api.router)

    async def _user() -> dict[str, Any]:
        return EMP

    app.dependency_overrides[dashboard_api.current_user] = _user
    c = TestClient(app)
    reg = c.post("/api/local-render/agents", json={"label": "小陈的笔记本", "platform": "darwin-arm64",
                                                  "engine": base.ENGINE}).json()
    hd = {"X-Agent-Id": reg["agent_id"], "X-Agent-Key": reg["key"]}
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(_draft(pics))
        row = loop.run_until_complete(_dispatch(mem))
    finally:
        loop.close()
    jobs = c.post(f"/api/local-render/agents/{reg['agent_id']}/beat", json={},
                  headers={"X-Agent-Key": reg["key"]}).json()["jobs"]
    assert len(jobs) == 1 and jobs[0]["draft"] == row["id"]
    base_url = f"/api/local-render/drafts/{row['id']}/jobs/{jobs[0]['job']}"
    payload = c.get(base_url, headers=hd).json()
    assert c.post(f"{base_url}/accept", headers=hd).status_code == 200
    refs = {}
    for m in payload["media"]:
        got = c.get(m["url"], headers=hd)
        assert got.status_code == 200
        p = tmp_path / m["ref"].split(":", 1)[1]
        p.write_bytes(got.content)
        refs[m["ref"]] = p
    files = _agent_render(payload, refs, tmp_path / "agent")
    monkeypatch.setattr(lr, "CHUNK_MAX", 64 * 1024)
    for name, p in files.items():
        raw = p.read_bytes()
        st = c.post(f"{base_url}/out/{name}", json={"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()},
                    headers=hd).json()
        ch = st["chunk"]
        for i in range(st["chunks"]):
            piece = raw[i * ch:(i + 1) * ch]
            r = c.post(f"{base_url}/out/{name}/{i}", content=piece,
                       headers={**hd, "X-Chunk-Sha256": hashlib.sha256(piece).hexdigest()})
            assert r.status_code == 200, r.text
        assert st["chunks"] >= 1
    assert c.post(f"{base_url}/beat", json={"progress": 0.9}, headers=hd).json()["cancel"] is False
    done = c.post(f"{base_url}/complete", json={"encoder": "hevc_videotoolbox"}, headers=hd)
    assert done.status_code == 200, done.text
    loop = asyncio.new_event_loop()
    try:
        d = loop.run_until_complete(cs.get(7, row["id"]))
    finally:
        loop.close()
    assert d["video"]["render"]["state"] == "done" and d["video"]["out"]["encoder"] == "videotoolbox"
