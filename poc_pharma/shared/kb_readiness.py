"""知识库就绪闸：自测未命中必须逐条处理，且有效分数必须 100。

**为什么两道一起要**：只看分数 → 老板不知道差在哪；只看"处理完" → 可能处理得敷衍。
两个一起才有意义：**每一条没答上的题都得有个交代，交代完分数自然是 100。**

**死结与解法**：自测题是 AI 从资料里出的，难免有几道本来就没标准答案（从一句话里编了个
细节问题）。若"不适用"的题仍算分母里的失败，100 分永远拿不到 = 永远上不了线。
故：标了"不适用"的题**从分母剔除**，两道闸自然合一、可达成。

**防放水两道**（不然 100 分可以靠把题都标掉凑出来）：
1. 每条"不适用"必须逐条点 + 留痕（谁标的、哪道题、什么时候）——可追溯；
2. 剔除比例超过阈值（默认 20%）→ `over_dismiss=True`，界面警告 + 上线闸不放行。

价格红线正交：本模块只读自测分数与题面，绝不碰价格/红线判定。
"""
from __future__ import annotations

import hashlib
import os
from typing import Any

_KEY = "settings:kb_selftest_dismissed"     # 老板标了"不适用"的题（按题面哈希）
_MAX_DISMISS_RATIO = 0.20                   # 剔除比例警戒线
_MAX_DISMISS = 500                          # 单次操作条数上限（防灌爆）


def _ratio_cap() -> float:
    try:
        v = float(str(os.getenv("KB_DISMISS_MAX_RATIO", "")).strip() or _MAX_DISMISS_RATIO)
    except Exception:  # noqa: BLE001
        return _MAX_DISMISS_RATIO
    return v if 0 < v < 1 else _MAX_DISMISS_RATIO


def qid(question: str) -> str:
    """题面 → 稳定短哈希。用哈希而不是原文当键：题面可能很长/含特殊字符。"""
    return hashlib.sha256((question or "").strip().encode("utf-8")).hexdigest()[:16]


async def _redis() -> Any:
    import redis.asyncio as aioredis
    return aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                             decode_responses=True, socket_connect_timeout=2, socket_timeout=2)


def _key(eid: int | None) -> str:
    """键。**只在多租户中央栈下按企业分开**——单租户客户机恒用裸键，免得不同调用方
    （无参的后台任务 vs 传 eid 的看板）读写两把不同的键。多租户下按企业隔离。"""
    try:
        from poc_pharma.shared.tenant import is_multi_tenant_sync
        if is_multi_tenant_sync() and eid is not None:
            return f"{_KEY}:{int(eid)}"
    except Exception:  # noqa: BLE001
        pass
    return _KEY


async def _dismissed(eid: int | None) -> set[str]:
    try:
        r = await _redis()
        return {str(x) for x in await r.smembers(_key(eid)) if str(x)}
    except Exception:  # noqa: BLE001 读不到 → 空集（宁可认为"还没处理"，不放水）
        return set()


def _miss_text(m: Any) -> str:
    """未命中项可能是字符串，也可能是 {question:...} 这类结构——统一取题面。"""
    if isinstance(m, dict):
        for k in ("question", "q", "text", "title"):
            v = m.get(k)
            if v:
                return str(v)
        return str(m)
    return str(m or "")


async def status(eid: int | None = None) -> dict[str, Any]:
    """自测就绪状态。**没跑过自测 = 没就绪**（不是"通过"——不能靠"没测"混过闸）。"""
    from poc_pharma.shared import kb_self_test
    try:
        last, readable = await kb_self_test.last_result(eid), True
    except Exception:  # noqa: BLE001
        last, readable = None, False
    if not readable:
        # **读不到 ≠ 确定没测**：DB 抖/老库无表时不能把老板锁在门外（fail-open，如实说明）
        return {"tested": False, "ok": True, "unknown": True, "n": 0, "hit": 0, "misses": [],
                "dismissed": 0, "effective_recall": 0.0, "over_dismiss": False,
                "hint": "暂时读不到自测记录，稍后再看"}
    if not last or not last.get("n"):
        # 查得到、但一条记录都没有 = **确定没测过** → 不放行（不能靠"没测"混过闸）
        return {"tested": False, "ok": False, "n": 0, "hit": 0, "misses": [],
                "dismissed": 0, "effective_recall": 0.0, "over_dismiss": False,
                "hint": "还没跑过知识库自测，先跑一次"}

    done = await _dismissed(eid)
    raw = last.get("misses") or []
    misses = []
    for m in raw:
        q = _miss_text(m)
        misses.append({"id": qid(q), "question": q, "dismissed": qid(q) in done,
                       **({"detail": m} if isinstance(m, dict) else {})})
    n = int(last.get("n") or 0)
    hit = int(last.get("hit") if last.get("hit") is not None else round(float(last.get("recall") or 0) * n))
    n_dis = sum(1 for m in misses if m["dismissed"])
    denom = max(n - n_dis, 0)
    eff = (hit / denom) if denom > 0 else 0.0     # 全被标掉 → 0，不是 1（防"全标不适用"凑满分）
    unhandled = [m for m in misses if not m["dismissed"]]
    over = (n > 0 and n_dis / n > _ratio_cap())
    # 分数没到 100，但未命中清单又是空/不全（老库没有 detail_json；或 misses 被上游截断到 60 条）→ 老板被拦住却一件可做的事
    # 都没有，而提示还写着「自测已通过」。这种"对不上账"的情况必须**说实话并指出唯一出路**：重跑一次自测。
    missing_detail = eff < 1.0 and len(unhandled) < (n - hit)
    try:
        stale = await _is_stale(last)
    except Exception:  # noqa: BLE001 判不出来就当"没测过"——闸宁可拦住，绝不静默放行
        stale = "自测记录核对失败，无法确认是不是针对当前知识库——请重新跑一次自测"
    ok = (not unhandled) and denom > 0 and eff >= 1.0 and not over and not missing_detail and not stale
    notes = []
    if unhandled:
        notes.append(f"{len(unhandled)} 道题还没答上，逐条补资料或标「不适用」")
    if missing_detail:
        notes.append(f"这次自测有 {n - hit} 道没答上，但系统没能把题目全列出来——请重新跑一次自测")
    if over:
        notes.append(f"标了「不适用」的题超过 {int(_ratio_cap() * 100)}%，先确认资料是不是没传齐")
    if denom <= 0:
        notes.append("题目全被标成「不适用」，等于没测")
    if stale:
        notes.append(stale)
    # 这道闸的隐含门槛是「至少 80% 的题一次命中」——`ok` 同时要求有效分 100 且「不适用」比例不超 20%，两条一乘就是它。界面上
    # 原来一个字都没说，老板会在"补资料 → 自测过期 → 重跑 → 还是不过"里空转。把门槛明说出来。
    if not ok and (unhandled or over):
        notes.append(f"这道关要求：没答上的题逐条补资料或标「不适用」，"
                     f"且标「不适用」的不超过 {int(_ratio_cap() * 100)}%")
    return {"tested": True, "ok": ok, "n": n, "hit": hit, "misses": misses,
            "dismissed": n_dis, "effective_recall": round(eff, 4), "over_dismiss": over,
            "at": last.get("at"), "scope": last.get("scope"), "stale": bool(stale),
            "hint": " · ".join(notes) if notes else "自测已通过（未命中项已全部处理）"}


_MIN_QUESTIONS = int(os.getenv("KB_SELFTEST_MIN_N", "20"))


async def _is_stale(last: dict[str, Any]) -> str:
    """自测记录**够不够格代表"知识库百分百没问题"**。不够格 → 返回一句要重跑的理由。

    原来只取最后一行、不看时间/题量/scope——一条两周前的 4 题满分记录就能让第三道闸直接绿灯，而这中间老板可能又传了一堆
    新资料。三条：
    1. **题量太少**没有代表性（默认少于 20 题）；
    2. **自测之后又传过资料**（库里最新一份资料比这次自测还新）→ 测的不是现在这个库；
    3. 记录本身没有时间戳 → 不下"通过"的结论。
    """
    n = int(last.get("n") or 0)
    at = last.get("at")
    scope = str(last.get("scope") or "")

    # 这里原来把两条查询裹在**同一个 try** 里、失败就 `return ""` —— 而第二条传的是 ISO 字符串，asyncpg 拒收（要 datetime）
    # → 每次都抛 → **整个闸被静默跳过、恒判「自测已通过」**。一条 12 天前的 4 题满分记录当场绿灯。闸的两个判据必须各自独立
    # try，任何一条查不到都**不能**顺带把另一条也放过。这个 import 原来**裸在所有 try 之外**——`knowledge_base` 一抛异常就穿
    # 过`status()` 落进 `gate()` 的 `except`，直接 `pass=True` **静默判「自测已通过」**。这正是本文件注释里记着的第 4 轮红
    # （闸的判据必须各自独立兜底）换到了 import 层。
    try:
        from poc_pharma.shared.knowledge_base import human_kind_sql
        human = human_kind_sql()      # 「人传的资料」单一口径（排除 AI 沉淀件，不是只留 file）
    except Exception:  # noqa: BLE001 取不到口径 → 用保守谓词（宁可多算几篇，绝不放行）
        human = "COALESCE(kind,'file') NOT IN ('research', 'experience')"

    n_src = -1
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            # 原来是全库无过滤 COUNT(*)，把**对客库/别的 scope/AI 沉淀件**都算进来 → 下限恒为 20，小知识库「永久上不了线」换个成因
            # 复活。上一版改成 `kind='file'` 又走反了——建库向导入的是 wizard、音视频是 media，于是用这两条路建的库 n_src=0 → 恒判「
            # 测的不是当前知识库」，重跑自测改变不了 kind = **永久红**；而纯向导库若实例里一条 file 都没有，下限又被算成 1 → 一道题
            # 就绿灯。方向必须是**排除 AI 沉淀件**。
            n_src = int(await conn.fetchval(
                f"SELECT COUNT(*) FROM kb_sources WHERE {human} "
                "AND superseded_at IS NULL" + (" AND chat_id=$1" if scope else ""),
                *([scope] if scope else [])) or 0)
    except Exception:  # noqa: BLE001 数不出来 → 用保守下限，**不跳过检查**
        n_src = -1

    # 自测那个库里**一份资料都没有**，而实例里别处有资料 → 这条记录测的不是当前知识库
    #（第4轮实测：最后一条自测跑在 scope='internal'，而资料其实在 internal:{eid} / 别的库里，
    #  下限被算成 1 → 一条 12 天前的 4 题记录照样绿灯）。
    # 出路必须写清楚：光重跑自测跑的还是同一个空 scope，老板会原地打转（第5轮实测过）。
    if n_src == 0:
        try:
            from poc_pharma.db import db_client
            async with db_client.get_connection() as conn:
                total = int(await conn.fetchval(
                    f"SELECT COUNT(*) FROM kb_sources WHERE {human} "
                    "AND superseded_at IS NULL") or 0)
        except Exception:  # noqa: BLE001
            total = 0
        if total > 0:
            return ("这次自测测的不是当前知识库（那个库里没有资料）"
                    "——请先在「知识库」页把资料传进来，再重新跑一次自测")
    # need 原来 = 4×篇数 = **理论最大出题量**（每篇最多出 4 题），余量为零：任何一篇少出一道题就永远补不上，而提示写的是"重
    # 新跑一次"——重跑变不出更多题。打七折留余量，并且保底 3 题（1 题的自测不足以说明任何问题）。
    need = _MIN_QUESTIONS if n_src < 0 else (
        min(_MIN_QUESTIONS, max(3, int(n_src * 4 * 0.7))) if n_src else 3)
    if n < need:
        return (f"这次自测只有 {n} 题（这个库最少要 {need} 题才有代表性）"
                f"——请重新跑一次完整自测；题目出不够时多传几份资料再测")
    if not at:
        return "这条自测记录没有时间，无法确认是不是针对当前知识库——请重新跑一次"

    newer = 0
    try:
        from datetime import datetime

        from poc_pharma.db import db_client
        # asyncpg 不吃字符串（即便写了 ::timestamptz）——必须转成 datetime，否则这条永远抛
        dt = datetime.fromisoformat(str(at))
        async with db_client.get_connection() as conn:
            # 同上：排除的是 AI 沉淀件（否则 AI 每沉淀一次就把自测判过期=重跑死循环），**不能**只保留 file——那样老板自测后又用向导
            # 灌 40 份、传 5 个培训视频，闸③ 仍显示「已通过」，上线的是一个从没测过的库。
            newer = int(await conn.fetchval(
                f"SELECT COUNT(*) FROM kb_sources WHERE created_at > $1 AND {human}"
                + (" AND chat_id=$2" if scope else ""),
                *([dt, scope] if scope else [dt])) or 0)
    except Exception:  # noqa: BLE001 这一条查不到 → 只是不下"过期"结论，上面的题量闸照样生效
        newer = 0
    if newer > 0:
        return f"自测之后又传了 {newer} 份新资料——请重新跑一次自测"
    return ""


async def dismiss(question_ids: list[str], on: bool = True,
                  eid: int | None = None, by: str = "") -> dict[str, Any]:
    """把某几道未命中题标为「不适用」（或撤销）。每次留痕。"""
    ids = [str(q).strip()[:64] for q in (question_ids or []) if str(q or "").strip()][:_MAX_DISMISS]
    if not ids:
        return {"ok": True, "changed": 0}
    try:
        r = await _redis()
        if on:
            await r.sadd(_key(eid), *ids)
        else:
            await r.srem(_key(eid), *ids)
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "暂时存不上，请稍后重试"}
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("kb_selftest_dismiss", on=bool(on), count=len(ids),
                     question_ids=ids[:20], enterprise_id=eid, by=by or "")
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "changed": len(ids), "on": on}


async def reset(eid: int | None = None) -> dict[str, Any]:
    """清空「不适用」标记（重新传了资料、想从头认真过一遍时用）。"""
    try:
        r = await _redis()
        await r.delete(_key(eid))
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "暂时清不掉，请稍后重试"}
    return {"ok": True}


async def gate(eid: int | None = None) -> dict[str, Any]:
    """上线闸的自测这一道。fail-open 仅限**模块自身异常**——"没测过"绝不算通过。"""
    try:
        st = await status(eid)
    except Exception:  # noqa: BLE001
        return {"pass": True, "reason": ""}      # 闸自己坏了不锁死老板
    return {"pass": bool(st["ok"]), "reason": st["hint"],
            "unhandled": [m["question"] for m in st["misses"] if not m["dismissed"]][:20],
            "effective_recall": st["effective_recall"], "over_dismiss": st["over_dismiss"]}


__all__ = ["status", "dismiss", "reset", "gate", "qid"]
