# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""按机器配置定上限，支持多人同时用。

- 并发数 = min(计算容器个数〔LUCIA_COMPUTE_SOCK 逗号隔开〕, 机器扛得住的个数〔核数一半、内存÷每作业〕)；只配一个 = 和原来一样；
- 单次内存上限按机器档位（小 / 中保持原来 1.5GB·大 3GB·env 显式值优先·代理还会再收紧）；
- 排队按人轮流（一个人连发不挤掉别人）、等不到给「正忙」；槽位 ↔ 计算容器（出图那一趟同一个容器）；
- 计数接口给 （字段固定）。
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from poc_pharma import compute_api as ca
from poc_pharma.shared import compute_client as cc
from poc_pharma.shared import compute_queue as cq
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, live, res  # noqa: F401

PKG = pathlib.Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    cq.reset_for_test()
    monkeypatch.setattr(ca, "_queue", cq)
    yield
    cq.reset_for_test()


def test_套接字可以配好几个_第一个兼容原来(monkeypatch):
    monkeypatch.setenv("LUCIA_COMPUTE_SOCK", "/run/a.sock, /run/b.sock,,off")
    assert cc.sock_paths() == ["/run/a.sock", "/run/b.sock"] and cc.sock_path() == "/run/a.sock"
    monkeypatch.setenv("LUCIA_COMPUTE_SOCK", "off")
    assert cc.sock_paths() == [] and cc.sock_path() is None and cc.configured() is False


def test_作业按槽位交给对应的计算容器(monkeypatch):
    monkeypatch.setenv("LUCIA_COMPUTE_SOCK", "/tmp/nope-a.sock,/tmp/nope-b.sock")
    seen = []

    async def _connect(path, wait):
        seen.append(path)
        raise cc.ComputeUnavailableError("x")
    monkeypatch.setattr(cc, "_connect", _connect)
    for slot in (1, 0, 7):
        with pytest.raises(cc.ComputeUnavailableError):
            asyncio.run(cc.run(job_id="j", code=b"x", inputs=[], limits={"timeout_s": 5}, extract=False, slot=slot))
    assert seen == ["/tmp/nope-b.sock", "/tmp/nope-a.sock", "/tmp/nope-a.sock"]


def test_并发数_按机器与容器个数取小_档位(monkeypatch):
    monkeypatch.setattr(cq, "host", lambda: {"cores": 16, "mem_mb": 64 * 1024})
    monkeypatch.setenv("LUCIA_COMPUTE_SOCK", "/a,/b,/c")
    assert cq.machine_cap() == 8 and cq.capacity() == 3 and cq.tier() == "large" and cq.job_mem_mb(1536) == 3072
    monkeypatch.setattr(cq, "host", lambda: {"cores": 2, "mem_mb": 4 * 1024})
    assert cq.machine_cap() == 1 and cq.capacity() == 1 and cq.tier() == "small" and cq.job_mem_mb(1536) == 1536
    monkeypatch.setattr(cq, "host", lambda: {"cores": 8, "mem_mb": 16 * 1024})
    assert cq.tier() == "medium" and cq.machine_cap() == 4                     # (16G-4G)/2G=6、核数一半 4
    monkeypatch.setenv("COMPUTE_CONCURRENCY", "2")
    assert cq.capacity() == 2
    monkeypatch.setenv("COMPUTE_SUBPROC_MEM_MB", "2000")
    assert cq.job_mem_mb(2000) == 2000                                          # env 显式值优先
    monkeypatch.setenv("LUCIA_COMPUTE_SOCK", "/only")
    assert cq.capacity() == 1                                                   # 只有一个容器 = 和原来一样


def test_按人轮流_一个人连发不挤掉别人(monkeypatch):
    monkeypatch.setattr(cq, "capacity", lambda: 1)
    order: list[str] = []

    async def main():
        q = cq.QUEUE
        first = await q.acquire("A", 5)
        tasks = [asyncio.create_task(q.acquire(w, 5)) for w in ("A", "A", "A", "B", "C")]
        await asyncio.sleep(0)
        assert q.stats()["queued"] == 5 and q.stats()["queued_users"] == 3 and q.stats()["full_now"] is True
        slot = first
        pending = list(zip(("A", "A", "A", "B", "C"), tasks, strict=True))
        for _ in range(5):
            q.release(slot)
            for _i in range(10):
                await asyncio.sleep(0)
            done = [(w, t) for w, t in pending if t.done()]
            assert len(done) == 1
            w, t = done[0]
            order.append(w)
            slot = t.result()
            pending.remove((w, t))
        q.release(slot)
    asyncio.run(main())
    assert order == ["A", "B", "C", "A", "A"]


def test_等不到就给正忙_计数(monkeypatch):
    monkeypatch.setattr(cq, "capacity", lambda: 1)

    async def main():
        q = cq.QUEUE
        s = await q.acquire("A", 1)
        assert await q.acquire("B", 0.2) is None
        q.release(s)
        st = q.stats()
        assert st["timeouts_total"] == 1 and st["queued"] == 0 and st["running"] == 0 and st["admitted_total"] == 1
    asyncio.run(main())


def test_计数接口字段固定_给批1():
    st = cq.stats()
    assert set(st) == {"capacity", "sockets", "machine_cap", "tier", "running", "queued", "queued_users", "oldest_wait_s",
                       "full_now", "full_for_s", "full_seconds_total", "admitted_total", "queued_total", "timeouts_total",
                       "max_queue_seen"}
    src = (PKG / "compute_api.py").read_text(encoding="utf-8")
    assert '@router.get("/api/internal/compute/stats")' in src
    seg = src[src.index('@router.get("/api/internal/compute/stats")'):][:400]
    assert "await _internal_ok(request)" in seg


def test_两个人同时算_各占一个容器_出图同一个容器(cpipe, monkeypatch):
    monkeypatch.setattr(cq, "capacity", lambda: 2)
    import json
    started: list[tuple[str, int]] = []
    gate = asyncio.Event()

    async def _run(**k):
        started.append((k["job_id"], k.get("slot", 0)))
        if k.get("trusted"):
            return cc.JobResult(header={"rc": 0, "files": []}, files=[])
        await gate.wait()
        spec = json.dumps({"kind": "chart", "type": "bar", "title": "t", "x": ["a"],
                           "series": [{"name": "数量", "unit": "", "values": [1]}]}).encode()
        return res("ok", [({"name": "c.chart.json", "kind": "chart", "size": len(spec)}, spec)])
    monkeypatch.setattr(cc, "run", _run)

    async def main():
        a = asyncio.create_task(ca.run_compute(ca._Body(chat_id="dash:1:7:main", agent="cockpit", code="import lucia\nprint(1)",
                                                        purpose="a")))
        b = asyncio.create_task(ca.run_compute(ca._Body(chat_id="dash:1:8:main", agent="cockpit", code="import lucia\nprint(2)",
                                                        purpose="b")))
        for _ in range(1000):      # 机器忙时 0.5 秒不够两个都起来（条件一到就停，平时照样很快）
            await asyncio.sleep(0.01)
            if len(started) >= 2:
                break
        assert len(started) == 2 and {s for _j, s in started} == {0, 1}       # 两个人同时在跑、各占一个容器
        gate.set()
        return await a, await b
    oa, ob = asyncio.run(main())
    assert oa["ok"] and ob["ok"]
    by_job = {}
    for j, s in started:
        by_job.setdefault(j.split("-")[0], set()).add(s)
    assert all(len(v) == 1 for v in by_job.values())                            # 出图那一趟和自己的作业同一个容器
    assert cq.stats()["running"] == 0
