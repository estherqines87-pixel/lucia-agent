"""专业视频 后半：上传判型改问渲染容器 + ProRes RAW 开关 + 系统页「视频引擎」。

锁住：
① 本机判「需要转码」的 APV / ProRes RAW / 读不出的编码，渲染容器在时再问它的 ffprobe——能解就改成「可用」（条目 engine=render、
   codec=编码名）；渲染容器不在照旧「需要转码」+ 做法（不碰渲染容器）；文件头就能断定的 BRAW 等不问；
② PRORES_RAW_DECODE 两态（晚改口「要开放·前提是法律条文要弄好」）：默认（未设 / 1）= 放行；设 0（或 off / false / no）
   = ProRes RAW 仍「需要转码」+ 原做法；APV 默认放行；开着时传上来、后来关了的 ProRes RAW 素材，成片照「需要转码」跳过；
   商标归属说明：系统页「视频引擎」完整一句（中英马·前后端同一句）；
③ 只有渲染容器能解的素材：识别 / 缩略图在渲染容器里跑（不在 = 识别失败「no_engine」·照常退避），成片规格带 engine=render；
④ render_remote.caps / status 与系统页 engine_view：标准版 / 增强版 / 增强版（显卡加速）+ 能处理的专业素材（只列探测通过的）
   + 关着时「ProRes RAW（未开放）」；
⑤ （LUCIA_TEST_RENDER_IMAGE 设了才跑）真渲染容器：本机认不出的 aprn / apv1 文件，渲染容器认得；开关两态真跑。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import content_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import content_upload as cu
from poc_pharma.shared import media_probe as mp
from poc_pharma.shared import media_sniff as ms
from poc_pharma.shared import render_agent as ra
from poc_pharma.shared import render_remote as rr
from poc_pharma.shared import video_encoders as venc
from poc_pharma.tests.unit import render_container_fixture as rcf
from poc_pharma.tests.unit import test_content_center_1018 as cc

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")
needs_rc = pytest.mark.skipif(not rcf.IMAGE, reason="设 LUCIA_TEST_RENDER_IMAGE 才跑真渲染容器")
mem = cc.mem
EMP = cc.EMP
BOSS = cc.BOSS
MOV_HEAD = b"\x00\x00\x00\x14ftypqt  \x00\x00\x02\x00qt  " + b"\x00" * 64


@pytest.fixture(autouse=True)
def _iso(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    monkeypatch.delenv("LUCIA_RENDER_SOCK", raising=False)
    monkeypatch.delenv("PRORES_RAW_DECODE", raising=False)
    venc._MEM.clear()
    rr._INFO.update(at=0.0, path="", val=None)
    rr._STATE.update(down_until=0.0, lost_at=0.0)
    rr._CAPS.update(key="", val=None)
    yield
    venc._MEM.clear()
    rr._INFO.update(at=0.0, path="", val=None)
    rr._STATE.update(down_until=0.0, lost_at=0.0)
    rr._CAPS.update(key="", val=None)


def _info(name: str, tag: str) -> dict[str, Any]:
    return {"streams": [{"index": 0, "codec_type": "video", "codec_name": name, "codec_tag_string": tag,
                         "width": 3840, "height": 2160}], "format": {"duration": "4.0", "format_name": "mov,mp4"}}


LOCAL_PRR = {"streams": [{"index": 0, "codec_type": "video", "codec_tag_string": "aprn", "width": 3840,
                          "height": 2160}], "format": {"duration": "4.0"}}
LOCAL_APV = {"streams": [{"index": 0, "codec_type": "video", "codec_tag_string": "apv1", "width": 3840,
                          "height": 2160}], "format": {"duration": "4.0"}}
RENDER_DECS = frozenset({"h264", "hevc", "prores", "prores_raw", "apv", "aac"})


# ═══ ① ② 判型 ══════════════════════════════════════════════════════════
def test_ProRes_RAW开关_默认开_设0才关() -> None:
    import os
    for v, want in ((None, True), ("", True), ("1", True), (" 1 ", True), ("yes", True), ("0", False), (" 0 ", False),
                    ("off", False), ("FALSE", False), ("no", False)):
        if v is None:
            os.environ.pop("PRORES_RAW_DECODE", None)
        else:
            os.environ["PRORES_RAW_DECODE"] = v
        assert rr.prores_raw_allowed() is want, v
    os.environ.pop("PRORES_RAW_DECODE", None)


def test_judge_av_ProRes_RAW两态_APV看解码器() -> None:
    det = ms.classify(MOV_HEAD, "A001.mov")
    assert det is not None and not det.get("transcode")
    info = _info("prores_raw", "aprn")
    assert cu.judge_av(det, info, RENDER_DECS)[:2] == ("transcode", "prores_raw"), "判型函数本身不看开关（调用方传）"
    assert cu.judge_av(det, info, RENDER_DECS, prores_raw_ok=True)[:2] == ("video", "")
    assert cu.judge_av(det, info, RENDER_DECS - {"prores_raw"}, prores_raw_ok=True)[:2] == ("transcode", "prores_raw"), \
        "开关开着、但这个构建没有解码器：照旧要转码"
    assert cu.judge_av(det, LOCAL_PRR, frozenset({"h264"}), prores_raw_ok=True)[:2] == ("transcode", "prores_raw"), \
        "本机认不出名字（只有四字符码）：开关开着也不放行"
    assert cu.judge_av(det, _info("apv", "apv1"), RENDER_DECS)[:2] == ("video", ""), "APV 默认放行"
    assert cu.judge_av(det, LOCAL_APV, frozenset({"h264"}))[:2] == ("transcode", "apv")


class _Probes:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, local: dict[str, Any], remote: dict[str, Any] | None,
                 avail: bool = True) -> None:
        self.remote_calls = 0

        async def _local(path: Path) -> dict[str, Any]:
            return local

        async def _remote(path: Path) -> dict[str, Any] | None:
            self.remote_calls += 1
            return remote

        monkeypatch.setattr(cu, "probe_streams", _local)
        monkeypatch.setattr(cu, "probe_streams_remote", _remote)
        monkeypatch.setattr(cu, "decoders", lambda: frozenset({"h264", "hevc", "prores"}))
        monkeypatch.setattr(rr, "available", lambda: avail)
        monkeypatch.setattr(rr, "caps", lambda force=False: {"decoders": RENDER_DECS, "filters": frozenset({"ocio"})}
                            if avail else None)


async def _finish(name: str = "A001.mov") -> dict[str, Any]:
    d = await cc._new(EMP)
    p = cs.media_dir(7, d["id"]) / "m_0123456789ab.mov"
    p.write_bytes(MOV_HEAD)
    det = ms.classify(MOV_HEAD, name)
    assert det is not None
    return await cu.finish_item(7, d, p, det, label=name, sha="ab" * 32, size=len(MOV_HEAD), source="web")


async def test_上传_APV_渲染容器在就可用(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = _Probes(monkeypatch, LOCAL_APV, _info("apv", "apv1"))
    it = await _finish()
    assert it["kind"] == "video" and it["engine"] == "render" and it["codec"] == "apv" and "transcode" not in it
    assert (it["w"], it["h"], it["dur"]) == (3840, 2160, 4.0) and pr.remote_calls == 1


async def test_上传_ProRes_RAW_默认放行_设0仍要转码(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    _Probes(monkeypatch, LOCAL_PRR, _info("prores_raw", "aprn"))
    it = await _finish()
    assert it["kind"] == "video" and it["engine"] == "render" and it["codec"] == "prores_raw", "默认开放"
    monkeypatch.setenv("PRORES_RAW_DECODE", "0")
    it2 = await _finish()
    assert it2["kind"] == "transcode" and it2["transcode"] == ms.guide("prores_raw") and "engine" not in it2
    assert it2["transcode"]["guide"] == ms.GUIDES["prores_raw"], "关着：做法原样"


async def test_上传_渲染容器不在_照旧要转码_不碰它(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = _Probes(monkeypatch, LOCAL_APV, _info("apv", "apv1"), avail=False)
    it = await _finish()
    assert it["kind"] == "transcode" and it["transcode"]["key"] == "apv" and pr.remote_calls == 0


async def test_上传_文件头就断定的RAW_不问渲染容器(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = _Probes(monkeypatch, LOCAL_APV, _info("apv", "apv1"))
    d = await cc._new(EMP)
    head = MOV_HEAD
    p = cs.media_dir(7, d["id"]) / "m_0123456789ab.braw"
    p.write_bytes(head)
    det = ms.classify(head, "A001.braw")
    assert det is not None and det.get("transcode") == "braw"
    it = await cu.finish_item(7, d, p, det, label="A001.braw", sha="cd" * 32, size=len(head), source="web")
    assert it["kind"] == "transcode" and pr.remote_calls == 0


async def test_上传_本机能解的_不问渲染容器(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = _Probes(monkeypatch, _info("h264", "avc1"), _info("h264", "avc1"))
    it = await _finish()
    assert it["kind"] == "video" and "engine" not in it and "codec" not in it and pr.remote_calls == 0, \
        "本机能解的素材条目与以前逐字节相同"


# ═══ ② 关了开关的老素材 / ③ 只有渲染容器能解的素材 ════════════════════════════
async def _draft_items(items: list[dict[str, Any]]) -> dict[str, Any]:
    d = await cc._new(EMP, kind="video")
    for it in items:
        (cs.media_dir(7, d["id"]) / it["name"]).write_bytes(MOV_HEAD)
        it["rel_path"] = cs.rel_path(7, d["id"], it["name"])
    return await cs.update(7, d["id"], {}, media=items)


def _vid(mid: str, **kw: Any) -> dict[str, Any]:
    return {"id": mid, "kind": "video", "name": f"{mid}.mov", "sha256": f"s{mid}", "size": 1, "label": f"{mid}.mov",
            "dur": 4.0, **kw}


async def test_成片_关了开关的ProRes_RAW照需要转码跳过_APV带引擎要求(mem: cc.MemBackend,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    d = await _draft_items([_vid("m_00000000000a", engine="render", codec="prores_raw"),
                            _vid("m_00000000000b", engine="render", codec="apv"), _vid("m_00000000000c")])
    rs2, _s2, _u2 = await cj._render_spec(d)
    assert len(rs2["shots"]) == 3 and rs2["shots"][0]["engine"] == "render" and "skipped" not in rs2, "默认开放：照常成片"
    monkeypatch.setenv("PRORES_RAW_DECODE", "0")
    rspec, _s, _u = await cj._render_spec(d)
    assert [s["path"].rsplit("/", 1)[-1] for s in rspec["shots"]] == ["m_00000000000b.mov", "m_00000000000c.mov"]
    assert rspec["shots"][0]["engine"] == "render" and "engine" not in rspec["shots"][1]
    assert rspec["skipped"] == ["m_00000000000a.mov"], "关了开关：老素材照「需要转码」跳过"
    only = await _draft_items([_vid("m_00000000000d", engine="render", codec="prores_raw")])
    with pytest.raises(cs.ContentError) as ei:
        await cj._render_spec(only)
    assert str(ei.value) == cj.TRANSCODE_ONLY


async def test_识别_只有渲染容器能解的_在渲染容器里跑(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "a.mov"
    f.write_bytes(MOV_HEAD)

    async def _boom(cmd: list[str], timeout: float, limit: int = 0) -> tuple[int, bytes]:
        raise AssertionError("本机 ffprobe 不该跑")

    monkeypatch.setattr(mp, "run_capped", _boom)
    monkeypatch.setattr(mp, "_apply_vendor_async", lambda *a, **k: _none())
    monkeypatch.setattr(rr, "available", lambda: False)
    p = await mp.probe_path(f, label="a.mov", engine="render")
    assert p["ok"] is False and p["error"] == "no_engine"
    ff = {"streams": [{"index": 0, "codec_type": "video", "codec_name": "apv", "codec_tag_string": "apv1",
                       "width": 3840, "height": 2160, "pix_fmt": "yuv422p10le", "r_frame_rate": "30/1",
                       "avg_frame_rate": "30/1"}], "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "4.0"}}
    seen: list[list[str]] = []

    def _run(args: list[str], *, timeout: float, input: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
        seen.append(args)
        out = json.dumps(ff).encode() if "-show_streams" in args else b"0.0\n0.033333\n0.066667\n"
        return subprocess.CompletedProcess(args, 0, out, b"")

    monkeypatch.setattr(rr, "available", lambda: True)
    monkeypatch.setattr(rr, "run", _run)
    p2 = await mp.probe_path(f, label="a.mov", engine="render")
    assert p2["ok"] is True and p2["engine"] == "render" and p2["video"]["codec"] == "apv"
    assert seen and all(a[0] == "ffprobe" and "nice" not in a for a in seen), "渲染容器里不带本机 nice 前缀"


async def _none() -> None:
    return None


# ═══ ④ 系统页「视频引擎」══════════════════════════════════════════════════
def test_引擎视图_标准版_增强版_显卡加速_关着的ProRes_RAW() -> None:
    v = content_api.engine_view({"engine": "local", "available": False})
    assert v == {"engine": "local", "key": "local", "label": "标准版", "hw": False, "accel": "", "tech": "", "gpu": "",
                 "pro": [], "closed": []}
    st = {"engine": "render", "available": True, "hw": True, "gpu": "NVIDIA GeForce RTX 4070",
          "pro": {"log_restore": True, "apv": True, "prores_raw": False, "prores_raw_closed": True,
                  "hevc_422_hw_dec": False, "h264_422_hw_dec": False, "h264_10_hw_enc": False, "hevc_422_hw_enc": False}}
    v2 = content_api.engine_view(st)
    assert v2["label"] == "增强版（显卡加速）" and v2["gpu"] == "NVIDIA GeForce RTX 4070"
    assert [p["key"] for p in v2["pro"]] == ["log_restore", "apv"]
    assert v2["closed"] == [{"key": "prores_raw", "label": "Apple ProRes RAW（未开放）"}]
    v3 = content_api.engine_view({**st, "hw": False, "pro": {**st["pro"], "prores_raw": True, "prores_raw_closed": False,
                                                             "hevc_422_hw_dec": True}})
    assert v3["label"] == "增强版（CPU）" and v3["gpu"] == "" and v3["closed"] == [] and v3["accel"] == "cpu"
    assert [p["key"] for p in v3["pro"]] == ["log_restore", "apv", "prores_raw", "hevc_422_hw_dec"]
    for p in v3["pro"]:
        assert not any(w in p["label"] for w in ("Claude", "Opus", "模型", "token")), "只出人话与专业名词"


def test_没配渲染容器_状态是标准版_不碰文件系统(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rr, "info", lambda *a, **k: (_ for _ in ()).throw(AssertionError("没配不该问代理")))
    st = rr.status()
    assert st["engine"] == "local" and st["configured"] is False and st["available"] is False and st["pro"] == {}
    assert rr.caps() is None and rr.can_decode("apv") is False and rr.has_filter("ocio") is False


@pytest.fixture
def agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """代理起在测试进程里（协议同容器·ffmpeg 用本机的）。"""
    root = tmp_path / "content"
    root.mkdir()
    monkeypatch.setenv("RENDER_AGENT_ROOTS", str(root))
    sock_dir = Path(tempfile.mkdtemp(prefix="rp", dir="/tmp"))
    srv = ra.make_server(str(sock_dir / "agent.sock"))
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    th.start()
    monkeypatch.setenv("LUCIA_RENDER_SOCK", str(sock_dir / "agent.sock"))
    try:
        yield root
    finally:
        ra.stop(srv)
        shutil.rmtree(sock_dir, ignore_errors=True)


@needs_ff
def test_能力清单与状态_经代理真问ffmpeg(agent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    c = rr.caps()
    assert c is not None and "h264" in c["decoders"] and "scale" in c["filters"] and "=" not in c["decoders"]
    assert rr.caps() is c, "同一构建：缓存（不再起进程）"
    st = rr.status()
    assert st["engine"] == "render" and st["available"] is True and st["hw"] is False, "CONTENT_HWENC=off → 不算显卡加速"
    assert st["pro"]["log_restore"] == ("ocio" in c["filters"])
    v = content_api.engine_view(st)
    assert v["label"] == "增强版（CPU）" and v["engine"] == "render" and v["accel"] == "cpu"
    monkeypatch.setattr(rr, "caps", lambda force=False: {"decoders": c["decoders"] | {"prores_raw"},
                                                          "filters": c["filters"]})
    st2 = rr.status()
    assert st2["pro"]["prores_raw"] is True and st2["pro"]["prores_raw_closed"] is False, "默认开放"
    monkeypatch.setenv("PRORES_RAW_DECODE", "0")
    st3 = rr.status()
    assert st3["pro"]["prores_raw"] is False and st3["pro"]["prores_raw_closed"] is True


async def test_系统页端点(mem: cc.MemBackend) -> None:
    r = await content_api.video_engine(user=BOSS)
    assert r["label"] == "标准版" and r["engine"] == "local" and r["log_restore"]["look"] == "soft709"
    assert r["trademark"] == rr.PRORES_TRADEMARK_NOTICE
    meta = await content_api.content_meta(user=BOSS)
    assert meta["render_engine"]["key"] == "local" and meta["log_restore"]["config"].startswith("ocio://studio-config-v5")


def test_商标归属说明_前后端同一句_三语都有_系统页卡片无条件显示() -> None:
    import re as _re
    notice = "Apple ProRes 和 ProRes RAW 是 Apple Inc. 的商标；本产品与 Apple 无关联、未获 Apple 认可。"
    assert rr.PRORES_TRADEMARK_NOTICE == notice
    src = Path(__file__).resolve().parents[3] / "frontend" / "src"
    card = (src / "VideoEngine.tsx").read_text(encoding="utf-8")
    assert f'export const PRORES_TM_NOTICE = "{notice}";' in card
    i_ret = card.index("return (\n    <QsCard")
    assert "{t(PRORES_TM_NOTICE)}" in card[i_ret:], "卡片里无条件显示（标准版的说明里也有 ProRes 字样）"
    en = (src / "i18n_en.ts").read_text(encoding="utf-8")
    ms_ = (src / "i18n_ms.ts").read_text(encoding="utf-8")
    assert _re.search(_re.escape(f'"{notice}": "Apple ProRes and ProRes RAW are trademarks of Apple Inc.') + r"[^\n]*Apple\.\",", en)
    assert f'"{notice}": "Apple ProRes dan ProRes RAW ialah tanda dagangan Apple Inc.' in ms_
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert "<VideoEngineCard />" in (src / f).read_text(encoding="utf-8"), f"{f}：系统页两壳都挂卡片"


# ═══ ⑤ 真渲染容器（opt-in）════════════════════════════════════════════════
@pytest.fixture
def real(monkeypatch: pytest.MonkeyPatch) -> Iterator[rcf.Container]:
    c = rcf.start()
    monkeypatch.setenv("LUCIA_RENDER_SOCK", str(c.sock))
    try:
        yield c
    finally:
        c.stop()


def _patched_mov(d: Path, tag: bytes) -> Path:
    """本机 ffmpeg 出一段 H.264 MOV，再把 stsd 里的 avc1 改成目标四字符码（aprn = ProRes RAW / apv1 = APV）——
    只为让两个 ffprobe 认「编码是什么」（内容不能解码）。不下载任何素材。"""
    base = d / "base.mov"
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-f", "mov", str(base)], check=True)
    raw = bytearray(base.read_bytes())
    j = raw.find(b"avc1", raw.find(b"stsd"))
    raw[j:j + 4] = tag
    out = d / f"m_{tag.decode()}00000000.mov"
    out.write_bytes(bytes(raw))
    base.unlink()
    return out


@needs_rc
@needs_ff
async def test_真容器_本机认不出的格式渲染容器认得_开关两态(real: rcf.Container, monkeypatch: pytest.MonkeyPatch) -> None:
    d = real.content / "7" / "1"
    d.mkdir(parents=True)
    prr, apv = _patched_mov(d, b"aprn"), _patched_mov(d, b"apv1")
    c = rr.caps()
    assert c is not None and {"prores_raw", "apv"} <= c["decoders"] and "ocio" in c["filters"]
    for f, key in ((prr, "prores_raw"), (apv, "apv")):
        det = ms.classify(f.read_bytes()[:4096], "A001.mov")
        assert det is not None
        local = await cu.probe_streams(f)
        assert cu.judge_av(det, local, cu.decoders())[:2] == ("transcode", key), "本机 7.1 认不出"
    det = ms.classify(apv.read_bytes()[:4096], "A001.mov")
    assert det is not None
    got = await cu.judge_render(det, "apv", apv)
    assert got is not None and got[0] == "video" and got[2]["codec_name"] == "apv", "APV 默认放行"
    got2 = await cu.judge_render(det, "prores_raw", prr)
    assert got2 is not None and got2[2]["codec_name"] == "prores_raw", "ProRes RAW 默认放行"
    st = rr.status()
    assert st["engine"] == "render" and st["pro"]["log_restore"] and st["pro"]["apv"] and st["pro"]["prores_raw"]
    monkeypatch.setenv("PRORES_RAW_DECODE", "0")
    assert await cu.judge_render(det, "prores_raw", prr) is None, "设 0：ProRes RAW 照旧要转码"
    assert rr.status()["pro"]["prores_raw_closed"] is True
    p = await mp.probe_path(apv, label="A001.mov", engine="render")
    assert p["engine"] == "render" and (p.get("video") or {}).get("codec") == "apv"
