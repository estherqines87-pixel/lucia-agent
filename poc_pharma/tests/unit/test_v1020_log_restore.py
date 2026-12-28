"""专业视频 后半：Log 自动还原 v2（shared/video_log + content_jobs + short_video）。

锁住：
① 配置固定成 studio-config v5（不用 latest·升级不悄悄换观感）、`ocio\\://` 冒号转义、三种观感的滤镜串、作业代理放行；
② 谁说了算：用户 LUT 优先 > 人工点选 / 同机型记忆 / 自动识别高置信 → 自动还原；自动识别中低置信、「疑似 Log」只提示；
   OCIO 没有内置变换的（N-Log / D-Log M / S-Log2 / 初代 Canon Log / F-Log…）只提示上传 LUT；人工说「不是 Log」不还原；
③ 只有会还原的素材才进预览指纹（低置信 / 疑似 / 要 LUT 的不改指纹·不让老预览无故过期）；
④ 渲染容器不在 / 没有 ocio 滤镜 / 成片中途改本机：原样出 + 一句警告（与以前一样）；只有渲染容器能解的素材本机成片说人话；
⑤ （LUCIA_TEST_RENDER_IMAGE 设了才跑）真渲染容器：每种 Log 内置空间都能跑；成片真还原、码值对得上理论值；有 LUT 时走 LUT。
"""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import render_agent as ra
from poc_pharma.shared import render_remote as rr
from poc_pharma.shared import short_video as sv
from poc_pharma.shared import video_encoders as venc
from poc_pharma.shared import video_log as vlog
from poc_pharma.shared import video_lut as vl
from poc_pharma.tests.unit import render_container_fixture as rcf
from poc_pharma.tests.unit import test_content_center_1018 as cc

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="需要 ffmpeg/ffprobe")
needs_rc = pytest.mark.skipif(not rcf.IMAGE, reason="设 LUCIA_TEST_RENDER_IMAGE 才跑真渲染容器")
mem = cc.mem
EMP = cc.EMP
SL3 = "slog3_sgamut3cine"


@pytest.fixture(autouse=True)
def _iso(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("CONTENT_HWENC", "off")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    monkeypatch.delenv("LUCIA_RENDER_SOCK", raising=False)
    monkeypatch.delenv("LOG_LOOK", raising=False)
    venc._MEM.clear()
    rr._INFO.update(at=0.0, path="", val=None)
    rr._STATE.update(down_until=0.0, lost_at=0.0)
    rr._CAPS.update(key="", val=None)
    yield
    venc._MEM.clear()
    rr._INFO.update(at=0.0, path="", val=None)
    rr._STATE.update(down_until=0.0, lost_at=0.0)
    rr._CAPS.update(key="", val=None)


def _col(value: str, *, source: str = "auto", conf: str = "high", family: str | None = None,
         suspect: str | None = None) -> dict[str, Any]:
    from poc_pharma.shared import media_probe as mp
    c: dict[str, Any] = {"value": value, "family": family or mp.color_family(value), "source": source, "conf": conf}
    if suspect:
        c["suspect"] = suspect
    return c


def _eff(color: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "video", "ok": True, "color": color, "speed": {"value": "normal"}, "lens": {"value": 1.0}}


# ═══ ① 滤镜串 ════════════════════════════════════════════════════════════
def test_配置固定v5_冒号转义_不用latest() -> None:
    assert vlog.OCIO_CONFIG == "ocio://studio-config-v5.0.0_aces-v2.1_ocio-v2.6"
    for look in vlog.LOOKS:
        chain = ",".join(vlog.ocio_chain(SL3, "bt709", look) or [])
        assert "config='ocio\\://studio-config-v5.0.0_aces-v2.1_ocio-v2.6'" in chain
        assert "latest" not in chain and "ocio://" not in chain, "冒号必须在单引号里再转义一次（）"


def test_内置空间登记表_名字安全() -> None:
    assert vlog.OCIO_SPACES == {
        "slog3_sgamut3cine": "S-Log3 S-Gamut3.Cine", "slog3_sgamut3": "S-Log3 S-Gamut3", "vlog": "V-Log V-Gamut",
        "dlog": "D-Log D-Gamut", "clog2": "CanonLog2 CinemaGamut D55", "clog3": "CanonLog3 CinemaGamut D55",
        "apple_log": "Apple Log", "apple_log2": "Apple Log 2", "bmd_film": "BMDFilm WideGamut Gen5"}
    from poc_pharma.shared import media_probe as mp
    logs = {k for k, v in mp.COLOR_OPTS.items() if v[1] == "log"}
    assert set(vlog.OCIO_SPACES) | vlog.NEED_LUT == logs, "每种 Log 要么有内置变换、要么明确要用户 LUT"
    assert not set(vlog.OCIO_SPACES) & vlog.NEED_LUT
    for name in [*vlog.OCIO_SPACES.values(), "Camera Rec.709", "Linear Rec.709 (sRGB)", "Rec.1886 Rec.709 - Display",
                 "ACES 2.0 - SDR 100 nits (Rec.709)"]:
        assert not set(name) & set("':,;\\=[]"), f"滤镜参数里不能有要转义的字符：{name}"


def test_三种观感的滤镜串() -> None:
    cam = vlog.ocio_chain(SL3, "bt709", "camera709")
    assert cam == ["scale=in_color_matrix=bt709:in_range=pc:out_range=pc", "format=gbrpf32le",
                   "ocio=config='ocio\\://studio-config-v5.0.0_aces-v2.1_ocio-v2.6':input='S-Log3 S-Gamut3.Cine':"
                   "output='Camera Rec.709'"]
    aces = vlog.ocio_chain("vlog", "bt709", "aces_sdr")
    assert aces is not None
    assert aces[-1].endswith(":input='V-Log V-Gamut':display='Rec.1886 Rec.709 - Display':"
                             "view='ACES 2.0 - SDR 100 nits (Rec.709)'")
    soft = vlog.ocio_chain("apple_log", "bt2020nc", "soft709")
    assert soft is not None
    assert soft[0] == "scale=in_color_matrix=bt2020:in_range=pc:out_range=pc", "矩阵按素材标记（Apple Log 一般 BT.2020）"
    assert ":input='Apple Log':output='Linear Rec.709 (sRGB)'" in soft[2]
    assert soft[3] == "setparams=color_trc=linear:colorspace=bt709:color_primaries=bt709"
    assert soft[4] == "tonemap=tonemap=mobius:param=0.5:peak=16.0:desat=2.0"
    assert soft[5].endswith(":input='Linear Rec.709 (sRGB)':output='Camera Rec.709'")
    assert vlog.ocio_chain("nlog") is None and vlog.ocio_chain("dlog_m") is None and vlog.ocio_chain("") is None


def test_作业代理放行这些滤镜串() -> None:
    for key in vlog.OCIO_SPACES:
        for look in vlog.LOOKS:
            vf = ",".join([*(vlog.ocio_chain(key, "bt709", look) or []), "format=rgb24"])
            argv = ["ffmpeg", "-i", "/srv/c/1/2/m_000000000001.mov", "-vf", vf, "-f", "rawvideo", "pipe:1"]
            assert ra.validate(argv, ["/srv/c"])[1:] == argv[1:]


def test_LOG_LOOK_默认柔和高光_可改_乱填回默认(monkeypatch: pytest.MonkeyPatch) -> None:
    assert vlog.DEFAULT_LOOK == "soft709" and vlog.look() == "soft709"
    for v in ("camera709", "aces_sdr", "SOFT709"):
        monkeypatch.setenv("LOG_LOOK", v)
        assert vlog.look() == v.lower()
    monkeypatch.setenv("LOG_LOOK", "vivid")
    assert vlog.look() == "soft709"
    monkeypatch.setenv("LOG_LOOK", "camera709")
    assert "tonemap" not in ",".join(vlog.ocio_chain(SL3) or [])


# ═══ ② 谁说了算 ═══════════════════════════════════════════════════════════
@pytest.mark.parametrize(("color", "state"), [
    (_col(SL3, source="manual", conf="high"), "auto"),
    (_col("vlog", source="remembered", conf="high"), "auto"),
    (_col(SL3, source="auto", conf="high"), "auto"),
    (_col("slog3_sgamut3", source="auto", conf="medium"), "confirm"),
    (_col("clog2", source="auto", conf="low"), "confirm"),
    (_col("nlog", source="manual"), "need_lut"),
    (_col("dlog_m", source="remembered"), "need_lut"),
    (_col("slog2", source="auto"), "need_lut"),
    (_col("clog", source="manual"), "need_lut"),
    (_col("log_other", source="manual"), "need_lut"),
    (_col("unknown", conf="low", family="unknown", suspect="log"), "suspect"),
    (_col("unknown", conf="low", family="unknown", suspect="apple_log"), "suspect"),
    (_col("unknown", conf="low", family="unknown", suspect="nlog"), "suspect"),
    (_col("unknown", conf="low", family="unknown"), "none"),
    (_col("sdr", conf="medium"), "none"),
    (_col("hlg"), "none"),
    (_col("as_is", source="manual", family="unknown"), "none"),
])
def test_还原判定(color: dict[str, Any], state: str) -> None:
    assert vlog.decide(color)["state"] == state


def test_成片键_只有会还原的才进预览指纹() -> None:
    a = cj.effective_shot(_eff(_col(SL3, source="manual")))
    assert a["log"] is True and a["log_restore"] == SL3 and a["log_look"] == "soft709"
    for c in (_col(SL3, conf="medium"), _col("nlog", source="manual")):
        h = cj.effective_shot(_eff(c))
        assert h.get("log") is True and "log_restore" not in h and "log_look" not in h, "中置信 / 要 LUT：键与以前相同"
    assert cj.effective_shot(_eff(_col("unknown", conf="low", family="unknown", suspect="log"))) == {}, "疑似 Log 不改指纹"


async def _draft_with(media: list[tuple[str, str, Path]], **kw: Any) -> dict[str, Any]:
    d = await cc._new(EMP, **kw)
    items = []
    for mid, kind, src in media:
        name = f"{mid}{src.suffix}"
        shutil.copy(src, cs.media_dir(7, d["id"]) / name)
        items.append({"id": mid, "kind": kind, "name": name, "rel_path": cs.rel_path(7, d["id"], name),
                      "sha256": f"s{mid}", "size": 1})
    return await cs.update(7, d["id"], {}, media=items)


def _cube_identity() -> bytes:
    rows = [f"{r} {g} {b}" for b in (0.0, 1.0) for g in (0.0, 1.0) for r in (0.0, 1.0)]
    return ("LUT_3D_SIZE 2\n" + "\n".join(rows) + "\n").encode()


async def test_成片规格_LUT优先_否则OCIO_人工说不是Log不还原(mem: cc.MemBackend, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    vid = tmp_path / "v.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    ids = ["m_00000000000a", "m_00000000000b", "m_00000000000c", "m_00000000000d"]
    d = await _draft_with([(i, "video", vid) for i in ids], channels=["douyin"])
    effs = {ids[0]: _eff(_col(SL3, source="manual")), ids[1]: _eff(_col("dlog_m", source="manual")),
            ids[2]: _eff(_col(SL3, conf="medium")), ids[3]: _eff(_col("unknown", conf="low", family="unknown",
                                                                         suspect="log"))}

    async def _e(eid: Any, draft: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return effs

    monkeypatch.setattr(cj, "effective_media", _e)
    rspec, _s, _u = await cj._render_spec({**d, "video": {"spec": cj.normalize_spec({}, d)}})
    a, b, c, e = rspec["shots"]
    assert a["log"] == SL3 and rspec["log_look"] == "soft709", "人工点选的 S-Log3：OCIO 还原"
    assert "log" not in b and "log" not in c and "log" not in e, "要 LUT / 中置信 / 疑似：不还原"
    assert not any("lut" in s for s in rspec["shots"])
    monkeypatch.setenv("LOG_LOOK", "aces_sdr")
    assert (await cj._render_spec({**d, "video": {"spec": cj.normalize_spec({}, d)}}))[0]["log_look"] == "aces_sdr"
    # 用户 LUT（只套 Log 素材）：LUT 优先、不再叠 OCIO
    info = vl.save(cs.media_dir(7, d["id"]), _cube_identity(), "我的.cube")
    spec = cj.normalize_spec({"lut": {"name": info["name"]}}, d)
    rs2, _s2, _u2 = await cj._render_spec({**d, "video": {"spec": spec}})
    a2, b2, c2, e2 = rs2["shots"]
    assert a2["lut"].endswith(info["name"]) and "log" not in a2, "用户自己的 LUT 优先"
    assert b2["lut"].endswith(info["name"]) and c2["lut"].endswith(info["name"]), "D-Log M / 中置信 Log 用用户 LUT"
    assert "lut" not in e2, "疑似 Log（色彩待确认）不算 Log：只套 Log 时不套"
    # 人工在成片里说「这段不是 Log」
    spec3 = cj.normalize_spec({"shots": [{"media_id": ids[0], "log": False}]}, d)
    rs3, _s3, _u3 = await cj._render_spec({**d, "video": {"spec": spec3}})
    assert "log" not in rs3["shots"][0] and "log_look" not in rs3


async def test_界面提示_四种Log状态(mem: cc.MemBackend, tmp_path: Path) -> None:
    vid = tmp_path / "v.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    ids = ["m_00000000000a", "m_00000000000b", "m_00000000000c", "m_00000000000d", "m_00000000000e"]
    d = await _draft_with([(i, "video", vid) for i in ids])
    effs = {ids[0]: _eff(_col(SL3, source="manual")), ids[1]: _eff(_col("nlog", source="manual")),
            ids[2]: _eff(_col("clog3", conf="medium")),
            ids[3]: _eff(_col("unknown", conf="low", family="unknown", suspect="apple_log")),
            ids[4]: _eff(_col("sdr", conf="medium"))}
    h = cj.source_hints(d, effs)
    assert h["log_auto"] == [ids[0]] and h["log_need_lut"] == [ids[1]] and h["log_confirm"] == [ids[2]]
    assert h["log_suspect"] == [ids[3]] and h["log"] == [ids[0], ids[1], ids[2]]


# ═══ ④ 成片模块：开关与回落 ═════════════════════════════════════════════
def _seg(**kw: Any) -> Any:
    s = sv._Seg(index=0, kind="video", path=Path("/x/a.mov"), dur=30)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _plan(segs: list[Any]) -> Any:
    return sv._Plan(fw=320, fh=180, fps=sv.Fraction(30), aspect="16:9", lang="zh", quality="draft", xf=12, segs=segs,
                    nfr=30, caps=[], music_kind="none", music_path=None, music_demuxer=None, end_card=None, title="",
                    warnings=[])


def test_开关_渲染容器在且有ocio才还原_否则原样加警告(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = _seg(log=SL3, log_look="camera709", color_space="bt709"), _seg(log=SL3, lut=Path("/x/lut_0.cube"))
    plan = _plan([a, b])
    monkeypatch.setattr(sv._TL, "engine", "remote", raising=False)
    monkeypatch.setattr(rr, "has_filter", lambda name: name == "ocio")
    sv._log_gate(plan)
    assert a.log_on is True and b.log_on is False and not plan.warnings, "有 LUT 的不走 OCIO"
    chain = ",".join(sv._VideoSource(a, 320, 180, 30, Path("/tmp")).pre_chain(False, False))
    assert "ocio=config=" in chain and "output='Camera Rec.709'" in chain
    assert "lut3d" in ",".join(sv._VideoSource(b, 320, 180, 30, Path("/tmp")).pre_chain(False, False))
    monkeypatch.setattr(rr, "has_filter", lambda name: False)        # 渲染容器是没有 ocio 的老构建
    sv._log_gate(plan)
    assert a.log_on is False and plan.warnings == [sv._W_LOG_LOCAL]
    assert "ocio" not in ",".join(sv._VideoSource(a, 320, 180, 30, Path("/tmp")).pre_chain(False, False))
    monkeypatch.setattr(sv._TL, "engine", "local", raising=False)
    monkeypatch.setattr(rr, "has_filter", lambda name: (_ for _ in ()).throw(AssertionError("本机引擎不问渲染容器")))
    p2 = _plan([_seg(log=SL3)])
    sv._log_gate(p2)
    assert p2.segs[0].log_on is False and p2.warnings == [sv._W_LOG_LOCAL]
    p3 = _plan([_seg()])
    sv._log_gate(p3)
    assert p3.warnings == [], "没有 Log 镜头：不加任何警告（与以前逐字节相同）"


def test_还原过的Log按SDR处理_不再做HDR色调映射() -> None:
    s = _seg(log=SL3, log_on=True, transfer="arib-std-b67")
    assert sv._VideoSource(s, 320, 180, 30, Path("/tmp"))._src_hdr is None
    s2 = _seg(log=SL3, log_on=False, transfer="arib-std-b67")
    assert sv._VideoSource(s2, 320, 180, 30, Path("/tmp"))._src_hdr == "hlg"


def test_中途改本机重做_Log不还原(monkeypatch: pytest.MonkeyPatch) -> None:
    a = _seg(log=SL3, log_on=True)
    plan = _plan([a])
    plan.encodes = []
    monkeypatch.setattr(sv._TL, "engine", "remote", raising=False)
    sv._go_local(plan, [])
    assert a.log_on is False and sv._W_LOG_LOCAL in plan.warnings


@needs_ff
def test_只有渲染容器能解的素材_本机成片说人话(tmp_path: Path) -> None:
    root = tmp_path / "c"
    root.mkdir()
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=25:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(root / "a.mp4")], check=True)
    spec = {"short_side": 120, "quality": "draft", "music": None, "end_card": None, "aspect": "16:9",
            "shots": [{"path": str(root / "a.mp4"), "kind": "video", "dur": 1.0, "engine": "render"}]}
    with pytest.raises(sv.SpecError) as ei:
        sv.render(spec, tmp_path / "out")
    assert str(ei.value) == sv.MSG_NEEDS_RENDER
    assert cj.spec_error_text(str(ei.value), {"media": []}) == sv.MSG_NEEDS_RENDER, "成片失败原因给人看的就是这句"
    assert cj._RENDER_HUMAN[sv.MSG_RENDER_LOST_NEEDED] == sv.MSG_RENDER_LOST_NEEDED
    assert cj._RENDER_HUMAN[sv.MSG_RENDER_NO_ENCODER] == sv.MSG_RENDER_NO_ENCODER


@needs_ff
def test_渲染容器缺编码器_只有它能解的素材_说人话不改本机(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "c"
    root.mkdir()
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=25:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(root / "a.mp4")], check=True)
    monkeypatch.setattr(sv, "_pick_engine", lambda: "remote")
    monkeypatch.setattr(venc, "engine_supports", lambda enc: False)      # lgpl 档：容器里没有 x264、也没有显卡编码
    spec = {"short_side": 120, "quality": "draft", "music": None, "end_card": None, "aspect": "16:9",
            "shots": [{"path": str(root / "a.mp4"), "kind": "video", "dur": 1.0, "engine": "render"}]}
    with pytest.raises(sv.RenderError) as ei:
        sv.render(spec, tmp_path / "out")
    assert str(ei.value) == sv.MSG_RENDER_NO_ENCODER and cj._fail_text(ei.value, {"media": []}) == sv.MSG_RENDER_NO_ENCODER


@needs_ff
def test_本机成片_Log键不改画面_时间线没有还原依据(tmp_path: Path) -> None:
    root = tmp_path / "c"
    root.mkdir()
    subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=192x108:r=25:d=1",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(root / "a.mp4")], check=True)
    base = {"short_side": 120, "quality": "draft", "music": None, "end_card": None, "aspect": "16:9",
            "shots": [{"path": str(root / "a.mp4"), "kind": "video", "dur": 1.0, "motion": "none"}]}
    r0 = sv.render(base, tmp_path / "o0")
    r1 = sv.render({**base, "shots": [{**base["shots"][0], "log": SL3}]}, tmp_path / "o1")
    f0 = subprocess.run(["ffmpeg", "-v", "error", "-i", r0["mp4"], "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                        capture_output=True, check=True).stdout
    f1 = subprocess.run(["ffmpeg", "-v", "error", "-i", r1["mp4"], "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                        capture_output=True, check=True).stdout
    assert f0 == f1, "渲染容器不在：画面与以前逐帧相同"
    assert sv._W_LOG_LOCAL in r1["timeline"]["warnings"] and sv._W_LOG_LOCAL not in r0["timeline"]["warnings"]
    assert "log_restore" not in r1["timeline"]["clips"][0]


# ═══ ⑤ 真渲染容器（opt-in）════════════════════════════════════════════════
@pytest.fixture
def real(monkeypatch: pytest.MonkeyPatch) -> Iterator[rcf.Container]:
    c = rcf.start()
    monkeypatch.setenv("LUCIA_RENDER_SOCK", str(c.sock))
    try:
        yield c
    finally:
        c.stop()


@needs_rc
def test_真容器_每种内置空间三种观感都能跑(real: rcf.Container) -> None:
    for key in vlog.OCIO_SPACES:
        for look in vlog.LOOKS:
            vf = ",".join([*(vlog.ocio_chain(key, "bt709", look) or []), "format=rgb24"])
            p = rr.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x696969:s=16x16:d=0.04",
                        "-vf", vf, "-frames:v", "1", "-f", "rawvideo", "pipe:1"], timeout=60)
            assert p.returncode == 0 and len(p.stdout) == 16 * 16 * 3, (key, look, p.stderr[-300:])
    assert rr.has_filter("ocio")


# 场景线性 Rec.709 的四条竖带：中灰以下 3 档 / 以下 1 档 / 中灰 / 以上 2 档
BANDS = (0.18 / 8, 0.18 / 2, 0.18, 0.72)


def _oetf709(x: float) -> float:
    return (4.5 * x if x < 0.018 else 1.099 * x ** 0.45 - 0.099) * 255


def _slog3_clip(c: rcf.Container) -> Path:
    """合成「相机文件」：场景线性四条竖带 → OCIO 编成 S-Log3 S-Gamut3.Cine → 10bit 4:2:2 ProRes（码值按全范围写·标有限范围
    ——与相机文件同口径：18% 灰 = 码值 420/1023）。"""
    w, h = 320, 180
    img = np.zeros((h, w, 3), np.float32)
    for i, v in enumerate(BANDS):
        img[:, i * w // 4:(i + 1) * w // 4] = v
    raw = np.concatenate([img[..., 1].ravel(), img[..., 2].ravel(), img[..., 0].ravel()]).astype("<f4").tobytes()
    d = c.content / "7" / "1"
    d.mkdir(parents=True, exist_ok=True)
    out = d / "m_00000000000a.mov"
    cfg = vlog.OCIO_CONFIG.replace("ocio://", "ocio\\://")
    vf = (f"ocio=config='{cfg}':input='Linear Rec.709 (sRGB)':output='S-Log3 S-Gamut3.Cine',"
          "scale=out_color_matrix=bt709:out_range=pc,format=yuv422p10le,setparams=range=tv")
    p = rr.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gbrpf32le",
                "-s", f"{w}x{h}", "-r", "25", "-i", "pipe:0", "-vf", vf, "-c:v", "prores_ks", "-profile:v", "3",
                "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                str(out)], timeout=120, input=raw * 100)
    assert p.returncode == 0, p.stderr[-400:]
    return out


def _bands(mp4: str) -> list[float]:
    w, h = 320, 180
    fr = subprocess.run(["ffmpeg", "-v", "error", "-i", mp4, "-vf", "select=eq(n\\,45)", "-frames:v", "1",
                         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    a = np.frombuffer(fr, np.uint8)[: w * h * 3].reshape(h, w, 3).astype(float)
    return [float(a[h // 2 - 10:h // 2 + 10, i * w // 4 + 15:(i + 1) * w // 4 - 15].mean()) for i in range(4)]


@needs_rc
def test_真容器_成片还原_码值对得上理论_LUT优先(real: rcf.Container) -> None:
    clip = _slog3_clip(real)
    base = {"short_side": 180, "quality": "final", "music": None, "end_card": None, "aspect": "16:9",
            "shots": [{"path": str(clip), "kind": "video", "dur": 3.0, "motion": "none"}]}
    wd = real.content / "7" / "1" / "_render"
    as_is = sv.render(base, wd / "a")
    cam = sv.render({**base, "log_look": "camera709", "shots": [{**base["shots"][0], "log": SL3}]}, wd / "b")
    soft = sv.render({**base, "shots": [{**base["shots"][0], "log": SL3}]}, wd / "c")
    v0, v1, v2 = _bands(as_is["mp4"]), _bands(cam["mp4"]), _bands(soft["mp4"])
    want = [_oetf709(x) for x in BANDS]
    assert all(abs(a - b) <= 4 for a, b in zip(v1, want, strict=True)), (v1, want)
    assert v0[0] - v1[0] > 15 and v1[3] - v0[3] > 50, ("不还原 = 发灰：暗部偏亮、亮部偏暗", v0, v1)
    assert all(abs(a - b) <= 4 for a, b in zip(v2[:3], v1[:3], strict=True)), "柔和高光：中间调与相机直出相同"
    assert v1[3] - v2[3] > 4, "柔和高光：中灰以上 2 档已开始压（不一刀切）"
    clip0 = cam["timeline"]["clips"][0]
    assert clip0["log_restore"] == {"via": "ocio", "from": "S-Log3 S-Gamut3.Cine", "look": "camera709",
                                    "config": vlog.OCIO_CONFIG}
    assert soft["timeline"]["clips"][0]["log_restore"]["look"] == "soft709"
    assert "log_restore" not in as_is["timeline"]["clips"][0] and sv._W_LOG_LOCAL not in cam["timeline"]["warnings"]
    assert cam["encodes"]["e0"]["info"].get("engine") == "render"
    # 用户 LUT（恒等）优先：画面与「不还原」一样（LUT 按以前的口径套·不叠 OCIO）
    lut = vl.save(clip.parent, _cube_identity())
    lt = sv.render({**base, "shots": [{**base["shots"][0], "log": SL3, "lut": str(clip.parent / lut["name"])}]}, wd / "d")
    assert all(abs(a - b) <= 3 for a, b in zip(_bands(lt["mp4"]), v0, strict=True))
    assert "log_restore" not in lt["timeline"]["clips"][0]
