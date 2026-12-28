"""素材整理 P1（专业视频·「第二阶段、第三阶段」）——行为锁。

覆盖：
① 真分析：本机 ffmpeg 现场合成小样本（几个镜头硬切拼接 + 中间一段黑场、整段模糊、整段白、0.6 秒过短、开头手指挡镜头、
  只有手指挡镜头的 1 秒误触、平摇运动镜头、重编码缩小提亮的重复片段、照片：正常 / 全黑 / 模糊 / 近似重复）跑 media_shots：
  切点准到帧、黑场自成一段、废片结论带规则号 + 依据 + 置信度、平摇不误切、代表帧 JPEG、重复片段指纹相近而不同画面相远。
② 纯算法（numpy 造帧·不用 ffmpeg）：自适应切点、短段合并、黑 / 白 / 遮挡 / 模糊判定、pHash 对缩放与提亮稳定。
③ 只读本地 + 无 GPL 部件 + 让路（YieldedError）+ 超时。
④ 后台循环：带条件写回 sift（只改那一个素材条目·不动状态 / 更新时间 / 内容指纹 / 审批）、期间被改 → 不覆盖、成片中让路、
  失败退避、代表帧落盘与孤儿清扫。
⑤ 素材库端点：废片筛选、重复分组（只标不删·默认保留画质最好的）、「标错了 / 保留这个 / 不是重复 / 恢复自动」、
  镜头代表帧与某一时刻画面（带鉴权·别家企业 / 别人的草稿 404）、员工只看自己的。
⑥ 对话剪辑「素材 X 的第 N 段」：edit_video 的 segment、get_video_edit 带 segments、各种人话报错、工具 schema。
⑦ 迁移三保险同 DDL、mypy 渐进闸与出厂 import 闸收编、挂进 main lifespan。
数据库用内存假后端（与 _PgBackend 同条件语义）。
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import itertools
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import content_api, dashboard_api, media_library_api
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_library as ml
from poc_pharma.shared import media_organize as mo
from poc_pharma.shared import media_probe as mp
from poc_pharma.shared import media_shots as ms
from poc_pharma.shared import media_understand as mu
from poc_pharma.shared import video_edit as ve

ROOT = Path(__file__).resolve().parents[3]
BACK = ROOT / "poc_pharma"
SRC = ROOT / "frontend" / "src"
HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ff = pytest.mark.skipif(not HAVE_FF, reason="本机没有 ffmpeg/ffprobe")

BOSS = {"role": "boss", "account": "boss@x", "name": "王老板", "user_id": 1, "enterprise_id": 7, "open_id": ""}
EMP = {"role": "sales", "account": "emp@x", "name": "小陈", "user_id": 3, "enterprise_id": 7, "open_id": ""}
EMP2 = {"role": "sales", "account": "emp2@x", "name": "小周", "user_id": 4, "enterprise_id": 7, "open_id": ""}
OTHER = {"role": "boss", "account": "boss@y", "name": "别家老板", "user_id": 9, "enterprise_id": 8, "open_id": ""}
X264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"]
LAV = ["-f", "lavfi", "-i"]


# ══ 合成样本（几秒·320×180·不下载任何样片）══════════════════════════════════
def _ff(out: Path, *args: str) -> Path:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(out)], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        pytest.skip(f"ffmpeg 合成失败：{r.stderr[-200:]}")
    return out


@pytest.fixture(scope="module")
def smp(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    if not HAVE_FF:
        pytest.skip("本机没有 ffmpeg/ffprobe")
    d = tmp_path_factory.mktemp("siftp1")
    s: dict[str, Path] = {}
    a = _ff(d / "a.mp4", *LAV, "testsrc2=s=320x180:r=30:d=2", *X264)
    blk = _ff(d / "blk.mp4", *LAV, "color=black:s=320x180:r=30:d=1.5", *X264)
    b = _ff(d / "b.mp4", *LAV, "mandelbrot=s=320x180:r=30", "-t", "2", *X264)
    c = _ff(d / "c.mp4", *LAV, "smptehdbars=s=320x180:r=30:d=2", *X264)
    s["shots"] = _ff(d / "shots.mp4", "-i", str(a), "-i", str(blk), "-i", str(b), "-i", str(c), "-filter_complex",
                     "[0:v][1:v][2:v][3:v]concat=n=4:v=1:a=0[v]", "-map", "[v]", *X264)
    s["blur"] = _ff(d / "blur.mp4", *LAV, "testsrc2=s=320x180:r=30:d=2", "-vf", "gblur=sigma=6", *X264)
    s["barsblur"] = _ff(d / "barsblur.mp4", *LAV, "smptehdbars=s=320x180:r=30:d=2", "-vf", "gblur=sigma=6", *X264)
    s["white"] = _ff(d / "white.mp4", *LAV, "color=white:s=320x180:r=30:d=4", *X264)
    s["short"] = _ff(d / "short.mp4", *LAV, "testsrc2=s=320x180:r=30:d=0.6", *X264)
    s["finger"] = _ff(d / "finger.mp4", *LAV, "color=c=0x5a2010:s=320x180:r=30:d=1.2", "-vf", "noise=alls=8:allf=t,gblur=sigma=4", *X264)
    s["fingerhead"] = _ff(d / "fingerhead.mp4", "-i", str(s["finger"]), "-i", str(a), "-filter_complex",
                          "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]", *X264)
    s["pan"] = _ff(d / "pan.mp4", *LAV, "testsrc2=s=960x180:r=30:d=3", "-vf", "crop=320:180:'t*180':0", *X264)
    s["dup"] = _ff(d / "dup.mp4", "-i", str(a), "-vf", "scale=240:136,eq=brightness=0.04", "-c:v", "libx264", "-crf", "32",
                   "-pix_fmt", "yuv420p", "-preset", "ultrafast")
    s["other"] = _ff(d / "other.mp4", *LAV, "cellauto=s=320x180:r=30:rule=110", "-t", "2", "-vf", "format=yuv420p", *X264)
    s["a"] = a
    return s


def _jpg(path: Path, kind: str) -> Path:
    from PIL import Image, ImageDraw, ImageFilter
    if kind == "black":
        im = Image.new("RGB", (480, 320), (4, 4, 6))
    else:
        im = Image.new("RGB", (480, 320), (235, 240, 236))
        dr = ImageDraw.Draw(im)
        for i in range(12):
            dr.rectangle([20 + i * 36, 40 + (i % 3) * 30, 44 + i * 36, 260 - (i % 4) * 20], fill=(30 + i * 15, 90, 160 - i * 8))
        dr.ellipse([300, 60, 440, 200], fill=(200, 60, 40))
        if kind == "blur":
            im = im.filter(ImageFilter.GaussianBlur(9))
        if kind == "dup":
            im = im.resize((360, 240)).point(lambda v: min(255, int(v * 1.05)))
    im.save(path, quality=88)
    return path


# ══ ② 纯算法（numpy 造帧）═══════════════════════════════════════════════
def _frame(color: tuple[int, int, int], w: int = 64, h: int = 36, noise: int = 0, seed: int = 0, pattern: bool = False) -> np.ndarray:
    rng = np.random.default_rng(seed)
    f = np.zeros((h, w, 3), np.int16) + np.array(color, np.int16)
    if pattern:
        f[::4, :, :] = 255 - f[::4, :, :]
        f[:, ::5, :] = 20
    if noise:
        f += rng.integers(-noise, noise + 1, size=f.shape, dtype=np.int16)
    return np.clip(f, 0, 255).astype(np.uint8)


def test_帧统计_黑白遮挡模糊判定() -> None:
    black, _ = ms.frame_stat(_frame((5, 5, 5)), None)
    assert black.black and not black.judge and not black.covered
    white, _ = ms.frame_stat(_frame((252, 252, 252)), None)
    assert white.white and not white.black
    card = _frame((250, 250, 250))
    card[16:20, 10:50] = 20                                   # 白底文字卡：有边缘 → 不算「全白」
    st, _ = ms.frame_stat(card, None)
    assert not st.white
    fin, _ = ms.frame_stat(_frame((90, 32, 16), noise=1), None)     # 偏红、几乎没细节 = 手指挡镜头
    assert fin.covered and not fin.black
    sharp, _ = ms.frame_stat(_frame((120, 120, 120), pattern=True), None)
    assert sharp.judge and not sharp.blurry and sharp.blur < 0.4


def test_自适应切点_硬切切_动态纹理与平稳不切() -> None:
    calm = [0.0, 3.0, 3.5, 4.0, 98.0, 3.0, 3.2, 3.1, 2.9, 3.0]
    assert [j for j in range(len(calm)) if ms.is_cut(calm, j, len(calm))] == [4]
    busy = [0.0] + [45.0, 50.0, 42.0, 60.0, 48.0, 44.0, 52.0]          # 动态纹理：处处高，比值 < 3 不切
    assert not any(ms.is_cut(busy, j, len(busy)) for j in range(len(busy)))
    low = [0.0, 1.0, 1.0, 1.0, 12.0, 1.0, 1.0, 1.0]                     # 比值高但差值 < 15：不切（避免平静画面里的小变化）
    assert not any(ms.is_cut(low, j, len(low)) for j in range(len(low)))
    edge = [0.0, 30.0, 2.0, 2.0, 2.0]                                   # 片头凑不满窗口：用绝对阈值 27
    assert ms.is_cut(edge, 1, len(edge))
    assert (ms.ADAPTIVE_T, ms.MIN_CONTENT, ms.WINDOW, ms.EDGE_ABS, ms.MIN_SHOT_S) == (3.0, 15.0, 2, 27.0, 0.5)


def test_累加器_黑场自成一段_过短段并进相邻段_代表帧不选黑帧() -> None:
    acc = ms.Accumulator(6.0)
    frames = ([_frame((200, 80, 40), pattern=True, seed=i) for i in range(12)] + [_frame((3, 3, 3)) for _ in range(6)]
              + [_frame((40, 90, 210), pattern=True, seed=i) for i in range(2)]          # 只有 2 帧（<0.5 秒）的闪帧
              + [_frame((60, 200, 90), pattern=True, seed=i) for i in range(12)])
    for f in frames:
        acc.feed(f)
    segs = acc.finish()
    spans = [(s.start, s.end) for s in segs]
    assert spans[0] == (0, 12) and spans[1] == (12, 18) and segs[1].black_run
    assert len(segs) == 3 and spans[2] == (18, 32), "闪帧并进了相邻段"
    assert all(s.thumb and s.thumb[:2] == b"\xff\xd8" for s in (segs[0], segs[2]))
    assert not acc.stats[segs[0].rep].black


def test_感知哈希_缩放提亮稳定_不同画面相远() -> None:
    from PIL import Image
    rng = np.random.default_rng(3)
    base = (rng.random((90, 160)) * 255).astype(np.uint8)
    base = np.asarray(Image.fromarray(base).resize((16, 9)).resize((320, 180), Image.Resampling.BILINEAR), np.float32)
    other = np.flipud(base)
    small = np.asarray(Image.fromarray(base.astype(np.uint8)).resize((200, 112)), np.float32) * 1.06
    h0, h1, h2 = ms.phash_of(base), ms.phash_of(small), ms.phash_of(other)
    assert ms.hamming(h0, h1) <= 6 and ms.hamming(h0, h2) >= 16
    assert len(ms.hex16(h0)) == 16 and int(ms.hex16(h0), 16) == h0


# ══ ① 真分析 ═══════════════════════════════════════════════════════════
async def _an(p: Path) -> tuple[dict[str, Any], list[bytes | None]]:
    probe = await mp.probe_path(p)
    assert probe["ok"], probe
    return await ms.analyze_video(p, probe)


@needs_ff
async def test_硬切准到帧_黑场自成一段并标黑场_依据与置信度(smp: dict[str, Path]) -> None:
    r, thumbs = await _an(smp["shots"])
    assert r["ok"] and r["kind"] == "video" and r["fps"] == 6.0
    shots = r["shots"]
    assert len(shots) == 4, [(s["in"], s["out"]) for s in shots]
    cuts = [s["in"] for s in shots[1:]]
    for got, want in zip(cuts, (2.0, 3.5, 5.5)):
        assert abs(got - want) <= 1 / 30 + 1e-6, cuts                 # 局部原帧率细查：准到一帧
    assert all(s["exact"] and s["conf"] == "high" for s in shots)
    assert [s["cut"] for s in shots] == ["", "C2", "C2", "C1"]
    blk = shots[1]
    assert [f["value"] for f in blk["flags"]] == ["black"]
    f = blk["flags"][0]
    assert (f["conf"], f["rule"]) == ("high", "W1") and f["pct"] >= 90 and "black_frames=" in f["evidence"]
    assert not shots[0]["flags"] and not shots[2]["flags"] and not shots[3]["flags"]
    assert r["waste"] == [], "只有一段废镜头：整个素材不算废片"
    assert len(thumbs) == 4 and all(t and t[:2] == b"\xff\xd8" for t in thumbs)
    assert blk["h"] == [] and all(len(s["h"]) >= 1 for s in (shots[0], shots[2], shots[3])), "黑场不参与去重"
    assert all(abs(shots[i]["out"] - shots[i + 1]["in"]) <= 1 / 30 + 1e-6 for i in range(3))


@needs_ff
async def test_废片_模糊_全白_过短_开头遮挡_误触(smp: dict[str, Path]) -> None:
    r, _ = await _an(smp["blur"])
    assert [w["value"] for w in r["waste"]] == ["blur"] and r["waste"][0]["rule"] == "W3" and r["waste"][0]["conf"] == "medium"
    assert r["waste"][0]["score"] >= ms.BLUR_CR
    r, _ = await _an(smp["white"])
    assert [w["value"] for w in r["waste"]] == ["white"] and r["waste"][0]["rule"] == "W2"
    r, _ = await _an(smp["short"])
    assert r["waste"][0]["value"] == "short" and r["waste"][0]["rule"] == "W4" and r["waste"][0]["conf"] == "high"
    r, _ = await _an(smp["fingerhead"])
    assert len(r["shots"]) == 2 and abs(r["shots"][1]["in"] - 1.2) <= 1 / 30 + 1e-6
    assert [f["value"] for f in r["shots"][0]["flags"]] == ["covered_head"] and r["shots"][0]["flags"][0]["conf"] == "low"
    assert not r["shots"][1]["flags"] and r["waste"] == []
    r, _ = await _an(smp["finger"])
    assert [w["value"] for w in r["waste"]] == ["pocket"] and r["waste"][0]["rule"] == "W6"


@needs_ff
async def test_平摇不误切_重复片段指纹相近_不同画面相远(smp: dict[str, Path]) -> None:
    r, _ = await _an(smp["pan"])
    assert len(r["shots"]) == 1 and not r["shots"][0]["flags"]
    ra, _ = await _an(smp["a"])
    rd, _ = await _an(smp["dup"])
    ro, _ = await _an(smp["other"])
    ha = [int(x, 16) for x in ra["shots"][0]["h"]]
    hd = [int(x, 16) for x in rd["shots"][0]["h"]]
    ho = [int(x, 16) for x in ro["shots"][0]["h"]]
    assert mo._shot_dist(ha, hd) <= mo.DUP_SHOT < mo._shot_dist(ha, ho)


@needs_ff
async def test_照片_黑_模糊_正常与近似重复(tmp_path: Path) -> None:
    ok = await ms.analyze_image(_jpg(tmp_path / "ok.jpg", "ok"))
    blk = await ms.analyze_image(_jpg(tmp_path / "blk.jpg", "black"))
    bl = await ms.analyze_image(_jpg(tmp_path / "bl.jpg", "blur"))
    dp = await ms.analyze_image(_jpg(tmp_path / "dp.jpg", "dup"))
    assert ok["ok"] and ok["waste"] == [] and len(ok["h"]) == 1
    assert [w["value"] for w in blk["waste"]] == ["black"] and blk["h"] == []
    assert [w["value"] for w in bl["waste"]] == ["blur"]
    assert ms.hamming(int(ok["h"][0], 16), int(dp["h"][0], 16)) <= mo.DUP_IMG
    missing = await ms.analyze_image(tmp_path / "nope.jpg")
    assert not missing["ok"] and missing["error"] == "file_missing"


# ══ ③ 只读本地 / 无 GPL 部件 / 让路 / 超时 ══════════════════════════════════
def test_命令_只读本地_低优先级_不用GPL滤镜(tmp_path: Path) -> None:
    for cmd in (ms.decode_cmd(tmp_path / "x.mp4", 6, 320, 180), ms.refine_cmd(tmp_path / "x.mp4", 1.0, 0.3, 30),
                mu.frame_cmd(tmp_path / "x.mp4", 1.0, {})):
        j = " ".join(cmd)
        assert "-protocol_whitelist file" in j and f"file:{tmp_path / 'x.mp4'}" in cmd
        assert "-nostdin" in cmd and "-threads" in cmd
        for gpl in ("signature", "mpdecimate", "vidstab", "deshake=", "libx264", "libx265"):
            assert gpl not in j
    assert "pipe:1" in ms.decode_cmd(tmp_path / "x.mp4", 6, 320, 180)


@needs_ff
async def test_成片中让路_分析当场停_不留进程(smp: dict[str, Path]) -> None:
    probe = await mp.probe_path(smp["shots"])
    with pytest.raises(ms.YieldedError):
        await ms.analyze_video(smp["shots"], probe, should_stop=lambda: True)
    r, _ = await ms.analyze_video(smp["shots"], probe, timeout=0.0)
    assert not r["ok"] and r["error"] == "timeout"


# ══ ④ 后台循环（内存假后端）══════════════════════════════════════════════
class MemCS:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.ids = itertools.count(1)

    async def insert(self, row: dict[str, Any]) -> dict[str, Any]:
        i = next(self.ids)
        now = datetime.now(UTC)
        r = {"id": i, "guard": None, "approval_id": None, "content_hash": None, "scheduled_at": None, "created_at": now,
             "updated_at": now, "results": {}, "media": [], "video": {}, "platform_opts": {}, "title": "", "status": "draft",
             "channels": [], **copy.deepcopy(row)}
        self.rows[i] = r
        return copy.deepcopy(r)

    async def get(self, eid: int, draft_id: int) -> dict[str, Any] | None:
        r = self.rows.get(int(draft_id))
        return copy.deepcopy(r) if r and r["eid"] == int(eid) else None


class MemLib:
    def __init__(self, c: MemCS) -> None:
        self.c = c

    async def drafts(self, eid: int, owners: list[str] | None, draft_id: int | None, limit: int) -> list[dict[str, Any]]:
        rows = [copy.deepcopy(r) for r in self.c.rows.values() if r["eid"] == int(eid) and r["media"]
                and (owners is None or r["created_by"] in owners) and (draft_id is None or r["id"] == draft_id)]
        return sorted(rows, key=lambda r: (r["updated_at"], r["id"]), reverse=True)[:limit]

    async def choices(self, eid: int, scope: str | None = None) -> list[dict[str, Any]]:
        return []


class MemSift:
    """media_organize 的内存后端：条件与 _PgBackend 的 SQL 一致（同 id + 同指纹 + sift.at 仍是读到时那一版才写·不动 updated_at）。"""

    def __init__(self, c: MemCS) -> None:
        self.c = c
        self.writes = 0
        self.marks_: dict[tuple[int, str, str], dict[str, Any]] = {}
        self.tr: dict[tuple[int, int, str], dict[str, Any]] = {}

    async def pending(self, version: int, limit: int) -> list[dict[str, Any]]:
        out = []
        for r in sorted(self.c.rows.values(), key=lambda r: r["updated_at"], reverse=True):
            for m in r["media"]:
                if not isinstance(m, dict) or not m.get("sha256") or m.get("kind") not in ("image", "video", "audio"):
                    continue
                if not (m.get("probe") or {}).get("ok"):
                    continue
                s = m.get("sift")
                if not isinstance(s, dict) or int(s.get("v") or 0) < version or not s.get("done"):
                    out.append({"draft_id": r["id"], "eid": r["eid"], "media": copy.deepcopy(m)})
        out.sort(key=lambda x: isinstance(x["media"].get("sift"), dict) and "p1" in x["media"]["sift"])
        return out[:limit]

    async def write_sift(self, eid: int, draft_id: int, media_id: str, sha256: str, expect_at: str,
                         sift: dict[str, Any]) -> bool:
        r = self.c.rows.get(int(draft_id))
        if not r or r["eid"] != int(eid):
            return False
        if not any(m.get("id") == media_id and m.get("sha256") == sha256
                   and str((m.get("sift") or {}).get("at") or "") == expect_at for m in r["media"]):
            return False
        r["media"] = [{**m, "sift": copy.deepcopy(sift)} if (m.get("id") == media_id and m.get("sha256") == sha256) else m
                      for m in r["media"]]
        self.writes += 1
        return True

    async def marks(self, eid: int) -> list[dict[str, Any]]:
        return [copy.deepcopy(v) for (e, _k, _key), v in self.marks_.items() if e == int(eid)]

    async def set_mark(self, eid: int, kind: str, key: str, sha256: str, value: str, by: str, by_name: str) -> None:
        self.marks_[(int(eid), kind, key)] = {"kind": kind, "key": key, "sha256": sha256, "value": value, "set_by_name": by_name,
                                              "updated_at": datetime.now(UTC)}

    async def del_mark(self, eid: int, kind: str, key: str) -> bool:
        return self.marks_.pop((int(eid), kind, key), None) is not None

    async def put_transcript(self, eid: int, draft_id: int, media_id: str, sha256: str, lang: str,
                             segs: list[dict[str, Any]]) -> None:
        if not segs:
            self.tr.pop((int(eid), int(draft_id), media_id), None)
            return
        self.tr[(int(eid), int(draft_id), media_id)] = {"sha256": sha256, "lang": lang, "segs": copy.deepcopy(segs)}

    async def get_transcript(self, eid: int, draft_id: int, media_id: str) -> dict[str, Any] | None:
        return copy.deepcopy(self.tr.get((int(eid), int(draft_id), media_id)))

    async def search_transcripts(self, eid: int, draft_ids: list[int], q: str, limit: int) -> list[dict[str, Any]]:
        out = []
        for (e, d, m), v in self.tr.items():
            body = "\n".join(s["t"] for s in v["segs"])
            if e == int(eid) and d in draft_ids and q.lower() in body.lower():
                out.append({"draft_id": d, "media_id": m, "sha256": v["sha256"], "segs": copy.deepcopy(v["segs"])})
        return out[:limit]

    async def sweep_transcripts(self) -> int:
        return 0


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[MemCS, MemSift]:
    return make_mem(monkeypatch, tmp_path)


def make_mem(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[MemCS, MemSift]:
    """内存假后端 + 隔离的素材目录（P2 测试复用）。"""
    c = MemCS()
    s = MemSift(c)
    monkeypatch.setattr(cs, "_backend", c)
    monkeypatch.setattr(ml, "_backend", MemLib(c))
    monkeypatch.setattr(mo, "_backend", s)
    monkeypatch.setattr(mo, "PAUSE_S", 0.0)
    monkeypatch.setenv("CONTENT_MEDIA_DIR", str(tmp_path / "content"))

    async def _no_status() -> None:
        return None
    monkeypatch.setattr(mu, "kb_status", _no_status)
    mo.LAST_PLAN.clear()
    return c, s


_mid = itertools.count(1)


async def draft_with(c: MemCS, user: dict[str, Any], files: list[tuple[Path, str]], **kw: Any) -> dict[str, Any]:
    """建一条草稿并把样本「上传」进它的媒体目录（与上传后的素材条目同形）+ 现场识别（probe）。"""
    eid = int(user["enterprise_id"])
    d = await c.insert({"eid": eid, "created_by": user["account"], "created_by_name": user["name"],
                        "title": kw.pop("title", "测试内容"), **kw})
    media = []
    for src, kind in files:
        mid = f"m_{next(_mid):012x}"
        name = f"{mid}{src.suffix.lower()}"
        dst = cs.media_dir(eid, d["id"]) / name
        shutil.copy2(src, dst)
        probe = await mp.probe_path(dst, kind="image" if kind == "image" else None)
        media.append({"id": mid, "kind": kind, "name": name, "rel_path": cs.rel_path(eid, d["id"], name),
                      "size": dst.stat().st_size, "sha256": hashlib.sha256(dst.read_bytes()).hexdigest(),
                      "label": src.name, "added_at": "2026-10-21T01:00:00+00:00", "probe": probe,
                      "w": (probe.get("video") or probe.get("photo") or {}).get("display_width"),
                      "h": (probe.get("video") or probe.get("photo") or {}).get("display_height"),
                      "dur": (probe.get("container") or {}).get("duration")})
    c.rows[d["id"]]["media"] = media
    return copy.deepcopy(c.rows[d["id"]])


async def drain() -> int:
    n = 0
    while True:
        k = await mo.run_once()
        if not k:
            return n
        n += k


@needs_ff
async def test_循环_带条件写回sift_不动状态更新时间与内容指纹(mem: tuple[MemCS, MemSift], smp: dict[str, Path],
                                                    tmp_path: Path) -> None:
    c, s = mem
    d = await draft_with(c, EMP, [(smp["shots"], "video"), (_jpg(tmp_path / "p.jpg", "ok"), "image")],
                         status="pending", approval_id=55)
    c.rows[d["id"]]["content_hash"] = cs.content_hash(c.rows[d["id"]])
    before = copy.deepcopy(c.rows[d["id"]])
    assert await drain() == 2 and s.writes == 2                        # P2 没有识别服务：这一轮只做 P1
    after = c.rows[d["id"]]
    assert (after["status"], after["updated_at"], after["approval_id"]) == ("pending", before["updated_at"], 55)
    assert cs.content_hash(after) == before["content_hash"] == after["content_hash"]     # 整理结果不进内容指纹（审批不失效）
    v, img = after["media"]
    assert v["sift"]["v"] == mo.SIFT_VERSION and v["sift"]["p1"]["ok"] and len(v["sift"]["p1"]["shots"]) == 4
    assert not v["sift"]["done"], "画面与讲话还没做：不算整理完"
    ddir = cs.media_dir(7, d["id"], create=False)
    for sh in v["sift"]["p1"]["shots"]:
        assert sh["thumb"] == mo.shot_thumb_name(v["sha256"], sh["n"]) and (ddir / sh["thumb"]).is_file()
    assert img["sift"]["p1"]["ok"] and img["sift"]["p1"]["kind"] == "image"
    assert v["probe"] == before["media"][0]["probe"], "probe 原样不动"
    assert await mo.run_once() == 0                                    # 没有识别服务：P2 不做、也不反复做 P1


@needs_ff
async def test_条件写回_期间素材被删被换或别人先写_一律不覆盖(mem: tuple[MemCS, MemSift], smp: dict[str, Path]) -> None:
    c, s = mem
    d = await draft_with(c, EMP, [(smp["shots"], "video")])
    m = copy.deepcopy(c.rows[d["id"]]["media"][0])
    theirs = {"v": mo.SIFT_VERSION, "at": "2026-10-21T09:00:00+00:00", "mark": "theirs"}
    c.rows[d["id"]]["media"][0]["sift"] = theirs
    assert await mo.run_stage(7, d["id"], m, "p1", {}) is False
    assert c.rows[d["id"]]["media"][0]["sift"] == theirs
    ddir = cs.media_dir(7, d["id"], create=False)
    assert not list(ddir.glob("shot_*.jpg")), "没写进去：刚落盘的代表帧删掉"
    c.rows[d["id"]]["media"][0].pop("sift")
    c.rows[d["id"]]["media"][0]["sha256"] = "0" * 64                    # 文件被换
    assert await mo.run_stage(7, d["id"], m, "p1", {}) is False and s.writes == 0
    assert await s.write_sift(8, d["id"], m["id"], "0" * 64, "", {"v": 1}) is False      # 别家企业写不进去


@needs_ff
async def test_成片或打工程包时让路_不开新活(mem: tuple[MemCS, MemSift], smp: dict[str, Path],
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    c, s = mem
    await draft_with(c, EMP, [(smp["shots"], "video")])
    from poc_pharma.shared import content_jobs as cj
    monkeypatch.setitem(cj._RUNNING, (7, 999), __import__("threading").Event())
    assert await mo.run_once() == 0 and s.writes == 0
    cj._RUNNING.pop((7, 999))
    await cj._PKG_LOCK.acquire()
    try:
        assert mo.busy() and await mo.run_once() == 0
    finally:
        cj._PKG_LOCK.release()
    assert await mo.run_once() == 1


async def test_文件不见了_退避重试_到上限为止(mem: tuple[MemCS, MemSift]) -> None:
    c, s = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "x"})
    c.rows[d["id"]]["media"] = [{"id": "m_00000000dead", "kind": "video", "name": "m_00000000dead.mp4",
                                 "rel_path": f"7/{d['id']}/m_00000000dead.mp4", "sha256": "d" * 64,
                                 "probe": {"ok": True, "kind": "video", "audio": []}}]
    assert await mo.run_once() == 1
    p1 = c.rows[d["id"]]["media"][0]["sift"]["p1"]
    assert (p1["ok"], p1["error"], p1["tries"]) == (False, "file_missing", 1)
    assert mo.stage_state(c.rows[d["id"]]["media"][0]["sift"], "p1") == "wait"
    assert await mo.run_once() == 0
    later = datetime.now(UTC) + timedelta(minutes=11)
    assert mo.stage_state(c.rows[d["id"]]["media"][0]["sift"], "p1", later) == "retry"
    c.rows[d["id"]]["media"][0]["sift"]["p1"]["tries"] = mo.MAX_TRIES
    assert mo.stage_state(c.rows[d["id"]]["media"][0]["sift"], "p1") == "done"


@needs_ff
async def test_孤儿代表帧清扫(mem: tuple[MemCS, MemSift], smp: dict[str, Path]) -> None:
    c, _s = mem
    d = await draft_with(c, EMP, [(smp["shots"], "video")])
    await drain()
    ddir = cs.media_dir(7, d["id"], create=False)
    stray = ddir / mo.shot_thumb_name("f" * 64, 3)
    stray.write_bytes(b"\xff\xd8x")
    keep = sorted(p.name for p in ddir.glob("shot_*.jpg") if p.name != stray.name)
    import time as _t
    assert await mo.sweep(now=_t.time() + 7200) == 1
    assert not stray.exists() and sorted(p.name for p in ddir.glob("shot_*.jpg")) == keep


# ══ ⑤ 素材库端点 ═══════════════════════════════════════════════════════
@pytest.fixture
def client(mem: tuple[MemCS, MemSift], monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, dict[str, Any]]:
    return make_client(monkeypatch)


def make_client(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, dict[str, Any]]:
    """只挂素材库端点的测试应用（限流换成空函数·登录身份可切换）。"""
    who: dict[str, Any] = {"u": EMP}

    async def _user() -> dict[str, Any]:
        return who["u"]

    async def _no_limit(*_a: Any, **_k: Any) -> None:
        return None
    monkeypatch.setattr(content_api, "_rate_limit", _no_limit)
    app = FastAPI()
    app.include_router(media_library_api.router)
    app.dependency_overrides[dashboard_api.current_user] = _user
    return TestClient(app), who


@needs_ff
async def test_素材库_废片筛选_重复分组_标错了与保留这个(client: tuple, mem: tuple[MemCS, MemSift],
                                           smp: dict[str, Path], tmp_path: Path) -> None:
    tc, who = client
    c, s = mem
    d1 = await draft_with(c, EMP, [(smp["a"], "video"), (smp["barsblur"], "video"), (_jpg(tmp_path / "p.jpg", "ok"), "image")],
                          title="小陈的稿")
    d2 = await draft_with(c, EMP, [(smp["dup"], "video"), (_jpg(tmp_path / "q.jpg", "dup"), "image")], title="小陈的另一稿")
    await draft_with(c, OTHER, [(smp["a"], "video")], title="别家的稿")
    await drain()
    r = tc.get("/api/content/library").json()
    assert r["total"] == 5 and r["sift"]["waste"] == 1 and r["sift"]["dup_groups"] == 2
    blur_id = c.rows[d1["id"]]["media"][1]["id"]
    w = tc.get("/api/content/library", params={"waste": 1}).json()["items"]
    assert [it["media_id"] for it in w] == [blur_id] and w[0]["sift"]["waste"][0]["value"] == "blur"
    dd = tc.get("/api/content/library", params={"dup": 1}).json()
    groups = dd["dup_groups"]
    assert len(groups) == 2 and {g["rule"] for g in groups} == {"D2", "D3"}
    vid = next(g for g in groups if g["rule"] == "D3")
    keep = next(m for m in vid["members"] if m["keeper"])
    assert keep["media_id"] == c.rows[d1["id"]]["media"][0]["id"], "默认保留画质最好的（原片分辨率更高）"
    assert all(g["members"][0]["keeper"] for g in groups)
    # 标错了：不是废片 → 废片筛选里没了；恢复自动 → 又回来
    assert tc.put(f"/api/content/drafts/{d1['id']}/media/{blur_id}/sift/mark",
                  json={"kind": "waste", "value": "not_waste"}).json()["ok"]
    assert tc.get("/api/content/library", params={"waste": 1}).json()["items"] == []
    det = tc.get(f"/api/content/drafts/{d1['id']}/media/{blur_id}/sift").json()
    assert det["waste"]["cleared"] and det["waste"]["effective"] == [] and det["waste"]["auto"][0]["rule"] == "W3"
    tc.put(f"/api/content/drafts/{d1['id']}/media/{blur_id}/sift/mark", json={"kind": "waste", "value": "auto"})
    assert len(tc.get("/api/content/library", params={"waste": 1}).json()["items"]) == 1
    # 保留这个：改保留重编码的那份；不是重复：这一组解散
    other = next(m for m in vid["members"] if not m["keeper"])
    tc.put(f"/api/content/drafts/{other['draft_id']}/media/{other['media_id']}/sift/mark", json={"kind": "dup", "value": "keep"})
    g2 = next(g for g in tc.get("/api/content/library", params={"dup": 1}).json()["dup_groups"] if g["rule"] == "D3")
    assert g2["keeper"] == other["key"] and g2["manual"]
    tc.put(f"/api/content/drafts/{other['draft_id']}/media/{other['media_id']}/sift/mark", json={"kind": "dup", "value": "not_dup"})
    assert [g["rule"] for g in tc.get("/api/content/library", params={"dup": 1}).json()["dup_groups"]] == ["D2"]
    # 人的判断按文件指纹生效：文件换了就失效
    c.rows[d2["id"]]["media"][0]["sha256"] = "e" * 64
    assert (await mo.load_marks(7)).value("dup", other["key"], "e" * 64) == ""
    # 改判不认识 / 没有这一段
    assert tc.put(f"/api/content/drafts/{d1['id']}/media/{blur_id}/sift/mark", json={"kind": "waste", "value": "keep"}).status_code == 400
    assert tc.put(f"/api/content/drafts/{d1['id']}/media/{blur_id}/sift/mark",
                  json={"kind": "waste", "value": "not_waste", "shot": 9}).status_code == 404
    # 别人的草稿 / 别家企业：一律 404（不暴露存在）
    who["u"] = EMP2
    assert tc.get("/api/content/library").json()["total"] == 0
    assert tc.get(f"/api/content/drafts/{d1['id']}/media/{blur_id}/sift").status_code == 404
    assert tc.put(f"/api/content/drafts/{d1['id']}/media/{blur_id}/sift/mark",
                  json={"kind": "waste", "value": "not_waste"}).status_code == 404
    who["u"] = OTHER
    r8 = tc.get("/api/content/library").json()
    assert r8["total"] == 1 and r8["sift"]["dup_groups"] == 0, "别家企业的同一个文件不和我们比"


@needs_ff
async def test_镜头代表帧与某一时刻画面_带鉴权(client: tuple, mem: tuple[MemCS, MemSift], smp: dict[str, Path]) -> None:
    tc, who = client
    c, _s = mem
    d = await draft_with(c, EMP, [(smp["shots"], "video")])
    await drain()
    mid = c.rows[d["id"]]["media"][0]["id"]
    det = tc.get(f"/api/content/drafts/{d['id']}/media/{mid}/sift").json()
    assert [s["n"] for s in det["shots"]] == [1, 2, 3, 4] and det["shots"][1]["flags"][0]["value"] == "black"
    assert det["shots"][0]["thumb_url"] == mo.shot_thumb_url(d["id"], mid, 1)
    assert det["stages"] == {"p1": "done", "vis": "todo"} and det["play_url"]
    r = tc.get(det["shots"][2]["thumb_url"])
    assert r.status_code == 200 and r.content[:2] == b"\xff\xd8" and "private" in r.headers["cache-control"]
    assert tc.get(f"/api/content/drafts/{d['id']}/media/{mid}/shots/9/thumb").status_code == 404
    fr = tc.get(f"/api/content/drafts/{d['id']}/media/{mid}/frame", params={"t": 4.2})
    assert fr.status_code == 200 and fr.content[:2] == b"\xff\xd8"
    who["u"] = OTHER
    assert tc.get(det["shots"][2]["thumb_url"]).status_code == 404
    assert tc.get(f"/api/content/drafts/{d['id']}/media/{mid}/frame", params={"t": 1}).status_code == 404


# ══ ⑥ 对话剪辑：素材 X 的第 N 段 ══════════════════════════════════════════
def _vdraft() -> dict[str, Any]:
    shots = [{"n": 1, "in": 0.0, "out": 2.0, "flags": []},
             {"n": 2, "in": 2.0, "out": 3.5, "flags": [{"value": "black", "conf": "high", "rule": "W1"}]},
             {"n": 3, "in": 3.5, "out": 3.9, "flags": []},
             {"n": 4, "in": 3.9, "out": 40.0, "flags": []}]
    return {"id": 5, "eid": 7, "media": [
        {"id": "m_v", "kind": "video", "dur": 40.0, "sha256": "a" * 64, "label": "C0042.MP4",
         "sift": {"v": 1, "p1": {"ok": True, "v": 1, "shots": shots}}},
        {"id": "m_new", "kind": "video", "dur": 12.0, "sha256": "b" * 64, "label": "C0043.MP4"},
        {"id": "m_img", "kind": "image", "sha256": "c" * 64, "label": "IMG.JPG"}]}


def test_对话剪辑_按素材的第N段加镜头与换素材() -> None:
    d = _vdraft()
    spec = {"shots": [{"sid": "s1", "media_id": "m_img", "dur": 3.0}]}
    out, used = ve.apply_ops(spec, [{"op": "add_shot", "media_id": "m_v", "segment": 2}], d)
    assert used == ["add_shot"] and out["shots"][1]["start"] == 2.0 and out["shots"][1]["dur"] == 1.5
    out, _ = ve.apply_ops(spec, [{"op": "add_shot", "media_id": "m_v", "segment": 4}], d)
    assert out["shots"][1]["start"] == 3.9 and out["shots"][1]["dur"] == ve.MAX_DUR, "长段只取前 20 秒"
    sp2 = {"shots": [{"sid": "s1", "media_id": "m_v", "dur": 4.0, "start": 10.0, "speed": 2.0}]}
    out, _ = ve.apply_ops(sp2, [{"op": "replace_media", "shot": 1, "media_id": "m_v", "segment": 1}], d)
    assert out["shots"][0].get("start", 0.0) == 0.0 and out["shots"][0]["dur"] == 1.0, "按速度换算成片里的时长（入点 0 存库时省略）"
    for op, msg in (({"op": "add_shot", "media_id": "m_img", "segment": 1}, ve.MSG["seg_not_video"]),
                    ({"op": "add_shot", "media_id": "m_new", "segment": 1}, ve.MSG["seg_pending"]),
                    ({"op": "add_shot", "media_id": "m_v", "segment": 5}, "这个素材只有 4 段"),
                    ({"op": "add_shot", "media_id": "m_v", "segment": 3}, "第 3 段只有 0.4 秒")):
        with pytest.raises(ve.EditError) as e:
            ve.apply_ops(spec, [op], d)
        assert str(e.value).startswith(msg[:8]), (op, str(e.value))
    segs = ve.segments(d["media"][0])
    assert [s["n"] for s in segs] == [1, 2, 3, 4] and segs[1]["flags"] == ["black"]
    v = ve.view(d, {"shots": [{"sid": "s1", "media_id": "m_img", "dur": 3.0}]}, True)
    assert list(v["segments"]) == ["m_v"]


def test_对话剪辑_工具描述与schema带segment_旧工具不动() -> None:
    from poc_pharma.agents.sales.capabilities import chat_edit
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    ev = next(t for t in SALES_TOOLS if t["name"] == "edit_video")
    items = ev["input_schema"]["properties"]["ops"]["items"]["properties"]
    assert items["segment"]["type"] == "integer" and "segment" in ev["description"] and "第几段" in ev["description"]
    assert "segments" in next(t for t in SALES_TOOLS if t["name"] == "get_video_edit")["description"]
    brief = chat_edit._brief({**ve.view(_vdraft(), {"shots": [{"sid": "s1", "media_id": "m_img", "dur": 3.0}]}, True,
                                         for_ai=True), "fps": "auto"})
    assert brief["segments"]["m_v"][1] == {"segment": 2, "in": 2.0, "out": 3.5, "waste": "黑场"}
    from poc_pharma.video_edit_api import EditOpBody
    assert EditOpBody(op="add_shot", media_id="m_v", segment=2).segment == 2


# ══ ⑦ 迁移 / 闸 / 挂载 ═════════════════════════════════════════════════
def test_迁移三保险同DDL_写回SQL不碰状态与指纹() -> None:
    mig = (BACK / "db/migrations/0020_media_sift.sql").read_text(encoding="utf-8")
    base = (BACK / "db/schema.sql").read_text(encoding="utf-8")
    for line in ("CREATE TABLE IF NOT EXISTS media_transcripts (", "CREATE TABLE IF NOT EXISTS media_sift_marks (",
                 "kind            TEXT NOT NULL CHECK (kind IN ('waste', 'dup'))", "PRIMARY KEY (eid, draft_id, media_id)",
                 "PRIMARY KEY (eid, kind, key)", "segs            JSONB NOT NULL DEFAULT '[]'::jsonb"):
        assert line in mig and line in base and line in mo._DDL, line
    w = mo._WRITE_SQL
    assert "updated_at" not in w and "status" not in w and "content_hash" not in w
    assert "d.eid = $2" in w and "COALESCE(x.value->'sift'->>'at', '') = $5" in w and "WITH ORDINALITY" in w
    assert "m.value->'probe'->>'ok' = 'true'" in mo._PENDING_SQL


def test_前端_镜头分段_废片与重复筛选_标错了_搜索框两种() -> None:
    sift = (SRC / "MediaSift.tsx").read_text(encoding="utf-8")
    lib = (SRC / "MediaLibrary.tsx").read_text(encoding="utf-8")
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    for k in ('t("镜头分段")', 't("标错了，不是废片")', 't("标错了")', 't("保留这个")', 't("不是重复")', 't("恢复自动判断")'):
        assert k in sift, k
    for k in ('t("废片")', 't("重复")', 't("有讲话")', '["visual", t("画面")]', '["speech", t("讲话")]', "<DupGroups ", "<AssetSheet "):
        assert k in lib, k
    for k in ("sift: (draftId: number, mediaId: string)", "mark: (draftId: number, mediaId: string, b: MediaSiftMarkBody)",
              "framePath: (draftId: number", "waste?: boolean; dup?: boolean; tag?: string; speech?: boolean; q?: string; mode?: string"):
        assert k in api, k
    for k in ("onMouseEnter", "onMouseOver", "onPointerEnter"):          # 鼠标经过只高亮、点了才开
        assert k not in sift
    assert "contentFileUrl" in sift and "fetch(" not in sift, "文件一律带鉴权取成 blob"
    css = (SRC / "medialib.css").read_text(encoding="utf-8")
    assert ".qk-ml-s-shots" in css and ".qk-ml-s-dg" in css and "prefers-reduced-motion" in css


def test_规则表_界面文字不露技术词() -> None:
    texts = [*ms.RULES.values(), *ms.WASTE_LABELS.values(), *mu.VIS_RULES.values(), *mo.DUP_RULES.values()]
    for x in texts:
        for bad in ("pHash", "Crété", "PySceneDetect", "ffmpeg", "模型", "Qwen", "LLM", "token"):
            assert bad not in x, (bad, x)


async def test_同一秒里写两次_时间戳也不一样(mem: tuple[MemCS, MemSift]) -> None:
    c, s = mem
    d = await c.insert({"eid": 7, "created_by": "emp@x", "title": "x"})
    c.rows[d["id"]]["media"] = [{"id": "m_0000000aud01", "kind": "audio", "name": "x.wav", "rel_path": f"7/{d['id']}/x.wav",
                                 "sha256": "a" * 64, "probe": {"ok": True, "kind": "audio", "audio": []}}]
    ddir = cs.media_dir(7, d["id"])
    (ddir / "x.wav").write_bytes(b"RIFF0000WAVE")
    m = copy.deepcopy(c.rows[d["id"]]["media"][0])
    assert await mo.run_stage(7, d["id"], m, "p1", {})
    m2 = copy.deepcopy(c.rows[d["id"]]["media"][0])
    m2["sift"]["at"] = mo._now()
    c.rows[d["id"]]["media"][0]["sift"]["at"] = m2["sift"]["at"]
    assert await mo.run_stage(7, d["id"], m2, "asr", {})
    assert c.rows[d["id"]]["media"][0]["sift"]["at"] != m2["sift"]["at"]
    assert c.rows[d["id"]]["media"][0]["sift"]["asr"]["state"] == "none" and c.rows[d["id"]]["media"][0]["sift"]["done"]


def test_事件循环里不阻塞_分析在子进程与线程里() -> None:
    src = (BACK / "shared/media_shots.py").read_text(encoding="utf-8")
    # S-A-07：解码子进程改经 media_subprocess 的笼子起（同样是 asyncio 子进程·用法与 asyncio.create_subprocess_exec 相同）
    assert "msp.create_subprocess_exec" in src and "asyncio.to_thread(acc.finish)" in src
    assert "subprocess.run(" not in src and "os.system" not in src and "shell=True" not in src
    assert asyncio.iscoroutinefunction(ms.analyze_video) and asyncio.iscoroutinefunction(mo.run_once)
