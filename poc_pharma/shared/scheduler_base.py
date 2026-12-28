"""Agent 定时任务调度器（AI 不下班）

Phase 3 落地。
4 Agent 24/7 自主运转（老板/员工不在也工作）。
业界对照: cron / Airflow / Temporal

设计原则:
- 每 Agent 独立 scheduler（容器内嵌）
- AsyncIO 与 FastAPI 共享 event loop
- 任务结果可推到 MessageBus
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

# 任务函数签名
ScheduledTask = Callable[[], Awaitable[None]]

# 防重复触发 / 防重入 / 防补爆（容器重启、event loop 卡顿后最易踩）：coalesce=True 漏掉的多次触发合并成一次
#   max_instances=1 同一 job 上一轮没跑完，这一轮直接跳过，绝不并发重入misfire_grace_time 迟到在该秒数内仍补跑、超出则
#   跳过（默认 5 分钟，env 可调）单容器单进程部署下这三条即可保证不双触发；真多副本集群再上 Redis jobstore。
_JOB_DEFAULTS = {
    "coalesce": True,
    "max_instances": 1,
    "misfire_grace_time": int(os.getenv("SCHED_MISFIRE_GRACE", "300")),
}

# 宿主休眠守卫：
# APScheduler 的 AsyncIOScheduler 用 loop.call_later 等「下一个任务的时间」——那是单调钟（time.monotonic）。宿主机睡眠（
# Windows 合盖/待机时 WSL2 虚拟机整个暂停·中央·Mac 上 Docker Desktop 的虚拟机多半同理·未实测）单调钟不走、墙钟醒来后跳
# 过去，调度器就按睡前算好的剩余单调时长继续睡：，一整天 03:00~09:30 的五个任务全被当「迟到超 5 分钟」跳过（日志 "was
# missed by 23:16:14"）。修法：每 _GUARD_TICK_SEC 秒看一次「墙钟比单调钟多走了多少」——多走 >_SLEEP_JUMP_SEC = 中间睡过：
#   · 睡着期间到点、且仍是今天、迟到不超过 _RESUME_CATCHUP_SEC 的任务 → 现在补跑一次（coalesce 照旧只跑一次）；
#   · 隔天的 / 太久的 → 按原规则跳过（例：23:00 当日总结不在第二天早上补发），打一行日志说明；
#   · 同一类汇报只补最近那一场（醒来同一天的遗漏巡检上午场、下午场会一起冒出来=刷屏）——同一任务的多个时段本来就只补最后
#     一次（coalesce）；拆成两个任务的「…_am / …_pm」算一族，下一场也已到点的旧场直接跳过；
#   · 然后立刻叫醒调度器重算等待时间（不再按睡前那段单调时长傻等）。
# 安全网：没检测到睡眠但最早的任务已过期超过一个巡视间隔（计时器因任何原因没醒）→ 也叫醒一次，按原规则补/跳。
# 只在「进程活着但计时器过期」时起作用：容器重启后调度器本来就从当前时间重算，行为不变。
_GUARD_TICK_SEC = float(os.getenv("SCHED_GUARD_TICK_SEC", "30"))
_SLEEP_JUMP_SEC = float(os.getenv("SCHED_SLEEP_JUMP_SEC", "120"))
_RESUME_CATCHUP_SEC = float(os.getenv("SCHED_RESUME_CATCHUP_SEC", str(12 * 3600)))   # 0 = 只叫醒不补跑


def _same_day(a: datetime, b: datetime) -> bool:
    """两个时刻在调度器时区里是否同一天（补跑只补当天的·隔天的不补）。"""
    return a.astimezone(b.tzinfo).date() == b.date()


_SLOT_SUFFIX = re.compile(r"_(am|pm)$")


# ── 运维暂停清单────────────────────────────────────────
# Redis 集合 sched:ops_paused 里的任务编号到点不执行。只给运维在服务器上用（不进任何面板）；
# 中央用来停掉自家测试公司里没人看的定时报告省 AI 费用。读不到 / 没设 → 照常执行（客户机永远是这条）。
OPS_PAUSED_KEY = "sched:ops_paused"
# 紧急锁定期间仍照跑的纯维护任务（不往外发消息）：员工行为监控（锁定时更该看着）、历史数据清理
_LOCKDOWN_KEEP = frozenset({"cockpit_monitor_scan", "cockpit_history_retention"})
_PAUSED_CACHE: dict[str, Any] = {"ts": 0.0, "ids": frozenset()}


def _hosted() -> bool:
    """中央多租户（我方托管）吗——部署形态唯一判定 shared/hosting。判不了 → False（按单租户走原路·锁定照常暂停）。"""
    try:
        from poc_pharma.shared import hosting
        return hosting.is_hosted()
    except Exception:  # noqa: BLE001
        return False


async def ops_paused(job_id: str) -> bool:
    now = time.monotonic()
    if now - float(_PAUSED_CACHE["ts"]) > 60:
        ids: frozenset[str] = frozenset()
        try:
            from poc_pharma.shared.webauth import _get_redis
            r = await _get_redis()
            raw = await r.smembers(OPS_PAUSED_KEY)
            ids = frozenset((x.decode() if isinstance(x, bytes) else str(x)) for x in (raw or ()))
        except Exception:  # noqa: BLE001 - 读不到一律照常执行
            ids = frozenset()
        _PAUSED_CACHE.update(ts=now, ids=ids)
    return job_id in _PAUSED_CACHE["ids"]


def job_family(job_id: str) -> str:
    """同一类定时汇报的不同时段归一族：orchestrator_loose_ends_am / _pm → orchestrator_loose_ends。"""
    return _SLOT_SUFFIX.sub("", job_id)


def resume_plan(due: list[tuple[str, datetime, float | None]], now: datetime,
                window_sec: float = _RESUME_CATCHUP_SEC,
                families: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """睡醒后哪些任务补跑、哪些跳过。due=[(job_id, 最近一次该跑的时刻, 原补跑宽限秒)]。

    同一族（families 指定，否则按 `job_family` 去掉 _am/_pm）只认最近该跑的那一场：更早的旧场已被下一场取代 → 跳过。
    原宽限内的（APScheduler 自己就会照常补）两边都不放；其余：仍是今天且迟到 ≤ window_sec → 补，否则跳。"""
    fam = families or {}
    newest: dict[str, datetime] = {}
    for job_id, last_due, _grace in due:
        k = fam.get(job_id) or job_family(job_id)
        if k not in newest or last_due > newest[k]:
            newest[k] = last_due
    catch: list[str] = []
    skip: list[str] = []
    for job_id, last_due, grace in due:
        late = (now - last_due).total_seconds()
        if late < 0 or grace is None or late <= grace:
            continue
        if last_due < newest[fam.get(job_id) or job_family(job_id)]:
            skip.append(job_id)          # 同族下一场也已到点：旧场不补（只补最近那一场）
            continue
        if window_sec > 0 and late <= window_sec and _same_day(last_due, now):
            catch.append(job_id)
        else:
            skip.append(job_id)
    return catch, skip


class AgentScheduler:
    """Agent 定时任务调度器"""

    def __init__(self, agent_name: str) -> None:
        self.agent_name = agent_name
        self.scheduler = AsyncIOScheduler(timezone="Asia/Kuala_Lumpur", job_defaults=_JOB_DEFAULTS)
        self._job_log: list[dict[str, Any]] = []
        self._clock: tuple[float, float] = (time.time(), time.monotonic())
        self._guard_task: asyncio.Task[None] | None = None
        self.last_resume: dict[str, Any] | None = None
        self._families: dict[str, str] = {}

    def add_cron(
        self,
        task: ScheduledTask,
        job_id: str,
        cron: str,
        description: str = "",
        family: str | None = None,
    ) -> None:
        """添加 cron 定时任务

        Args:
            task: async 任务函数
            job_id: 任务唯一 ID
            cron: cron 表达式 (e.g. "0 9 * * 1-5" 工作日 9 点)
            description: 描述
            family: 同一类汇报拆成几个任务时的族名（睡醒补跑只补最近一场）；不填按 job_id 去掉 _am/_pm
        """
        if family:
            self._families[job_id] = family
        wrapped_task = self._wrap_task(task, job_id, description)
        trigger = CronTrigger.from_crontab(cron, timezone="Asia/Kuala_Lumpur")
        self.scheduler.add_job(
            wrapped_task,
            trigger=trigger,
            id=job_id,
            name=description,
            replace_existing=True,
        )
        print(f"[Scheduler] {self.agent_name} +cron [{job_id}] '{description}' ({cron})")

    def add_interval(
        self,
        task: ScheduledTask,
        job_id: str,
        seconds: int = 0,
        minutes: int = 0,
        hours: int = 0,
        description: str = "",
    ) -> None:
        """添加间隔定时任务

        Args:
            task: async 任务函数
            job_id: 任务唯一 ID
            seconds/minutes/hours: 间隔
            description: 描述
        """
        wrapped_task = self._wrap_task(task, job_id, description)
        trigger = IntervalTrigger(
            seconds=seconds,
            minutes=minutes,
            hours=hours,
        )
        self.scheduler.add_job(
            wrapped_task,
            trigger=trigger,
            id=job_id,
            name=description,
            replace_existing=True,
        )
        total_sec = seconds + minutes * 60 + hours * 3600
        print(f"[Scheduler] {self.agent_name} +interval [{job_id}] '{description}' (every {total_sec}s)")

    def _wrap_task(
        self,
        task: ScheduledTask,
        job_id: str,
        description: str,
    ) -> ScheduledTask:
        """包装任务函数，记录执行历史"""

        async def wrapped() -> None:
            started_at = datetime.now().isoformat()
            if await ops_paused(job_id):
                # 运维暂停清单（不在任何界面上·只有运维在服务器上设）——到点照常「跑过」（下次时间照算、不会被巡检当漏跑），但不执行任务
                # 本身。客户机从不设这个键＝行为与原来一致。
                print(f"[Scheduler] {self.agent_name} ⏸ [{job_id}] 运维暂停中，本次不跑")
                self._job_log.append({"job_id": job_id, "description": description, "started_at": started_at,
                                      "finished_at": started_at, "status": "paused", "error": None})
                if len(self._job_log) > 50:
                    self._job_log.pop(0)
                return
            if job_id not in _LOCKDOWN_KEEP and not _hosted():
                # 中央多租户（我方托管·shared/hosting 判）不走这道全局暂停——一个调度器替所有托管企业跑，这里按 home_locked()（中央自家
                # 企业那把锁）一停就是全部企业一起停。调度器这一层不知道任务替哪家跑，没有干净的按企业判断办法 → 已知限制：多租户下托管
                # 企业锁定不暂停定时任务（晨会 / 日间冒泡 /遗漏巡检在各自任务里另判中央自家那把锁，照旧；长期目标续跑多租户本就不跑）。
                # 单租户客户机逐字不变。
                try:
                    from poc_pharma.shared import lockdown
                    if await lockdown.background_paused(job_id):
                        # 合并复核：紧急锁定期间所有定时任务暂停（原来只接了晨会 / 遗漏巡检 / 目标续跑，日报、流程巡检、健康广播、提醒类照常往
                        # 外发）；只留两项纯维护。
                        self._job_log.append({"job_id": job_id, "description": description,
                                              "started_at": started_at, "finished_at": started_at,
                                              "status": "paused", "error": None})
                        if len(self._job_log) > 50:
                            self._job_log.pop(0)
                        return
                except Exception:  # noqa: BLE001 - 判不了 → 照常执行
                    pass
            print(f"[Scheduler] {self.agent_name} ⚙️ [{job_id}] 执行中...")
            error: str | None = None

            try:
                await task()
            except Exception as e:  # noqa: BLE001 - 原只捕 4 类，KeyError/TypeError/
                # httpx 异常等会逃逸到 APScheduler 执行器=不进 _job_log 半静默。失败一律留痕。
                error = f"{type(e).__name__}: {e}"
                print(f"[Scheduler] {self.agent_name} ❌ [{job_id}] 失败: {error}")
                # 巡检修复：①错误签名计数（只有类型+仓库帧+版本）②失败记进 Redis，供运维自愈「失败重试一次」用（重启不丢·只放异常类型名）。
                # 都在告警之前、都绝不抛。
                try:
                    from poc_pharma.shared import error_signatures, selfheal
                    await error_signatures.record(e, "sched")
                    await selfheal.sched_mark_failed(self.agent_name, job_id, type(e).__name__)
                except Exception:  # noqa: BLE001
                    pass
                # 失败原来只 print+进程内 50 条日志（重启即失·无人轮询）——台账同步(03:00)连挂三天=报价/库存全用旧数据没人知道。接厂商暗
                # 线告警，按 job 节流 6h 防刷；告警失败吞掉，绝不影响调度器。
                try:
                    from poc_pharma.shared import alert_notify
                    await alert_notify.alert(
                        f"定时任务失败: {self.agent_name}/{job_id}",
                        f"{type(e).__name__}", key=f"sched:{job_id}", throttle_sec=21600)
                except Exception:  # noqa: BLE001
                    pass

            finished_at = datetime.now().isoformat()
            record = {
                "job_id": job_id,
                "description": description,
                "started_at": started_at,
                "finished_at": finished_at,
                "status": "error" if error else "success",
                "error": error,
            }
            self._job_log.append(record)
            # 只保留最近 50 条
            if len(self._job_log) > 50:
                self._job_log.pop(0)

            if not error:
                print(f"[Scheduler] {self.agent_name} ✅ [{job_id}] 完成")
                try:   # 成功即结束这一串失败（之后再失败才重新有一次重试名额）
                    from poc_pharma.shared import selfheal
                    await selfheal.sched_mark_ok(self.agent_name, job_id)
                except Exception:  # noqa: BLE001
                    pass

        return wrapped

    def start(self) -> None:
        """启动 scheduler（+ 宿主休眠守卫）"""
        self.scheduler.start()
        self._clock = (time.time(), time.monotonic())
        try:
            self._guard_task = asyncio.get_running_loop().create_task(self._guard_loop())
        except RuntimeError:   # 没有运行中的事件循环（同步单测）→ 不起守卫
            self._guard_task = None
        job_count = len(self.scheduler.get_jobs())
        print(f"[Scheduler] {self.agent_name} 启动 ({job_count} jobs)")

    def shutdown(self) -> None:
        """关闭 scheduler"""
        if self._guard_task is not None:
            self._guard_task.cancel()
            self._guard_task = None
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        print(f"[Scheduler] {self.agent_name} 关闭")

    # ── 宿主休眠守卫（说明见文件头 _GUARD_TICK_SEC 一段）──
    async def _guard_loop(self) -> None:
        while True:
            await asyncio.sleep(_GUARD_TICK_SEC)
            try:
                self.guard_tick()
            except Exception as e:  # noqa: BLE001 - 守卫自己绝不能把调度器带崩
                print(f"[Scheduler] {self.agent_name} 休眠守卫异常(忽略): {type(e).__name__}")

    def _overdue(self, now: datetime) -> list[tuple[Any, datetime]]:
        """下次运行时刻已过的任务 → [(job, 最近一次该跑的时刻)]。"""
        out: list[tuple[Any, datetime]] = []
        for job in self.scheduler.get_jobs():
            nrt = job.next_run_time
            if nrt is None or nrt > now:
                continue
            try:
                runs = job._get_run_times(now)   # APScheduler 自己算补跑时刻用的同一个函数
            except Exception:  # noqa: BLE001
                runs = []
            out.append((job, runs[-1] if runs else nrt))
        return out

    def guard_tick(self, *, wall: float | None = None, mono: float | None = None) -> dict[str, Any]:
        """看一眼墙钟与单调钟：睡过 → 当天的补跑一次 + 叫醒；计时器过期 → 叫醒。返回本次做了什么。"""
        wall = time.time() if wall is None else wall
        mono = time.monotonic() if mono is None else mono
        prev_wall, prev_mono = self._clock
        self._clock = (wall, mono)
        out: dict[str, Any] = {"slept_sec": 0, "caught_up": [], "skipped": [], "woke": False}
        if not self.scheduler.running:
            return out
        slept = (wall - prev_wall) - (mono - prev_mono)
        now = datetime.fromtimestamp(wall, tz=self.scheduler.timezone)
        overdue = self._overdue(now)
        if slept > _SLEEP_JUMP_SEC:
            plan = [(job.id, last_due, job.misfire_grace_time) for job, last_due in overdue]
            catch, skip = resume_plan(plan, now, families=self._families)
            for job, _ in overdue:
                if job.id in catch:
                    job.modify(next_run_time=now)   # 到点即跑（coalesce=只跑一次），其后按触发器算下次
            out.update(slept_sec=int(slept), caught_up=catch, skipped=skip, woke=True)
            self.last_resume = {"ts": int(wall), "slept_sec": int(slept), "caught_up": catch, "skipped": skip}
            print(f"[Scheduler] {self.agent_name} 宿主休眠恢复（墙钟比单调钟多走 {int(slept // 60)} 分钟）"
                  f"→ 补跑 {catch or '无'}；隔天或超出补跑窗口按原规则跳过 {skip or '无'}")
            self.scheduler.wakeup()
            return out
        if any((now - last_due).total_seconds() > _GUARD_TICK_SEC for _, last_due in overdue):
            self.scheduler.wakeup()      # 计时器没醒（非休眠）→ 叫醒，按 APScheduler 原规则补/跳
            out["woke"] = True
        return out

    async def jobs_info_fresh(self) -> list[dict[str, Any]]:
        """先过一遍休眠守卫再列任务（/scheduler/jobs 用）：巡检刚好在宿主醒来那几秒来看，也拿到重算后的下次时间。"""
        try:
            if self.guard_tick()["woke"]:
                for _ in range(2):          # 让叫醒回调（call_soon_threadsafe 排进同一循环）先跑完
                    await asyncio.sleep(0)
        except Exception:  # noqa: BLE001
            pass
        return self.get_jobs_info()

    def get_jobs_info(self) -> list[dict[str, Any]]:
        """获取所有定时任务信息"""
        jobs_info = []
        for job in self.scheduler.get_jobs():
            next_run = job.next_run_time.isoformat() if job.next_run_time else None
            jobs_info.append({
                "job_id": job.id,
                "description": job.name,
                "trigger": str(job.trigger),
                "next_run": next_run,
            })
        return jobs_info

    def get_job_log(self) -> list[dict[str, Any]]:
        """获取任务执行日志"""
        return list(self._job_log)
