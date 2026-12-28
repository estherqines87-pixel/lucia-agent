# ruff: noqa: N802  （中文测试名·与 pyproject 里各批中文测试名同一豁免）
"""① 定时任务漏跑：AsyncIOScheduler 用单调钟等下一个任务，宿主睡眠时单调钟不走 → 醒来后调度器按睡前剩下的时长继续睡，到点
  的任务全被当「迟到」跳过 → 休眠守卫。
② 周对账/备份没按时：cron 不补跑，机器在 04:00 / 03:30 睡着就整周/整天没做 → 每小时补跑脚本。
③ 对账「2 项不变量被破坏」：一项是规则漏了 CONSUMED（核销单是合法状态）。
④ 巡检器心跳停了：机器刚醒，心跳还停在睡前 → 醒来 10 分钟内心跳与定时任务不判。
⑤ 回复耗时慢烧：10 秒线是默认桶逼出来的；补桶、线改 60 秒。真慢照样烧。
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import re
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from poc_pharma.shared import scheduler_base as sb

ROOT = Path(__file__).resolve().parents[2]
REPO = ROOT.parent
TZ = ZoneInfo("Asia/Kuala_Lumpur")


# ══════════════ ① 调度器休眠守卫 ══════════════
def _stale(s: sb.AgentScheduler, job_id: str, when: datetime) -> None:
    """模拟「计时器还在按睡前的单调时长等」：只改任务存储里的下次时间，不叫醒调度器。"""
    job = s.scheduler.get_job(job_id)
    job._modify(next_run_time=when)
    s.scheduler._lookup_jobstore("default").update_job(job)


async def _sched_with(counter: dict[str, int]) -> sb.AgentScheduler:
    """每天一次的任务，钟点取现在 +12 小时——过去几小时里不会真有一次到点，结果与跑测试的钟点无关。"""
    s = sb.AgentScheduler("t")
    cron = f"0 {(datetime.now(TZ).hour + 12) % 24} * * *"

    async def _task() -> None:
        counter["n"] = counter.get("n", 0) + 1
    s.add_cron(_task, "job", cron, "测试任务")
    s.start()
    return s


async def _drain() -> None:
    for _ in range(20):
        await asyncio.sleep(0.01)


def test_补跑计划_当天且不超窗口才补_隔天与太久跳过_宽限内不管():
    now = datetime(2026, 11, 2, 9, 45, tzinfo=TZ)
    due = [("ledger", now.replace(hour=3, minute=0), 300.0),          # 当天 6h45m 前 → 补
           ("summary", now - timedelta(hours=10, minutes=45), 300.0),  # 昨天 23:00 → 隔天不补
           ("fresh", now - timedelta(seconds=120), 300.0),            # 宽限内 → APScheduler 自己会补
           ("old", now.replace(hour=0, minute=1), 300.0)]              # 当天但窗口给 8 小时 → 超窗跳过
    catch, skip = sb.resume_plan(due, now, window_sec=8 * 3600)
    assert catch == ["ledger"] and skip == ["summary", "old"]
    assert sb.resume_plan(due, now, window_sec=0) == ([], ["ledger", "summary", "old"]), "窗口 0 = 只叫醒不补跑"


async def test_宿主睡过_当天到点的任务醒来立刻补跑一次_下次时间回到未来(monkeypatch):
    monkeypatch.setattr(sb, "_same_day", lambda a, b: True)    # 与跑测试的钟点无关
    c: dict[str, int] = {}
    s = await _sched_with(c)
    try:
        now = datetime.now(TZ)
        _stale(s, "job", now - timedelta(hours=2))
        w, m = time.time(), time.monotonic()
        s._clock = (w - 9 * 3600, m - 60)                     # 墙钟走了 9 小时、单调钟只走 1 分钟 = 睡过
        out = s.guard_tick(wall=w, mono=m)
        await _drain()
        assert out["woke"] and out["caught_up"] == ["job"] and out["slept_sec"] > 8 * 3600
        assert c.get("n") == 1, "补跑一次（不是 0 次·也不是按漏掉的次数补爆）"
        assert s.scheduler.get_job("job").next_run_time > datetime.now(TZ)
        assert s.last_resume and s.last_resume["caught_up"] == ["job"]
    finally:
        s.shutdown()


async def test_宿主睡过_隔天的任务不补_但调度器被叫醒重算(monkeypatch):
    monkeypatch.setattr(sb, "_same_day", lambda a, b: False)
    c: dict[str, int] = {}
    s = await _sched_with(c)
    try:
        _stale(s, "job", datetime.now(TZ) - timedelta(hours=2))
        w, m = time.time(), time.monotonic()
        s._clock = (w - 9 * 3600, m - 60)
        out = s.guard_tick(wall=w, mono=m)
        await _drain()
        assert out["skipped"] == ["job"] and not c.get("n")
        assert s.scheduler.get_job("job").next_run_time > datetime.now(TZ), "不再卡在过去的时间"
    finally:
        s.shutdown()


async def test_没睡过_计时器过期_叫醒后按原规则跳过不补跑():
    c: dict[str, int] = {}
    s = await _sched_with(c)
    try:
        _stale(s, "job", datetime.now(TZ) - timedelta(minutes=20))   # 迟到 20 分钟 > 原宽限 5 分钟
        out = s.guard_tick()
        await _drain()
        assert out["woke"] and out["caught_up"] == [] and not c.get("n")
        assert s.scheduler.get_job("job").next_run_time > datetime.now(TZ)
    finally:
        s.shutdown()


async def test_一切正常_不叫醒(monkeypatch):
    c: dict[str, int] = {}
    s = await _sched_with(c)
    try:
        called: list[int] = []
        monkeypatch.setattr(s.scheduler, "wakeup", lambda: called.append(1))
        out = s.guard_tick()
        assert out == {"slept_sec": 0, "caught_up": [], "skipped": [], "woke": False} and called == []
    finally:
        s.shutdown()


async def test_巡检来看任务列表_先过守卫_拿到的是重算后的下次时间(monkeypatch):
    monkeypatch.setattr(sb, "_same_day", lambda a, b: True)
    c: dict[str, int] = {}
    s = await _sched_with(c)
    try:
        _stale(s, "job", datetime.now(TZ) - timedelta(hours=3))
        s._clock = (time.time() - 5 * 3600, time.monotonic() - 30)
        jobs = await s.jobs_info_fresh()
        nr = datetime.fromisoformat(jobs[0]["next_run"])
        assert nr > datetime.now(TZ), "巡检刚好在醒来那几秒来看，也不该再看到过期的下次时间"
        await _drain()
        assert c.get("n") == 1
    finally:
        s.shutdown()


def test_没有事件循环时启动不起守卫_关闭不报错():
    s = sb.AgentScheduler("t")
    assert s._guard_task is None
    s.shutdown()


def test_任务列表端点走守卫():
    src = (ROOT / "shared/service_base.py").read_text(encoding="utf-8")
    body = src.split('@app.get("/scheduler/jobs")', 1)[1].split("@app.get", 1)[0]
    assert "jobs_info_fresh()" in body


# ══════════════ ② 睡眠补跑脚本 ══════════════
@contextlib.contextmanager
def _held(lock: Path):
    """测试进程自己占着锁（flock(2)·与 flock 命令同一种锁），退出即放。"""
    with open(lock, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# ══════════════ ③ 对账规则 ══════════════
def _approval_db(rows: list[tuple[str, str | None]]) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE approval_requests (status TEXT, decided_at TEXT)")
    db.executemany("INSERT INTO approval_requests VALUES (?, ?)", rows)
    return db


def _check_sql(name: str) -> str:
    from poc_pharma.scripts import data_reconcile as dr
    return dict(dr.CHECKS)[name]


def test_对账_核销单是合法状态_真非法状态照报():
    sql = _check_sql("审批单状态合法")
    db = _approval_db([("PENDING", None), ("APPROVED", "t"), ("REJECTED", "t"), ("CONSUMED", "t"), ("CONSUMED", "t")])
    assert db.execute(sql).fetchone()[0] == 0, "10-07/10-09 两张核销单原来被当成 2 条违例"
    db.execute("INSERT INTO approval_requests VALUES ('DONE', 't')")
    db.execute("INSERT INTO approval_requests VALUES ('approved', 't')")
    assert db.execute(sql).fetchone()[0] == 2


def test_对账_核销单也必须有决定时间():
    db = _approval_db([("CONSUMED", None)])
    assert db.execute(_check_sql("已决审批必有 decided_at")).fetchone()[0] == 1


def test_对账_合法状态表覆盖代码里写进库的每一种状态():
    from poc_pharma.scripts import data_reconcile as dr
    seen: set[str] = set()
    for f in (ROOT / "shared").rglob("*.py"):
        t = f.read_text(encoding="utf-8")
        if "approval_requests" not in t:
            continue
        seen |= set(re.findall(r"approval_requests SET status='([A-Z_]+)'", t))     # 核销等固定写法
        for a, b in re.findall(r'status = "([A-Z_]+)" if approved else "([A-Z_]+)"', t):   # 批 / 驳
            seen |= {a, b}
    gate = (ROOT / "shared/approval_gate.py").read_text(encoding="utf-8")
    seen |= set(re.findall(r"status\s+VARCHAR\(\d+\) DEFAULT '([A-Z_]+)'", gate))       # 建单默认
    assert {"PENDING", "APPROVED", "REJECTED", "CONSUMED"} <= seen
    assert seen <= set(dr.APPROVAL_STATUSES), f"代码写了对账不认的状态：{seen - set(dr.APPROVAL_STATUSES)}"


NOW = 1_800_000_000.0


# ══════════════ ⑤ 回复耗时 SLO ══════════════
def _delta(svc: str, n_by_le: dict[str, float], total: float) -> dict[str, float]:
    d = {f"pharma_request_seconds_bucket|le={le},path=/ask,service={svc}": v for le, v in n_by_le.items()}
    d[f"pharma_request_seconds_count|path=/ask,service={svc}"] = total
    return d


def _intervals(good: float, total: float, n: int, now: float) -> list[dict]:
    return [{"ts": now - i * 300, "slo": {"chat_latency": [good, total]}} for i in range(n)]


# ══════════════ 跨批复查补两条 ══════════════
def test_补跑计划_同一类汇报只补最近那一场_下一场也到点的旧场跳过():
    now = datetime(2026, 11, 2, 17, 0, tzinfo=TZ)
    due = [("orchestrator_loose_ends_am", now.replace(hour=11, minute=0), 300.0),
           ("orchestrator_loose_ends_pm", now.replace(hour=16, minute=30), 300.0),
           ("orchestrator_morning_standup", now.replace(hour=8, minute=30), 300.0)]
    catch, skip = sb.resume_plan(due, now, window_sec=12 * 3600)
    assert catch == ["orchestrator_loose_ends_pm", "orchestrator_morning_standup"]
    assert skip == ["orchestrator_loose_ends_am"], "上午场已被下午场取代"
    # 中午醒：下午场还没到点 → 上午场照补
    noon = now.replace(hour=12, minute=0)
    assert sb.resume_plan(due[:1], noon, window_sec=12 * 3600) == (["orchestrator_loose_ends_am"], [])
    # 下午场刚到点（在原宽限内·APScheduler 自己会跑）→ 上午场仍算被取代
    just = now.replace(hour=16, minute=32)
    assert sb.resume_plan(due[:2], just, window_sec=12 * 3600) == ([], ["orchestrator_loose_ends_am"])
    # 显式指定族名：名字不带 _am/_pm 的也能归一族
    fam = {"report_morning": "report", "report_evening": "report"}
    d2 = [("report_morning", now.replace(hour=9), 300.0), ("report_evening", now.replace(hour=15), 300.0)]
    assert sb.resume_plan(d2, now, window_sec=12 * 3600, families=fam) == (["report_evening"], ["report_morning"])
    assert sb.job_family("orchestrator_loose_ends_am") == sb.job_family("orchestrator_loose_ends_pm")
    assert sb.job_family("cockpit_daily_inventory") == "cockpit_daily_inventory"


async def test_宿主睡过_上午场下午场都错过_醒来只补下午场(monkeypatch):
    monkeypatch.setattr(sb, "_same_day", lambda a, b: True)
    c: dict[str, int] = {}
    s = sb.AgentScheduler("orchestrator")
    hour = (datetime.now(TZ).hour + 12) % 24

    def _mk(name: str):
        async def _t() -> None:
            c[name] = c.get(name, 0) + 1
        return _t
    s.add_cron(_mk("am"), "orchestrator_loose_ends_am", f"0 {hour} * * *", "上午场")
    s.add_cron(_mk("pm"), "orchestrator_loose_ends_pm", f"30 {hour} * * *", "下午场")
    s.start()
    try:
        now = datetime.now(TZ)
        _stale(s, "orchestrator_loose_ends_am", now - timedelta(hours=5))
        _stale(s, "orchestrator_loose_ends_pm", now - timedelta(minutes=30))
        w, m = time.time(), time.monotonic()
        s._clock = (w - 9 * 3600, m - 60)
        out = s.guard_tick(wall=w, mono=m)
        await _drain()
        assert out["caught_up"] == ["orchestrator_loose_ends_pm"] and out["skipped"] == ["orchestrator_loose_ends_am"]
        assert c == {"pm": 1}, "醒来只冒一条遗漏巡检，不是两条"
        assert all(j.next_run_time > datetime.now(TZ) for j in s.scheduler.get_jobs())
    finally:
        s.shutdown()
