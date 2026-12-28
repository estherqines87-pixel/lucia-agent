# ruff: noqa: N802
"""「跑满和排队告警」——行为锁。

① 排上了但等太久 → Argus 低级「计算排队太久」；等到超时没排上（跑满）→ 中级「计算环境跑满了」，同一小时第 3 次起高级；
② 同时排队人数到门槛 → 低级提醒；只带秒数 / 人数 / 次数；
③ 总开关关了不告警（计数照记）；中央自家企业另走运维值守；
④ compute_api 只加了排队前后两处计数接线（准入逻辑没动）；Argus 标题三语齐。
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import compute_pressure as cp

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def sig(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    from poc_pharma.shared import argus
    got: list[tuple[Any, ...]] = []
    monkeypatch.setattr(argus, "signal_nowait", lambda eid, f=None, **kw: got.append((eid, f.code, f.severity, f.title,
                                                                                      f.detail, f.key, f.ttl)))
    monkeypatch.delenv("FF_COMPUTE_PRESSURE_ALERT", raising=False)
    for k in ("COMPUTE_QUEUE_ALERT_S", "COMPUTE_QUEUE_ALERT_DEPTH", "COMPUTE_BUSY_ALERT_N"):
        monkeypatch.delenv(k, raising=False)
    cp._reset_for_test()
    yield got
    cp._reset_for_test()


def _fake_wait(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    base = time.monotonic()
    seq = iter([base, base + seconds])
    monkeypatch.setattr(cp.time, "monotonic", lambda: next(seq, base + seconds))


def test_排太久_低级_没排上_中级_一小时第三次高级(sig: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_wait(monkeypatch, 30)
    assert cp.leave(cp.enter(5), admitted=True) == 30.0
    assert sig == [], "等 30 秒不告警"
    _fake_wait(monkeypatch, 150)
    cp.leave(cp.enter(5), admitted=True)
    eid, code, sev, title, detail, key, ttl = sig[-1]
    assert (eid, code, sev, title) == (5, "sys.compute_queue", "low", "计算排队太久") and "150 秒" in detail
    assert key.startswith("sys.compute_queue:") and ttl == 86400
    for i in range(3):
        _fake_wait(monkeypatch, 600)
        cp.leave(cp.enter(5), admitted=False)
        assert sig[-1][1] == "sys.compute_full" and sig[-1][3] == "计算环境跑满了"
        assert sig[-1][2] == ("high" if i == 2 else "medium") and f"第 {i + 1} 次" in sig[-1][4]
    assert cp.snapshot()["busy_1h"] == 3 and cp.snapshot()["waiting"] == 0
    for _, _, _, _, detail, _, _ in sig:
        assert "程序" not in detail.split("（")[0] or "秒" in detail


def test_排队人数到门槛提醒(sig: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPUTE_QUEUE_ALERT_DEPTH", "2")
    toks = [cp.enter(7) for _ in range(3)]
    assert len(sig) == 1 and sig[0][1] == "sys.compute_queue" and "3 个计算任务在排队" in sig[0][4]
    assert cp.snapshot()["waiting"] == 3 and cp.snapshot()["max_waiting"] == 3
    for t in toks:
        cp.leave(t, admitted=True)
    assert cp.snapshot()["waiting"] == 0


def test_总开关关了不告警_计数照记(sig: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_COMPUTE_PRESSURE_ALERT", "0")
    _fake_wait(monkeypatch, 900)
    cp.leave(cp.enter(5), admitted=False)
    assert sig == [] and cp.snapshot()["last_wait_s"] == 900.0


def test_中央自家企业另走运维值守(sig: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import alert_notify, hosting, tenant
    sent: list[dict[str, Any]] = []

    async def _alert(title: str, detail: str = "", **kw: Any) -> bool:
        sent.append({"title": title, **kw})
        return True
    monkeypatch.setattr(alert_notify, "alert", _alert)
    monkeypatch.setattr(hosting, "is_hosted", lambda: True)
    monkeypatch.setattr(tenant, "is_home", lambda eid: eid == 1)

    async def _go() -> None:
        _fake_wait(monkeypatch, 700)
        cp.leave(cp.enter(1), admitted=False)
        _fake_wait(monkeypatch, 700)
        cp.leave(cp.enter(9), admitted=False)       # 别的托管企业：只走它自己的 Argus
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    asyncio.run(_go())
    assert len(sent) == 1 and sent[0]["title"] == "计算环境｜计算环境跑满了" and sent[0]["key"] == "compute_pressure:sys.compute_full"


def test_compute_api只加了计数接线_标题三语() -> None:
    src = (ROOT / "poc_pharma/compute_api.py").read_text(encoding="utf-8")
    i = src.index("_q = compute_pressure.enter(eid)")
    seg = src[i:i + 900]   # 合并 / 后这一段变长
    # 合并 后准入换成按人轮流排队（返回槽位·没拿到为 None）：计数仍包住「拿准入」那一步
    assert "await _admit(" in seg and "_ok = slot is not None" in seg and "compute_pressure.leave(_q, admitted=_ok)" in seg
    # 合并 后「没拿到准入」那一支中间多了释放算力计费名额（sandbox_billing.release_slot）——仍以「忙」返回
    j = seg.index("if not _ok")
    assert 'return _fail("busy", MSG["busy"])' in seg[j:j + 160]
    for lang in ("en", "ms"):
        d = (ROOT / f"frontend/src/i18n_{lang}.ts").read_text(encoding="utf-8")
        for t in (cp.TITLE_SLOW, cp.TITLE_FULL):
            assert f'"{t}":' in d, (lang, t)
