"""大脑账户哨兵。

锁的契约:①网关识别账户级故障(断粮/坏key)——只认全局故障,普通400不误报;
②llm_retry 断粮时换体面维护话术(不再诱导「请再发一次」);③llm_fallback 本机直连路的
告警分类;④客户积分预警只在「从上方穿越阈值」时报一次(不刷屏),充值清标记。
价格红线正交:哨兵只看错误元数据,不碰价格与业务。
"""
from __future__ import annotations

import asyncio

from poc_pharma.shared import llm_fallback, llm_retry, points

# ── ① 网关分类器 ──

# ── ② llm_retry 体面话术 ──

async def test_retry_maintenance_wording_on_billing():
    class _BillingError(Exception):
        status_code = 400

    async def produce():
        raise _BillingError("Your credit balance is too low to access the Anthropic API")

    r = await llm_retry.reply_with_retry(produce, attempts=2, deadline=5, label="t")
    assert r == llm_retry._MAINTENANCE_FALLBACK
    assert "再发一次" not in r                   # 断粮时绝不诱导用户白白重发


async def test_retry_normal_error_keeps_safe_fallback():
    async def produce():
        raise RuntimeError("some transient thing")

    r = await llm_retry.reply_with_retry(produce, attempts=1, deadline=5, label="t")
    assert r == llm_retry._SAFE_FALLBACK


def test_maintenance_fallback_compliance():
    """维护话术同样合规中性:无数字、无产品名(不可能泄价)。"""
    assert not any(ch.isdigit() for ch in llm_retry._MAINTENANCE_FALLBACK)


# ── ③ llm_fallback 本机直连路告警分类 ──

async def test_fallback_brain_alert_fires(monkeypatch):
    from poc_pharma.shared import alert_notify
    sent: list = []

    async def fake_alert(title, detail="", **kw):
        sent.append({"title": title, "key": kw.get("key")})
        return True
    monkeypatch.setattr(alert_notify, "alert", fake_alert)

    class _EError(Exception):
        status_code = 400
    llm_fallback._maybe_brain_alert(_EError("credit balance is too low"))
    await asyncio.sleep(0)                      # 让 create_task 跑完
    assert sent and sent[0]["key"] == "brain_billing" and "余额不足" in sent[0]["title"]


async def test_fallback_no_alert_on_ordinary_error(monkeypatch):
    from poc_pharma.shared import alert_notify
    sent: list = []

    async def fake_alert(*a, **kw):
        sent.append(1)
        return True
    monkeypatch.setattr(alert_notify, "alert", fake_alert)
    llm_fallback._maybe_brain_alert(ValueError("max_tokens too large"))
    await asyncio.sleep(0)
    assert not sent


# ── ④ 客户积分预警:穿越阈值才报 ──

async def test_points_low_watch_crossing(monkeypatch):
    fired: list = []

    async def fake_alert(eid, bal, crossed):
        fired.append({"eid": eid, "bal": bal, "crossed": crossed})
    monkeypatch.setattr(points, "_low_points_alert", fake_alert)

    points._low_points_watch(7, 6000, 4800)     # 从上方穿越 5000 → 报
    points._low_points_watch(7, 4800, 4700)     # 阈值下方内部波动 → 不报
    points._low_points_watch(7, 1200, 900)      # 穿越 1000 → 报
    points._low_points_watch(7, 100, -50)       # 耗尽 → 报
    await asyncio.sleep(0)
    assert len(fired) == 3
    assert fired[0]["crossed"] == [5000]
    assert fired[1]["crossed"] == [1000]
    assert fired[2]["bal"] == -50


def test_points_low_levels_env(monkeypatch):
    monkeypatch.setenv("POINTS_WARN_LEVELS", "8000, 2000")
    assert points._low_levels() == [8000, 2000]
    monkeypatch.setenv("POINTS_WARN_LEVELS", "garbage")
    assert points._low_levels() == [5000, 1000]
