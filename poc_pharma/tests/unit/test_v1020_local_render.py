"""本机出片·派单通道锁。

覆盖：派单选人规则（原片在哪台 / 草稿主人 / 硬件编码 / 插电 / 最近在用 / 手上活少 / 编号定序；离线 / 暂停 / 能力不够 / 看不到草稿
的不派）· 领单超时换人 · 断开 = 等待后改派（同一台回来接着派 / 等够了改派别的电脑 → 服务器 → 继续等 → 最长等待标失败）·
旧任务号交卷一律拒 · 派单开关（hosted 应用端优先 / private 只在必须时派 / off）· 白名单载荷（没有服务器路径 / 只认 media: 引用）·
多租户隔离（别家电脑不派 / 别家任务 404）· 端点鉴权（会话本人 + 电脑密钥）· main 重启不把应用端的成片标失败。

应用端用假客户端模拟（不改 Electron）；数据库用内存假后端（content_store / local_render / local_media 三处 _backend 可替换），不连真库。
"""
from __future__ import annotations

import copy
import inspect
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import content_api, dashboard_api, local_render_api
from poc_pharma.shared import (
    compute_billing,
    hosting,
    local_media,
    local_render,
    points,
    runtime_flags,
)
from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.tests.unit import test_content_center_1018 as cc

mem = cc.mem
BOSS, MGR, EMP, EMP2, OTHER = cc.BOSS, cc.MGR, cc.EMP, cc.EMP2, cc.OTHER
PNG = cc.PNG
ENGINE: dict[str, Any] = {"version": 1, "encoders": ["libx264", "libx265", "h264_nvenc", "hevc_nvenc"], "hw": "nvidia",
                          "max_short": 2160, "codecs": {"h264": [8], "hevc": [8, 10]}, "hdr": True}
CPU_ENGINE: dict[str, Any] = {"version": 1, "encoders": ["libx264"], "hw": "cpu", "max_short": 2160,
                              "codecs": {"h264": [8]}, "hdr": False}


# ── 内存假后端 ────────────────────────────────────────────────────────────
class FakeAgents:
    """local_render._backend 的内存版（同接口·同样按企业过滤）。active_jobs 直接扫内容中心内存后端的草稿。"""

    def __init__(self, mem: cc.MemBackend) -> None:
        self.mem = mem
        self.rows: dict[str, dict[str, Any]] = {}

    async def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        a = self.rows.get(str(agent_id))
        return copy.deepcopy(a) if a and not a.get("revoked") else None

    async def insert_agent(self, row: dict[str, Any]) -> None:
        self.rows[row["agent_id"]] = {**copy.deepcopy(row), "revoked": False}

    async def update_agent(self, agent_id: str, *, info: Any = None, state: Any = None, seen_at: Any = None) -> None:
        a = self.rows[str(agent_id)]
        if info is not None:
            a["info"] = copy.deepcopy(info)
        if state is not None:
            a["state"] = copy.deepcopy(state)
        if seen_at is not None:
            a["seen_at"] = float(seen_at)

    async def revoke_agent(self, agent_id: str) -> None:
        self.rows[str(agent_id)]["revoked"] = True

    async def agents(self, eid: int, *, user_id: int | None = None) -> list[dict[str, Any]]:
        out = [copy.deepcopy(a) for a in self.rows.values() if a["eid"] == int(eid) and not a.get("revoked")
               and (user_id is None or a["user_id"] == int(user_id))]
        return sorted(out, key=lambda a: -float(a.get("seen_at") or 0))

    async def active_jobs(self, eid: int | None = None) -> list[dict[str, Any]]:
        out = []
        for r in self.mem.rows.values():
            rd = (r.get("video") or {}).get("render") or {}
            if rd.get("state") == "running" and rd.get("where") in ("desktop", "wait") and (eid is None or r["eid"] == eid):
                out.append({"id": r["id"], "eid": r["eid"], "created_by": r["created_by"], "render": copy.deepcopy(rd)})
        return out


class FakeLocalMedia:
    """local_media._backend 的内存版：带条件写回 local 块（不动 updated_at）+ 按电脑号找草稿。"""

    def __init__(self, mem: cc.MemBackend) -> None:
        self.mem = mem

    async def patch_media(self, eid: int, draft_id: int, media_id: str, sha256: str, expect_at: str,
                          patch: dict[str, Any]) -> bool:
        r = self.mem.rows.get(int(draft_id))
        if not r or r["eid"] != int(eid):
            return False
        for m in r.get("media") or []:
            if m.get("id") == media_id and m.get("sha256") == sha256 and str((m.get("local") or {}).get("at") or "") \
                    == str(expect_at):
                m.update(copy.deepcopy(patch))
                return True
        return False

    async def drafts_with_holder(self, eid: int, agent_id: str) -> list[dict[str, Any]]:
        return [{"draft_id": r["id"], "media": copy.deepcopy(r.get("media") or [])} for r in self.mem.rows.values()
                if r["eid"] == int(eid) and any(agent_id in ((m.get("local") or {}).get("holders") or [])
                                                 for m in r.get("media") or [] if isinstance(m, dict))]


class Ledger:
    """积分假钱包：points_state / deduct_points / accrue_points（不连库不连 Redis）。"""

    def __init__(self) -> None:
        self.ok = True
        self.deducted: list[tuple[int, int, str, str]] = []
        self.frac: dict[str, float] = {}
        self.state_calls = 0

    async def points_state(self, eid: int) -> dict[str, Any]:
        self.state_calls += 1
        return {"balance": 100 if self.ok else -1, "ok": self.ok, "in_grace": False, "grace_until": None}

    async def deduct_points(self, eid: int, pts: int, reason: str = "", note: str = "") -> bool:
        self.deducted.append((int(eid), int(pts), reason, note))
        return True

    async def accrue_points(self, key: str, pts_f: float) -> int:
        v = self.frac.get(key, 0.0) + float(pts_f)
        whole = int(v)
        self.frac[key] = v - whole
        return whole


@pytest.fixture
def env(mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """hosted（中央多租户栈）+ 假电脑表 / 假本地素材表 / 假钱包 / 可拨的时钟。识别合并结果一律空（不读库）。"""
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    for k in ("INSTANCE_ENTERPRISE_ID", "SOUL_REMOTE_URL", "LOCAL_RENDER", "FF_CONTENT_LOCAL_FIRST",
              "LOCAL_RENDER_MIN_ENGINE"):
        monkeypatch.delenv(k, raising=False)
    runtime_flags._CACHE.pop("FF_CONTENT_LOCAL_FIRST", None)
    agents = FakeAgents(mem)
    monkeypatch.setattr(local_render, "_backend", agents)
    monkeypatch.setattr(local_media, "_backend", FakeLocalMedia(mem))
    clock = [1_800_000_000.0]
    monkeypatch.setattr(local_render, "now_s", lambda: clock[0])

    async def _eff(eid: Any, draft: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(cj, "effective_media", _eff)
    led = Ledger()
    monkeypatch.setattr(points, "points_state", led.points_state)
    monkeypatch.setattr(points, "deduct_points", led.deduct_points)
    monkeypatch.setattr(points, "accrue_points", led.accrue_points)

    async def _nousage(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(compute_billing, "_record_usage", _nousage)

    async def _norefresh(force: bool = False) -> None:
        return None

    monkeypatch.setattr(compute_billing, "refresh", _norefresh)
    kicks: list[int] = []
    monkeypatch.setattr(cj, "kick", lambda: kicks.append(1))
    notes: list[tuple[str, str, Any]] = []      # 改用服务器出片前的确认通知（不连 Redis）
    note_tags: list[str] = []                   # 每条通知的去重标记（G7）

    async def _notify(text: str, from_agent: str = "team", eid: Any = None, *, dedup: str = "") -> bool:
        notes.append((text, from_agent, eid))
        note_tags.append(dedup)
        return True

    from poc_pharma.shared import secretary_outbox
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)
    monkeypatch.delenv("COMPUTE_BILLING", raising=False)
    monkeypatch.setattr(compute_billing, "_VENDOR_ON", {})
    return {"agents": agents, "clock": clock, "ledger": led, "kicks": kicks, "tmp": tmp_path, "notes": notes,
            "note_tags": note_tags}


async def new_agent(user: dict[str, Any], label: str = "笔记本", engine: dict[str, Any] | None = None,
                    **state: Any) -> dict[str, Any]:
    out = await local_render.register(user, int(user["enterprise_id"]),
                                      {"label": label, "platform": "win32-x64", "engine": engine or ENGINE})
    a = await local_render._backend.get_agent(out["agent_id"])
    if state:
        await local_render.beat(user, a, state)
    return {**out, "agent": await local_render._backend.get_agent(out["agent_id"])}


async def img_draft(user: dict[str, Any] = EMP, n: int = 2, **kw: Any) -> dict[str, Any]:
    """一条有 n 张服务器上的图片的视频草稿（文件真在草稿目录里·服务器能出片）。"""
    d = await cc._new(user, kind="video", body="", lang="en", channels=[], **kw)
    did, eid = int(d["id"]), int(d["eid"])
    ddir = cs.media_dir(eid, did)
    items = []
    for i in range(n):
        mid = f"m_{i + 10:012x}"
        (ddir / f"{mid}.png").write_bytes(PNG)
        items.append({"id": mid, "kind": "image", "name": f"{mid}.png", "label": f"p{i}.png",
                      "rel_path": cs.rel_path(eid, did, f"{mid}.png"), "sha256": f"{i:064x}", "size": len(PNG)})
    await cs.update(eid, did, {}, media=items)
    return await cs.get(eid, did)


def local_item(mid: str, sha: str, holders: list[str], *, dur: float = 4.0, labels: dict[str, str] | None = None
               ) -> dict[str, Any]:
    return {"id": mid, "kind": "video", "name": "", "rel_path": "", "sha256": sha, "size": 1000, "dur": dur,
            "label": "clip.mp4", "demuxer": "mov", "source": "desktop_local",
            "local": {"holders": list(holders), "labels": labels or {h: f"电脑{h[-2:]}" for h in holders},
                      "at": "2026-10-22T00:00:00+00:00"}}


async def claim_and_run(mem: cc.MemBackend) -> dict[str, Any]:
    d = await mem.claim_render(cj._claim_stamp())
    assert d is not None, "队列里没有可认领的成片"
    await cj._run_render(d)
    return await cs.get(int(d["eid"]), int(d["id"]))


def fake_server_render(monkeypatch: pytest.MonkeyPatch, seen: list[dict[str, Any]] | None = None,
                       duration: float = 6.0) -> None:
    """服务器出片替身（不跑 ffmpeg）：写一个假成片文件。"""
    def _fake(rspec: dict[str, Any], workdir: Path, progress: Any, stop: Any = None) -> dict[str, Any]:
        if seen is not None:
            seen.append(copy.deepcopy(rspec))
        p = Path(workdir) / "video.mp4"
        p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
        return {"mp4": str(p), "duration": duration}

    monkeypatch.setattr(cj, "_call_render_all", _fake)


def rnd(d: dict[str, Any]) -> dict[str, Any]:
    return dict((d.get("video") or {}).get("render") or {})


# ══ ① 派单选人规则 ═══════════════════════════════════════════════════════
async def test_hosted_有在线电脑_派给员工自己的电脑_服务器不做(env: dict[str, Any], mem: cc.MemBackend,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    fake_server_render(monkeypatch, seen)
    a = await new_agent(EMP, "小陈的笔记本")
    d = await img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await claim_and_run(mem)
    r = rnd(row)
    assert r["state"] == "running" and r["where"] == "desktop" and r["agent"] == a["agent_id"]
    assert r["agent_label"] == "小陈的笔记本" and r["job"].startswith("rj_") and r["attempt"] == 1
    assert seen == [], "派给电脑 = 服务器一帧都不出"
    assert env["ledger"].deducted == [], "电脑出片不扣积分"


async def test_原片在哪台优先_其次草稿主人_其次硬件_插电_最近在用(env: dict[str, Any]) -> None:
    mgr_pc = await new_agent(MGR, "经理台式机")
    emp_cpu = await new_agent(EMP, "小陈旧本", engine=CPU_ENGINE)
    emp_gpu = await new_agent(EMP, "小陈新本")
    d = await img_draft(EMP)
    d = await cs.update(7, d["id"], {}, video={"spec": {"res": "720p", "end_card": None}})
    rspec, _s, _p = await local_render.build_job(d)
    order = [a["agent_id"] for a in await local_render.candidates(d, rspec)]
    assert order == [emp_gpu["agent_id"], emp_cpu["agent_id"], mgr_pc["agent_id"]], "主人的电脑先·有硬件编码的先"
    # 插着电的优先于用电池的
    await local_render.beat(EMP, emp_gpu["agent"], {"on_battery": True})
    order = [a["agent_id"] for a in await local_render.candidates(d, rspec)]
    assert order[0] == emp_gpu["agent_id"], "硬件编码比插电优先（同一主人）"
    emp_gpu2 = await new_agent(EMP, "小陈第三台")
    order = [a["agent_id"] for a in await local_render.candidates(d, rspec)]
    assert order[0] == emp_gpu2["agent_id"] and order[1] == emp_gpu["agent_id"], "同样有硬件：插着电的先"
    # 最近有人在用的优先
    await local_render.beat(EMP, emp_gpu["agent"], {"on_battery": False, "active_at": 1_800_000_500.0})
    order = [a["agent_id"] for a in await local_render.candidates(d, rspec)]
    assert order[0] == emp_gpu["agent_id"], "都插着电：最近有人在用的先"
    # 原片在哪台：本地优先素材只在经理那台 → 只有它合格
    item = local_item("m_0000000000aa", "a" * 64, [mgr_pc["agent_id"]])
    await cs.update(7, d["id"], {}, media=[*d["media"], item])
    d2 = await cs.update(7, d["id"], {}, video={"spec": {"res": "720p", "end_card": None,
                                                        "shots": [{"media_id": "m_0000000000aa"}]}})
    order = [a["agent_id"] for a in await local_render.candidates(d2, rspec)]
    assert order == [mgr_pc["agent_id"]], "原片只在经理电脑上 → 只能派给它"


async def test_不合格的不派_离线_暂停_能力不够_看不到草稿_活太多(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_render, "MAX_AGENTS_PER_USER", 10)
    d = await img_draft(EMP)
    d = await cs.update(7, d["id"], {}, video={"spec": {"res": "2160p", "codec": "hevc", "bit_depth": 10, "hdr": "hlg",
                                                       "end_card": None}})
    rspec, _s, _p = await local_render.build_job(d)
    other_emp = await new_agent(EMP2, "小周的电脑")                          # 看不到小陈的草稿
    weak = await new_agent(EMP, "旧电脑", engine={**ENGINE, "max_short": 1080})  # 出不了 4K
    sdr_only = await new_agent(EMP, "无 HDR", engine={**ENGINE, "hdr": False})
    paused = await new_agent(EMP, "暂停的", paused=True)
    old_ver = await new_agent(EMP, "旧组件", engine={**ENGINE, "version": 0})
    gone = await new_agent(EMP, "离线的")
    env["agents"].rows[gone["agent_id"]]["seen_at"] = env["clock"][0] - local_render.ONLINE_S - 1
    good = await new_agent(EMP, "能出的")
    cands = [a["agent_id"] for a in await local_render.candidates(d, rspec)]
    assert cands == [good["agent_id"]], cands
    for a in (other_emp, weak, sdr_only, paused, old_ver, gone):
        assert a["agent_id"] not in cands
    # 手上已挂满 AGENT_QUEUE 条 → 不再派
    active = [{"id": 900 + i, "eid": 7, "created_by": "emp@x",
               "render": {"where": "desktop", "agent": good["agent_id"]}} for i in range(local_render.AGENT_QUEUE)]
    assert await local_render.candidates(d, rspec, active=active) == []


async def test_选人结果可复现_编号定序(env: dict[str, Any]) -> None:
    a1 = await new_agent(EMP, "甲")
    a2 = await new_agent(EMP, "乙")
    env["agents"].rows[a1["agent_id"]]["seen_at"] = env["agents"].rows[a2["agent_id"]]["seen_at"] = env["clock"][0]
    d = await img_draft(EMP)
    rspec, _s, _p = await local_render.build_job(d)
    first = [a["agent_id"] for a in await local_render.candidates(d, rspec)]
    assert first == sorted([a1["agent_id"], a2["agent_id"]])
    assert first == [a["agent_id"] for a in await local_render.candidates(d, rspec)]


# ══ ② 派单开关：hosted 应用端优先 / private 只在必须时派 / off ═══════════
async def test_private默认_没有本地优先原片_服务器照旧出片(env: dict[str, Any], mem: cc.MemBackend,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "0")
    seen: list[dict[str, Any]] = []
    fake_server_render(monkeypatch, seen)
    await new_agent(EMP)
    d = await img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await claim_and_run(mem)
    assert rnd(row)["state"] == "done" and len(seen) == 1 and "where" not in rnd(row), "私有化默认零变化"
    assert env["ledger"].deducted == [] and env["ledger"].state_calls == 0, "私有化不扣分、连积分都不查"


async def test_off_从不派(env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_RENDER", "off")
    seen: list[dict[str, Any]] = []
    fake_server_render(monkeypatch, seen)
    await new_agent(EMP)
    d = await img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await claim_and_run(mem)
    assert rnd(row)["state"] == "done" and len(seen) == 1


async def test_派单开关取值(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    for mt, raw, want in (("1", "", "desktop_first"), ("0", "", "need_only"), ("1", "need_only", "need_only"),
                          ("0", "desktop_first", "desktop_first"), ("1", "off", "off"), ("0", "乱写", "need_only")):
        monkeypatch.setenv("FF_MULTI_TENANT", mt)
        monkeypatch.setenv("LOCAL_RENDER", raw)
        assert hosting.dispatch_mode() == want, (mt, raw)


async def test_没有合格电脑_服务器能做就服务器做_hosted扣分(env: dict[str, Any], mem: cc.MemBackend,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    fake_server_render(monkeypatch, seen, duration=60.0)
    d = await img_draft(EMP)
    await cj.queue_render(7, d["id"], {"res": "1080p", "end_card": None})
    row = await claim_and_run(mem)
    assert rnd(row)["state"] == "done" and len(seen) == 1
    assert len(env["ledger"].deducted) == 1 and env["ledger"].deducted[0][2:] == ("compute_render", "视频出片")


async def test_原片只在员工电脑_没有合格电脑_终版等电脑上线(env: dict[str, Any], mem: cc.MemBackend,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    fake_server_render(monkeypatch, seen)
    d = await cc._new(EMP, kind="video", body="", lang="en", channels=[])
    item = local_item("m_0000000000aa", "a" * 64, ["ra_00000000000000000001"], labels={"ra_00000000000000000001": "小陈的笔记本"})
    await cs.update(7, d["id"], {}, media=[item])
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await claim_and_run(mem)
    r = rnd(row)
    assert r["state"] == "running" and r["where"] == "wait" and r["wait_reason"] == "no_agent"
    assert r["holder_label"] == "小陈的笔记本" and seen == []
    assert local_render.MSG["wait_no_agent"].replace("{x}", r["holder_label"]).startswith("原片在 小陈的笔记本 的电脑上")


async def test_原片只在员工电脑_派单关了_服务器说人话不拿代理出终版(env: dict[str, Any], mem: cc.MemBackend,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_RENDER", "off")
    seen: list[dict[str, Any]] = []
    fake_server_render(monkeypatch, seen)
    d = await cc._new(EMP, kind="video", body="", lang="en", channels=[])
    item = local_item("m_0000000000aa", "a" * 64, ["ra_00000000000000000001"])
    await cs.update(7, d["id"], {}, media=[item])
    # 代理已经在服务器上了，终版也绝不拿它出
    (cs.media_dir(7, d["id"]) / f"proxy_{'a' * 16}.mp4").write_bytes(b"proxy")
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await claim_and_run(mem)
    assert rnd(row)["state"] == "failed" and rnd(row)["error"] == cj.LOCAL_ONLY == local_media.MSG["local_only"]
    assert seen == []


# ══ ③ 领单 / 心跳 / 断开 = 等待后改派 ═════════════════════════════════════
async def _dispatched(env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch,
                      user: dict[str, Any] = EMP) -> tuple[dict[str, Any], dict[str, Any]]:
    fake_server_render(monkeypatch)
    a = await new_agent(user, "小陈的笔记本")
    d = await img_draft(user)
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await claim_and_run(mem)
    assert rnd(row)["where"] == "desktop"
    return a, row


async def test_心跳回包带派给我的任务_领单_续租约(env: dict[str, Any], mem: cc.MemBackend,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _dispatched(env, mem, monkeypatch)
    r = rnd(row)
    hb = await local_render.beat(EMP, a["agent"], {})
    assert hb["jobs"] == [{"draft": row["id"], "job": r["job"], "mode": "final", "accepted": False}]
    await local_render.accept(a["agent"], row["id"], r["job"])
    r = rnd(await cs.get(7, row["id"]))
    assert r["accepted_at"] == int(env["clock"][0]) and r["lease_until"] == int(env["clock"][0] + local_render.LEASE_S)
    env["clock"][0] += 30
    out = await local_render.job_beat(a["agent"], row["id"], r["job"], 0.5)
    assert out["ok"] and not out["cancel"]
    r = rnd(await cs.get(7, row["id"]))
    assert r["progress"] == 50 and r["lease_until"] == int(env["clock"][0] + local_render.LEASE_S)
    payload = await local_render.job_payload(a["agent"], row["id"], r["job"])
    assert payload["outputs"] == ["enc_e0.mp4"] and payload["mode"] == "final"


async def test_领单超时_换下一台_不算断开(env: dict[str, Any], mem: cc.MemBackend,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _dispatched(env, mem, monkeypatch)
    b = await new_agent(EMP, "第二台")
    env["agents"].rows[b["agent_id"]]["seen_at"] = env["clock"][0] + local_render.ACCEPT_S   # 第二台一直在线
    env["clock"][0] += local_render.ACCEPT_S + 1
    env["agents"].rows[a["agent_id"]]["seen_at"] = env["clock"][0]
    assert await local_render.reap_once() == 1
    r = rnd(await cs.get(7, row["id"]))
    assert r["where"] == "desktop" and r["agent"] == b["agent_id"] and r["attempt"] == 2
    assert r["skip"] == [a["agent_id"]], "领单超时的那台记进 skip：这条任务不再派回给它"


async def test_断开_先等同一台_回来接着派_旧任务号作废(env: dict[str, Any], mem: cc.MemBackend,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _dispatched(env, mem, monkeypatch)
    old = rnd(row)["job"]
    await local_render.accept(a["agent"], row["id"], old)
    env["clock"][0] += local_render.LEASE_S + 1              # 合盖睡了：租约过期
    await local_render.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["where"] == "wait" and r["wait_reason"] == "offline" and r["prev_agent"] == a["agent_id"]
    assert r["wait_until"] == int(env["clock"][0] + local_render.REASSIGN_S)
    assert (await cs.get(7, row["id"]))["video"]["render"]["state"] == "running", "等待中仍是成片中（界面照旧显示）"
    env["clock"][0] += 120                                  # 两分钟后同一台回来了
    await local_render.beat(EMP, a["agent"], {})
    await local_render.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["where"] == "desktop" and r["agent"] == a["agent_id"] and r["job"] != old and r["attempt"] == 2
    with pytest.raises(local_render.LocalRenderError) as ei:   # 旧任务号交卷 / 心跳一律拒（不会两份成片打架）
        await local_render.job_beat(a["agent"], row["id"], old, 0.9)
    assert ei.value.status == 409 and str(ei.value) == local_render.MSG["job_gone"]


async def test_断开_等够了还不回来_先问员工_确认后才改派服务器_hosted扣分(env: dict[str, Any], mem: cc.MemBackend,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _dispatched(env, mem, monkeypatch)
    await local_render.accept(a["agent"], row["id"], rnd(row)["job"])
    env["clock"][0] += local_render.LEASE_S + 1
    await local_render.reap_once()
    env["clock"][0] += local_render.REASSIGN_S + 1
    kicks0 = len(env["kicks"])
    await local_render.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    # 要扣积分的服务器出片先问员工——停在「等确认」，没确认绝不交服务器
    assert r["state"] == "running" and r["where"] == "wait" and r["wait_reason"] == "confirm"
    assert len(env["kicks"]) == kicks0, "没确认：没叫成片循环"
    assert r["confirm_why"] == "offline" and r["est_points"] >= 1 and len(env["notes"]) == 1
    out = await local_render.confirm_server(7, row["id"], "server", by="小陈")
    assert out == {"ok": True, "next": "server"}
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "queued" and r["target"] == "server" and env["kicks"], "确认后整段改由服务器重出"
    seen: list[dict[str, Any]] = []
    fake_server_render(monkeypatch, seen)
    row2 = await claim_and_run(mem)
    assert rnd(row2)["state"] == "done" and len(seen) == 1, "target=server：派单钩子不再派给电脑"
    assert [x[2] for x in env["ledger"].deducted] == ["compute_render"]


async def test_断开_原片只在那台电脑_继续等_最长等待到点标失败(env: dict[str, Any], mem: cc.MemBackend,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    fake_server_render(monkeypatch)
    a = await new_agent(EMP, "小陈的笔记本")
    d = await cc._new(EMP, kind="video", body="", lang="en", channels=[])
    await cs.update(7, d["id"], {}, media=[local_item("m_0000000000aa", "a" * 64, [a["agent_id"]],
                                                       labels={a["agent_id"]: "小陈的笔记本"})])
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await claim_and_run(mem)
    await local_render.accept(a["agent"], row["id"], rnd(row)["job"])
    env["clock"][0] += local_render.LEASE_S + 1
    await local_render.reap_once()
    env["clock"][0] += local_render.REASSIGN_S + 1
    await local_render.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["where"] == "wait" and r["wait_reason"] == "no_agent", "服务器没有原片：不能改服务器重做，只能等"
    env["clock"][0] += local_render.WAIT_MAX_S + 1
    await local_render.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "failed" and r["error"] == local_render.MSG["wait_timeout"]


async def test_断开后在等_原片那台电脑回来了_派回给它(env: dict[str, Any], mem: cc.MemBackend,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    fake_server_render(monkeypatch)
    a = await new_agent(EMP, "小陈的笔记本")
    d = await cc._new(EMP, kind="video", body="", lang="en", channels=[])
    await cs.update(7, d["id"], {}, media=[local_item("m_0000000000aa", "a" * 64, [a["agent_id"]])])
    await cj.queue_render(7, d["id"], {"res": "720p", "end_card": None})
    row = await claim_and_run(mem)
    await local_render.accept(a["agent"], row["id"], rnd(row)["job"])
    env["clock"][0] += local_render.LEASE_S + 1
    await local_render.reap_once()
    env["clock"][0] += local_render.REASSIGN_S + 1
    await local_render.reap_once()
    assert rnd(await cs.get(7, row["id"]))["wait_reason"] == "no_agent"
    env["clock"][0] += 3600                                   # 一小时后开机
    await local_render.beat(EMP, a["agent"], {})
    await local_render.reap_once()
    r = rnd(await cs.get(7, row["id"]))
    assert r["where"] == "desktop" and r["agent"] == a["agent_id"] and r["attempt"] == 2, "断开 ≠ 拒单：回来还能派给它"


async def test_组件一直崩_派满次数就不再派给电脑(env: dict[str, Any], mem: cc.MemBackend,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_render, "MAX_ATTEMPTS", 3)
    a, row = await _dispatched(env, mem, monkeypatch)
    for _ in range(5):
        r = rnd(await cs.get(7, row["id"]))
        if r.get("where") != "desktop":
            break
        await local_render.accept(a["agent"], row["id"], r["job"])       # 领了就崩：再没有心跳
        env["clock"][0] += local_render.LEASE_S + 1
        await local_render.reap_once()                                    # → 等它回来
        await local_render.beat(EMP, a["agent"], {})                      # 应用端自己重启又上线了
        await local_render.reap_once()                                    # → 派回给它（直到次数用完）
    r = rnd(await cs.get(7, row["id"]))
    # 派满次数：不再派给电脑；hosted 交服务器前先问员工
    assert r["state"] == "running" and r["wait_reason"] == "confirm" and r["attempt"] == 3, r
    await local_render.confirm_server(7, row["id"], "server")
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "queued" and r["target"] == "server" and r["attempt"] == 3, r


async def test_草稿视图不露派单内部键(env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _dispatched(env, mem, monkeypatch)
    v = content_api.view(await cs.get(7, row["id"]), EMP)
    r = v["video"]["render"]
    assert r["where"] == "desktop" and r["agent_label"] == "小陈的笔记本" and r["state"] == "running"
    for k in ("agent", "job", "key", "spec", "pdig", "skip", "target"):
        assert k not in r, k
    assert a["agent_id"] not in str(v)
    assert local_render.public_render({"state": "done", "run": "x"}) == {"state": "done", "run": "x"}


async def test_拒单_马上换人或交服务器(env: dict[str, Any], mem: cc.MemBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _dispatched(env, mem, monkeypatch)
    out = await local_render.decline(a["agent"], row["id"], rnd(row)["job"], "busy")
    assert out["next"] == "confirm", "hosted：交服务器（要扣积分）之前先问员工"
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "running" and r["wait_reason"] == "confirm" and r["confirm_why"] == "other"
    assert r["skip"] == [a["agent_id"]]
    await local_render.confirm_server(7, row["id"], "server")
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "queued" and r["target"] == "server" and r["skip"] == [a["agent_id"]]


async def test_拒单_私有化不扣分_照旧直接交服务器(env: dict[str, Any], mem: cc.MemBackend,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_RENDER", "desktop_first")      # 私有化默认只在必须时派：这里强制应用端优先才有单可拒
    a, row = await _dispatched(env, mem, monkeypatch)
    monkeypatch.setenv("FF_MULTI_TENANT", "0")
    out = await local_render.decline(a["agent"], row["id"], rnd(row)["job"], "busy")
    assert out["next"] == "server" and env["notes"] == []
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "queued" and r["target"] == "server" and r["skip"] == [a["agent_id"]]


async def test_内容改了_心跳叫停_终版按服务器同一句失败(env: dict[str, Any], mem: cc.MemBackend,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _dispatched(env, mem, monkeypatch)
    job = rnd(row)["job"]
    await local_render.accept(a["agent"], row["id"], job)
    cur = await cs.get(7, row["id"])
    spec = {**cur["video"]["spec"], "captions": [{"start": 0, "end": 1, "text": "改了字幕"}]}
    await mem.update(7, row["id"], {"video": {"spec": spec}}, merge_video=True)   # 出片期间有人改了规格
    out = await local_render.job_beat(a["agent"], row["id"], job, 0.4)
    assert out["cancel"] is True
    r = rnd(await cs.get(7, row["id"]))
    assert r["state"] == "failed" and r["error"] == local_render.MSG["job_changed"] == "成片期间内容有改动，请重新成片"


# ══ ④ 白名单载荷 ═══════════════════════════════════════════════════════════
async def test_载荷只有白名单规格_没有服务器路径(env: dict[str, Any], mem: cc.MemBackend,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    a, row = await _dispatched(env, mem, monkeypatch)
    p = await local_render.job_payload(a["agent"], row["id"], rnd(row)["job"])
    import json as _json
    raw = _json.dumps(p, ensure_ascii=False)
    root = str(cs.content_root())
    assert root not in raw and "/var/" not in raw and str(env["tmp"]) not in raw
    for sh in p["spec"]["shots"]:
        assert sh["path"].startswith("media:m_") and set(sh) <= set(local_render._SHOT_KEYS)
    assert set(p["spec"]) <= {*local_render._TOP_KEYS, "also"}
    assert all(m["url"] is None or m["url"].startswith(f"/api/local-render/drafts/{row['id']}/jobs/") for m in p["media"])


def test_portable_spec_拒绝路径与不认识的键(env: dict[str, Any]) -> None:
    ok = {"aspect": "9:16", "fps": 30, "shots": [{"path": "media:m_00000000000a", "kind": "image", "dur": 2.0,
                                                  "evil": "rm -rf /"}], "music": "soft_keys", "evil_top": 1,
          "encodes": [{"name": "e0", "codec": "h264", "bit_depth": 8, "hdr": "sdr", "cmd": "x"}],
          "captions": [{"start": 0, "end": 1, "text": "/ 新品 / 到店"}]}
    p = local_render.portable_spec(ok)
    assert "evil_top" not in p and "evil" not in p["shots"][0] and "cmd" not in p["encodes"][0]
    assert p["captions"][0]["text"] == "/ 新品 / 到店", "字幕里的斜杠不是路径（不误杀）"
    root = str(cs.content_root())
    for bad in ({**ok, "shots": [{"path": "/var/spool/qk/content/7/1/m.png", "kind": "image", "dur": 2}]},
                {**ok, "music": "/etc/passwd"}, {**ok, "shots": [{"path": "file:/etc/passwd", "kind": "image"}]},
                {**ok, "captions": [{"start": 0, "end": 1, "text": f"{root}/7/1/m_x.png"}]}):
        with pytest.raises(local_render.PayloadError):
            local_render.portable_spec(bad)
    p2 = local_render.portable_spec({**ok, "shots": [{"path": "media:m_00000000000a", "kind": "video", "lut": "/x.cube"}]})
    assert p2["shots"][0]["lut"] == "file:lut"


def test_引擎能力只认白名单() -> None:
    e = local_render.norm_engine({"version": "3", "encoders": ["libx264", "evil", "hevc_videotoolbox"], "hw": "gpu?",
                                  "max_short": 99999, "codecs": {"h264": [8, 12, True], "av1": [8]}, "hdr": 1})
    assert e == {"version": 3, "encoders": ["hevc_videotoolbox", "libx264"], "hw": "cpu", "max_short": 4320,
                 "codecs": {"h264": [8]}, "hdr": True}


# ══ ⑤ 多租户隔离 + 端点鉴权 ═════════════════════════════════════════════════
async def test_别家企业的电脑不派_别家任务一律当不存在(env: dict[str, Any], mem: cc.MemBackend,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    other = await new_agent(OTHER, "别家老板的电脑")
    a, row = await _dispatched(env, mem, monkeypatch)
    assert rnd(row)["agent"] == a["agent_id"] != other["agent_id"]
    hb = await local_render.beat(OTHER, other["agent"], {})
    assert hb["jobs"] == [], "别家心跳看不到这家的任务"
    for fn in (local_render.job_payload, local_render.accept):
        with pytest.raises(local_render.LocalRenderError):
            await fn(other["agent"], row["id"], rnd(row)["job"])
    with pytest.raises(local_render.LocalRenderError) as ei:
        await local_render.auth_agent(OTHER, 8, a["agent_id"], a["key"])
    assert ei.value.status == 404


@pytest.fixture
def client(env: dict[str, Any]) -> tuple[TestClient, dict[str, Any]]:
    who: dict[str, Any] = {"u": EMP}

    async def _user() -> dict[str, Any]:
        return who["u"]

    app = FastAPI()
    app.include_router(local_render_api.router)
    app.include_router(content_api.router)
    app.dependency_overrides[dashboard_api.current_user] = _user
    return TestClient(app), who


def test_端点_登记_心跳_密钥不对一律拒(client: tuple[TestClient, dict[str, Any]]) -> None:
    c, who = client
    r = c.post("/api/local-render/agents", json={"label": "小陈的笔记本", "platform": "win32-arm64", "engine": ENGINE})
    assert r.status_code == 200, r.text
    aid, key = r.json()["agent_id"], r.json()["key"]
    assert aid.startswith("ra_") and len(key) > 30
    r2 = c.post("/api/local-render/agents", json={"agent_id": aid, "key": key, "label": "改名", "engine": ENGINE})
    assert r2.json() == {"agent_id": aid, "key": None}, "同一台再登记 = 更新、不换密钥"
    assert c.post(f"/api/local-render/agents/{aid}/beat", json={}, headers={"X-Agent-Key": key}).status_code == 200
    assert c.post(f"/api/local-render/agents/{aid}/beat", json={}, headers={"X-Agent-Key": "x"}).status_code == 403
    who["u"] = EMP2                                  # 别人的会话拿着这台电脑的密钥也不行
    assert c.post(f"/api/local-render/agents/{aid}/beat", json={}, headers={"X-Agent-Key": key}).status_code == 404
    who["u"] = OTHER
    assert c.post(f"/api/local-render/agents/{aid}/beat", json={}, headers={"X-Agent-Key": key}).status_code == 404
    who["u"] = EMP
    items = c.get("/api/local-render/agents").json()["items"]
    assert [i["label"] for i in items] == ["改名"] and "key_hash" not in items[0] and items[0]["online"] is True
    assert c.delete(f"/api/local-render/agents/{aid}").status_code == 200
    assert c.post(f"/api/local-render/agents/{aid}/beat", json={}, headers={"X-Agent-Key": key}).status_code == 404


def test_端点_每人最多5台(client: tuple[TestClient, dict[str, Any]]) -> None:
    c, _who = client
    for _ in range(local_render.MAX_AGENTS_PER_USER):
        assert c.post("/api/local-render/agents", json={"label": "x", "engine": ENGINE}).status_code == 200
    r = c.post("/api/local-render/agents", json={"label": "x", "engine": ENGINE})
    assert r.status_code == 409 and r.json()["detail"] == local_render.MSG["too_many_agents"]


async def test_端点_任务_只有派给的那台电脑能领_能下载这条任务用到的服务器素材(
        client: tuple[TestClient, dict[str, Any]], env: dict[str, Any], mem: cc.MemBackend,
        monkeypatch: pytest.MonkeyPatch) -> None:
    c, who = client
    a, row = await _dispatched(env, mem, monkeypatch)
    b = await new_agent(EMP, "另一台")
    job = rnd(row)["job"]
    base = f"/api/local-render/drafts/{row['id']}/jobs/{job}"
    hd = {"X-Agent-Id": a["agent_id"], "X-Agent-Key": a["key"]}
    assert c.get(base, headers={"X-Agent-Id": b["agent_id"], "X-Agent-Key": b["key"]}).status_code == 409
    p = c.get(base, headers=hd)
    assert p.status_code == 200 and p.json()["job"] == job
    mid = p.json()["media"][0]["ref"].split(":", 1)[1]
    got = c.get(f"{base}/media/{mid}", headers=hd)
    assert got.status_code == 200 and got.content == PNG
    assert c.get(f"{base}/media/m_ffffffffffff", headers=hd).status_code == 404
    assert c.post(f"{base}/accept", headers=hd).status_code == 200
    assert c.post(f"{base}/out/..%2F..%2Fetc.mp4", json={"size": 10, "sha256": "0" * 64},
                  headers=hd).status_code in (400, 404, 405)
    assert c.post(f"{base}/out/evil.sh", json={"size": 10, "sha256": "0" * 64}, headers=hd).status_code == 400
    assert c.post(f"{base}/out/enc_e9.mp4", json={"size": 10, "sha256": "0" * 64}, headers=hd).status_code == 400


def test_重启不把应用端正在出的成片标失败_SQL锁() -> None:
    src = inspect.getsource(cs._PgBackend.fail_stale_renders)
    assert "NOT IN ('desktop', 'wait')" in src
    assert "video->'render'->>'where' IN ('desktop', 'wait')" in local_render._ACTIVE_SQL
    assert "eid = $1" in local_render._ACTIVE_SQL


def test_迁移三保险_同DDL() -> None:
    back = Path(__file__).resolve().parents[2]
    mig = (back / "db/migrations/0021_render_agents.sql").read_text(encoding="utf-8")
    base = (back / "db/schema.sql").read_text(encoding="utf-8")
    for line in ("CREATE TABLE IF NOT EXISTS render_agents (", "agent_id        TEXT PRIMARY KEY",
                 "key_hash        TEXT NOT NULL", "seen_at         DOUBLE PRECISION NOT NULL DEFAULT 0",
                 "CREATE INDEX IF NOT EXISTS idx_render_agents_eid_seen ON render_agents(eid, seen_at DESC);"):
        assert line in mig and line in base and line in local_render._DDL, line
    migs = sorted(p.name for p in (back / "db/migrations").glob("*.sql"))
    assert migs[migs.index("0021_render_agents.sql") - 1] == "0020_media_sift.sql"


def test_密钥只存哈希() -> None:
    src = inspect.getsource(local_render.register)
    assert "_hash_key(key)" in src and '"key_hash"' in src
    assert "hmac.compare_digest" in inspect.getsource(local_render.auth_agent)


def test_比画面只取每个镜头正中间_避开转场() -> None:
    rs = {"shots": [{"dur": 2.0}, {"dur": 1.0}, {"dur": 4.0}]}
    ts = local_render.sample_times(rs)
    cuts = [0.0, 2.0, 3.0, 7.0]
    assert 1.0 in ts and 2.5 in ts and 5.0 in ts and len(ts) >= 3
    assert all(min(abs(t - c) for c in cuts) >= 0.3 for t in ts), ts
