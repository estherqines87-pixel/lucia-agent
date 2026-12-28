"""知识库自测：AI 读这家企业的资料自动出题 → 跑检索 → 给分。

为什么不用固定题库：每家企业资料不同，固定题只对一家准。这里按**这家自己的 KB 内容**生成
~N 道"客户/员工真会问"的题（每题标好答案在哪篇），再跑检索看能不能命中 → recall@k + MRR。
每接一家新企业，自动给它出题自测，当场知道这家知识库准不准。

价格红线正交：只评"找得准不准"，不碰价格。LLM 出题失败的源跳过。防手抖：Redis 锁。
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

_N = int(os.getenv("KB_SELFTEST_QUESTIONS", "200"))     # 目标出题数（就是要 200 道·后台异步跑+前端轮询进度，不再受公网 100s 上限约束）
_PER_SOURCE = int(os.getenv("KB_SELFTEST_PER_SOURCE", "4"))  # 每篇资料出几题
_GEN_CONCURRENCY = int(os.getenv("KB_SELFTEST_GEN_CONCURRENCY", "8"))  # 出题并发上限(篇多时别一口气全冲LLM)
_TOP_K = int(os.getenv("KB_SELFTEST_TOPK", "3"))
_SRC_CLIP = 2500
_DEADLINE = float(os.getenv("KB_SELFTEST_DEADLINE", "40"))
# 出题=每篇一发 LLM，没上限时几千篇的库一轮自测就是几千次调用（钱+时长双爆）。超上限只对前 N 篇出题（按名字序·确定性），
# 覆盖缺口由 coverage_note 如实亮出、绝不装全测。
_MAX_SOURCES = int(os.getenv("KB_SELFTEST_MAX_SOURCES", "300"))

_SYS = content_text("knowledge.self_test_sys")


def _model() -> str:
    from poc_pharma.shared.model_registry import default_model, effective_model
    return effective_model(default_model())


async def _gen_for_source(client: Any, name: str, text: str, k: int) -> list[dict[str, str]]:
    try:
        resp = await asyncio.wait_for(
            client.messages.create(
                model=_model(), max_tokens=600, system=_SYS.format(k=k),
                messages=[{"role": "user", "content": f"【资料：{name}】\n{text[:_SRC_CLIP]}"}]),
            timeout=_DEADLINE)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "kb_self_test")   # 补计费
        raw = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text").strip()
        if raw.startswith("```"):
            raw = raw.split("```", 2)[1].lstrip("json").strip() if "```" in raw[3:] else raw.strip("`")
        qs = json.loads(raw)
        return [{"q": str(q).strip(), "source": name} for q in qs if str(q).strip()][:k]
    except Exception:  # noqa: BLE001 单篇出题失败 → 跳过
        return []


async def generate_questions(scope: str, *, n: int = _N, anthropic_client: Any = None,
                             progress_cb: Any = None) -> list[dict[str, str]]:
    """按 scope 下的资料自动出题，**每篇资料都至少被出到 1 题**。返回 [{q, source}]。

    普查#10：原来 `LIMIT n//_PER_SOURCE`(=50) 且无 ORDER BY——传 200 篇只有 Postgres 随机挑的50 篇被出过题，剩 150 篇零
    覆盖、200 题全中照样让上线闸③亮绿灯（直顶 硬要求③「知识库百分百没问题才能上线」）。改法：不再按篇数裁剪，篇多时**
    摊薄每篇题数**（总题量≈n），结尾也不再 [:n] 尾切（那一刀会把排在后面的资料的题整篇切没）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        srcs = await conn.fetch(
            "SELECT source_name, string_agg(text, ' ' ORDER BY chunk_idx) AS body "
            "FROM kb_chunks WHERE chat_id=$1 AND superseded IS NOT TRUE "  # 遗忘分区不出题(KB2.0)
            "GROUP BY source_name ORDER BY source_name", scope)
    if not srcs:
        return []
    # 经验沉淀/研究沉淀是系统自产内容——拿它们出题=自考自答，污染「客户资料检索质量」这个口径。只考真实上传资料。
    try:
        from poc_pharma.shared import soul_evolution as _se
        srcs = [s for s in srcs
                if not _se.is_experience_source(source_name=s["source_name"])
                and not _se.is_research_source(s["source_name"])]
    except Exception:  # noqa: BLE001 - 判定层异常 → 不过滤（保持出题能力）
        pass
    if not srcs:
        return []
    if len(srcs) > _MAX_SOURCES:
        srcs = srcs[:_MAX_SOURCES]
    per = max(1, min(_PER_SOURCE, n // len(srcs)))   # 摊薄但每篇 ≥1 题
    client = anthropic_client
    if client is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        client = AsyncAnthropic(internal=True)   # 自测出题非真人对话，不进对话日志
    sem = asyncio.Semaphore(max(1, _GEN_CONCURRENCY))
    done_cnt = 0

    async def _one(s: Any) -> list[dict[str, str]]:
        nonlocal done_cnt
        async with sem:
            r = await _gen_for_source(client, s["source_name"], s["body"] or "", per)
        # 出题期原来全程无进度心跳——大库出题 >5 分钟锁自然过期，第二个人一点又并行跑一轮。每 10 篇上报一次（_set_progress 顺手
        # 给锁续期），出题多久锁就活多久。
        done_cnt += 1
        if progress_cb is not None and (done_cnt % 10 == 0 or done_cnt == len(srcs)):
            try:
                await progress_cb(done_cnt, len(srcs))
            except Exception:  # noqa: BLE001 - 进度上报失败不影响出题
                pass
        return r

    batches = await asyncio.gather(*[_one(s) for s in srcs], return_exceptions=True)
    out: list[dict[str, str]] = []
    for b in batches:
        if isinstance(b, list):
            out.extend(b)
    return out


async def _sources_total(scope: str) -> int:
    """scope 下在役资料篇数（覆盖率分母）。失败回 -1=未知，绝不冒充 0。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT DISTINCT source_name FROM kb_chunks "
                "WHERE chat_id=$1 AND superseded IS NOT TRUE", scope)
        # 分母与出题同口径：沉淀件不算（否则覆盖率永远到不了 100%，注释见 generate_questions）
        try:
            from poc_pharma.shared import soul_evolution as _se
            return sum(1 for r in rows
                       if not _se.is_experience_source(source_name=r["source_name"])
                       and not _se.is_research_source(r["source_name"]))
        except Exception:  # noqa: BLE001
            return len(rows)
    except Exception:  # noqa: BLE001
        return -1


async def run_eval(scope: str, questions: list[dict[str, str]], top_k: int = _TOP_K,
                   progress_cb: Any = None) -> dict[str, Any]:
    """跑检索评测：每题查 scope，看期望来源在不在 top_k → recall@k + MRR。

    misses 带详情（题目/答案在哪篇/实际检索到了哪几篇）——客户要能看到"没命中的是什么情况"。
    progress_cb(done, total, hit) 每题回调一次（异步进度上报用，可为 None）。
    """
    from poc_pharma.shared import knowledge_base as kb
    if not questions:
        return {"recall": 0.0, "mrr": 0.0, "n": 0, "misses": [], "judge_used": 0}
    hit, rr, misses = 0, 0.0, []
    judge_used = 0
    judge_rescued = 0   # 快速判断认为「检索到的资料其实能答」的未命中题（只提示·不计入 recall）
    total = len(questions)
    for idx, item in enumerate(questions):
        try:
            hits = await kb.search(scope, item["q"], top_k=top_k)
        except Exception:  # noqa: BLE001
            hits = []
        rank = next((i + 1 for i, h in enumerate(hits) if h.get("source_name") == item["source"]), 0)
        # 快速判断判题：期望来源没进 top_k 时，问一句「检索到的别的资料能不能答上」。明确能答 → 算命中（别的篇也写了答案＝客户
        # 问得到·不该误报「查不到」）；明确不能/拿不准→ 照旧按名次判（原路径逐字节不变）。MRR 只记期望来源的名次，判题救回的不
        # 加分（不虚高）。
        verdict = None
        if not rank and hits:
            try:
                from poc_pharma.shared.judge_slots import selftest_answerable
                material = "\n---\n".join(str(h.get("text") or "")[:1500] for h in hits[:top_k])
                verdict = await selftest_answerable(item["q"], material)
            except Exception:  # noqa: BLE001 判断层非承重
                verdict = None
            if verdict is not None:
                judge_used += 1
        if rank:
            hit += 1
            rr += 1.0 / rank
        else:
            # 快速判断说「资料其实能答」只做提示、不算命中（上线闸③读 recall——判断模型只许让系统更严，不许放宽上线门槛）
            if verdict is True:
                judge_rescued += 1
            got = [str(h.get("source_name") or "") for h in hits[:top_k]]
            misses.append({"q": item["q"], "expected": item["source"], "got": got})
        if progress_cb is not None:
            try:
                await progress_cb(idx + 1, total, hit)
            except Exception:  # noqa: BLE001 - 进度上报失败不影响评测
                pass
    n = len(questions)
    return {"recall": round(hit / n, 3), "mrr": round(rr / n, 3), "n": n,
            "hit": hit, "misses": misses[:60], "judge_used": judge_used, "judge_rescued": judge_rescued}


async def recheck_one(scope: str, q: str, expected: str, top_k: int = _TOP_K) -> dict[str, Any]:
    """单题复测：点未命中列表里某题 → 立刻重跑检索、看现在命中没有。资料补传/改密级后不用重跑 200 题全量，点一下就知道这题好
    没好。"""
    from poc_pharma.shared import knowledge_base as kb
    try:
        hits = await kb.search(scope, q, top_k=top_k)
    except Exception:  # noqa: BLE001
        hits = []
    rank = next((i + 1 for i, h in enumerate(hits)
                 if h.get("source_name") == expected), 0)
    return {"q": q, "expected": expected, "hit": bool(rank), "rank": rank,
            "got": [str(h.get("source_name") or "") for h in hits[:top_k]]}


def _prog_key(eid: int | None) -> str:
    return f"kbselftest:prog:{eid}"


async def _set_progress(eid: int | None, payload: dict[str, Any], ttl: int = 240) -> None:
    # 运行中进度 TTL 从 1800→240s——任务活着每≤5题就刷新(远快于240s)；进程重启任务死了, 4 分钟后进度键自灭,POST 不再被残留
    # phase=eval 卡住 30 分钟。done/error 调用方显式传更长/更短 ttl。
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        await r.set(_prog_key(eid), json.dumps(payload, ensure_ascii=False), ex=ttl)
    except Exception:  # noqa: BLE001
        pass
    await _touch_lock(eid)   # 心跳：每次写进度顺手给锁续期（任务活着锁就不会过期）


async def get_progress(eid: int | None) -> dict[str, Any] | None:
    """当前自测进度（没在跑/已过期 → None）。前端轮询用。"""
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        raw = await r.get(_prog_key(eid))
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None


async def self_test(
    scope: str, *, enterprise_id: int | None = None, n: int = _N, top_k: int = _TOP_K,
    created_by: str = "", anthropic_client: Any = None, _locked: bool = False,
) -> dict[str, Any]:
    """一键自测：按 scope 资料出题 → 跑检索 → 存分数+未命中详情 → 返回。防手抖锁。

    进度全程写 Redis（phase=gen 出题中 / eval 第x/n题 / done|error）——异步模式下前端轮询它。
    `_locked=True`：调用方（start_async）已抢到锁，这里不再重复抢，但仍负责 finally 释放。
    """
    if not _locked and not await _lock(enterprise_id):
        return {"note": "正在自测中，请稍候"}
    try:
        await _set_progress(enterprise_id, {"phase": "gen", "done": 0, "total": n})

        async def _gen_cb(done: int, total: int) -> None:
            await _set_progress(enterprise_id, {"phase": "gen", "done": done, "total": total})

        qs = await generate_questions(scope, n=n, anthropic_client=anthropic_client,
                                      progress_cb=_gen_cb)
        if not qs:
            await _set_progress(enterprise_id, {"phase": "error", "error": "该知识库还没有资料可出题，请先建库"}, ttl=120)
            return {"error": "该知识库还没有资料可出题，请先建库", "n": 0}

        async def _cb(done: int, total: int, hit: int) -> None:
            if done % 5 == 0 or done == total:   # 每5题上报一次，别刷爆 Redis
                await _set_progress(enterprise_id, {"phase": "eval", "done": done, "total": total, "hit": hit})

        await _set_progress(enterprise_id, {"phase": "eval", "done": 0, "total": len(qs), "hit": 0})
        res = await run_eval(scope, qs, top_k=top_k, progress_cb=_cb)
        # 普查#10 回执带覆盖率：测了几篇/共几篇。出题失败的篇如实亮出来，别让"200 题全中"
        # 冒充"全库都测过"。分母查失败(-1)=未知，也如实标，绝不装满分。
        _total = await _sources_total(scope)
        _covered = len({q.get("source") for q in qs if q.get("source")})
        res["sources_total"] = _total
        res["sources_covered"] = _covered
        if _total >= 0 and _covered < _total:
            if _total > _MAX_SOURCES:
                res["coverage_note"] = (
                    f"共 {_total} 篇资料，单轮最多对 {_MAX_SOURCES} 篇出题，本轮实际测到 {_covered} 篇"
                    "——大库建议分库自测，或联系管理员调大单轮篇数上限")
            else:
                res["coverage_note"] = f"共 {_total} 篇资料，本轮 {_covered} 篇被出到题，{_total - _covered} 篇出题失败未被测到——建议重跑或检查这些资料"
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            # 幂等补列：未命中详情持久化（老库自动补，失败不阻塞打分入库）
            try:
                await conn.execute("ALTER TABLE kb_self_tests ADD COLUMN IF NOT EXISTS detail_json TEXT")
            except Exception:  # noqa: BLE001
                pass
            await conn.execute(
                "INSERT INTO kb_self_tests(enterprise_id, scope, n_questions, top_k, recall, mrr, created_by, detail_json) "
                "VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
                enterprise_id, scope, res["n"], top_k, res["recall"], res["mrr"], created_by or None,
                json.dumps({"misses": res.get("misses", []), "hit": res.get("hit", 0),
                            "judge_used": res.get("judge_used", 0),
                            "sources_total": res.get("sources_total"),
                            "sources_covered": res.get("sources_covered")}, ensure_ascii=False))
        await _set_progress(enterprise_id, {"phase": "done", "recall": res["recall"], "n": res["n"],
                                            "sources_total": res.get("sources_total"),
                                            "sources_covered": res.get("sources_covered")}, ttl=300)
        return {"ok": True, "scope": scope, **res, "top_k": top_k}
    except Exception as exc:  # noqa: BLE001 - 后台任务里跑，必须自己收尾进度
        await _set_progress(enterprise_id, {"phase": "error", "error": f"自测异常：{type(exc).__name__}"}, ttl=120)
        raise
    finally:
        await _release(enterprise_id)


_BG_TASKS: set[Any] = set()   # 保存后台任务引用（asyncio.create_task 无引用可能被 GC 掐掉）


async def start_async(scope: str, *, enterprise_id: int | None = None, n: int = _N,
                      created_by: str = "") -> dict[str, Any]:
    """后台启动自测（立即返回·前端轮询 get_progress/last_result）。200 题不再受公网 100s 上限约束。

    **先抢锁再 spawn**——抢不到就诚实回 started=False（原来无脑回 started=True，而后台任务里抢锁失败的返回值无人消费 →
    用户看到"已启动"却永远没进度，容器重启后残留锁会静默卡住整个锁 TTL）。锁随进度心跳续期（_set_progress→_touch_lock），
    进程死了锁按 _LOCK_TTL 自然过期，不再长期卡人。
    """
    if not await _lock(enterprise_id):
        return {"started": False, "note": "正在自测中，请稍候"}
    task = asyncio.create_task(
        self_test(scope, enterprise_id=enterprise_id, n=n, created_by=created_by, _locked=True))
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
    return {"started": True, "n": n}


async def last_result(enterprise_id: int | None) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    where, params = "", []
    if enterprise_id is not None:
        where = "WHERE enterprise_id = $1 OR enterprise_id IS NULL"
        params = [enterprise_id]
    async with db_client.get_connection() as conn:
        try:
            r = await conn.fetchrow(
                f"SELECT scope, n_questions, top_k, recall, mrr, created_at, detail_json FROM kb_self_tests "
                f"{where} ORDER BY created_at DESC LIMIT 1", *params)
        except Exception:  # noqa: BLE001 - 老库无 detail_json 列 → 降级不带详情
            r = await conn.fetchrow(
                f"SELECT scope, n_questions, top_k, recall, mrr, created_at, NULL AS detail_json FROM kb_self_tests "
                f"{where} ORDER BY created_at DESC LIMIT 1", *params)
    if r is None:
        return None
    detail: dict[str, Any] = {}
    try:
        detail = json.loads(r["detail_json"]) if r["detail_json"] else {}
    except Exception:  # noqa: BLE001
        pass
    return {"scope": r["scope"], "n": r["n_questions"], "top_k": r["top_k"],
            "recall": r["recall"], "mrr": r["mrr"],
            "hit": detail.get("hit"), "misses": detail.get("misses", []),
            "sources_total": detail.get("sources_total"),        # 普查#10：覆盖率进回执
            "sources_covered": detail.get("sources_covered"),
            "judge_used": int(detail.get("judge_used") or 0),
            "at": r["created_at"].isoformat() if r["created_at"] else None}


_LOCK_OWNER: dict[str, str] = {}   # eid → 本进程持锁 token（属主校验·防误删他人锁）
# 锁 TTL 短（5 分钟）+ **随进度心跳续期**（_touch_lock）。任务活着就一直续（每≤5 题/每阶段刷一次，远快于 5 分钟）；进程
# 被 rebuild 杀掉 → 没人续 → 5 分钟后锁自灭，用户能重跑。反面教材（本轮踩过）：为覆盖 200 题耗时把锁设成 3600s 死 TTL →
# 重启后残留锁静默卡人整整 1 小时。
_LOCK_TTL = int(os.getenv("KB_SELFTEST_LOCK_TTL", "300"))


async def _lock(eid: int | None) -> bool:
    try:
        import secrets

        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        tok = secrets.token_hex(8)
        ok = bool(await r.set(f"kbselftest:lock:{eid}", tok, nx=True, ex=_LOCK_TTL))
        if ok:
            _LOCK_OWNER[str(eid)] = tok
        return ok
    except Exception:  # noqa: BLE001
        return True


async def _touch_lock(eid: int | None) -> None:
    """续期本进程持有的锁（任务活着的心跳）。不是自己的锁/无锁 → 什么都不做。"""
    tok = _LOCK_OWNER.get(str(eid), "")
    if not tok:
        return
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        if (await r.get(f"kbselftest:lock:{eid}") or "") == tok:
            await r.expire(f"kbselftest:lock:{eid}", _LOCK_TTL)
    except Exception:  # noqa: BLE001 - 续期失败不影响跑（最坏是锁提前过期）
        pass


async def _release(eid: int | None) -> None:
    # 属主校验——只删自己持有的锁（无校验时任务A收尾会误删任务B的锁,放大重叠窗口）
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        mine = _LOCK_OWNER.pop(str(eid), "")
        cur = await r.get(f"kbselftest:lock:{eid}")
        if not mine or (cur or "") == mine:
            await r.delete(f"kbselftest:lock:{eid}")
    except Exception:  # noqa: BLE001
        pass
