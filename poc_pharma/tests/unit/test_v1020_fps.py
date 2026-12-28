"""行为锁（纯函数 / 前后端对拍 / 内容中心接线；真出片在 test_v1020_fps_render.py）。

① 预设扩充：低帧率 12/15/20 + 47.952/95.904/100/119.88/120（1001 系列分子分母原样）；144 / 240 不做预设（有理由）；
   分组 常用 / 电影与广播 / 高帧率 / 低帧率（+ 自动 / 跟随原片 / 自定义）每个预设恰好一组；
② 自定义帧率：只收 1～240 的整数或 1001 制式（23.98 = 24000/1001、30000/1001），12.5 这类写不成时间码的拒、说人话；
   前端 vpParseFps 与后端 fps_value 用 node 逐条对拍；
③ 各平台帧率上下限一处登记（PLATFORM_FPS·官方出处 / 原句 / 哪端是推断）；超上限只把那个平台那一版整除降帧
   （119.88→59.94、120→60、100→50），低于下限每帧重复（12→24），别的平台那一版不动；所选帧率没平台用上 → 成片原版；
   主版本帧率 = 合成帧率；「出一版兼容」按交集出一个；H.264 4K 超过 60 帧（Level 6）与抖音 1080p 只按 30 帧播放给提示；
④「自动」不变（同制式基础帧率、不升 60）、老草稿整数 30 与规格指纹不变；「跟随原片」成片前按素材定帧率（原片 120 → 原版 120）；
⑤ 发布要求：官方写了帧率的平台多一条「成片帧率在范围内」（成片后才勾的平台拿到主版本也拦得住）；
⑥ 前端：帧率分组、自定义输入、每一版下面的降帧提示、三语词典。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from poc_pharma import content_api
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import platform_rules as pr
from poc_pharma.shared import timeline_export as te
from poc_pharma.shared import video_presets as vp
from poc_pharma.tests.unit import test_content_center_1018 as cc
from poc_pharma.tests.unit import test_v1020_render as r20

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend" / "src"
mem = cc.mem
EMP = cc.EMP
NEW_KEYS = ("12", "15", "20", "47.952", "95.904", "100", "119.88", "120")
ALL_CH = list(cs.CHANNELS)


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _by(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p: e for e in plan["encodes"] for p in e["platforms"]}


# ═══ ② 自定义帧率 ══════════════════════════════════════════════════════════
GOOD: list[tuple[Any, str]] = [
    ("29.97", "29.97"), (29.97, "29.97"), ("30000/1001", "29.97"), ([30000, 1001], "29.97"), ("23.98", "23.976"),
    ("23.976", "23.976"), ("24000/1001", "23.976"), ("18", "18"), (18, "18"), ("18000/1001", "18000/1001"),
    ("17.982", "18000/1001"), ("17.98", "18000/1001"), ("47.95", "47.952"), ("95.9", "95.904"), ("119.88", "119.88"),
    ("120000/1001", "119.88"), (" 59.94 ", "59.94"), ("240", "240"), (240, "240"), (1, "1"), ("1.0", "1"),
    ("29.999", "30"), ("72", "72"), ("96", "96"), ("14000/1001", "14000/1001"), ("48/2", "24"), ("100", "100"),
    ("16", "16"), ("12", "12"), ("7", "7"),
]
BAD: list[tuple[Any, str]] = [
    (29.5, vp.FPS_BAD_FORM), ("12.5", vp.FPS_BAD_FORM), ("2997/100", vp.FPS_BAD_FORM), ("7.5", vp.FPS_BAD_FORM),
    (241, vp.FPS_BAD_RANGE), ("300", vp.FPS_BAD_RANGE), ("1000/1001", vp.FPS_BAD_RANGE), ("0.5", vp.FPS_BAD_FORM),
    ("abc", vp.FPS_BAD), (None, vp.FPS_BAD), (True, vp.FPS_BAD), (0, vp.FPS_BAD), ("-5", vp.FPS_BAD),
    ([1, 0], vp.FPS_BAD), ("1e3", vp.FPS_BAD), ("", vp.FPS_BAD), ("30/0", vp.FPS_BAD), ("1/2/3", vp.FPS_BAD),
    ("12345678/1", vp.FPS_BAD),
]


def test_自定义帧率_只收整数与1001制式_范围1到240_不合格说人话() -> None:
    for v, k in GOOD:
        assert vp.parse_fps(v) == k, v
    for v, msg in BAD:
        with pytest.raises(vp.PresetError) as ei:
            vp.parse_fps(v)
        assert str(ei.value) == msg, v
        assert re.search(r"[一-鿿]", str(ei.value))
    assert vp.check_fps(18) == 18 and vp.check_fps("18") == 18, "整数一律存整数"
    assert vp.check_fps("23.98") == "23.976" and vp.check_fps("17.982") == "18000/1001"
    assert vp.fps_label("18000/1001") == "17.982" and vp.fps_label("119.88") == "119.88" and vp.fps_label("18") == "18"
    assert vp.fps_parts(Fraction(14000, 1001)) == (14000, 1001), "约分成 2000/143 的 1001 制式要还原分母 1001"
    assert vp.fps_parts(vp.fps_fraction("119.88")) == (120000, 1001)
    # 编码器 / 容器的实际约束（真跑过·见 test_v1020_fps_render）：1～240 都能编；1001 制式只认 m×1000/1001
    assert all(Fraction(n, d) == vp.fps_value(k) for k, (n, d) in vp.FPS.items())


def test_丢帧时间码只适用于2997与5994() -> None:
    assert [k for k, (n, d) in vp.FPS.items() if vp.drop_frame_ok(n, d)] == ["29.97", "59.94"]
    assert not vp.drop_frame_ok(120000, 1001) and not vp.drop_frame_ok(48000, 1001) and not vp.drop_frame_ok(30, 1)


# ═══ ③ 平台帧率上下限 ═══════════════════════════════════════════════════════
def test_各平台帧率上下限_一处登记_官方出处或标推断() -> None:
    assert set(vp.PLATFORM_FPS) == set(cs.CHANNELS) == set(vp.PLATFORMS)
    want = {"tiktok": (23, 60), "instagram": (23, 60), "facebook": (24, 60), "threads": (23, 60), "youtube": (1, 60),
            "douyin": (23, 60), "xiaohongshu": (23, 60), "wechat_channels": (23, 60), "bilibili": (23, 120),
            "kuaishou": (23, 60), "wechat_mp": (23, 60), "moments": (23, 60), "wecom_moments": (23, 30)}
    for k, (lo, hi) in want.items():
        e = vp.PLATFORM_FPS[k]
        assert (e["min"], e["max"]) == (lo, hi) == (vp.PLATFORMS[k]["fps_min"], vp.PLATFORMS[k]["fps_max"]), k
        assert e["quote"] and set(e["inferred"]) <= {"min", "max"}, k
        assert e["src"].startswith("https://") or set(e["inferred"]) == {"min", "max"}, f"{k}：有官方数字就要有出处"
        assert vp.PLATFORMS[k]["fps_inferred"] == bool(e["inferred"])
    # 官方两端都写了的：TikTok / Instagram / Facebook / Threads；只写了上限的：视频号 / B站；「支持 60」：快手（上限推断）
    assert {k for k, e in vp.PLATFORM_FPS.items() if not e["inferred"]} == {"tiktok", "instagram", "facebook", "threads"}
    assert vp.PLATFORM_FPS["bilibili"]["inferred"] == ("min",) and "120fps" in vp.PLATFORM_FPS["bilibili"]["quote"]
    assert vp.PLATFORM_FPS["youtube"]["inferred"] == ("max",) and "1080p60" in vp.PLATFORM_FPS["youtube"]["quote"]
    assert vp.PLATFORMS["bilibili"]["cap_mbps"] == 60.0, "B站开放平台：峰值码率 ≤60Mbps（官方）"
    assert vp.PLATFORMS["douyin"]["fps_play"] == [1440, 30], "抖音：1080p 及以下最高按 30 帧播放（官方表）"
    assert vp.fps_window("_default") == (1.0, 240.0) and vp.fps_window("nope") == (1.0, 240.0)
    # 下限沿用老口径（「自动」档按平台下限抬帧率的结果不变）
    assert vp.fps_min(["xiaohongshu"]) == 23.0 and vp.fps_min(["facebook", "tiktok"]) == 24.0


FIT: list[tuple[str, float, float, str]] = [
    ("119.88", 23, 60, "59.94"), ("120", 23, 60, "60"), ("100", 23, 60, "50"), ("95.904", 23, 60, "47.952"),
    ("240", 23, 60, "60"), ("240", 23, 120, "120"), ("144", 23, 60, "48"), ("72", 23, 60, "24"), ("61", 23, 60, "60"),
    ("59.94", 23, 30, "29.97"), ("60", 23, 30, "30"), ("50", 23, 30, "25"), ("47.952", 23, 30, "23.976"),
    ("12", 23, 60, "24"), ("15", 23, 60, "30"), ("20", 23, 60, "60"), ("18", 23, 60, "36"), ("23.976", 24, 60, "47.952"),
    ("12", 24, 60, "24"), ("1", 23, 60, "24"), ("30", 23, 60, "30"), ("119.88", 1, 240, "119.88"), ("29.97", 30, 24, "29.97"),
]


def test_平台范围换算_整除降帧与每帧重复_优先标准帧率() -> None:
    for key, lo, hi, want in FIT:
        got = vp.fit_fps(vp.fps_fraction(key), lo, hi)
        assert vp.fps_key(got) == want, (key, lo, hi, vp.fps_key(got))
    for key, lo, hi, want in FIT:          # 整除 / 整倍的确是整数比（除了「一个都没有」的兜底：61 → 60）
        a, b = vp.fps_fraction(key), vp.fps_fraction(want)
        r = a / b if a > b else b / a
        assert r.denominator == 1 or key == "61", key


def test_超上限只改那个平台那一版_成片原版按所选帧率() -> None:
    p = vp.plan_outputs({"aspect": "9:16", "fps": "119.88"}, ["youtube", "tiktok", "douyin", "instagram"])
    assert p["fps"] == "119.88"
    e0 = p["encodes"][0]
    assert (e0["name"], e0["fps"], e0["master"], e0["platforms"]) == ("e0", "119.88", True, []), "成片原版 = 主版本"
    by = _by(p)
    assert {k: e["fps"] for k, e in by.items()} == {"youtube": "59.94", "tiktok": "59.94", "douyin": "59.94",
                                                    "instagram": "59.94"}
    for k in by:
        assert {"kind": "fps_cap", "platform": k, "value": "59.94"} in p["notes"]
    # 不偷偷改别的平台：B站上限 120 → B站那一版仍是 119.88，而且它就是主版本（不另出原版）
    b = vp.plan_outputs({"aspect": "16:9", "fps": "119.88"}, ["tiktok", "bilibili"])
    bb = _by(b)
    assert bb["bilibili"]["fps"] == "119.88" and bb["tiktok"]["fps"] == "59.94"
    assert b["encodes"][0]["platforms"] == ["bilibili"] and not any(e["master"] for e in b["encodes"]), "主版本帧率 = 合成帧率"
    assert not any(n["platform"] == "bilibili" and n["kind"].startswith("fps") for n in b["notes"])
    alone = vp.plan_outputs({"aspect": "16:9", "fps": "119.88"}, ["bilibili"])
    assert [(e["fps"], e["master"]) for e in alone["encodes"]] == [("119.88", False)]
    # 其它规格（分辨率 / 编码 / 码率上限）不因为降帧变：tiktok 那一版与 60 帧时一样（帧率除外）
    t60 = _by(vp.plan_outputs({"aspect": "16:9", "fps": "59.94"}, ["tiktok"]))["tiktok"]
    assert {k: v for k, v in bb["tiktok"].items() if k != "name"} == {k: v for k, v in t60.items() if k != "name"}
    for key, want in (("120", "60"), ("100", "50"), ("95.904", "47.952")):
        assert _by(vp.plan_outputs({"aspect": "9:16", "fps": key}, ["tiktok"]))["tiktok"]["fps"] == want
    # 低于下限：每帧重复；YouTube 下限 1 → 照 12 出（它就是主版本）
    low = vp.plan_outputs({"aspect": "9:16", "fps": 12}, ["youtube", "tiktok", "facebook"])
    assert {k: e["fps"] for k, e in _by(low).items()} == {"youtube": "12", "tiktok": "24", "facebook": "24"}
    assert low["encodes"][0]["platforms"] == ["youtube"] and {"kind": "fps_up", "platform": "tiktok", "value": "24"} in low["notes"]
    w = vp.plan_outputs({"aspect": "9:16", "fps": 60}, ["wecom_moments", "tiktok"])
    assert [(e["fps"], e["platforms"]) for e in w["encodes"]] == [("60", ["tiktok"]), ("30", ["wecom_moments"])], \
        "主版本排到按所选帧率出的那一版"
    assert w["per_platform"] == {"wecom_moments": "e1", "tiktok": "e0"}


def test_出一版兼容_按所有平台的交集出一个_不另出原版() -> None:
    s = vp.plan_outputs({"aspect": "9:16", "fps": 120, "outputs": "single"}, ["tiktok", "bilibili", "wecom_moments"])
    assert len(s["encodes"]) == 1 and s["encodes"][0]["fps"] == "30" and s["fps"] == "30" and not s["encodes"][0]["master"]
    assert {(n["kind"], n["platform"]) for n in s["notes"] if n["kind"].startswith("fps")} == {
        ("fps_cap", "tiktok"), ("fps_cap", "wecom_moments")}, "B站自己收 120：不提示（成片那一行写着 30 帧）"
    fb = vp.plan_outputs({"aspect": "9:16", "fps": "23.976", "outputs": "single"}, ["facebook", "tiktok"])
    assert fb["fps"] == "47.952" and [n for n in fb["notes"] if n["kind"] == "fps_up"] == [
        {"kind": "fps_up", "platform": "facebook", "value": "47.952"}], "只有范围不含 23.976 的平台才提示"


def test_H264_4K超过60帧提示Level6_抖音1080p只按30帧播放提示() -> None:
    p = vp.plan_outputs({"aspect": "16:9", "fps": "119.88", "res": "2160p"}, ["youtube"])
    assert {"kind": "h264_l6", "platform": vp.MASTER_KEY, "value": None} in p["notes"]
    hevc = vp.plan_outputs({"aspect": "16:9", "fps": "119.88", "res": "2160p", "codec": "hevc"}, ["youtube"])
    assert not any(n["kind"] == "h264_l6" for n in hevc["notes"]), "HEVC 4K120 = Level 5.2"
    assert not any(n["kind"] == "h264_l6" for n in vp.plan_outputs({"aspect": "17:9", "fps": 60, "res": "2160p"},
                                                                   ["youtube"])["notes"]), "DCI 4K60 刚好 Level 5.2"
    assert vp.h264_level6(3840, 2160, 120) and not vp.h264_level6(3840, 2160, 60) and not vp.h264_level6(1920, 1080, 240)
    assert vp.h264_level6(4096, 2304, 1) is False and vp.h264_level6(4112, 2304, 1), "帧大小 36,864 宏块是 5.2 的上限"
    d = vp.plan_outputs({"aspect": "9:16", "fps": 60}, ["douyin"])
    assert d["notes"] == [{"kind": "fps_play", "platform": "douyin", "value": "1440p"}]
    assert vp.plan_outputs({"aspect": "9:16", "fps": 60, "res": "1440p"}, ["douyin"])["notes"] == []
    assert vp.plan_outputs({"aspect": "9:16", "fps": 30}, ["douyin"])["notes"] == []


def test_高帧率码率按帧数外推_最多按120帧算_不超过成片模块上限() -> None:
    assert vp.target_mbps(1080, Fraction(120000, 1001), False) == 23.98
    assert vp.target_mbps(2160, Fraction(120), False) == 136.0 and vp.target_mbps(2160, Fraction(240), False) == 136.0
    assert vp.target_mbps(720, Fraction(120000, 1001), False) == 14.99, "有理数算·两位小数四舍五入（前端同算法）"
    assert vp.target_mbps(1080, 60, False) == 12.0 and vp.target_mbps(1080, 30, False) == 8.0, "60 帧以内照旧"
    worst = vp.plan_outputs({"aspect": "16:9", "fps": 240, "res": "2160p", "hdr": "pq"}, [])["encodes"][0]["rate"]
    assert worst["buf_mbps"] <= 1000 and worst["max_mbps"] <= 400


# ═══ ④ 自动不变 / 老草稿 / 跟随原片 ══════════════════════════════════════════
def test_自动档不变_同制式基础帧率不升60_老草稿整数30与指纹不变() -> None:
    fam = {23.976: "23.976", 24: "24", 48: "24", 25: "25", 50: "25", 100: "25", 29.97: "29.97", 59.94: "29.97",
           119.88: "29.97", 30: "30", 60: "30", 120: "30", 240: "30", 12: "30", 15: "30", 20: "30"}
    for f, k in fam.items():
        assert vp.auto_fps([(f, 1.0)]) == k, f
    assert vp.auto_fps([(23.976, 1.0)], fps_min=24) == "24" and vp.auto_fps([]) == "30"
    auto = vp.plan_outputs({"aspect": "9:16", "fps": "auto"}, ["tiktok", "facebook", "youtube"])
    assert all(e["fps"] is None and not e["master"] for e in auto["encodes"]) and auto["fps"] is None
    assert not any(n["kind"].startswith("fps") for n in auto["notes"])
    for old in ({"aspect": "9:16", "fps": 30}, {"aspect": "16:9", "fps": 24}, {"aspect": "1:1", "fps": "29.97"},
                {"aspect": "9:16", "fps": "auto"}, {"aspect": "9:16", "fps": 60}, {"aspect": "9:16", "fps": "source"}):
        assert vp.check_fps(old["fps"]) == old["fps"], old
        assert type(vp.check_fps(old["fps"])) is type(old["fps"]), "整数仍存整数（规格指纹 = 规格本身的 JSON）"


async def test_老草稿规格规整不变_自定义帧率存规范值(mem: cc.MemBackend, tmp_path: Path) -> None:
    img = tmp_path / "a.png"
    r20._png_file(img)
    d = await r20._draft_with([("m_00000000000a", "image", img)])
    for old in ({"aspect": "9:16", "fps": 30}, {"aspect": "16:9", "fps": "29.97"}, {"aspect": "9:16", "fps": "auto"},
                {"aspect": "4:5", "fps": 24}):
        dd = {**d, "video": {"spec": dict(old)}}
        got = cj.normalize_spec({}, dd)
        assert got["fps"] == old["fps"] and type(got["fps"]) is type(old["fps"]) and got["aspect"] == old["aspect"], old
        assert not ({"res", "codec", "hdr", "rate", "outputs"} & set(got)), "没改过设置的老草稿不多存键（指纹不变）"
    assert cj.normalize_spec({"fps": 18}, d)["fps"] == 18
    assert cj.normalize_spec({"fps": "23.98"}, d)["fps"] == "23.976"
    assert cj.normalize_spec({"fps": "18000/1001"}, d)["fps"] == "18000/1001"
    assert cj.normalize_spec({"fps": "119.88"}, d)["fps"] == "119.88"
    for bad, msg in (("12.5", vp.FPS_BAD_FORM), (241, vp.FPS_BAD_RANGE)):
        with pytest.raises(cs.ContentError) as ei:
            cj.normalize_spec({"fps": bad}, d)
        assert str(ei.value) == msg


def test_超时预算按真实帧率() -> None:
    base = {"shots": [{"dur": 180.0}], "short_side": 1080, "encodes": [{"hdr": "sdr"}]}
    assert cj.render_budget_s({**base, "fps": "auto"}) == cj.RENDER_TIMEOUT_S
    t60 = cj.render_budget_s({**base, "fps": "60"})
    assert t60 == pytest.approx(cj.RENDER_TIMEOUT_S * 2)
    assert cj.render_budget_s({**base, "fps": "119.88"}) == pytest.approx(cj.RENDER_TIMEOUT_S * (120000 / 1001) / 30)
    assert cj.render_budget_s({**base, "fps": 48}) == t60, "47～60 帧仍按 60 算（与以前同）"
    assert cj.render_budget_s({**base, "fps": "12"}) == cj.RENDER_TIMEOUT_S


class _FakeSV:
    """替身成片模块：只有 resolve_fps（跟随原片按素材定帧率）——不跑 ffprobe。"""

    def __init__(self, key: str) -> None:
        self.key = key
        self.calls = 0

    def resolve_fps(self, shots: Any) -> str:
        self.calls += 1
        return self.key


async def test_跟随原片_成片前按素材定帧率_原片120出原版120_平台按上限降(mem: cc.MemBackend, tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    vid = tmp_path / "v.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    d = await r20._draft_with([("m_00000000000a", "video", vid)], channels=["tiktok", "instagram"])
    fake = _FakeSV("120")
    real_mod = cj._mod
    monkeypatch.setattr(cj, "_mod", lambda name: fake if name == "short_video" else real_mod(name))
    spec = cj.normalize_spec({"fps": "source"}, d)
    rspec, _s, _u = await cj._render_spec({**d, "video": {"spec": spec}})
    assert fake.calls == 1 and rspec["fps"] == "120"
    assert [(e["name"], e.get("fps")) for e in rspec["encodes"]] == [("e0", None), ("e1", "60")], \
        "原版按合成帧率（不带 fps）；平台那一版带自己的帧率"
    assert rspec["variant_map"] == {"tiktok": "e1", "instagram": "e1"}
    assert {"kind": "fps_cap", "platform": "tiktok", "value": "60"} in rspec["output_notes"]
    # 「自动」：不预先读素材帧率、不改 rspec 帧率、每一路都不带 fps（与以前逐字节同）
    fake.calls = 0
    rs2, _s2, _u2 = await cj._render_spec({**d, "video": {"spec": cj.normalize_spec({"fps": "auto"}, d)}})
    assert fake.calls == 0 and rs2["fps"] == "auto" and all("fps" not in e for e in rs2["encodes"])
    # 老草稿整数 30：成片规格里每一路也不带 fps
    rs3, _s3, _u3 = await cj._render_spec({**d, "video": {"spec": {"aspect": "9:16", "fps": 30}}})
    assert rs3["fps"] == 30 and all("fps" not in e for e in rs3["encodes"])
    # 「出一版兼容」：整条按交集合成
    rs4, _s4, _u4 = await cj._render_spec({**d, "channels": ["tiktok", "wecom_moments"],
                                           "video": {"spec": cj.normalize_spec({"fps": 60, "outputs": "single"}, d)}})
    assert rs4["fps"] == "30" and len(rs4["encodes"]) == 1 and "fps" not in rs4["encodes"][0]


async def test_视图带每一版帧率与成片原版(mem: cc.MemBackend, tmp_path: Path) -> None:
    img = tmp_path / "a.png"
    r20._png_file(img)
    d = await r20._draft_with([("m_00000000000a", "image", img)], channels=["tiktok"])
    v = content_api.video_outputs_view({**d, "video": {"spec": {"aspect": "9:16", "fps": "119.88"}}})
    assert [(e["fps"], e["master"], e["platforms"]) for e in v["plan"]["encodes"]] == [("119.88", True, []),
                                                                                      ("59.94", False, ["tiktok"])]


# ═══ ⑤ 发布要求：成片帧率在平台官方范围内 ═══════════════════════════════════════
def _vdraft(fps: str, var: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"kind": "video", "title": "t", "body": "b", "hashtags": [], "channels": ["tiktok"],
            "video": {"mp4": "7/1/video_aa.mp4", "mp4_sha256": "aa", "mp4_size": 1000, "duration": 10.0, "spec": {},
                      "out": {"w": 1080, "h": 1920, "fps": fps}, "variants": var}}


def test_发布要求_官方写了帧率的平台多一条_成片后才勾的平台拿主版本也拦得住() -> None:
    have = {k for k, r in pr.RULES.items() for c in r["checks"] if c["type"] == "video_fps"}
    # （审计 G-Y5）：帧率检查项从 video_presets.PLATFORM_FPS 派生——十三个平台都有兜底；上限官方写了的才算硬性，上限是【推断
    # 】的（YouTube / 小红书 / 公众号 / 朋友圈 / 快手 / 企微客户朋友圈）只建议不拦
    assert have == set(pr.RULES) == set(vp.PLATFORM_FPS)
    official = {"tiktok", "instagram", "facebook", "threads", "bilibili", "wechat_channels", "douyin"}
    for k in have:
        c = next(c for c in pr.RULES[k]["checks"] if c["type"] == "video_fps")
        assert c["hard"] is (k in official) and c["src"].startswith("https://"), k
        assert (c.get("lo"), c["n"]) == ((vp.PLATFORM_FPS[k]["min"] if k in ("tiktok", "instagram", "facebook", "threads")
                                          else None), vp.PLATFORM_FPS[k]["max"]), k
    assert pr.RULES["tiktok"]["checks"][-1]["msg"] == "fps_range"
    master = _vdraft("120000/1001")             # 只有主版本（成片原版 119.88）：后来才勾的 TikTok 会拿到它
    rows = {r["type"]: r for r in pr.evaluate("tiktok", pr.facts(master, "tiktok"))}
    assert not rows["video_fps"]["ok"] and pr.first_block("tiktok", pr.facts(master, "tiktok"))["type"] == "video_fps"
    assert rows["video_fps"]["kind"] == "media_invalid"
    ok = _vdraft("120000/1001", {"tiktok": {"mp4": "7/1/video_bb.mp4", "mp4_sha256": "bb", "mp4_size": 900,
                                            "w": 1080, "h": 1920, "fps": "60000/1001"}})
    assert all(r["ok"] for r in pr.evaluate("tiktok", pr.facts(ok, "tiktok"))), "按平台出的那一版在范围内"
    assert next(r for r in pr.evaluate("bilibili", pr.facts(master, "bilibili")) if r["type"] == "video_fps")["ok"], \
        "B站收到 120"
    fb = {r["type"]: r for r in pr.evaluate("facebook", pr.facts(_vdraft("24000/1001"), "facebook"))}
    assert not fb["video_fps"]["ok"], "23.976 < Facebook 下限 24"
    assert "video_fps" not in {r["type"] for r in pr.evaluate("tiktok", pr.facts(_vdraft(""), "tiktok"))}, "帧率不知道不判"
    assert pr.fps_num("60000/1001") == pytest.approx(59.94, abs=1e-3) and pr.fps_num("x/y") is None and pr.fps_num(30) == 30
    v = pr.platform_view(master, "tiktok", auto=True)
    assert any("帧率" in c["text"] for c in v["checks"])
    from poc_pharma.channels import publish_tiktok
    assert publish_tiktok.MSG["fps_range"].startswith("TikTok 视频帧率要在 23～60 帧之间")
    assert re.findall(r"\d+", publish_tiktok.MSG["fps_range"])[:2] == ["23", "60"]


def test_自动发布素材带本平台那一版的帧率() -> None:
    src = (ROOT / "poc_pharma/channels/publish_meta.py").read_text(encoding="utf-8")
    assert '"fps": str(mine.get("fps") or "")' in src
    f = pr.facts_from_items(_vdraft("120000/1001"), [{"kind": "video", "path": None, "w": 1080, "h": 1920,
                                                       "dur": 10.0, "fps": "60000/1001"}], "tiktok")
    assert f["videos"][0]["fps"] == pytest.approx(59.94, abs=1e-3)


# ═══ ⑥ 前端 ════════════════════════════════════════════════════════════════
def test_前端_帧率分组_自定义输入_每一版下面的降帧提示_三语() -> None:
    rs = _read("RenderSpec.tsx")
    for k in ("常用", "电影与广播", "高帧率", "低帧率", "自定义帧率", "手动填写…", "成片原版（下载、剪辑工程包）"):
        assert f't("{k}")' in rs, k
    assert "<optgroup key={g.key}" in rs and 'value="custom"' in rs and "vpParseFps" in rs
    assert "const mine = plan.notes.filter((n) => (e.master ? n.platform === VP_MASTER_KEY : e.platforms.includes(n.platform)));" in rs
    for kind in ("fps_cap", "fps_up", "fps_play", "h264_l6"):
        assert f'case "{kind}"' in rs, kind
    assert 'case "fps_min"' not in rs, "老提示「23.976 可能被拒」已被按平台换算取代"
    keys_en = set(json.loads(m.group(1)) for m in re.finditer(r'^\s*("(?:[^"\\]|\\.)*")\s*:\s*"', _read("i18n_en.ts"), re.M))
    keys_ms = set(json.loads(m.group(1)) for m in re.finditer(r'^\s*("(?:[^"\\]|\\.)*")\s*:\s*"', _read("i18n_ms.ts"), re.M))
    tpl = re.findall(r'tf\("((?:[^"\\]|\\.)*)"', rs) + re.findall(r'(?<![\w.])t\("((?:[^"\\]|\\.)*)"\)', rs)
    for k in tpl:
        if re.search(r"[一-鿿]", k):
            assert k in keys_en and k in keys_ms, k
    for k in (vp.FPS_BAD, vp.FPS_BAD_FORM, vp.FPS_BAD_RANGE, publish_tiktok_msg()):
        assert k in keys_en and k in keys_ms, k
    for s in pr.ui_strings():
        if "帧率" in s:
            assert s in keys_en and s in keys_ms, s
    vpt = _read("videoPlan.ts")
    assert f'VP_FPS_BAD = "{vp.FPS_BAD}"' in vpt and f'VP_FPS_BAD_FORM = "{vp.FPS_BAD_FORM}"' in vpt
    assert f'VP_FPS_BAD_RANGE = "{vp.FPS_BAD_RANGE}"' in vpt and f'VP_MASTER_KEY = "{vp.MASTER_KEY}"' in vpt


def publish_tiktok_msg() -> str:
    from poc_pharma.channels import publish_tiktok
    return publish_tiktok.MSG["fps_range"]


# ═══ 前后端逐条对拍（node 原生跑 .ts）══════════════════════════════════════════
@pytest.mark.skipif(not r20._node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_前端帧率校验_平台换算_选路与后端逐条对拍(tmp_path: Path) -> None:
    (tmp_path / "videoPresets.gen.ts").write_text(_read("videoPresets.gen.ts"), encoding="utf-8")
    src = _read("videoPlan.ts").replace('from "./videoPresets.gen";', 'from "./videoPresets.gen.ts";')
    (tmp_path / "videoPlan.ts").write_text(src, encoding="utf-8")
    parse_in = [v for v, _ in GOOD] + [v for v, _ in BAD] + list(vp.FPS) + ["23.9761", "29.9985", "59.9", "120.1",
                                                                            "0.999", "5000/1001", "30.0001", "23.97"]
    fit_in = [[list(vp.fps_parts(vp.fps_fraction(k))), lo, hi] for k, lo, hi, _ in FIT]
    chans = [[], ["tiktok"], ["youtube", "tiktok", "douyin", "instagram"], ["tiktok", "bilibili"], ["bilibili"],
             ["wecom_moments", "tiktok"], ["facebook"], ["douyin"], ["youtube", "facebook", "wechat_channels"], ALL_CH]
    specs: list[dict[str, Any]] = []
    for fps in (*NEW_KEYS, "23.976", "59.94", 60, 30, "auto", "source", 18, "18000/1001", 144, 240, 1, "12.5"):
        for extra in ({}, {"res": "2160p"}, {"outputs": "single"}, {"res": "2160p", "codec": "hevc"},
                      {"res": "720p", "hdr": "hlg", "codec": "hevc", "bit_depth": 10},
                      {"rate": {"mode": "bitrate", "mbps": 30}}, {"aspect": "16:9", "res": "1440p"},
                      {"frame_mode": "source", "source_fit": "scope_matte", "matte_in": "9:16", "aspect": "2.39:1",
                       "res": "2160p"}):
            specs.append({"aspect": "9:16", "fps": fps, **extra})
    cases = [{"spec": s, "ch": c} for s in specs for c in chans]
    resolved = [{"spec": {"aspect": "16:9", "fps": "source"}, "ch": c, "fps": k} for c in chans for k in ("120", "24", "18")]
    (tmp_path / "in.json").write_text(json.dumps({"parse": parse_in, "fit": fit_in, "cases": cases, "resolved": resolved}),
                                      encoding="utf-8")
    (tmp_path / "run.mjs").write_text(
        f'import * as M from {json.dumps(str(tmp_path / "videoPlan.ts"))};\nimport fs from "node:fs";\n'
        f'const I = JSON.parse(fs.readFileSync({json.dumps(str(tmp_path / "in.json"))}, "utf8"));\n'
        'console.log(JSON.stringify({ parse: I.parse.map((v) => M.vpParseFps(v)), fit: I.fit.map(([f, lo, hi]) => M.vpFitFps(f, lo, hi)),\n'
        '  plan: I.cases.map((c) => M.vpPlan(c.spec, c.ch)), res: I.resolved.map((c) => M.vpPlan(c.spec, c.ch, c.fps)),\n'
        '  label: ["18000/1001", "119.88", "18", "14000/1001"].map(M.vpFpsLabel) }));\n', encoding="utf-8")
    r = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-1500:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    for v, g in zip(parse_in, got["parse"], strict=True):
        try:
            want: dict[str, str] = {"key": vp.parse_fps(v)}
        except vp.PresetError as e:
            want = {"err": str(e)}
        assert g == want, (v, g, want)
    for (k, lo, hi, _w), g in zip(FIT, got["fit"], strict=True):
        assert g == list(vp.fps_parts(vp.fit_fps(vp.fps_fraction(k), lo, hi))), (k, lo, hi)
    assert len(got["plan"]) == len(cases) >= 1500
    for c, g in zip(cases, got["plan"], strict=True):
        assert r20._num_norm(g) == r20._num_norm(vp.plan_outputs(c["spec"], c["ch"])), c
    for c, g in zip(resolved, got["res"], strict=True):
        assert r20._num_norm(g) == r20._num_norm(vp.plan_outputs(c["spec"], c["ch"], fps=c["fps"])), c
    assert got["label"] == [vp.fps_label(k) for k in ("18000/1001", "119.88", "18", "14000/1001")]


# ═══ 工程包时间码（纯函数部分·真出片导包在 test_v1020_fps_render）═════════════════
def test_工程包帧率_新帧率都认_丢帧只给2997与5994_超过100帧不出EDL() -> None:
    for k, (n, d) in vp.FPS.items():
        r = te.rate_of({"rate": [n, d], "fps": 0})
        assert (r.num, r.den) == (n, d) and r.ntsc == (d == 1001), k
        assert r.drop_frame_ok == (k in ("29.97", "59.94")), k
        assert r.edl_ok == (round(n / d) <= 100), k
    assert (te.rate_of({"rate": [2000, 143]}).num, te.rate_of({"rate": [2000, 143]}).den) == (14000, 1001), "约分过的还原"
    for bad in ({"rate": [29970, 1000]}, {"rate": [241, 1]}, {"rate": [25, 2]}, {"fps": 23}, {"fps": 29.97}, {}):
        with pytest.raises(te.PackageError):
            te.rate_of(bad)
    assert {k: te.rate_of({"rate": list(v)}).fcp_tag for k, v in vp.FPS.items() if v[1] == 1001} == {
        "23.976": "2398", "29.97": "2997", "47.952": "4795", "59.94": "5994", "95.904": "9590", "119.88": "11988"}
    r2997, r5994 = te.rate_of({"rate": [30000, 1001]}), te.rate_of({"rate": [60000, 1001]})
    assert [te.rate_tc(x, r2997, drop=True) for x in (0, 1799, 1800, 17982, 107892)] == [
        "00:00:00;00", "00:00:59;29", "00:01:00;02", "00:10:00;00", "01:00:00;00"]
    assert [te.rate_tc(x, r5994, drop=True) for x in (3599, 3600, 35964, 215784)] == [
        "00:00:59;59", "00:01:00;04", "00:10:00;00", "01:00:00;00"]
    assert te.rate_tc(1800, r2997) == "00:01:00:00", "不要丢帧 = 非丢帧（工程包一律这样写）"
    for k in ("23.976", "47.952", "95.904", "119.88", "24", "30", "60", "12"):
        with pytest.raises(ValueError):
            te.rate_tc(10, te.rate_of({"rate": list(vp.FPS[k])}), drop=True)
    tsrc = (ROOT / "poc_pharma/shared/timeline_export.py").read_text(encoding="utf-8")
    assert tsrc.count("rate_tc(") == 1 and 'FCM: NON-DROP FRAME' in tsrc and 'tcFormat="NDF"' in tsrc, \
        "工程包导出路径不用丢帧（只有定义处）"


def test_不碰价格红线_不拼shell() -> None:
    for f in ("video_presets.py", "timeline_export.py", "platform_rules.py"):
        s = (ROOT / "poc_pharma/shared" / f).read_text(encoding="utf-8")
        assert "rx_filter" not in s and "shell=True" not in s, f
    assert shutil.which("python3") is not None
