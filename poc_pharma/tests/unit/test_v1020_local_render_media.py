"""素材本地优先·服务器侧锁。

覆盖：登记员工电脑上的原片（判型 / 识别结果按同一套规则规整 / 只收视频 / 开关）· 代理上传核对（H.264、短边 ≤ 720、时长一致）
并落在与服务器自己生成的代理同名同位置 · 截图从像素重建 · holders 变化不动更新时间 / 状态 / 内容指纹 · 原片找不到（心跳上报）→
状态 missing → 找回原片（指纹一致才认）· 服务器预览用代理、终版绝不用代理 · AI 识别吃代理（代理没到就跳过不记失败）·
服务器不自己给本地优先素材生成代理 · 草稿视图带本地优先状态但不露电脑编号 · 端点全链路与企业隔离。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from poc_pharma import content_api, dashboard_api, local_render_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import local_media as lm
from poc_pharma.shared import local_render as lr
from poc_pharma.shared import media_library as ml
from poc_pharma.shared import media_organize as mo
from poc_pharma.shared import media_proxy
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_local_render as base

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")
mem = cc.mem
env = base.env
EMP, EMP2, OTHER = cc.EMP, cc.EMP2, cc.OTHER


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *args], check=True)


@pytest.fixture(scope="module")
def clips(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    if not HAVE_FF:
        pytest.skip("需要 ffmpeg/ffprobe")
    d = tmp_path_factory.mktemp("lm_clips")
    src = "testsrc2=size={s}:rate=25:duration={t}"
    for name, size, t, extra in (("orig", "1280x720", 3, []), ("proxy", "640x360", 3, []),
                                 ("big_proxy", "1920x1080", 3, []), ("short_proxy", "640x360", 1, []),
                                 ("hevc_proxy", "640x360", 3, ["-c:v", "libx265", "-tag:v", "hvc1"])):
        codec = extra or ["-c:v", "libx264"]
        _ff("-f", "lavfi", "-i", src.format(s=size, t=t), "-f", "lavfi", "-i", f"sine=duration={t}",
            *codec, "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(d / f"{name}.mp4"))
    return {p.stem: p for p in d.glob("*.mp4")}


def _ffprobe_json(p: Path) -> dict[str, Any]:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(p)],
                       capture_output=True, check=True)
    return json.loads(r.stdout)


def _body(p: Path, *, probe: bool = True) -> dict[str, Any]:
    raw = p.read_bytes()
    return {"label": "A001_C002.MP4", "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "head_b64": base64.b64encode(raw[:65536]).decode(), "ffprobe": _ffprobe_json(p) if probe else None}


async def _stream(b: bytes) -> Any:
    yield b


async def _setup(clips: dict[str, Path], user: dict[str, Any] = EMP, *, probe: bool = True
                 ) -> tuple[dict[str, Any], dict[str, Any], str]:
    a = await base.new_agent(user, "小陈的笔记本")
    d = await cc._new(user, kind="video", body="", lang="en", channels=[])
    out = await lm.register(user, int(user["enterprise_id"]), d, a["agent"], _body(clips["orig"], probe=probe))
    return a, await cs.get(int(user["enterprise_id"]), d["id"]), out["media_id"]


async def _put_proxy(a: dict[str, Any], d: dict[str, Any], mid: str, p: Path) -> dict[str, Any]:
    raw = p.read_bytes()
    eid = int(d["eid"])
    st = await lm.proxy_start(eid, d, mid, a["agent"], len(raw), hashlib.sha256(raw).hexdigest())
    ch = int(st["chunk"])
    for i in range(int(st["chunks"])):
        await lm.proxy_put(eid, d, mid, a["agent"], i, _stream(raw[i * ch:(i + 1) * ch]))
    return await lm.proxy_complete(eid, await cs.get(eid, d["id"]), mid, a["agent"])


# ══ ① 登记 ═════════════════════════════════════════════════════════════════
@needs_ff
async def test_登记_hosted默认收_原片不上服务器_识别结果同一套规则(env: dict[str, Any], clips: dict[str, Path]) -> None:
    a, d, mid = await _setup(clips)
    m = next(x for x in d["media"] if x["id"] == mid)
    assert lm.is_local(m) and m["name"] == "" and m["rel_path"] == "" and m["kind"] == "video"
    assert m["sha256"] == hashlib.sha256(clips["orig"].read_bytes()).hexdigest()
    assert lm.holders(m) == [a["agent_id"]] and lm.holder_labels(m) == ["小陈的笔记本"]
    assert m["probe"]["ok"] and m["probe"]["tool"] == "desktop" and m["probe"]["video"]["width"] == 1280
    assert m["probe"]["video"]["fps"]["value"] == 25.0 and (m["w"], m["h"]) == (1280, 720)
    assert not list(cs.media_dir(7, d["id"]).glob("m_*")), "服务器上没有原片文件"
    again = await lm.register(EMP, 7, d, a["agent"], _body(clips["orig"]))
    assert again == {"media_id": mid, "existed": True}, "同一个文件再登记 = 同一条素材"


@needs_ff
async def test_登记_私有化默认关_开了开关才收_只收视频(env: dict[str, Any], clips: dict[str, Path],
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "0")
    a = await base.new_agent(EMP)
    d = await cc._new(EMP, kind="video", body="", lang="en", channels=[])
    with pytest.raises(cs.ContentError) as ei:
        await lm.register(EMP, 7, d, a["agent"], _body(clips["orig"]))
    assert str(ei.value) == lm.MSG["local_off"]
    monkeypatch.setenv("FF_CONTENT_LOCAL_FIRST", "1")
    out = await lm.register(EMP, 7, d, a["agent"], _body(clips["orig"]))
    assert out["existed"] is False
    png = cc.PNG + b"\x00" * 64
    with pytest.raises(cs.ContentError) as ei:
        await lm.register(EMP, 7, d, a["agent"], {"label": "x.png", "size": len(png),
                                                 "sha256": hashlib.sha256(png).hexdigest(),
                                                 "head_b64": base64.b64encode(png).decode()})
    assert str(ei.value) == lm.MSG["video_only"]
    with pytest.raises(cs.ContentError):
        await lm.register(EMP, 7, d, a["agent"], {"label": "x.mp4", "size": 10, "sha256": "nothex", "head_b64": "AAAA"})


# ══ ② 代理 / 截图 ═══════════════════════════════════════════════════════════
@needs_ff
async def test_代理_核对通过落在标准代理位置_不动内容(env: dict[str, Any], mem: cc.MemBackend, clips: dict[str, Path]) -> None:
    a, d, mid = await _setup(clips)
    before = mem.rows[d["id"]]
    upd, h, st = before["updated_at"], cs.content_hash(before), before["status"]
    view = await _put_proxy(a, d, mid, clips["proxy"])
    assert view == {"state": "ok", "labels": ["小陈的笔记本"], "proxy": True}
    row = await cs.get(7, d["id"])
    m = next(x for x in row["media"] if x["id"] == mid)
    pp = lm.proxy_path(7, d["id"], m)
    assert pp is not None and pp.name == media_proxy.name_for(m["sha256"])
    assert pp.read_bytes() == clips["proxy"].read_bytes()
    assert (row["updated_at"], cs.content_hash(row), row["status"]) == (upd, h, st), "代理不是内容改动"
    assert media_proxy.state_of(7, d["id"], m)["state"] == "ready", "素材库直接认它（与服务器自己生成的同名同位置）"


@needs_ff
async def test_代理_不合规一律拒(env: dict[str, Any], clips: dict[str, Path]) -> None:
    a, d, mid = await _setup(clips)
    for bad in ("big_proxy", "short_proxy", "hevc_proxy", "orig"):
        if bad == "orig":
            continue                       # 1280×720 短边 720：允许（上限就是 720）
        with pytest.raises(cs.ContentError) as ei:
            await _put_proxy(a, d, mid, clips[bad])
        assert str(ei.value) == lm.MSG["proxy_bad"], bad
    other = await base.new_agent(EMP, "没有原片的电脑")
    raw = clips["proxy"].read_bytes()
    with pytest.raises(cs.ContentError) as ei:
        await lm.proxy_start(7, d, mid, other["agent"], len(raw), hashlib.sha256(raw).hexdigest())
    assert str(ei.value) == lm.MSG["not_holder"]


@needs_ff
async def test_截图_从像素重建_去元数据_只收JPEG(env: dict[str, Any], clips: dict[str, Path]) -> None:
    a, d, mid = await _setup(clips)
    im = Image.new("RGB", (1280, 720), (10, 200, 30))
    buf = io.BytesIO()
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"
    im.save(buf, format="JPEG", exif=exif.tobytes())
    await lm.thumb(7, d, mid, a["agent"], buf.getvalue())
    row = await cs.get(7, d["id"])
    m = next(x for x in row["media"] if x["id"] == mid)
    p = cs.media_dir(7, d["id"]) / m["thumb"]
    assert m["thumb"] == ml.thumb_name(m["sha256"]) and p.is_file()
    with Image.open(p) as t:
        assert max(t.size) <= ml.THUMB_PX and not t.getexif()
    with pytest.raises(cs.ContentError):
        await lm.thumb(7, d, mid, a["agent"], cc.PNG)


# ══ ③ 原片找不到 / 换电脑 ═══════════════════════════════════════════════════
@needs_ff
async def test_心跳报原片找不到了_状态missing_找回原片指纹一致才认(env: dict[str, Any], mem: cc.MemBackend,
                                                         clips: dict[str, Path]) -> None:
    a, d, mid = await _setup(clips)
    upd = mem.rows[d["id"]]["updated_at"]
    sha = next(x for x in d["media"] if x["id"] == mid)["sha256"]
    await lr.beat(EMP, a["agent"], {"missing": [sha]})
    row = await cs.get(7, d["id"])
    m = next(x for x in row["media"] if x["id"] == mid)
    assert lm.holders(m) == [] and lm.view_of(m)["state"] == "missing" and row["updated_at"] == upd
    v = content_api.view(row, EMP)
    it = next(x for x in v["media"] if x["id"] == mid)
    assert it["local"] == {"state": "missing", "labels": [], "proxy": False}
    assert a["agent_id"] not in json.dumps(it), "草稿视图不露电脑编号"
    assert lm.MSG["missing"].startswith("这段原片不在任何一台登记过的电脑上")
    new_pc = await base.new_agent(EMP, "新电脑")
    with pytest.raises(cs.ContentError) as ei:
        await lm.relink(7, row, mid, new_pc["agent"], "0" * 64)
    assert str(ei.value) == lm.MSG["not_same"]
    out = await lm.relink(7, row, mid, new_pc["agent"], sha)
    assert out["state"] == "ok" and out["labels"] == ["新电脑"]


# ══ ④ 预览用代理、终版不用；AI 识别吃代理 ═══════════════════════════════════
@needs_ff
async def test_服务器预览用代理_终版等原片电脑(env: dict[str, Any], mem: cc.MemBackend, clips: dict[str, Path],
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    base.fake_server_render(monkeypatch, seen)
    a, d, mid = await _setup(clips)
    await _put_proxy(a, d, mid, clips["proxy"])
    env["agents"].rows[a["agent_id"]]["seen_at"] = 0          # 员工电脑关着
    await cj.queue_exact(await cs.get(7, d["id"]), "preview")
    row = await base.claim_and_run(mem)
    # （G 路 Y1）：登记过电脑、此刻没有在线的 → 交服务器（要扣分）前先问员工；确认了才由服务器出
    assert base.rnd(row)["wait_reason"] == "confirm" and base.rnd(row)["confirm_why"] == "no_agent" and seen == []
    assert env["ledger"].deducted == []
    await lr.confirm_server(7, d["id"], "server")
    row = await base.claim_and_run(mem)
    assert base.rnd(row)["state"] == "done" and len(seen) == 1
    assert seen[0]["shots"][0]["path"].endswith(media_proxy.name_for(row["media"][0]["sha256"])), "预览用代理"
    assert [x[2] for x in env["ledger"].deducted] == ["compute_render"], "服务器出预览：hosted 计费"
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await base.claim_and_run(mem)
    assert base.rnd(row)["where"] == "wait" and len(seen) == 1, "终版：服务器绝不拿代理出，等原片那台电脑"


@needs_ff
async def test_AI识别_读代理_代理没到跳过不记失败(env: dict[str, Any], mem: cc.MemBackend, clips: dict[str, Path],
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    a, d, mid = await _setup(clips, probe=False)
    m = next(x for x in d["media"] if x["id"] == mid)
    written: list[Any] = []

    class B:
        async def write_probe(self, *x: Any) -> bool:
            written.append(x)
            return True

    monkeypatch.setattr(ml, "_backend", B())
    assert await ml.index_item(7, d["id"], m) is False and written == [], "代理还没到：这一轮跳过"
    await _put_proxy(a, d, mid, clips["proxy"])
    assert await ml.index_item(7, d["id"], m) is True
    probe = written[0][-1]["probe"]
    assert probe["ok"] and probe["source_file"] == "proxy" and probe["video"]["width"] == 640
    paths: list[Path] = []

    class S:
        async def write_sift(self, *x: Any) -> bool:
            return True

    monkeypatch.setattr(mo, "_backend", S())
    from poc_pharma.shared import media_shots as ms

    async def _p1(path: Path, probe: Any, *, should_stop: Any = None) -> tuple[dict[str, Any], list[Any]]:
        paths.append(path)
        return {"v": ms.P1_VERSION, "ok": True, "error": "", "kind": "video", "shots": []}, []

    monkeypatch.setattr(ms, "analyze_video", _p1)
    row = await cs.get(7, d["id"])
    assert await mo.run_stage(7, d["id"], next(x for x in row["media"] if x["id"] == mid), "p1", {})
    assert paths and paths[0].name == media_proxy.name_for(m["sha256"]), "整理 / 识别吃代理"


@needs_ff
async def test_服务器不给本地优先素材自己生成代理(env: dict[str, Any], clips: dict[str, Path],
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    a, d, mid = await _setup(clips)
    m = next(x for x in d["media"] if x["id"] == mid)
    m["probe"]["video"]["width"] = m["probe"]["video"]["display_width"] = 3840
    m["probe"]["video"]["height"] = m["probe"]["video"]["display_height"] = 2160
    assert media_proxy.needs_proxy(m)

    class B:
        async def candidates(self, limit: int) -> list[dict[str, Any]]:
            return [{"eid": 7, "draft_id": d["id"], "media": m}]

    monkeypatch.setattr(media_proxy, "_backend", B())

    async def _boom(*x: Any) -> str:
        raise AssertionError("不该给本地优先素材在服务器上生成代理")

    monkeypatch.setattr(media_proxy, "make_proxy", _boom)
    assert await media_proxy.run_once() == 0


# ══ ⑤ 端点全链路 + 企业隔离 ═══════════════════════════════════════════════
@needs_ff
def test_端点_登记_多片传代理_找回原片_别家一律拒(env: dict[str, Any], mem: cc.MemBackend, clips: dict[str, Path],
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    who: dict[str, Any] = {"u": EMP}

    async def _user() -> dict[str, Any]:
        return who["u"]

    app = FastAPI()
    app.include_router(local_render_api.router)
    app.include_router(content_api.router)
    app.dependency_overrides[dashboard_api.current_user] = _user
    c = TestClient(app)
    reg = c.post("/api/local-render/agents", json={"label": "小陈的笔记本", "engine": base.ENGINE}).json()
    hd = {"X-Agent-Id": reg["agent_id"], "X-Agent-Key": reg["key"]}
    did = c.post("/api/content/drafts", json={"kind": "video", "title": "t"}).json()["id"]
    r = c.post(f"/api/content/drafts/{did}/local-media", json=_body(clips["orig"]), headers=hd)
    assert r.status_code == 200, r.text
    mid = r.json()["media_id"]
    it = next(x for x in r.json()["draft"]["media"] if x["id"] == mid)
    assert it["url"] is None and it["local"]["state"] == "ok"
    monkeypatch.setattr(lr, "CHUNK_MAX", 64 * 1024)
    raw = clips["proxy"].read_bytes()
    st = c.post(f"/api/content/drafts/{did}/local-media/{mid}/proxy",
                json={"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}, headers=hd).json()
    assert st["chunks"] > 1
    for i in range(st["chunks"]):
        piece = raw[i * st["chunk"]:(i + 1) * st["chunk"]]
        assert c.post(f"/api/content/drafts/{did}/local-media/{mid}/proxy/{i}", content=piece,
                      headers=hd).status_code == 200
    done = c.post(f"/api/content/drafts/{did}/local-media/{mid}/proxy/complete", headers=hd)
    assert done.status_code == 200 and done.json()["local"]["proxy"] is True
    sha = hashlib.sha256(clips["orig"].read_bytes()).hexdigest()
    assert c.post(f"/api/content/drafts/{did}/local-media/{mid}/relink", json={"sha256": sha},
                  headers=hd).status_code == 200
    # 同企业另一个员工：看不到这条草稿 → 404（不暴露存在）
    who["u"] = EMP2
    reg2 = c.post("/api/local-render/agents", json={"label": "小周", "engine": base.ENGINE}).json()
    hd2 = {"X-Agent-Id": reg2["agent_id"], "X-Agent-Key": reg2["key"]}
    assert c.post(f"/api/content/drafts/{did}/local-media", json=_body(clips["orig"]), headers=hd2).status_code == 404
    assert c.post(f"/api/content/drafts/{did}/local-media/{mid}/relink", json={"sha256": sha},
                  headers=hd2).status_code == 404
    # 别家企业：拿着这台电脑的密钥也不行
    who["u"] = OTHER
    assert c.post(f"/api/content/drafts/{did}/local-media", json=_body(clips["orig"]), headers=hd).status_code == 404
    loop = asyncio.new_event_loop()
    try:
        row = loop.run_until_complete(cs.get(7, did))
    finally:
        loop.close()
    m = next(x for x in row["media"] if x["id"] == mid)
    assert lm.holders(m) == [reg["agent_id"]]
