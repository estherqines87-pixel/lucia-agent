# ruff: noqa: N802
"""运维自愈（巡检修复 Agent 第 1 层）行为锁。

覆盖：内部端点鉴权（令牌/转发头/来源）、动作白名单、限频、各动作幂等、
音视频与资料精读「被打断 → 文件保留 → 只重排一次」、简历补打（积分用完不补·首份仍失败即停）、
锁只补过期不删、定时任务每串失败只重试一次、模型下载唤醒判据、哨兵脚本接线。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from poc_pharma.shared import selfheal
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def fr(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    r = FakeRedis()

    async def _g() -> FakeRedis:
        return r
    monkeypatch.setattr(selfheal, "_get_redis", _g)
    monkeypatch.setattr("poc_pharma.shared.error_signatures._get_redis", _g)
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _g)
    selfheal._SCHED_CLEAN.clear()
    return r


class _H(dict):
    def get(self, k: str, d: Any = None) -> Any:  # type: ignore[override]
        return super().get(k.lower(), d)


# ── 鉴权 ──
async def test_鉴权_无令牌错令牌转发头公网来源一律拒(fr: FakeRedis) -> None:
    tok = await selfheal.ensure_token(fr)
    assert tok and len(tok) > 20
    assert await selfheal.ensure_token(fr) == tok, "令牌被重复生成（SET NX 失效）"
    ok_h = _H({"x-selfheal-token": tok})
    assert await selfheal.check_internal(ok_h, "172.18.0.1", fr) is True
    assert await selfheal.check_internal(ok_h, "127.0.0.1", fr) is True
    assert await selfheal.check_internal(_H({}), "127.0.0.1", fr) is False
    assert await selfheal.check_internal(_H({"x-selfheal-token": "x" + tok}), "127.0.0.1", fr) is False
    for fwd in ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "x-real-ip", "forwarded"):
        h = _H({"x-selfheal-token": tok, fwd: "1.2.3.4"})
        assert await selfheal.check_internal(h, "127.0.0.1", fr) is False, f"带 {fwd} 竟放行"
    assert await selfheal.check_internal(ok_h, "8.8.8.8", fr) is False
    assert await selfheal.check_internal(ok_h, "testclient", fr) is False


async def test_鉴权_令牌丢了照拒并补一个(fr: FakeRedis) -> None:
    assert await selfheal.check_internal(_H({"x-selfheal-token": "abc"}), "127.0.0.1", fr) is False
    assert await fr.get(selfheal.TOKEN_KEY), "Redis 被清后没补令牌 → 哨兵永远调不通"


async def test_鉴权_端点403与未知动作400(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as api
    req = SimpleNamespace(headers=_H({}), client=SimpleNamespace(host="127.0.0.1"))
    with pytest.raises(HTTPException) as ei:
        await api.internal_selfheal(req, api.SelfhealBody())
    assert ei.value.status_code == 403
    tok = await selfheal.ensure_token(fr)
    req2 = SimpleNamespace(headers=_H({"x-selfheal-token": tok}), client=SimpleNamespace(host="127.0.0.1"))
    with pytest.raises(HTTPException) as ei2:
        await api.internal_selfheal(req2, api.SelfhealBody(actions=["rm_rf"]))
    assert ei2.value.status_code == 400
    route = [r for r in api.router.routes if getattr(r, "path", "") == "/api/internal/selfheal"]
    assert route and route[0].include_in_schema is False


async def test_白名单_未知动作被拒且列表固定(fr: FakeRedis) -> None:
    assert selfheal.ACTIONS == ("kb_media", "kb_vision", "resume", "locks", "sched", "model_fetch")
    with pytest.raises(ValueError):
        await selfheal.run(["locks", "drop_table"], r=fr)


# ── 锁：只补过期不删 + 限频 + 幂等 ──
async def test_锁_只补过期时间不删_第二次无动作(fr: FakeRedis) -> None:
    await fr.set("research:lock:internal", "1")              # 丢了 TTL
    await fr.set("memdigest:lock:5", "1", ex=100)            # 正常
    await fr.set("kb:media:pending", "x")                    # 不是锁
    out = await selfheal.run(["locks"], force=True, r=fr)
    assert out["did_any"] is True
    assert 590 <= await fr.ttl("research:lock:internal") <= 600
    assert 0 < await fr.ttl("memdigest:lock:5") <= 100
    assert await fr.get("research:lock:internal") == "1", "锁被删了（只许补过期）"
    assert await fr.ttl("kb:media:pending") == -1, "非锁键被动了"
    again = await selfheal.run(["locks"], force=True, r=fr)
    assert again["did_any"] is False
    log = await selfheal.recent_log(r=fr)
    assert log and log[0]["kind"] == "lock_fix"
    hour = time.strftime("%Y%m%d%H", time.gmtime())
    assert (await fr.hgetall(f"selfheal:cnt:{hour}")).get("lock_fix") == "1"


async def test_限频_同一动作窗口内第二次跳过(fr: FakeRedis) -> None:
    a = await selfheal.run(["locks"], r=fr)
    b = await selfheal.run(["locks"], r=fr)
    assert a["results"][0].get("skipped") != "限频"
    assert b["results"][0]["skipped"] == "限频"


# ── 音视频转写：被打断保留文件 → 重排一次 ──
@pytest.fixture
def spill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from poc_pharma.shared import kb_media
    monkeypatch.setattr(kb_media, "_spill_dir", lambda: str(tmp_path))
    return tmp_path


async def test_音视频_取消时保留暂存文件并打dead(fr: FakeRedis, spill: Path,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_media
    f = spill / "kbm_up_会议.mp4"
    f.write_bytes(b"VIDEO")
    started = asyncio.Event()

    async def _block(*a: Any, **k: Any) -> Any:
        started.set()
        await asyncio.sleep(3600)
    monkeypatch.setattr(kb_media, "media_to_text_path", _block)
    t = asyncio.ensure_future(kb_media.transcribe_and_ingest("internal", "会议.mp4", path=str(f)))
    await asyncio.wait_for(started.wait(), timeout=5)
    t.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await t
    assert f.exists(), "被取消时删了暂存文件 → 下一代进程没法重排，只能让老板重传"
    meta = json.loads((await fr.hgetall(kb_media._PENDING_KEY))["internal|会议.mp4"])
    assert meta["dead"] is True and meta["path"] == str(f)


async def test_音视频_换代孤儿重排一次_再被打断走诚实失败(fr: FakeRedis, spill: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_media
    f = spill / "kbm_up_培训.mp4"
    f.write_bytes(b"VIDEO")
    calls: list[dict[str, Any]] = []

    async def _fake(scope: str, name: str, raw: Any = None, **kw: Any) -> dict[str, Any]:
        calls.append({"scope": scope, "name": name, **kw})
        return {"ok": True}
    monkeypatch.setattr(kb_media, "transcribe_and_ingest", _fake)
    receipts: list[tuple[str, bool]] = []

    async def _rr(scope: str, name: str, ok: bool, note: str, chunks: int = 0) -> None:
        receipts.append((name, ok))
    monkeypatch.setattr(kb_media, "record_result", _rr)
    await fr.hset(kb_media._PENDING_KEY, "internal|培训.mp4",
                  json.dumps({"boot": "old-boot", "ts": 1, "path": str(f), "by": "ou_x",
                              "spec": {"fr": {"eid": 3, "conf": False}}}))
    assert await kb_media.sweep_orphans() == 1
    await asyncio.sleep(0)
    assert calls and calls[0]["retries"] == 1 and calls[0]["path"] == str(f)
    assert calls[0]["uploaded_by"] == "ou_x" and calls[0]["frame_reader"] is not None
    assert receipts == [], "能重排的被判了失败"
    assert f.exists()
    # 同一份并发清点：认领键挡住第二次（同一份只重排一次）
    assert await kb_media._requeue_orphan(fr, "internal|培训.mp4", "internal", "培训.mp4",
                                          {"boot": "old-boot", "path": str(f)}) is False
    # 重排后又被打断（retries=1）→ 不再重排，诚实失败
    await fr.hset(kb_media._PENDING_KEY, "internal|培训.mp4",
                  json.dumps({"boot": "old-boot-2", "ts": 1, "path": str(f), "retries": 1}))
    assert await kb_media.sweep_orphans() == 1
    assert len(calls) == 1 and receipts == [("培训.mp4", False)]


async def test_音视频_文件不在了不重排(fr: FakeRedis, spill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_media
    calls: list[Any] = []

    async def _fake(*a: Any, **k: Any) -> dict[str, Any]:
        calls.append(1)
        return {}
    monkeypatch.setattr(kb_media, "transcribe_and_ingest", _fake)

    async def _rr(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(kb_media, "record_result", _rr)
    await fr.hset(kb_media._PENDING_KEY, "internal|x.mp4",
                  json.dumps({"boot": "old", "ts": 1, "path": str(spill / "kbm_up_gone")}))
    assert await kb_media.sweep_orphans() == 1
    assert calls == []


async def test_音视频_自愈动作汇报并且幂等(fr: FakeRedis, spill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_media
    f = spill / "kbm_up_a.mp3"
    f.write_bytes(b"A")

    async def _fake(scope: str, name: str, raw: Any = None, **kw: Any) -> dict[str, Any]:
        await fr.hset(kb_media._PENDING_KEY, f"{scope}|{name}",
                      json.dumps({"boot": kb_media._BOOT, "ts": int(time.time()), "path": kw["path"],
                                  "retries": kw["retries"]}))
        return {}
    monkeypatch.setattr(kb_media, "transcribe_and_ingest", _fake)
    await fr.hset(kb_media._PENDING_KEY, "internal|a.mp3", json.dumps({"boot": "old", "ts": 1, "path": str(f)}))
    one = await selfheal.run(["kb_media"], force=True, r=fr)
    await asyncio.sleep(0)
    assert one["did_any"] and "重新排队" in one["results"][0]["did"][0]
    two = await selfheal.run(["kb_media"], force=True, r=fr)
    assert two["did_any"] is False, "本代进程正在跑的任务被二次处理"


# ── 资料精读 ──
async def test_资料精读_取消时文件保留_标记dead(fr: FakeRedis, spill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_vision
    f = spill / "kbm_q_scan"
    f.write_bytes(b"PDF")
    started = asyncio.Event()

    async def _no(*a: Any, **k: Any) -> bool:
        return False

    async def _block(*a: Any, **k: Any) -> Any:
        started.set()
        await asyncio.sleep(3600)
    monkeypatch.setattr(kb_vision, "is_confidential", _no)
    monkeypatch.setattr(kb_vision, "local_available", _no)
    monkeypatch.setattr(kb_vision, "read_document", _block)
    lt = spill / "kbm_q_lt"
    lt.write_text("普通识别文字", encoding="utf-8")
    t = asyncio.ensure_future(kb_vision._tracked(
        "s", "扫描.pdf", str(f), str(lt), 0,
        {"kind": "scan", "local_text": "", "eid": 1, "sensitivity": "internal", "queued_row": True}))
    await asyncio.wait_for(started.wait(), timeout=5)
    t.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await t
    assert f.exists() and lt.exists(), "被取消时删了暂存 → 没法重排"
    meta = json.loads((await fr.hgetall(kb_vision._PENDING_KEY))["s|扫描.pdf"])
    assert meta["dead"] is True and meta["lt_path"] == str(lt) and meta["queued_row"] is True


async def test_资料精读_重排一次_重排不了诚实收尾_陈旧进度清理(fr: FakeRedis, spill: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kb_vision
    f = spill / "kbm_q_a"
    f.write_bytes(b"IMG")
    tracked: list[tuple[Any, ...]] = []

    async def _tr(scope: str, name: str, path: str, lt_path: str, retries: int, kw: dict[str, Any]) -> dict:
        tracked.append((scope, name, path, retries, kw))
        return {}
    monkeypatch.setattr(kb_vision, "_tracked", _tr)
    recs: list[tuple[str, bool, bool]] = []

    async def _rec(scope: str, name: str, ok: bool, note: str, chunks: int = 0, queued_row: bool = False) -> None:
        recs.append((name, ok, queued_row))
    monkeypatch.setattr(kb_vision, "_record", _rec)
    await fr.hset(kb_vision._PENDING_KEY, "s|a.png", json.dumps(
        {"boot": "old", "path": str(f), "lt_path": "", "retries": 0, "kind": "image", "eid": 2,
         "sensitivity": "confidential", "queued_row": False}))
    await fr.hset(kb_vision._PENDING_KEY, "s|b.png", json.dumps(
        {"boot": "old", "path": str(spill / "kbm_q_gone"), "retries": 0, "queued_row": True}))
    await fr.hset(kb_vision._PENDING_KEY, "s|c.png", json.dumps(
        {"boot": kb_vision._BOOT, "path": str(f), "retries": 0}))          # 本代在跑 → 不动
    await fr.hset("kb:vision:progress:s", "旧.pdf", json.dumps({"ts": 1}))
    await fr.hset("kb:vision:progress:s", "新.pdf", json.dumps({"ts": int(time.time())}))
    out = await selfheal.run(["kb_vision"], force=True, r=fr)
    await asyncio.sleep(0)
    assert [x[1] for x in tracked] == ["a.png"] and tracked[0][3] == 1
    assert tracked[0][4]["sensitivity"] == "confidential", "重排丢了密级 → 机密资料可能被送去云端"
    assert recs == [("b.png", False, True)], "重排不了的没有如实翻失败（queued 台账行会永远卡住）"
    prog = await fr.hgetall("kb:vision:progress:s")
    assert "旧.pdf" not in prog and "新.pdf" in prog
    assert "s|c.png" in await fr.hgetall(kb_vision._PENDING_KEY)
    assert out["did_any"]
    # 幂等：同一份已认领 → 第二趟不再重排
    out2 = await selfheal.run(["kb_vision"], force=True, r=fr)
    await asyncio.sleep(0)
    assert len(tracked) == 1 and not out2["results"][0]["did"]


# ── 简历补打 ──
async def test_简历_积分用完不补打(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import points

    async def _st() -> dict[str, Any]:
        return {"balance": 0}
    monkeypatch.setattr(points, "is_projection_client", lambda: True)
    monkeypatch.setattr(points, "fetch_central_points_state", _st)

    async def _todo(limit: int = 200) -> list[tuple[Any, int]]:
        raise AssertionError("积分用完还去查/补打")
    monkeypatch.setattr(selfheal, "_resume_todo", _todo)
    out = await selfheal.run(["resume"], force=True, r=fr)
    assert out["results"][0]["skipped"] == "积分已用完，不补打"


async def test_简历_首份仍不可用即停并冷却(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import resume_screener
    from poc_pharma.shared.kb_tool import current_chat_id
    seen: list[tuple[int, str]] = []

    async def _rs(cid: int, *, enterprise_id: Any, client: Any = None) -> dict[str, Any]:
        seen.append((cid, current_chat_id.get()))
        return {"retryable": True, "ok": False}
    monkeypatch.setattr(resume_screener, "rescore_candidate", _rs)
    res = await selfheal.rescore_batch([(7, 1), (7, 2), (8, 3)], fr)
    assert res["stopped"] is True and len(seen) == 1, "AI 仍不可用还继续烧"
    assert seen[0][1] == "dash:7:sys", "补打没挂到所属企业计费"
    assert await fr.exists(selfheal._RESUME_COOLDOWN_KEY)
    out = await selfheal.run(["resume"], force=True, r=fr)
    assert out["results"][0]["skipped"] == "AI 暂不可用，冷却中"


async def test_简历_恢复后按企业补打并留痕(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import resume_screener
    from poc_pharma.shared.kb_tool import current_chat_id
    seen: list[tuple[int, Any, str]] = []

    async def _rs(cid: int, *, enterprise_id: Any, client: Any = None) -> dict[str, Any]:
        seen.append((cid, enterprise_id, current_chat_id.get()))
        return {"ok": True}
    monkeypatch.setattr(resume_screener, "rescore_candidate", _rs)
    res = await selfheal.rescore_batch([(7, 1), (8, 2)], fr)
    assert res == {"done": 2, "stopped": False}
    assert seen == [(1, 7, "dash:7:sys"), (2, 8, "dash:8:sys")]
    assert (await selfheal.recent_log(r=fr))[0]["kind"] == "resume_rescore"


# ── 定时任务：每串失败只重试一次 ──
class _Job:
    def __init__(self, nrt: float | None) -> None:
        from datetime import UTC, datetime
        self.next_run_time = datetime.fromtimestamp(nrt, tz=UTC) if nrt else None
        self.calls = 0

    async def func(self) -> None:
        self.calls += 1


class _Sched:
    def __init__(self, jobs: dict[str, _Job]) -> None:
        self.scheduler = SimpleNamespace(get_job=lambda jid: jobs.get(jid))


async def test_定时任务_失败串只重试一次_成功后重新计(fr: FakeRedis) -> None:
    job = _Job(time.time() + 6 * 3600)
    sch = _Sched({"ledger_sync": job})
    await selfheal.sched_mark_failed("sales", "ledger_sync", "KeyError", r=fr)
    a = await selfheal.retry_failed_jobs("sales", sch, fr)
    await asyncio.sleep(0)
    assert a["retried"] == ["ledger_sync"] and job.calls == 1
    # 重试本身又失败了：retried_at 必须保留
    await selfheal.sched_mark_failed("sales", "ledger_sync", "KeyError", r=fr)
    assert json.loads(await fr.hget(selfheal.SCHED_FAILED_KEY, "sales:ledger_sync"))["retried_at"]
    b = await selfheal.retry_failed_jobs("sales", sch, fr)
    assert b["retried"] == [] and job.calls == 1, "一串失败被重试了不止一次"
    # 别的同事的失败不归这里管
    await selfheal.sched_mark_failed("client", "x", "E", r=fr)
    assert (await selfheal.retry_failed_jobs("sales", sch, fr))["retried"] == []
    # 成功一次 → 这串结束；再失败重新有一次名额
    await selfheal.sched_mark_ok("sales", "ledger_sync", r=fr)
    assert await fr.hget(selfheal.SCHED_FAILED_KEY, "sales:ledger_sync") is None
    await selfheal.sched_mark_failed("sales", "ledger_sync", "KeyError", r=fr)
    c = await selfheal.retry_failed_jobs("sales", sch, fr)
    await asyncio.sleep(0)
    assert c["retried"] == ["ledger_sync"] and job.calls == 2


async def test_定时任务_马上就要再跑的与超过24小时的不重试(fr: FakeRedis) -> None:
    soon = _Job(time.time() + 120)
    sch = _Sched({"poll": soon, "old": _Job(time.time() + 9000)})
    await selfheal.sched_mark_failed("sales", "poll", "E", r=fr)
    await fr.hset(selfheal.SCHED_FAILED_KEY, "sales:old", json.dumps({"ts": time.time() - 90000, "err": "E"}))
    out = await selfheal.retry_failed_jobs("sales", sch, fr)
    assert out["retried"] == [] and out["skipped_soon"] == ["poll"]


async def test_定时任务_调度器失败路径写记录_不含异常原文(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import alert_notify
    from poc_pharma.shared.scheduler_base import AgentScheduler

    async def _noalert(*a: Any, **k: Any) -> bool:
        return False
    monkeypatch.setattr(alert_notify, "alert", _noalert)

    async def _boom() -> None:
        raise ValueError("客户张三 13800000000 的单价 99")
    sch = AgentScheduler("sales")
    await sch._wrap_task(_boom, "nightly", "夜间同步")()
    rec = await fr.hget(selfheal.SCHED_FAILED_KEY, "sales:nightly")
    assert rec and json.loads(rec)["err"] == "ValueError"
    assert "张三" not in rec and "138" not in stable(rec)   # 记录里带秒级时间戳，先盖掉再查
    meta = await fr.hgetall("errsig:meta")
    assert meta and all("张三" not in v and "1380" not in stable(v) for v in meta.values())

    async def _ok() -> None:
        return None
    await sch._wrap_task(_ok, "nightly", "夜间同步")()
    assert await fr.hget(selfheal.SCHED_FAILED_KEY, "sales:nightly") is None


async def test_定时任务_扇出带令牌并汇报(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    seen: list[str] = []
    tok = await selfheal.ensure_token(fr)

    def _h(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers.get("x-selfheal-token", ""))
        if "sales" in str(req.url):
            return httpx.Response(200, json={"agent": "sales", "retried": ["ledger_sync"]})
        return httpx.Response(404)
    monkeypatch.setenv("SELFHEAL_AGENT_BASES", "http://sales:8000,http://client:8000")
    out = await selfheal.act_sched(fr, transport=httpx.MockTransport(_h))
    assert seen == [tok, tok]
    assert out["did"] and "sales" in out["did"][0]


# ── 模型下载 ──
def test_模型下载_唤醒判据(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import model_fetch as mf
    now = time.time()
    monkeypatch.setattr(mf, "SYNCING", False)
    assert mf.needs_kick({"state": "waiting"}, now) is True
    assert mf.needs_kick({"state": "error"}, now) is True
    assert mf.needs_kick({"state": "downloading", "ts": now - 3600}, now) is True
    assert mf.needs_kick({"state": "downloading", "ts": now - 60}, now) is False
    assert mf.needs_kick({"state": "ready"}, now) is False
    assert mf.needs_kick({}, now) is False
    monkeypatch.setattr(mf, "SYNCING", True)
    assert mf.needs_kick({"state": "waiting"}, now) is False, "正在同步还去叫醒"


async def test_模型下载_叫醒一次_第二趟不重复(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import model_fetch as mf
    monkeypatch.setattr(mf, "SYNCING", False)
    monkeypatch.setattr(mf, "_WAKE", None)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.test")   # 没配中央时下载循环不开、也无从叫醒

    async def _p() -> dict[str, Any]:
        return {"state": "waiting", "ts": 1}
    monkeypatch.setattr(mf, "progress", _p)
    a = await selfheal.run(["model_fetch"], force=True, r=fr)
    assert a["did_any"] and mf._wake_event().is_set()
    b = await selfheal.run(["model_fetch"], force=True, r=fr)
    assert b["did_any"] is False


# ── 接线 ──
def test_接线_同事服务重试端点与main启动() -> None:
    sb = (ROOT / "poc_pharma" / "shared" / "service_base.py").read_text(encoding="utf-8")
    assert "/internal/scheduler/retry-failed" in sb and "internal_guard" in sb
    mn = (ROOT / "poc_pharma" / "main.py").read_text(encoding="utf-8")
    assert "ensure_token()" in mn and "report_loop()" in mn


def test_不碰价格红线与不删数据_源码边界() -> None:
    s = (ROOT / "poc_pharma" / "shared" / "selfheal.py").read_text(encoding="utf-8")
    for bad in ("rx_filter", "rx_scrub", "price_lookup", "DROP ", "TRUNCATE", "DELETE FROM", "flushdb",
                "ALTER TABLE"):
        assert bad not in s, bad
    assert "Lucia" not in s
    assert os.path.exists(ROOT / "poc_pharma" / "shared" / "error_signatures.py")
