"""语义缓存：重复的事实型问题直接命中缓存，省 LLM 调用与等待。

口径（一字不让）：**只缓存正确合规的，错误的违规的不缓存；配严格失效机制（价格/政策一变立刻清缓存）；不能有任何偏差。
** 据此本模块刻意做窄：

【只进不犯错的窄门——五道准入（put 全过才缓存）】
1. 只缓存「纯查价/查产品」回复：本轮调用的工具 == {query_product}（生成器/分析类
   回复有副作用或时效性，不缓存）；
2. 价格红线安全：回复里出现处方药合规话术 → 不缓存（处方药相关永远现算）；
3. 兜底/报错文案不缓存（「抱歉…」「没接住…」等）；
4. 多模态输入（content_blocks）/反问回放等上下文相关轮次由调用方跳过；
5. 问题里能提取出明确品名（extract_product_term），且命中时**品名必须一致**——
   语义相似度再高，品名不同一律不命中（双保险防「维C/维生素C」级别的误命中）。

【命中判定（get）】先精确归一化哈希（零成本零误差）；未命中再语义：本地 bge 向量
余弦 ≥ SEMCACHE_THRESHOLD（默认 0.97，刻意苛刻）且品名一致。

【严格失效】所有键带版本号 semcache:ver——价格/政策一变，跑
`scripts/flush_semantic_cache.py`（或任何写价格的流程调 bump_version()）即整体作废，
旧缓存永不再被读到。另有 TTL 兜底（默认 4h——改价忘了 flush 最坏 4 小时自动失效）
与条数封顶（超限整体清空重积累）。**规范：将来任何改价格的功能入口必须调 bump_version()**。

【杀开关】FF_SEMCACHE=0 全局关闭。Redis 挂 → fail-open 当无缓存（主链路照常）。

【分人】缓存的是「查产品」的回复——老板/经理问，回复里带出厂价；销售问同一句，查价工具会把出厂价裁掉。原来缓存不分人：
老板问过的价 4 小时内销售问同一句直接拿到出厂价。现在：
- 键按「看不看得到出厂价」分两档（老板/经理/系统=原键逐字节不变；其余员工=`:s` 后缀），两档互不读写；
- 读之前先过一遍能力权限（rbac.can_use("query_product")）——被老板关了「报价与产品资料」的人，缓存一律不给。
- 本轮带了说话人的个人资料或个人记忆（称呼、私事）→ 不读也不写（见 _personalized / _may_personalize）。

【不串前情】键只有「同事 × 版本 × 企业 × 档」，没有人 / 会话维：A 员工在对话中枢里聊了半天客户情况，再问一句「维生素C
片多少钱」，那句回复是带着 A 的前情写的，原来照样写进缓存，4 小时内同企业同档的 B问同一句就直接拿到。现在：对话中枢会
话（`hub_transcript.in_scope` 为真）、或本轮带着非空对话历史的，**不读也不写**（见 _context_bound·调用方把本轮会话号与
历史传进来；没传就按进程内会话号判）。只剩「没有前情的头一句纯查价」能进出缓存。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
from typing import Any

_redis: Any = None

TTL_SECONDS = int(os.environ.get("SEMCACHE_TTL", "14400"))        # 4h(人肉flush纪律靠不住,TTL兜底压到4h)
THRESHOLD = float(os.environ.get("SEMCACHE_THRESHOLD", "0.97"))   # 刻意苛刻
MAX_ENTRIES = int(os.environ.get("SEMCACHE_MAX", "200"))

# 这些文案出现即视为「不正确/不该缓存」（兜底、报错、合规拦截、处方药话术）
_NEVER_CACHE_MARKS = ("抱歉", "没接住", "处理出错", "暂时无法", "资质", "审批", "依规不可", "请勿提供价格",
                      # E6：价格红线替换句按语种出英 / 马后，英 / 马那一版同样不缓存（与 shared/price_patterns.RX_REPLY_MARKS 同一截·有锁）
                      "regulated or sensitive category", "kategori terkawal atau sensitif")


def _enabled() -> bool:
    from poc_pharma.shared.feature_flags import ff

    return ff("SEMCACHE", default=True)


async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis  # 懒导入

        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
        )
    return _redis


def _norm(q: str) -> str:
    return re.sub(r"[\s，。？！,.?!~～　]+", "", (q or "")).lower()


def _h(q: str) -> str:
    return hashlib.sha1(_norm(q).encode("utf-8")).hexdigest()


def _cos(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return dot / (na * nb) if na and nb else 0.0


def _term(question: str) -> str:
    from poc_pharma.agents.sales.capabilities.product_query import extract_product_term

    t = (extract_product_term(question) or "").strip()
    return re.sub(r"[\s，。？！,.?!~～]+", "", t)  # 去标点：「维生素C片？」=「维生素C片」


async def current_version(r: Any) -> str:
    # 默认 "0"：首次 bump 得到 "1" ≠ 默认值 → 失效机制从第一次起就真生效
    return str(await r.get("semcache:ver") or "0")


async def bump_version() -> str:
    """失效机制：价格/政策一变调这个——版本号一跳，全部旧缓存永不再命中。"""
    r = await _get_redis()
    v = await r.incr("semcache:ver:counter")
    await r.set("semcache:ver", str(v))
    return str(v)


def _key(agent: str, ver: str, eid: int | None = None, tier: str = "f") -> str:
    """缓存键。单租户（每台客户机一家）：`semcache:{agent}:{ver}` 一字不变——存量缓存不失效、零成本抖动；多租户（中央栈）：再
    带企业维度 `:e{eid}`（原来 A 企业的查价回复能命中给 B 企业）。tier：f=看得到出厂价（老板/经理/系统·键不变）；s=看
    不到（其余员工·再带 `:s`）。"""
    base = f"semcache:{agent}:{ver}"
    if eid is not None:
        base = f"{base}:e{int(eid)}"
    return base if tier == "f" else f"{base}:s"


def _tier() -> str | None:
    """本轮发起人的缓存档：f / s；判不出 → None（不读不写·宁可现算）。"""
    try:
        from poc_pharma.shared import rbac
        return "f" if rbac.sees_factory_price() else "s"
    except Exception:  # noqa: BLE001
        return None


def _allowed() -> bool:
    """发起人现在还能用「查产品」吗（老板在能力权限里关掉的人，缓存里的答案也不给）。"""
    try:
        from poc_pharma.shared import rbac
        return bool(rbac.can_use("query_product"))
    except Exception:  # noqa: BLE001
        return False


async def _scope() -> tuple[bool, int | None]:
    """本轮缓存归属：返回 (可用, eid)。

    - 单租户 → (True, None)：键与过去逐字节相同；
    - 多租户 → 按 dash:{eid} 会话咽喉 / operator 派生企业（与 db 层 `_resolve_eid` 同一判法）→ (True, eid)；
      派生不出 → (False, None)：**不读不写**（fail-closed·绝不让别家的价格回复串出来）。"""
    try:
        from poc_pharma.shared import tenant
        if not tenant.is_multi_tenant_sync():
            return True, None
        from poc_pharma.shared.kb_tool import current_chat_id
        from poc_pharma.shared.operator_context import get_operator
        eid = await tenant.current_eid(chat_id=current_chat_id.get() or None,
                                       operator=get_operator() or None)
        return (eid is not None), eid
    except Exception:  # noqa: BLE001 - 判不出归属 → 当多租户派生失败处理（不读不写）
        return False, None


_BG: set[Any] = set()  # fire-and-forget 任务引用（防 GC）


def put_async(agent: str, question: str, reply: str, tools_called: set[str], *,
              chat_id: str | None = None, history: Any = None) -> None:
    """写缓存丢后台：首次写会触发 bge 模型加载（可达数十秒），绝不拖累用户回复路径。"""
    if _context_bound(agent, chat_id, history):
        return   # 带前情的回复不写（发起时就判：后台任务里的会话号与这里同一份）
    t = asyncio.get_event_loop().create_task(put(agent, question, reply, tools_called, chat_id=chat_id))
    _BG.add(t)
    t.add_done_callback(_BG.discard)


def _personalized() -> bool:
    """本轮带了「这个人」的东西 → 回复是给这个人的，绝不跨人复用：不读别人的缓存（别人的称呼/格式会串过来），
    也不把自己的写进去（自己的称呼会串给别人）。两样都算：
    ①用户个人偏好（称呼/个人指令·2026-10-11 个人资料批）；
    ②本轮注入了说话人本人的个人记忆（自动记忆个人级·原来只看①，「王总，…」这种回复照样写进缓存，4 小时内同档其他员工问
      同一句直接拿到）。"""
    try:
        from poc_pharma.shared import user_profile
        if user_profile.context_block():
            return True
    except Exception:  # noqa: BLE001
        pass
    try:   # ④本对话带临时口径（组织架构·临时破例）：回复按这个人这个对话的放宽口径写，绝不跨人复用
        from poc_pharma.shared import temp_exceptions
        if temp_exceptions.in_turn():
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import auto_memory
        if auto_memory.personal_injected():
            return True
    except Exception:  # noqa: BLE001
        return False
    # ③本轮注入了说话人本人的个人级相处习惯（同事性格养成·「叫他老王」「回答简短」只对他本人）。运维总闸关 → 恒 False（与原
    # 来一致）。
    try:
        from poc_pharma.shared import colleague_habits
        return colleague_habits.personal_injected()
    except Exception:  # noqa: BLE001
        return False


async def _may_personalize(agent: str) -> bool:
    """读缓存时还没走到注入记忆那一步（sales 先查缓存、后取历史）：这一轮**会不会**带上说话人本人的个人记忆（他有个人条目、又
    不是群会话/多人共用的对接）。会 / 判不出 → True（不读·宁可现算）。个人级相处习惯同一口径（运维总闸关 → 那一项恒
    False=与原来一致）。"""
    try:
        from poc_pharma.shared import auto_memory
        from poc_pharma.shared.kb_tool import current_chat_id
        if await auto_memory.personal_possible(agent, current_chat_id.get() or None):
            return True
    except Exception:  # noqa: BLE001
        return True
    try:
        from poc_pharma.shared import colleague_habits
        from poc_pharma.shared.kb_tool import current_chat_id
        return await colleague_habits.personal_possible(agent, current_chat_id.get() or None)
    except Exception:  # noqa: BLE001
        return True


def _context_bound(agent: str, chat_id: str | None = None, history: Any = None) -> bool:
    """本轮回复会不会依赖对话前情：带着非空历史、或对话中枢会话（整段记录不分同事都喂给模型）→ True＝不读也不写。chat_id 没传
    就取进程内会话号（service_base 每次 /ask 都设）。判不出 → True（宁可现算）。"""
    if history:
        return True
    try:
        from poc_pharma.shared import hub_transcript
        cid = chat_id
        if not cid:
            from poc_pharma.shared.kb_tool import current_chat_id
            cid = current_chat_id.get() or ""
        return bool(hub_transcript.in_scope(agent, cid))
    except Exception:  # noqa: BLE001
        return True


async def get(agent: str, question: str, *, chat_id: str | None = None, history: Any = None) -> str | None:
    """命中返回缓存回复；未命中/任何异常 → None（fail-open，主链路照常）。
    chat_id / history：本轮会话号与已取到的对话历史——带前情的轮次一律不读（见 _context_bound）。"""
    if not _enabled() or not (question or "").strip() or _personalized():
        return None
    if _context_bound(agent, chat_id, history):
        return None   # 对话中枢会话 / 带历史：回复依赖前情，不读别人写进来的
    tier = _tier()
    if tier is None or not _allowed():
        return None   # 判不出档 / 被关了查产品能力 → 不读
    if await _may_personalize(agent):
        return None   # 这轮会带说话人本人的个人记忆 → 不读别人的缓存
    try:
        ok, eid = await _scope()
        if not ok:
            return None   # 多租户派生不出企业 → 不读
        r = await _get_redis()
        ver = await current_version(r)
        key = _key(agent, ver, eid, tier)
        qt = _term(question)
        # 1) 精确归一化哈希（零成本零误差）
        raw = await r.hget(key, _h(question))
        if raw:
            d = json.loads(raw)
            if d.get("term") == qt:
                # 日志收敛：不打用户问句原文（可能含客户名/医院名）
                print(f"[semcache] 精确命中 agent={agent} qlen={len(question)}")
                return str(d["reply"])
        # 2) 语义相似（条目少且本地向量，成本可控；空缓存直接跳过不付嵌入成本）
        entries = await r.hgetall(key)
        if not entries:
            return None
        from poc_pharma.shared.embeddings import embed_query

        qv = await asyncio.to_thread(embed_query, question)
        best, best_sim = None, 0.0
        for raw in entries.values():
            try:
                d = json.loads(raw)
            except Exception:
                continue
            if d.get("term") != qt:  # 品名不一致一票否决（防维C/维生素C级误命中）
                continue
            sim = _cos(qv, d.get("vec") or [])
            if sim > best_sim:
                best, best_sim = d, sim
        if best and best_sim >= THRESHOLD:
            print(f"[semcache] 语义命中 sim={best_sim:.3f} agent={agent} qlen={len(question)}")
            return str(best["reply"])
        return None
    except Exception:
        return None


async def put(agent: str, question: str, reply: str, tools_called: set[str], *,
              chat_id: str | None = None, history: Any = None) -> bool:
    """五道准入全过才缓存。返回是否已缓存（测试/可观测用）。"""
    if not _enabled() or _personalized():
        return False
    if _context_bound(agent, chat_id, history):
        return False  # 对话中枢会话 / 带历史：回复是带着这个人的前情写的，绝不给别人
    if tools_called != {"query_product"}:
        return False  # 只缓存纯查价/查产品
    if not (reply or "").strip() or len(reply) < 30:
        return False
    if any(m in reply for m in _NEVER_CACHE_MARKS):
        return False  # 兜底/报错/合规拦截/处方药话术，一概不缓存
    qt = _term(question)
    if not qt or qt.isdigit():
        return False  # 提不出品名/纯数字（序号选择类）的问题上下文相关性强，不缓存
    tier = _tier()
    if tier is None or not _allowed():
        # 判不出是哪一档 → 不写（绝不让带出厂价的回复落进员工档）；发起人自己没有查产品能力 → 这轮回复是「被拦」的话术，别存给
        # 能查的人
        return False
    try:
        ok, eid = await _scope()
        if not ok:
            return False   # 多租户派生不出企业 → 不写
        from poc_pharma.shared.embeddings import embed_query

        vec = await asyncio.to_thread(embed_query, question)
        r = await _get_redis()
        ver = await current_version(r)
        key = _key(agent, ver, eid, tier)
        if int(await r.hlen(key) or 0) >= MAX_ENTRIES:
            await r.delete(key)  # 封顶整体清空重积累（宁可少缓存绝不淘汰出错）
        await r.hset(key, _h(question), json.dumps(
            {"q": question[:200], "term": qt, "vec": vec, "reply": reply},
            ensure_ascii=False,
        ))
        await r.expire(key, TTL_SECONDS)
        return True
    except Exception:
        return False
