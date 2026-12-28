# ruff: noqa: N802
"""渲染容器全设备适配：中央清单 / 出厂 / 编排 / 主服务探测 / 系统页的行为锁。

① 签名清单带 AMD 变体（render_images.amd64.amd）仍能验签；篡改变体的 url / sha 即验签失败；没配时签名串与上一版逐字节
   相同；默认包不在时不出变体；判定把 render_amd_url / sha 交给更新器（升级与同版本都给·arm64 没有）；旧客户端（判定代
   码）见到它照常验签升级；
② 中央发布表 AMD 两列（ADD COLUMN IF NOT EXISTS）、注入 / 撤掉环境变量；服务方后台按 lucia-render-<版本>-amd64-amd.tar.gz
   找包（默认包在才上架）、不和默认包 / 主镜像规则串；
③ 出厂：factory 给 amd64 另出 AMD 变体（VA_DRIVERS=all）、闸多查 VA-API 驱动、开源清单按 render_amd 一节核对、release.sh
   抽包与 SBOM；渲染镜像每 90 天强制重建且重建时 apt-get upgrade（基础镜像按 digest 钉死）；老 Docker 整卷挂载（不强制升级）；
④ 编排：没 NVIDIA 不带显卡申请；Intel / AMD 给 /dev/dri + 属组（属组只收纯数字、去 0）；真 docker compose 校验各变体；
⑤ 主服务：VA-API 的厂商按驱动自报的名字判（Intel iHD / Mesa radeonsi）、加速方 nvidia / intel / amd / gpu / cpu
   只在试编 + 回读通过后才算；系统页「增强版（NVIDIA 显卡加速 / Intel 加速 / AMD 加速 / CPU）」+ 专业名词，三语都有。
"""
from __future__ import annotations

import copy
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from poc_pharma.tests.unit.test_v1020_render_release_central import (
    _REL_ENV,
    _keys,
    _old_release_manifest,
    _set_render,
    _src,
)

AMD_URL = "https://c/updates/server/lucia-render-1.3.72-amd64-amd.tar.gz"


@pytest.fixture
def relenv(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for k in (*_REL_ENV, "RELEASE_RENDER_AMD_URL_AMD64", "RELEASE_RENDER_AMD_SHA256_AMD64"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("RELEASE_VERSION", "1.3.72")
    monkeypatch.setenv("RELEASE_IMAGE_URL_AMD64", "https://c/updates/server/lucia-agent-1.3.72-amd64.tar.gz")
    monkeypatch.setenv("RELEASE_SHA256_AMD64", "a" * 64)
    monkeypatch.setenv("RELEASE_IMAGE_URL_ARM64", "https://c/updates/server/lucia-agent-1.3.72-arm64.tar.gz")
    monkeypatch.setenv("RELEASE_SHA256_ARM64", "b" * 64)
    monkeypatch.setenv("RELEASE_ISSUED_AT", "")
    return monkeypatch


def _set_amd(mp: pytest.MonkeyPatch) -> None:
    mp.setenv("RELEASE_RENDER_AMD_URL_AMD64", AMD_URL)
    mp.setenv("RELEASE_RENDER_AMD_SHA256_AMD64", "d" * 64)


# ═══ ① 签名清单 ══════════════════════════════════════════════════════════════════════
def test_清单_AMD变体挂在amd64那一项_没配时与上一版逐字节相同(relenv: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import release_manifest as rm
    _set_render(relenv)
    plain = rm.build_manifest()
    _set_amd(relenv)
    m = rm.build_manifest()
    assert m and plain and m["render_images"]["amd64"]["amd"] == {"url": AMD_URL, "sha256": "d" * 64}
    assert "amd" not in m["render_images"]["arm64"], "AMD 变体只有 amd64"
    stripped = copy.deepcopy(m)
    del stripped["render_images"]["amd64"]["amd"]
    assert stripped == plain, "去掉变体那一项 = 与没配时完全相同（没配时签名串逐字节不变）"
    # 默认包不在 → 变体不进清单（AMD 变体是同一渲染容器的另一份，不能单独存在）
    relenv.delenv("RELEASE_RENDER_URL_AMD64")
    m2 = rm.build_manifest() or {}
    assert "amd64" not in m2.get("render_images", {})


def test_清单_带AMD变体验签通过_篡改变体即失败(relenv: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import release_manifest as rm
    _set_render(relenv)
    _set_amd(relenv)
    priv, pub = _keys()
    signed = rm.build_signed_manifest(priv)
    assert signed and rm.verify_manifest(signed, pub)["render_images"]["amd64"]["amd"]["sha256"] == "d" * 64
    d = rm.decide_update("1.3.71", signed, pub, "amd64")
    assert d["update"] is True and d["render_amd_url"] == AMD_URL and d["render_amd_sha256"] == "d" * 64
    assert d["render_sha256"] == "r" * 64, "默认包照给（不是 AMD 的机器用它）"
    for mutate in (lambda m: m["render_images"]["amd64"]["amd"].__setitem__("sha256", "f" * 64),
                   lambda m: m["render_images"]["amd64"]["amd"].__setitem__("url", "https://evil/x.tar.gz"),
                   lambda m: m["render_images"]["amd64"].pop("amd")):
        bad = copy.deepcopy(signed)
        mutate(bad["manifest"])
        out = rm.decide_update("1.3.71", bad, pub, "amd64")
        assert out["update"] is False and "验签" in out["reason"] and "render_amd_url" not in out
    # 没带变体的签名清单，被人塞进一段 AMD 变体 → 同样验签失败
    relenv.delenv("RELEASE_RENDER_AMD_URL_AMD64")
    plain = rm.build_signed_manifest(priv)
    assert plain
    forged = copy.deepcopy(plain)
    forged["manifest"]["render_images"]["amd64"]["amd"] = {"url": "https://evil/a.tar.gz", "sha256": "e" * 64}
    assert rm.verify_manifest(forged, pub) is None


def test_判定_同版本也给AMD变体_arm64没有_形状不对不崩(relenv: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import release_manifest as rm
    _set_render(relenv)
    _set_amd(relenv)
    priv, pub = _keys()
    signed = rm.build_signed_manifest(priv)
    same = rm.decide_update("1.3.72", signed, pub, "amd64")
    assert same["update"] is False and same["render_amd_sha256"] == "d" * 64, "老机器下一轮靠它补装"
    arm = rm.decide_update("1.3.71", signed, pub, "arm64")
    assert arm["update"] and "render_amd_url" not in arm and arm["render_sha256"] == "s" * 64
    man = {"version": "1.3.72", "images": {"amd64": {"url": "u", "sha256": "s"}},
           "render_images": {"amd64": {"url": "r", "sha256": "r", "amd": ["oops"]}}}
    assert "render_amd_url" not in rm._extra_images(man, "amd64") and rm._extra_images(man, "amd64")["render_url"] == "r"
    man["render_images"]["amd64"]["amd"] = {"url": "x", "sha256": ""}
    assert "render_amd_url" not in rm._extra_images(man, "amd64"), "url / sha 缺一不给"


def test_旧客户端_v1371判定代码_见到AMD变体照常验签照常升级(relenv: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import release_manifest as rm
    old = _old_release_manifest()
    _set_render(relenv)
    _set_amd(relenv)
    priv, pub = _keys()
    signed = rm.build_signed_manifest(priv)
    assert signed and old.verify_manifest(signed, pub) == signed["manifest"]
    d = old.decide_update("1.3.71", signed, pub, "amd64")
    assert d["update"] is True and d["version"] == "1.3.72" and not any(k.startswith("render") for k in d)


# ═══ ④ 编排 ══════════════════════════════════════════════════════════════════════════
def test_片段_节点与属组白名单_厂商只认intel与amd(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import deploy_requirements as dr
    assert dr._dri_gids("44, 0,abc,109,44,-1,1234567,5,6,7") == ["44", "109", "5", "6"]
    assert dr._dri_nodes("renderD128, card0,renderD128,../x,renderD12345,renderD129") == ["renderD128", "renderD129"]
    monkeypatch.setenv("QK_RENDER_DRI", "nvidia")
    monkeypatch.setenv("QK_RENDER_DRI_NODES", "renderD128")
    monkeypatch.setenv("QK_RENDER_DRI_GIDS", "44")
    r = yaml.safe_load(dr.compose_override(False))["services"]["render"]
    assert "devices" not in r, "认不出的厂商一个设备都不给"
    monkeypatch.setenv("QK_RENDER_DRI", "AMD")
    monkeypatch.setenv("QK_RENDER_DRI_NODES", "card0")
    assert "devices" not in yaml.safe_load(dr.compose_override(False))["services"]["render"], "只认 renderD 节点"
    monkeypatch.setenv("QK_RENDER_DRI_NODES", "renderD128")
    monkeypatch.setenv("QK_RENDER_DRI_GIDS", "44\n  privileged: true")
    out = dr.compose_override(False)
    r = yaml.safe_load(out)["services"]["render"]
    assert r["devices"] == ["/dev/dri/renderD128:/dev/dri/renderD128"] and "group_add" not in r and "privileged" not in out
    assert "card" not in str(r["devices"]), "不交显示节点"
    for k in ("QK_RENDER_DRI", "QK_RENDER_DRI_NODES", "QK_RENDER_DRI_GIDS"):
        monkeypatch.delenv(k)
    monkeypatch.setenv("QK_HOST_GPU", "0")
    r = yaml.safe_load(dr.compose_override())["services"]["render"]
    assert "deploy" not in r and "devices" not in r, "旧更新器说没显卡 / 没传 → 不带任何设备"


# ═══ ⑤ 主服务探测 + 系统页 ═══════════════════════════════════════════════════════════
INTEL_DRV = "Intel iHD driver for Intel(R) Gen Graphics - 24.1.0 ()"
AMD_DRV = "Mesa Gallium driver 25.0.7-2 for AMD Radeon RX 7600 (radeonsi, navi33, LLVM 19.1.7, DRM 3.57, 6.8.0-45-generic)"


def test_VAAPI厂商_按驱动自报的名字判() -> None:
    from poc_pharma.shared import video_encoders as venc
    assert venc.vaapi_vendor(INTEL_DRV) == "intel" and venc.vaapi_vendor(AMD_DRV) == "amd"
    assert venc.vaapi_vendor("") == "" and venc.vaapi_vendor("Splitted-Desktop Systems VDPAU backend for VA-API") == ""
    assert venc.accel_of("vaapi", AMD_DRV) == "amd" and venc.accel_of("vaapi", "") == "gpu"
    assert venc.accel_of("nvenc") == "nvidia" and venc.accel_of("qsv") == "intel" and venc.accel_of("cpu") == "cpu"
    log = f"[AVHWDeviceContext @ 0x55] Initialised VAAPI connection: version 1.22\n[AVHWDeviceContext @ 0x55] VAAPI driver: {AMD_DRV}.\n"
    m = venc._VA_DRIVER.search(log)
    assert m and m.group(1) == AMD_DRV


class _VaContainer:
    """假渲染容器：VA-API 试编结果、驱动名可配。"""

    def __init__(self, driver: str, va_ok: bool = True, encoders: tuple[str, ...] = ("h264_vaapi", "hevc_vaapi",
                                                                                  "h264_qsv", "hevc_qsv", "libx264",
                                                                                  "libx265")) -> None:
        self.driver, self.va_ok, self.encoders = driver, va_ok, encoders
        self.calls: list[list[str]] = []
        self.last: dict[str, str] = {}

    def __call__(self, cmd: list[str], timeout: float, input: bytes | None = None) -> Any:
        self.calls.append(cmd)
        cp = subprocess.CompletedProcess
        if cmd[:3] == ["ffmpeg", "-hide_banner", "-version"]:
            return cp(cmd, 0, b"ffmpeg version 9.0.2-lucia-gpl\n", b"")
        if cmd[:3] == ["ffmpeg", "-hide_banner", "-encoders"]:
            return cp(cmd, 0, "".join(f" V....D {e:<20} x\n" for e in self.encoders).encode(), b"")
        if "-v" in cmd and "verbose" in cmd:
            return cp(cmd, 0, b"", f"[AVHWDeviceContext @ 0x1] VAAPI driver: {self.driver}.\n".encode())
        if cmd[0] == "ffprobe":
            enc = self.last.get("enc", "")
            codec = "h264" if enc.startswith("h264") else "hevc"
            tenbit = self.last.get("pix") in ("p010", "p010le")
            prof = ("Main 10" if tenbit else "Main") if codec == "hevc" else "High"
            import json
            return cp(cmd, 0, json.dumps({"streams": [{"codec_name": codec, "pix_fmt": "yuv420p10le" if tenbit
                                                       else "yuv420p", "profile": prof}]}).encode(), b"")
        enc = cmd[cmd.index("-c:v") + 1] if "-c:v" in cmd else ""
        vf = cmd[cmd.index("-vf") + 1] if "-vf" in cmd else ""
        self.last = {"enc": enc, "pix": vf.replace("format=", "").split(",")[0]}
        if enc.endswith("_qsv"):
            return cp(cmd, 1, b"", b"Error creating a MFX session: -9.\n")       # 镜像里没有 oneVPL 运行时
        if enc.endswith("_vaapi") and not self.va_ok:
            return cp(cmd, 1, b"", b"[vaapi] Failed to initialise VAAPI connection: -1 (unknown libva error).\n")
        return cp(cmd, 0, b"\x00\x00\x00\x18ftyp", b"")


@pytest.fixture
def _venc_iso(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    from poc_pharma.shared import video_encoders as venc
    monkeypatch.setenv("CONTENT_HWENC", "auto")
    monkeypatch.setenv("CONTENT_HWENC_CACHE", str(tmp_path / "hwenc.json"))
    venc._MEM.clear()
    yield
    venc._MEM.clear()
    venc.set_engine("local")


def _remote_info(dri: list[str], nvidia: bool = False) -> dict[str, Any]:
    return {"ok": True, "agent": 1, "ffmpeg": {"version": "ffmpeg version 9.0.2-lucia-gpl", "buildconf_sha256": "b" * 64,
                                               "license": "gpl"},
            "devices": {"nvidia": nvidia, "wsl_dxg": False, "dri": dri, "darwin": False}, "gpu": {}}


@pytest.mark.parametrize(("driver", "va_ok", "accel", "pick"), [
    (INTEL_DRV, True, "intel", "h264_vaapi"),
    (AMD_DRV, True, "amd", "h264_vaapi"),
    ("", True, "gpu", "h264_vaapi"),
    (AMD_DRV, False, "cpu", "libx264"),         # 默认包（只有 Intel 驱动）在 AMD 机器上：试编失败 → CPU
])
def test_渲染容器探测_核显与AMD_试编加回读通过才算加速(monkeypatch: pytest.MonkeyPatch, _venc_iso: None,
                                         driver: str, va_ok: bool, accel: str, pick: str) -> None:
    from poc_pharma.shared import render_remote as rr
    from poc_pharma.shared import video_encoders as venc
    fake = _VaContainer(driver, va_ok)
    monkeypatch.setattr(rr, "info", lambda *a, **k: _remote_info(["/dev/dri/renderD128"]))
    monkeypatch.setattr(venc, "_rrun", fake)
    with venc.using("remote"):
        rep = venc.detect(force=True)
        st = venc.status()
    assert rep["pick"]["h264_8"] == pick and rep["accel"] == accel and st["accel"] == accel
    assert st["tech"] == ("VA-API" if va_ok else "libx264 / libx265")
    assert any(c[0] == "ffprobe" for c in fake.calls) == va_ok, "试编通过之后才用 ffprobe 回读核对（试编失败直接判不可用）"
    asked = [c for c in fake.calls if "verbose" in c]
    assert bool(asked) == va_ok, "只有 VA-API 真会被用到时才问驱动名"
    if asked:
        assert asked[0][asked[0].index("-vaapi_device") + 1] == "/dev/dri/renderD128"


def test_渲染容器探测_没有设备_CPU_不问驱动(monkeypatch: pytest.MonkeyPatch, _venc_iso: None) -> None:
    from poc_pharma.shared import render_remote as rr
    from poc_pharma.shared import video_encoders as venc
    fake = _VaContainer(INTEL_DRV)
    monkeypatch.setattr(rr, "info", lambda *a, **k: _remote_info([]))
    monkeypatch.setattr(venc, "_rrun", fake)
    with venc.using("remote"):
        rep = venc.detect(force=True)
    assert rep["accel"] == "cpu" and rep["pick"]["h264_8"] == "libx264"
    assert not any("_vaapi" in " ".join(c) or "verbose" in c for c in fake.calls), "没有 /dev/dri：一个 VA-API 命令都不跑"


def test_中途失败_加速方跟着回CPU(monkeypatch: pytest.MonkeyPatch, _venc_iso: None) -> None:
    from poc_pharma.shared import render_remote as rr
    from poc_pharma.shared import video_encoders as venc
    monkeypatch.setattr(rr, "info", lambda *a, **k: _remote_info(["/dev/dri/renderD128"]))
    monkeypatch.setattr(venc, "_rrun", _VaContainer(AMD_DRV))
    with venc.using("remote"):
        assert venc.detect(force=True)["accel"] == "amd"
        for e in ("h264_vaapi", "hevc_vaapi"):
            venc.mark_failed(e, "session lost")
        assert venc.status()["accel"] == "cpu"


@pytest.mark.parametrize(("st", "key", "label"), [
    ({"accel": "nvidia", "hw": True, "tech": "NVENC", "gpu": "NVIDIA GeForce RTX 4070"}, "render_nvidia",
     "增强版（NVIDIA 显卡加速）"),
    ({"accel": "intel", "hw": True, "tech": "VA-API"}, "render_intel", "增强版（Intel 加速）"),
    ({"accel": "amd", "hw": True, "tech": "VA-API"}, "render_amd", "增强版（AMD 加速）"),
    ({"accel": "gpu", "hw": True, "tech": "VA-API"}, "render_gpu", "增强版（显卡加速）"),
    ({"accel": "cpu", "hw": False, "tech": "libx264 / libx265"}, "render_cpu", "增强版（CPU）"),
    ({"hw": True}, "render_gpu", "增强版（显卡加速）"),                 # 旧代理 / 旧缓存没有 accel
    ({"hw": False}, "render_cpu", "增强版（CPU）"),
])
def test_系统页_按加速方显示_人话加专业名词(st: dict[str, Any], key: str, label: str) -> None:
    from poc_pharma import content_api
    v = content_api.engine_view({"engine": "render", "available": True, "pro": {}, **st})
    assert v["key"] == key and v["label"] == label and v["engine"] == "render"
    assert v["tech"] == str(st.get("tech") or "")
    assert v["gpu"] == (str(st.get("gpu") or "") if st.get("hw") else "")
    assert content_api.engine_view({"engine": "local", "available": False})["label"] == "标准版"


def test_render_remote状态带加速方(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import render_remote as rr
    from poc_pharma.shared import video_encoders as venc
    monkeypatch.setattr(rr, "available", lambda: True)
    monkeypatch.setattr(rr, "caps", lambda force=False: {"decoders": frozenset({"apv"}), "filters": frozenset({"ocio"})})
    monkeypatch.setattr(venc, "status", lambda: {"hw": True, "family": "vaapi", "accel": "amd", "tech": "VA-API",
                                                 "label": "VA-API", "gpu": "", "hw_caps": {}})
    st = rr.status()
    assert st["accel"] == "amd" and st["tech"] == "VA-API" and st["engine"] == "render"
    monkeypatch.setattr(rr, "available", lambda: False)
    assert rr.status()["accel"] == ""


_NEW = ("增强版（NVIDIA 显卡加速）", "增强版（Intel 加速）", "增强版（AMD 加速）", "增强版（CPU）",
        "成片用 NVIDIA 显卡编码", "成片用 Intel 核显编码", "成片用 AMD 显卡编码", "成片在独立的渲染服务里用处理器（CPU）编码")


def test_系统页_三语都有_前端用加速方说明() -> None:
    from poc_pharma import content_api
    en, ms = _src("frontend/src/i18n_en.ts"), _src("frontend/src/i18n_ms.ts")
    for z in _NEW:
        for name, src in (("en", en), ("ms", ms)):
            m = re.search(re.escape(f'"{z}": "') + r'([^"]+)"', src)
            assert m and m.group(1).strip() and not re.search(r"[一-鿿]", m.group(1)), (name, z)
    assert set(_NEW[:4]) <= set(content_api.ENGINE_LABELS.values())
    ve = _src("frontend/src/VideoEngine.tsx")
    for z in _NEW[4:]:
        assert f't("{z}")' in ve, z
    assert "v.tech" in ve and "accelDesc(accel)" in ve and 'key: "render_nvidia"' in ve
