"""运维自愈（巡检修复 Agent 第 1 层）。

全确定性、零 AI：宿主机哨兵每 10 分钟调 main 的内部端点 `POST /api/internal/selfheal`，
main 按**白名单动作**逐个检查、该修的修，每个动作都幂等、限频、留痕：

  kb_media     音视频转写被重启/取消打断 → 文件还在就重排一次（实现在 kb_media 的孤儿清点里）
  kb_vision    资料精读被打断 → 重排一次；重排不了 → 如实翻成失败；清 6 小时没动的陈旧进度
  resume       简历打分「AI 暂时不可用」的 → 按企业补打（积分用完不补·首份仍失败即停并冷却 1 小时）
  locks        各类后台互斥锁丢了过期时间（TTL=-1）→ 补回标准过期时间（只补不删）
  sched        定时任务失败 → 每串失败最多重试一次（扇出到各同事服务）
  model_fetch  本机识别模型下载断了/卡住 → 唤醒立即续传

**不做**：不删数据、不改配置、不动库结构、不碰价格判定。

鉴权（`internal_guard`）：令牌存在本机 Redis（`selfheal:token`，main 启动生成），宿主机哨兵用
`docker exec <redis> redis-cli GET selfheal:token` 取；另要求请求不带任何转发头（经隧道/反代来的
公网请求必带）、来源是回环或私网地址。三条缺一 403。
"""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import os
import secrets
import time
from typing import Any

TOKEN_KEY = "selfheal:token"
LOG_KEY = "selfheal:log"
LOG_KEEP = 200
SCHED_FAILED_KEY = "sched:failed"
ACTIONS = ("kb_media", "kb_vision", "resume", "locks", "sched", "model_fetch")
_MIN_INTERVAL = {"kb_media": 120, "kb_vision": 300, "resume": 900, "locks": 300,
                 "sched": 300, "model_fetch": 600}
_FWD_HEADERS = ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "x-real-ip", "forwarded")
# 后台互斥锁：键前缀 → 标准过期秒（与各模块 SET NX EX 的值一致）
LOCK_TTLS = {"research:lock:": 600, "experience:lock:": 600, "kbwizard:lock:": 600,
             "memdigest:lock:": 300, "kbselftest:lock:": int(os.getenv("KB_SELFTEST_LOCK_TTL", "300"))}
_RESUME_COOLDOWN_KEY = "selfheal:cooldown:resume"
_RESUME_MAX = 10


async def _get_redis() -> Any:
    from poc_pharma.shared import error_signatures
    return await error_signatures._get_redis()


# ── 鉴权 ──
async def ensure_token(r: Any = None) -> str:
    """没有就生成（SET NX·多进程并发也只生成一个）。返回当前令牌；Redis 不可用 → 空串。"""
    try:
        r = r or await _get_redis()
        await r.set(TOKEN_KEY, secrets.token_urlsafe(32), nx=True)
        return str(await r.get(TOKEN_KEY) or "")
    except Exception:  # noqa: BLE001
        return ""


def _client_ok(host: str | None) -> bool:
    try:
        ip = ipaddress.ip_address(str(host or "").split("%")[0])
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_private)


async def check_internal(headers: Any, client_host: str | None, r: Any = None) -> bool:
    """纯判定（便于测试）：令牌一致 + 无转发头 + 回环/私网来源。"""
    try:
        if any(headers.get(h) for h in _FWD_HEADERS):
            return False
        if not _client_ok(client_host):
            return False
        got = str(headers.get("x-selfheal-token") or "")
        if not got:
            return False
        r = r or await _get_redis()
        want = str(await r.get(TOKEN_KEY) or "")
        if not want:
            await ensure_token(r)       # 令牌丢了（Redis 被清）→ 补一个，本次照拒
            return False
        return hmac.compare_digest(got.encode(), want.encode())
    except Exception:  # noqa: BLE001 判不了 = 拒
        return False


async def internal_guard(request: Any) -> None:
    """FastAPI 端点内调用：不过 → 403（不说明原因·不给探测者信息）。"""
    from fastapi import HTTPException
    host = getattr(getattr(request, "client", None), "host", None)
    if not await check_internal(request.headers, host):
        raise HTTPException(status_code=403, detail="forbidden")


# ── 留痕 ──
async def note(kind: str, did: str, n: int = 1, r: Any = None) -> None:
    """记一笔自愈动作：计数（随签名上报给中央）+ 本机日志。绝不抛。"""
    try:
        from poc_pharma.shared import error_signatures
        r = r or await _get_redis()
        await error_signatures.bump("selfheal", kind, n, r=r)
        await r.lpush(LOG_KEY, json.dumps({"ts": int(time.time()), "kind": kind, "did": str(did)[:300]},
                                          ensure_ascii=False))
        await r.ltrim(LOG_KEY, 0, LOG_KEEP - 1)
    except Exception:  # noqa: BLE001
        pass


async def recent_log(limit: int = 50, r: Any = None) -> list[dict[str, Any]]:
    try:
        r = r or await _get_redis()
        return [json.loads(x) for x in (await r.lrange(LOG_KEY, 0, max(1, limit) - 1) or [])]
    except Exception:  # noqa: BLE001
        return []


async def _rate_ok(r: Any, action: str) -> bool:
    try:
        return bool(await r.set(f"selfheal:last:{action}", str(int(time.time())), nx=True,
                                ex=int(_MIN_INTERVAL.get(action, 300))))
    except Exception:  # noqa: BLE001
        return False


# ── ① 音视频转写 ──
async def act_kb_media(r: Any) -> dict[str, Any]:
    """孤儿清点（重排一次在 kb_media 内部完成并自己留痕）；这里只汇报本次清点的结果。"""
    from poc_pharma.shared import kb_media
    before = kb_media.REQUEUED_TOTAL
    n = await kb_media.sweep_orphans()
    did: list[str] = []
    requeued = max(0, kb_media.REQUEUED_TOTAL - before)
    if requeued:
        did.append(f"{requeued} 份音视频转写被打断，已自动重新排队")
    failed = max(0, int(n) - requeued)
    if failed:
        did.append(f"{failed} 份音视频转写无法自动恢复，已如实标记失败（老板可重传）")
    return {"did": did}


# ── ② 资料精读 ──
async def act_kb_vision(r: Any) -> dict[str, Any]:
    from poc_pharma.shared import kb_vision
    res = await kb_vision.recover_orphans()
    did: list[str] = []
    if res["requeued"]:
        did.append(f"{len(res['requeued'])} 份资料精读被打断，已自动重新排队")
        await note("kb_vision_requeue", did[-1], len(res["requeued"]), r=r)
    if res["closed"]:
        did.append(f"{len(res['closed'])} 份资料精读无法自动恢复，已如实标记失败")
        await note("kb_stuck_closed", did[-1], len(res["closed"]), r=r)
    if res["stale"]:
        did.append(f"清理了 {len(res['stale'])} 条停滞的精读进度显示")
    return {"did": did}


# ── ③ 简历补打 ──
_BG_TASKS: set[asyncio.Task[Any]] = set()
_RESUME_RUNNING = False


async def _resume_todo(limit: int = 200) -> list[tuple[Any, int]]:
    """status=error 且「AI 暂时不可用」类（可重打）的候选人：[(企业, 候选人id)]，最近 7 天内的。"""
    from poc_pharma.db.db_client import get_connection
    from poc_pharma.shared import resume_screener
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT c.id, b.enterprise_id, c.error_note, c.result_json FROM resume_candidates c "
            "JOIN resume_batches b ON b.id=c.batch_id WHERE c.status='error' "
            "AND c.created_at > now() - interval '7 days' ORDER BY c.id DESC LIMIT $1", limit)
    out: list[tuple[Any, int]] = []
    for row in rows:
        rj = row["result_json"] or {}
        if isinstance(rj, str):
            try:
                rj = json.loads(rj)
            except Exception:  # noqa: BLE001
                rj = {}
        if resume_screener._show_meta("error", row["error_note"], rj).get("retryable"):
            out.append((row["enterprise_id"], int(row["id"])))
    return out


async def _points_exhausted() -> bool:
    """客户实例：问中央自己企业的积分；余额≤0 → 不补打（补打也会被 402 拒，白占队列）。拿不到 → 不拦。"""
    try:
        from poc_pharma.shared import points
        if not points.is_projection_client():
            return False
        st = await points.fetch_central_points_state()
        return st is not None and int(st.get("balance") or 0) <= 0
    except Exception:  # noqa: BLE001
        return False


async def rescore_batch(todo: list[tuple[Any, int]], r: Any) -> dict[str, Any]:
    """按企业分组补打。首份就仍不可用（断粮/AI 故障）→ 立刻停并冷却 1 小时（一份都不多烧）。"""
    from poc_pharma.shared import resume_screener
    from poc_pharma.shared.kb_tool import current_chat_id
    done = 0
    stopped = False
    by_eid: dict[Any, list[int]] = {}
    for eid, cid in todo[:_RESUME_MAX]:
        by_eid.setdefault(eid, []).append(cid)
    from poc_pharma.shared import usage_tracker
    btok = usage_tracker.mark_background()   # 自愈补打是后台：扣分照旧按企业，「成本与用量」里算后台（不算人主动）
    try:
        for eid, cids in by_eid.items():
            tok = current_chat_id.set(f"dash:{int(eid)}:sys") if eid is not None else None
            try:
                for cid in cids:
                    try:
                        res = await resume_screener.rescore_candidate(cid, enterprise_id=eid)
                    except Exception:  # noqa: BLE001
                        res = {"retryable": True}
                    if res.get("retryable"):     # AI 仍不可用（含断粮）→ 后面的一份都不再烧
                        stopped = True
                        break
                    if res.get("ok"):
                        done += 1
            finally:
                if tok is not None:
                    current_chat_id.reset(tok)
            if stopped:
                break
    finally:
        usage_tracker.unmark_background(btok)
    if stopped:
        try:
            await r.set(_RESUME_COOLDOWN_KEY, "1", ex=3600)
        except Exception:  # noqa: BLE001
            pass
    if done:
        await note("resume_rescore", f"{done} 份简历在 AI 恢复后已自动补打分", done, r=r)
    return {"done": done, "stopped": stopped}


async def act_resume(r: Any) -> dict[str, Any]:
    global _RESUME_RUNNING
    if _RESUME_RUNNING:
        return {"did": [], "skipped": "上一轮补打还在进行"}
    if await r.exists(_RESUME_COOLDOWN_KEY):
        return {"did": [], "skipped": "AI 暂不可用，冷却中"}
    if await _points_exhausted():
        return {"did": [], "skipped": "积分已用完，不补打"}
    todo = await _resume_todo()
    if not todo:
        return {"did": []}

    async def _bg() -> None:
        global _RESUME_RUNNING
        _RESUME_RUNNING = True
        try:
            await rescore_batch(todo, r)
        except Exception as exc:  # noqa: BLE001
            print(f"[selfheal] 简历补打失败: {type(exc).__name__}")
        finally:
            _RESUME_RUNNING = False
    t = asyncio.get_running_loop().create_task(_bg())
    _BG_TASKS.add(t)
    t.add_done_callback(_BG_TASKS.discard)
    n = min(len(todo), _RESUME_MAX)
    return {"did": [f"开始在后台补打 {n} 份之前因 AI 暂时不可用没打出分的简历"]}


# ── ④ 过期锁 ──
async def act_locks(r: Any) -> dict[str, Any]:
    fixed = 0
    for prefix, ttl in LOCK_TTLS.items():
        async for key in r.scan_iter(match=f"{prefix}*"):
            k = str(key)
            try:
                if int(await r.ttl(k)) == -1:
                    await r.expire(k, int(ttl))
                    fixed += 1
            except Exception:  # noqa: BLE001
                continue
    did: list[str] = []
    if fixed:
        did.append(f"{fixed} 个后台任务锁丢了过期时间，已补回（到点自动释放）")
        await note("lock_fix", did[-1], fixed, r=r)
    return {"did": did}


# ── ⑤ 定时任务失败重试 ──
_SCHED_CLEAN: set[str] = set()


async def sched_mark_failed(agent: str, job_id: str, err_type: str, r: Any = None) -> None:
    """定时任务失败：记 {ts, err, retried_at}——已经重试过的那一串保留 retried_at（不再重试）。"""
    field = f"{agent}:{job_id}"
    _SCHED_CLEAN.discard(field)
    try:
        r = r or await _get_redis()
        cur = await r.hget(SCHED_FAILED_KEY, field)
        prev = json.loads(cur) if cur else {}
        rec: dict[str, Any] = {"ts": int(time.time()), "err": str(err_type)[:60]}
        if prev.get("retried_at"):
            rec["retried_at"] = prev["retried_at"]
        await r.hset(SCHED_FAILED_KEY, field, json.dumps(rec))
    except Exception:  # noqa: BLE001
        pass


async def sched_mark_ok(agent: str, job_id: str, r: Any = None) -> None:
    """成功即结束这一串失败。每个任务每个进程只真正碰一次 Redis（之后只在失败过时才碰）。"""
    field = f"{agent}:{job_id}"
    if field in _SCHED_CLEAN:
        return
    try:
        r = r or await _get_redis()
        await r.hdel(SCHED_FAILED_KEY, field)
        _SCHED_CLEAN.add(field)
    except Exception:  # noqa: BLE001
        pass


async def retry_failed_jobs(agent: str, scheduler: Any, r: Any = None, *,
                            now: float | None = None, soon_sec: int = 900) -> dict[str, Any]:
    """同事服务内调用：本 agent 失败且未重试过、24 小时内、任务还在的 → 置 retried_at 后在后台跑一次。

    下次计划运行就在 15 分钟内的不重试（马上就会再跑一遍，重试只会和它撞车）。"""
    r = r or await _get_redis()
    t = float(now if now is not None else time.time())
    retried: list[str] = []
    skipped: list[str] = []
    rows = await r.hgetall(SCHED_FAILED_KEY) or {}
    for field, raw in rows.items():
        a, _, job_id = str(field).partition(":")
        if a != agent:
            continue
        try:
            rec = json.loads(raw) or {}
        except Exception:  # noqa: BLE001
            continue
        if rec.get("retried_at") or t - float(rec.get("ts") or 0) > 86400:
            continue
        job = scheduler.scheduler.get_job(job_id) if scheduler else None
        if job is None:
            continue
        nrt = getattr(job, "next_run_time", None)
        try:
            if nrt is not None and nrt.timestamp() - t < soon_sec:
                skipped.append(job_id)
                continue
        except Exception:  # noqa: BLE001
            pass
        rec["retried_at"] = int(t)
        await r.hset(SCHED_FAILED_KEY, str(field), json.dumps(rec))
        task = asyncio.get_running_loop().create_task(job.func())
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)
        retried.append(job_id)
    return {"agent": agent, "retried": retried, "skipped_soon": skipped}


_AGENTS = ("orchestrator", "sales", "client", "cockpit", "secretary", "constant")


def _agent_bases() -> list[str]:
    raw = os.getenv("SELFHEAL_AGENT_BASES", "").strip()
    if raw:
        return [b.strip().rstrip("/") for b in raw.split(",") if b.strip()]
    return [f"http://{a}:8000" for a in _AGENTS]


async def act_sched(r: Any, *, transport: Any = None) -> dict[str, Any]:
    tok = await ensure_token(r)
    if not tok:
        return {"did": [], "skipped": "令牌不可用"}
    import httpx
    did: list[str] = []
    total = 0
    async with httpx.AsyncClient(timeout=8, transport=transport) as c:
        for base in _agent_bases():
            try:
                resp = await c.post(f"{base}/internal/scheduler/retry-failed",
                                    headers={"X-Selfheal-Token": tok})
                if resp.status_code != 200:
                    continue
                d = resp.json() or {}
                n = len(d.get("retried") or [])
                if n:
                    total += n
                    did.append(f"{d.get('agent') or base} 的 {n} 个定时任务上次失败，已自动重试一次")
            except Exception:  # noqa: BLE001 某个同事服务连不上 → 跳过（哨兵会管它的健康）
                continue
    if total:
        await note("sched_retry", "；".join(did), total, r=r)
    return {"did": did}


# ── ⑥ 模型下载续传 ──
async def act_model_fetch(r: Any) -> dict[str, Any]:
    from poc_pharma.shared import model_fetch
    if not model_fetch.enabled():
        return {"did": [], "skipped": "未启用"}
    prog = await model_fetch.progress()
    if model_fetch.needs_kick(prog) and model_fetch.kick():
        msg = "本机识别模型下载中断/停滞，已唤醒立即续传"
        await note("model_fetch_kick", msg, r=r)
        return {"did": [msg]}
    return {"did": []}


_ACT = {"kb_media": act_kb_media, "kb_vision": act_kb_vision, "resume": act_resume,
        "locks": act_locks, "sched": act_sched, "model_fetch": act_model_fetch}


async def run(actions: list[str] | None = None, *, force: bool = False, r: Any = None) -> dict[str, Any]:
    """跑一趟。actions=None → 全部；未知动作名 → ValueError（端点回 400）。force=跳过限频（测试/手动）。"""
    names = list(actions) if actions else list(ACTIONS)
    bad = [a for a in names if a not in ACTIONS]
    if bad:
        raise ValueError(f"unknown action: {','.join(bad)[:80]}")
    r = r or await _get_redis()
    results: list[dict[str, Any]] = []
    for a in names:
        if not force and not await _rate_ok(r, a):
            results.append({"action": a, "did": [], "skipped": "限频"})
            continue
        try:
            res = await asyncio.wait_for(_ACT[a](r), timeout=30)
        except Exception as exc:  # noqa: BLE001 单个动作出错不影响其它动作
            res = {"did": [], "skipped": f"出错:{type(exc).__name__}"}
        results.append({"action": a, **res})
    return {"ok": True, "results": results, "did_any": any(x.get("did") for x in results)}
