"""13 层记忆路由 + 看门狗。

把散落的记忆子系统统一成 **分层(L0..L12) × 分区(chat/employee/customer/project/enterprise)**
的一个路由：每个 Agent **按需只拉「被允许 + 与意图相关」的层/分区**，看门狗拦越界并留痕。

三条设计原则（都在本模块内代码强制，不靠提示词）：
1. **分层 ≠ 分区**：层由「职能」定（12 活跃/知识/治理层 + L12 冷库），分区由「归属」定
   （enterprise/员工 open_id/客户/项目）——**员工/数据一多 → 自动多分区键，不是多层**，天然扛 100+ 人。
2. **按需 + 看门狗**：`select_layers` 按 agent×意图挑候选，`guard` 拦显式越界（跨 Agent 读禁层/
   非管理读治理层）并 `log_decision` 留痕。避免每次 13 层全灌爆 token。
3. **价格红线 / 隐私正交**：每层内容注入前过 `filter_rx_price`（记忆里永远没 Rx 价）；对外客服(concierge)
   **物理隔离**只读公开层；跨企业分区靠 enterprise 键硬隔离；治理层(L11)加角色门。

**遗忘分区 L12**：聊太多、活跃层装不下的老内容 → `archive` 搬冷库（存前也过价格红线），
`recall` 按当前问题**语义/关键词召回** top-k 捞回来（平时不占上下文，要用才现捞）。

杀开关 `FF_MEMORY_ROUTER`（**默认关** → `assemble` 返回空串 → 行为零变化，逐步接入不阻塞）。
全程 fail-open：任何异常/单层取数失败 → 跳过该层或返回空，绝不影响主链路。
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


def _enabled() -> bool:
    from poc_pharma.shared.feature_flags import ff

    return ff("MEMORY_ROUTER", default=True)   # 默认开（原默认关+靠.env模板点亮=存量客户功能沉睡·FF_MEMORY_ROUTER=0 可关）


# ───────────────────────── 分层登记表（L0..L12）─────────────────────────
@dataclass(frozen=True)
class Layer:
    id: str
    name: str
    tier: str      # active(近期常驻候选) / scoped(按人/客户/项目) / knowledge / cold(遗忘召回) / governance
    scope: str     # 分区键：chat / employee / customer / project / enterprise
    source: str    # 出处适配器名（见 _SOURCES）


LAYERS: dict[str, Layer] = {
     layer.id: layer
    for layer in [
        # source 每层唯一（不同层拉不同数据，避免撞源重复注入）。
        Layer("L0", "工作记忆", "active", "chat", "working"),        # 当前轮=已在 live messages，本层 no-op
        Layer("L1", "会话短期", "active", "chat", "chat_memory"),     # ← chat_memory 最近 N 轮
        Layer("L2", "会话摘要", "active", "chat", "session_topics"),  # ← memory_context 过去聊过的话题
        Layer("L3", "员工近期", "scoped", "employee", "employee_recent"),
        Layer("L4", "员工画像", "scoped", "employee", "employee_profile"),
        Layer("L5", "客户记忆", "scoped", "customer", "customer_profile"),
        Layer("L6", "项目记忆", "scoped", "project", "project_board"),
        Layer("L7", "组织共享", "knowledge", "enterprise", "org_shared"),  # ← 租户/产品信息
        Layer("L8", "知识库", "knowledge", "enterprise", "kb"),
        Layer("L9", "经验教训", "knowledge", "enterprise", "experience"),
        Layer("L10", "长期蒸馏", "active", "enterprise", "digest"),   # ← memory_context 历史沉淀摘要
        Layer("L11", "审计合规", "governance", "enterprise", "audit"),
        Layer("L12", "遗忘召回", "cold", "chat", "archive"),
    ]
}

# ───────────────────── 每 Agent 可读层策略（看门狗依据）─────────────────────
# 对外客服(concierge/Ann)【物理隔离】：只读公开层，绝不碰任何内部/隐私/治理记忆（价格红线+隐私铁律）。
_ALL_INTERNAL = ["L0", "L1", "L2", "L3", "L4", "L5", "L6", "L7", "L8", "L9", "L10", "L12"]
AGENT_LAYERS: dict[str, list[str]] = {
    "sales": _ALL_INTERNAL,
    "client": _ALL_INTERNAL,
    "cockpit": _ALL_INTERNAL + ["L11"],        # 经营驾驶舱：可读审计/合规聚合
    "orchestrator": ["L0", "L1", "L2", "L7", "L10"],  # 编排：轻
    "secretary": ["L0", "L1", "L2", "L7"],      # 秘书：转达为主
    "concierge": ["L7", "L8"],                   # 对外：仅公开组织信息 + 对客知识库
}
_DEFAULT_LAYERS = ["L0", "L1", "L2", "L7"]       # 未登记 Agent 的保守默认

# 治理层(L11)额外角色门：只有 boss/manager 能读（空 operator/未知角色一律拒）。
_GOVERNANCE_ROLES = {"boss", "manager"}

# ───────────────────── 意图 → 相关层（按需，不每次全灌）─────────────────────
INTENT_LAYERS: dict[str, list[str]] = {
    "quote": ["L5", "L7", "L8", "L12", "L4"],    # 报价：客户+组织+知识库+召回+谁在问
    "follow": ["L5", "L3", "L7", "L12", "L4"],   # 跟进：客户+本人近期+谁在问
    "biz": ["L7", "L9", "L10", "L11", "L6"],     # 经营：组织+经验+蒸馏+审计+项目台账
    "kb": ["L8", "L7"],                          # 查知识：知识库
    "chat": ["L0", "L1"],                        # 闲聊：只近期，省 token
    "default": ["L0", "L1", "L2", "L12", "L4"],  # 通用：近期+召回+发起人画像
}

_BLOCK_CAP = int(os.getenv("MEMORY_ROUTER_BLOCK_CAP", "1600"))   # 整块 token 硬上限
_RECALL_K = int(os.getenv("MEMORY_ROUTER_RECALL_K", "3"))        # L12 召回条数
_ARCHIVE_MAX = int(os.getenv("MEMORY_ROUTER_ARCHIVE_MAX", "500"))  # 每分区冷库上限


@dataclass
class MemScope:
    """一次记忆请求的分区上下文。enterprise_id 缺省=单实例私有部署（本库即本企业）。"""
    enterprise_id: int | None = None
    chat_id: str | None = None
    agent: str | None = None         # 发起 Agent（assemble 内注入；chat_memory 等按 agent 分键要用）
    operator: str | None = None      # 发起人 open_id
    role: str | None = None          # 发起人角色（boss/manager/sales/...）
    customer_id: str | None = None
    project_id: str | None = None


def resolve_scope(chat_id: str | None = None, operator: str | None = None,
                  role: str | None = None, **extra: Any) -> MemScope:
    """从 chat_id(`dash:{eid}:{uid}`) 派生可信 enterprise_id（前端不可伪造），其余透传。"""
    eid: int | None = None
    if chat_id and chat_id.startswith("dash:"):
        parts = chat_id.split(":")
        if len(parts) >= 3 and parts[1].isdigit():
            eid = int(parts[1])
    return MemScope(enterprise_id=eid, chat_id=chat_id, operator=operator, role=role,
                    customer_id=extra.get("customer_id"), project_id=extra.get("project_id"))


# ───────────────────────── 看门狗（策略 + 留痕）─────────────────────────
def allowed(agent: str, layer_id: str, scope: MemScope) -> bool:
    """纯策略判定（无副作用）：该 Agent 是否被允许读这一层（含治理层角色门）。"""
    layer = LAYERS.get(layer_id)
    if layer is None:
        return False
    if layer_id not in AGENT_LAYERS.get(agent, _DEFAULT_LAYERS):
        return False
    if layer.tier == "governance" and (scope.role not in _GOVERNANCE_ROLES):
        return False
    return True


def guard(agent: str, layer_id: str, scope: MemScope) -> bool:
    """看门狗：显式请求某层时判定；**越界 → 拒 + log_decision 留痕**（fail-open 不阻断）。"""
    ok = allowed(agent, layer_id, scope)
    if not ok:
        try:
            from poc_pharma.shared.observability import log_decision

            log_decision("MEMORY_LAYER_DENIED", agent=agent, layer=layer_id,
                         enterprise_id=scope.enterprise_id, role=scope.role or "")
        except Exception:  # noqa: BLE001 - 留痕失败绝不影响主链路
            pass
    return ok


def select_layers(agent: str, intent: str, scope: MemScope) -> list[str]:
    """按需 + 看门狗：意图候选层 ∩ 本 Agent 被允许的层（策略不放行的不算越界、只是不选）。"""
    cands = INTENT_LAYERS.get(intent, INTENT_LAYERS["default"])
    return [lid for lid in cands if allowed(agent, lid, scope)]


# ───────────────────── 层出处适配器（wired 调既有子系统 / stub 留桩）─────────────────────
# 每个适配器 async(scope, query) -> str（本层文本或空）。未注册的 source 走 _empty（fail-open 空层）。
_Source = Callable[["MemScope", str], Awaitable[str]]


async def _empty(_scope: MemScope, _query: str) -> str:
    return ""


_SOURCES: dict[str, _Source] = {}


def register_source(name: str, fn: _Source) -> None:
    """把某层出处接到既有子系统（或测试注入）。未注册的 source 走 _empty（fail-open 空层）。"""
    _SOURCES[name] = fn


# ───────────────────────── L12 遗忘分区（冷库 + 召回）─────────────────────────
# 默认进程内后端（单进程/测试）；生产 wire_redis_archive() 换 Redis（跨容器共享·异步后端）。
_ARCHIVE: dict[str, list[dict[str, Any]]] = {}
_archive_put: Callable[[str, str], Awaitable[None]] | None = None
_archive_get: Callable[[str], Awaitable[list[str]]] | None = None
_ARCHIVE_TTL = int(os.getenv("MEMORY_ROUTER_ARCHIVE_TTL", "604800"))   # 冷库 7 天无更新即遗忘


def set_archive_backend(put: Callable[[str, str], Awaitable[None]],
                        get: Callable[[str], Awaitable[list[str]]]) -> None:
    """生产接入：async put(key,text) 落冷库、async get(key)->[text] 取该分区全部（供召回打分）。"""
    global _archive_put, _archive_get
    _archive_put, _archive_get = put, get


def _akey(scope: MemScope) -> str:
    return f"{scope.enterprise_id}:{scope.chat_id}"


def _vector_on() -> bool:
    """L12 语义向量召回开关（记忆中枢 2.0）。关=纯关键词重叠（旧行为）。"""
    return os.getenv("MEMORY_RECALL_VECTOR", "1") == "1"   # 默认开：嵌入失败自动回落关键词(_try_embed→None)


async def _try_embed(text: str, *, query: bool = False) -> list[float] | None:
    """本地嵌入（复用知识库同款 fastembed·数据不出境）。失败/未装 → None（回落关键词）。"""
    try:
        from poc_pharma.shared.embeddings import embed_query, embed_texts
        if query:
            return await asyncio.to_thread(embed_query, text)
        return (await asyncio.to_thread(embed_texts, [text]) or [None])[0]
    except Exception:  # noqa: BLE001
        return None


def _cos(a: list[float], b: list[float]) -> float:
    try:
        if len(a) != len(b):
            return 0.0   # 换嵌入模型的过渡期新旧维度混存——zip 截断算出的是噪音分，直接判 0
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5
        nb = sum(x * x for x in b) ** 0.5
        return dot / (na * nb) if na and nb else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


# ── 时间感(全系统时间戳批)：冷库条目带存入时间，召回按时间衰减 ──
# 每条冷库条目带 ts（epoch 秒·存入时刻）；老条目没有 ts → 视为 MEMORY_RECALL_HALFLIFE_DAYS 天前。召回打分（关键词重叠 /
# 语义向量两路）各乘 0.5 ** (age_days / 半衰期)，召回条数不变（只改排序）；召回片段前带日期（无 ts 的老条目不带）。价格
# 红线正交：存前过价格红线那段一字不动。
def _halflife_days() -> float:
    try:
        v = float(os.getenv("MEMORY_RECALL_HALFLIFE_DAYS", "90") or "90")
        return v if v > 0 else 90.0
    except (TypeError, ValueError):
        return 90.0


def _num_ts(v: Any) -> float | None:
    """条目 ts 归一：正数 epoch 秒才算有效；缺/非数/≤0（旧占位）→ None=未知。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if v > 0 else None


def _age_days(ts: float | None) -> float:
    """条目年龄（天·未来=0）。无 ts 的老条目视为一个半衰期前。"""
    if ts is None:
        return _halflife_days()
    try:
        from poc_pharma.shared import clock
        return max(0.0, (clock.now_local().timestamp() - ts) / 86400.0)
    except Exception:  # noqa: BLE001
        return _halflife_days()


def _decay(ts: float | None) -> float:
    """时间衰减系数 ∈ (0, 1]：刚存=1，一个半衰期=0.5。"""
    try:
        return 0.5 ** (_age_days(ts) / _halflife_days())
    except Exception:  # noqa: BLE001
        return 0.5


def _date_prefix(ts: float | None) -> str:
    """召回片段前的日期标注；无 ts → 空串。"""
    if ts is None:
        return ""
    try:
        from datetime import datetime

        from poc_pharma.shared import clock
        return f"（{datetime.fromtimestamp(ts, clock.tz()).strftime('%Y-%m-%d')}）"
    except Exception:  # noqa: BLE001
        return ""


def _decode_entry(raw: Any) -> dict[str, Any]:
    """冷库条目归一：JSON({"t","e","ts"}) / 进程内 dict / 旧版纯文本
    → {"t": 文本, "e": 向量|None, "ts": 存入 epoch 秒|None}。"""
    if isinstance(raw, dict):
        return {"t": str(raw.get("t") or ""), "e": raw.get("e"), "ts": _num_ts(raw.get("ts"))}
    s = str(raw or "")
    if s.startswith("{"):
        try:
            d = json.loads(s)
            if isinstance(d, dict) and "t" in d:
                return {"t": str(d.get("t") or ""), "e": d.get("e"), "ts": _num_ts(d.get("ts"))}
        except Exception:  # noqa: BLE001
            pass
    return {"t": s, "e": None, "ts": None}


def _tok(text: str) -> set[str]:
    """极简分词：连续字母数字块 + 每个中文字符（关键词重叠打分用，无需嵌入也能召回）。"""
    out: set[str] = set()
    buf = ""
    for ch in (text or "").lower():
        if ch.isascii() and ch.isalnum():
            buf += ch
        else:
            if buf:
                out.add(buf)
                buf = ""
            if "一" <= ch <= "鿿":   # 中文单字入词
                out.add(ch)
    if buf:
        out.add(buf)
    return out


async def archive(scope: MemScope, text: str) -> None:
    """把活跃层装不下的老内容搬进冷库。**存前过价格红线**（冷库里也永远没 Rx 价）。fail-open。"""
    try:
        if not text or not text.strip():
            return
        from poc_pharma.shared.rx_filter import filter_rx_price

        _stripped = text.strip()
        safe = filter_rx_price(_stripped, _stripped)   # 冷库存前也过价格红线（自含标记+价→抹）
        key = _akey(scope)
        # 2.0：向量召回开着 → 存入时顺手算一次嵌入（本地模型·失败照存纯文本，旧数据/新数据混存均可召回）
        emb = await _try_embed(safe) if _vector_on() else None
        if _archive_put is not None:
            # 时间感(C3)：Redis 条目一律 JSON 带 ts（原来无嵌入时存纯文本=没有存入时间）
            remote: dict[str, Any] = {"t": safe, "ts": time.time()}
            if emb:
                remote["e"] = [round(x, 4) for x in emb]
            await _archive_put(key, json.dumps(remote, ensure_ascii=False))
            return
        entry: dict[str, Any] = {"t": safe, "ts": time.time()}
        if emb:
            entry["e"] = emb
        lst = _ARCHIVE.setdefault(key, [])
        lst.append(entry)
        if len(lst) > _ARCHIVE_MAX:      # 冷库封顶：丢最旧（真·遗忘）
            del lst[0]
    except Exception:  # noqa: BLE001
        pass


async def recall(scope: MemScope, query: str, k: int = _RECALL_K) -> list[str]:
    """按当前问题从冷库召回最相关 top-k。fail-open→[]。

    2.0（MEMORY_RECALL_VECTOR 开）：语义向量 + 关键词双路排序 → RRF 融合（照 KB 的双路召回口径）——「上个月聊过的那个事」
    这类措辞对不上的模糊召回才真找得回。向量/嵌入不可用或 FF 关 → 纯关键词重叠（旧行为，一键回旧）。
    """
    try:
        if not query or not query.strip():
            return []
        key = _akey(scope)
        if _archive_get is not None:
            entries = [_decode_entry(x) for x in await _archive_get(key)]
        else:
            entries = [_decode_entry(x) for x in _ARCHIVE.get(key, [])]
        entries = [e for e in entries if e["t"].strip()]
        if not entries:
            return []
        q = _tok(query)
        # 时间感(C3)：两路打分各乘时间衰减（门槛仍按原始分判=「相关不相关」不受年龄影响，
        # 过了门槛的按衰减后的分排序=同样相关时新的排前）。
        decay = [_decay(e.get("ts")) for e in entries]

        def _rank(scored: list[tuple[float, int]]) -> list[int]:
            return [i for _s, i in sorted(scored, key=lambda s: s[0], reverse=True)]

        kw_scored = [(len(q & _tok(e["t"])), i) for i, e in enumerate(entries)] if q else []
        kw_rank = _rank([(s * decay[i], i) for s, i in kw_scored if s > 0])
        qv = await _try_embed(query, query=True) if _vector_on() else None

        def _out(idx: list[int]) -> list[str]:
            return [_date_prefix(entries[i].get("ts")) + entries[i]["t"] for i in idx]

        if qv:
            vec_scored = [(_cos(qv, e["e"]), i) for i, e in enumerate(entries) if e.get("e")]
            vec_rank = _rank([(s * decay[i], i) for s, i in vec_scored if s > 0.1])
            if vec_rank:
                # RRF 融合两路名次（k=60 业界常数）；只进了一路的条目拿单路分
                rrf: dict[int, float] = {}
                for rank_list in (vec_rank, kw_rank):
                    for pos, i in enumerate(rank_list):
                        rrf[i] = rrf.get(i, 0.0) + 1.0 / (60 + pos)
                order = sorted(rrf, key=lambda i: rrf[i], reverse=True)
                return _out(order[:k])
        return _out(kw_rank[:k])
    except Exception:  # noqa: BLE001
        return []


# ── Redis 冷库后端（跨容器共享）+ 会话溢出钩子 ──
_archive_redis: Any = None


async def _get_archive_redis() -> Any:
    global _archive_redis
    if _archive_redis is None:
        import redis.asyncio as aioredis  # 懒导入

        _archive_redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    return _archive_redis


async def _redis_archive_put(key: str, text: str) -> None:
    r = await _get_archive_redis()
    rk = f"mem_archive:{key}"
    await r.lpush(rk, text)
    await r.ltrim(rk, 0, _ARCHIVE_MAX - 1)   # 冷库封顶（真·遗忘最旧）
    await r.expire(rk, _ARCHIVE_TTL)


async def _redis_archive_get(key: str) -> list[str]:
    r = await _get_archive_redis()
    return await r.lrange(f"mem_archive:{key}", 0, _ARCHIVE_MAX - 1)


def wire_redis_archive() -> None:
    """把 L12 冷库换成 Redis（跨容器共享）。幂等：已是 Redis 后端则跳过。生产由 prime 懒调。"""
    if _archive_put is _redis_archive_put:
        return
    set_archive_backend(_redis_archive_put, _redis_archive_get)


async def archive_overflow(chat_id: str | None, text: str) -> None:
    """会话溢出钩子（chat_memory 滑出活跃窗口时调）：把老对话搬冷库。FF 关/无内容→不动·fail-open。"""
    try:
        if not _enabled() or not chat_id or not (text or "").strip():
            return
        await archive(resolve_scope(chat_id=chat_id), text)
    except Exception:  # noqa: BLE001
        pass


# ───────────────────────── 按需组装（对外主入口）─────────────────────────
# 每轮都可能变的层（长对话跨轮缓存修复）：按本轮问题现取（L7 组织共享 / L8 知识库 / L12 遗忘召回）、每轮都在变（L1 会话
# 短期＝最近几条对话）、滑动时间窗计数（本对话每派一次工都在涨）。这几层放本轮用户消息末尾（turn_block →
# llm_cache.turn_request）——留在 system 里会把对话中枢历史上的缓存断点每轮打掉。其余层（L2 话题 / L4 发起人画像 / L5 客
# 户画像 / L6 项目看板 / L9 经验 / L10 蒸馏摘要）同一对话里基本不变（最多按天变），照旧留 system（context_block）。
TURN_LAYERS: frozenset[str] = frozenset({"L1", "L3", "L7", "L8", "L11", "L12"})


async def _pieces(agent: str, scope: MemScope, intent: str, query: str) -> list[tuple[str, str]]:
    """按 agent×意图挑层 → 逐层取数(fail-open) → 过价格红线 → [(层号, 片段)]（攒够 _BLOCK_CAP 即停）。"""
    from dataclasses import replace
    scope = replace(scope, agent=agent)   # 注入发起 Agent（chat_memory 等按 agent 分键要用）
    out: list[tuple[str, str]] = []
    total = 0
    for lid in select_layers(agent, intent, scope):
        layer = LAYERS[lid]
        try:
            if layer.source == "archive":                 # L12 遗忘召回
                frags = await recall(scope, query, _RECALL_K)
                txt = " ／ ".join(frags)
            else:
                txt = await _SOURCES.get(layer.source, _empty)(scope, query)
        except Exception:  # noqa: BLE001 - 单层 fail-open，不拖垮整块
            txt = ""
        if not txt or not txt.strip():
            continue
        from poc_pharma.shared.rx_filter import filter_rx_price
        _stripped = txt.strip()
        # 价格红线兜底：文本自身兼作 Rx 上下文（自含 is_prescription/compliance_note 标记 + 价 → 抹掉；
        # 无标记的 OTC 价不误伤）。记忆本就存过滤后安全文本，这是防深一层。
        safe = filter_rx_price(_stripped, _stripped)
        piece = f"【{layer.name}】{safe}"
        out.append((lid, piece))
        total += len(piece)
        if total >= _BLOCK_CAP:
            break
    return out


async def assemble(agent: str, scope: MemScope, intent: str = "default",
                   query: str = "") -> str:
    """「分层记忆」全文：按 agent×意图挑层 → 逐层取数(fail-open) → 过价格红线 → 拼装封顶。

    FF_MEMORY_ROUTER 关 → 空串（零变化）。任何异常/单层失败 → 跳过或空串，绝不冒泡进主链路。
    注入走 assemble_parts（常驻层进 system、每轮会变的层进本轮用户消息末尾）；本函数给整段看全貌用。
    """
    if not _enabled():
        return ""
    try:
        return ("\n".join(p for _lid, p in await _pieces(agent, scope, intent, query)))[:_BLOCK_CAP]
    except Exception:  # noqa: BLE001
        return ""


async def assemble_parts(agent: str, scope: MemScope, intent: str = "default",
                         query: str = "") -> tuple[str, str]:
    """同 assemble，拆成 (常驻层, 每轮会变的层) 两段（层的取舍与 assemble 一致·各自封顶）。关 / 异常 → ("", "")。"""
    if not _enabled():
        return "", ""
    try:
        pieces = await _pieces(agent, scope, intent, query)
        keep = "\n".join(p for lid, p in pieces if lid not in TURN_LAYERS)[:_BLOCK_CAP]
        turn = "\n".join(p for lid, p in pieces if lid in TURN_LAYERS)[:_BLOCK_CAP]
        return keep, turn
    except Exception:  # noqa: BLE001
        return "", ""


# ───────────────────── 接入既有子系统（增量 wiring）─────────────────────
# 每个适配器全程 fail-open（子系统挂/无数据 → 空串，不拖垮组装）。逐层接入，未接的层保持 stub。
def _hub_session(scope: MemScope) -> bool:
    """对话中枢会话（对话连续性开着）：整段对话记录已在 messages 里，本对话内的会话层不再重复注入。"""
    try:
        from poc_pharma.shared import hub_transcript
        return hub_transcript.in_scope(scope.agent, scope.chat_id)
    except Exception:  # noqa: BLE001
        return False


async def _src_chat_memory(scope: MemScope, _query: str) -> str:
    """L1 会话短期 ← chat_memory 最近 N 轮（按 agent+chat_id·已是过滤后安全文本）。"""
    try:
        if not scope.agent or not scope.chat_id or _hub_session(scope):
            return ""   # 对话中枢会话已带整段对话记录（hub_transcript）——这一层是它的截短副本，重复不给
        from poc_pharma.shared import chat_memory

        hist = await chat_memory.get_history(scope.agent, scope.chat_id)
        if not hist:
            return ""
        def _txt(c: object) -> str:   # 最后一条带缓存断点时内容是块列表（对话连续性）
            if isinstance(c, list):
                return "".join(str(b.get("text") or "") for b in c if isinstance(b, dict))
            return str(c or "")
        lines = [f"{'我' if m['role'] == 'user' else 'AI'}：{_txt(m['content'])[:80]}"
                 for m in hist[-6:]]
        return " ｜ ".join(lines)
    except Exception:  # noqa: BLE001
        return ""


async def _src_session_topics(scope: MemScope, _query: str) -> str:
    """L2 会话摘要 ← memory_context 过去聊过的话题。"""
    try:
        if not scope.agent or not scope.chat_id or _hub_session(scope):
            return ""   # 对话中枢会话已带整段对话记录——「本对话聊过的话题」重复不给
        from poc_pharma.shared import memory_context

        return await memory_context.fetch_topics_text(scope.agent, scope.chat_id)
    except Exception:  # noqa: BLE001
        return ""


async def _src_digest(scope: MemScope, _query: str) -> str:
    """L10 长期蒸馏 ← memory_context 历史沉淀摘要。"""
    try:
        from poc_pharma.shared import memory_context

        return await memory_context.fetch_digest_text(scope.chat_id)
    except Exception:  # noqa: BLE001
        return ""


def _profile_stale_days() -> int:
    try:
        v = int(os.getenv("PROFILE_STALE_DAYS", "90") or "90")
        return v if v > 0 else 90
    except (TypeError, ValueError):
        return 90


def _profile_stamp(updated_at: Any) -> str:
    """时间感(C1)：「（画像更新）」；超过 PROFILE_STALE_DAYS 天没更新 →追加「已 3 个月没更新，可能过时，用前核实」。缺/异形时
    间 → 空串（注入照旧）。"""
    try:
        from datetime import datetime

        from poc_pharma.shared import clock
        if not isinstance(updated_at, datetime):
            return ""
        local = updated_at.astimezone(clock.tz()) if updated_at.tzinfo else updated_at
        stamp = f"画像更新于 {local.strftime('%Y-%m-%d')}"
        days = clock.days_ago(updated_at)
        if days is not None and days > _profile_stale_days():
            span = clock.ago_cn(updated_at).removesuffix("前") or f"{days} 天"
            stamp += f"·已 {span}没更新，可能过时，用前核实"
        return f"（{stamp}）"
    except Exception:  # noqa: BLE001 - 标注层非承重
        return ""


async def _src_customer(scope: MemScope, _query: str) -> str:
    """L5 客户记忆 ← customer_profile（按 scope.customer_id/客户名）。价格红线正交：本表无价格字段。

    时间感(C1)：注入文本带画像更新日期；太久没更新的明说「可能过时，用前核实」（阈值 PROFILE_STALE_DAYS）。"""
    try:
        name = (scope.customer_id or "").strip()
        if not name:
            return ""
        from poc_pharma.db import customer_profile

        prof = await customer_profile.load_profile(name)
        if not prof:
            return ""
        labels = customer_profile.LABELS
        parts = [
            f"{labels.get(f, f)}：{prof.get(f)}"
            for f in customer_profile.PROFILE_FIELDS
            if str(prof.get(f) or "").strip()
        ]
        stamp = _profile_stamp(prof.get("updated_at"))
        return (f"客户「{name}」画像{stamp}：" + "；".join(parts)) if parts else ""
    except Exception:  # noqa: BLE001
        return ""


async def _src_org(scope: MemScope, query: str) -> str:
    """L7 组织共享 ← product_knowledge 认准的产品事实（对客口径·防瞎编·无价格）。

    仅取 query 里提到的产品（最多 2 个）的事实——组织级"官方产品说法"，与 L8(上传文档)互补。
    """
    try:
        if not query:
            return ""
        from poc_pharma.jinnang import product_knowledge as pk

        catalog = pk._load_all() or {}
        hits = [n for n in catalog if n and n in query][:2]
        blocks: list[str] = []
        for n in hits:
            entry = pk.get_product_knowledge(n, external=True)   # 对客口径
            if entry:
                b = pk.render_facts_block(entry)
                if b and b.strip():
                    blocks.append(b.strip())
        return " ".join(blocks)
    except Exception:  # noqa: BLE001
        return ""


async def _src_kb(scope: MemScope, query: str) -> str:
    """L8 知识库 ← kb_tool 检索。**价格红线关键**：Rx 标记在返回 dict 里（不在文本里），
    须显式把标记喂给 filter_rx_price 才能抹掉 Rx 价（否则通用兜底扫不到）。"""
    try:
        if not query:
            return ""
        from poc_pharma.shared.kb_tool import search_knowledge_base

        res = await search_knowledge_base(query, scope.chat_id)
        text = (res.get("formatted") or "").strip()
        if not text:
            return ""
        from poc_pharma.shared.rx_filter import filter_rx_price

        # 命中片含 Rx 品名+价 → kb_tool 附了 is_prescription/compliance_note 标记 → 按标记抹价；
        # 非 Rx → 文本自兜（无标记不误伤 OTC 价）。
        marker = ("compliance_note is_prescription"
                  if (res.get("is_prescription") or res.get("compliance_note")) else text)
        return filter_rx_price(text, marker)
    except Exception:  # noqa: BLE001
        return ""


async def _src_project(scope: MemScope, _query: str) -> str:
    """L6 项目记忆 ← project_board 未完成项目一眼版（board_digest 已格式化+封顶）。"""
    try:
        from poc_pharma.feishu import project_board

        return await project_board.board_digest(limit=5)
    except Exception:  # noqa: BLE001
        return ""


async def _src_experience(scope: MemScope, _query: str) -> str:
    """    计费只按积分：所有企业都注入。**只取已确认的**——status='confirmed' 才注入。 fail-to-human 的产物绝不能提前进 AI 脑
    子;draft(储备)也还没被老板按「进化」吸收。"""
    try:
        from poc_pharma.shared import experience_engine

        reports = await experience_engine.list_reports(scope.enterprise_id, limit=20)
        parts = [
            f"{r.get('title', '')}（成{r.get('won_count', 0)}/败{r.get('lost_count', 0)}）"
            for r in (reports or []) if r.get("title") and r.get("status") == "confirmed"
        ][:3]
        return ("近期经验沉淀：" + "；".join(parts)) if parts else ""
    except Exception:  # noqa: BLE001
        return ""


async def _src_employee_profile(scope: MemScope, _query: str) -> str:
    """L4 员工画像 ← rbac 角色/展示名（轻画像·不调通讯录）。偏好/风格待建独立库。"""
    try:
        oid = (scope.operator or "").strip()
        if not oid:
            return ""
        from poc_pharma.shared import rbac

        name = rbac.name_of(oid)
        role = rbac.role_of(oid)
        bits = []
        if name:
            bits.append(f"姓名{name}")
        if role and role != "default":
            bits.append(f"角色{role}")
        return ("发起人：" + "·".join(bits)) if bits else ""
    except Exception:  # noqa: BLE001
        return ""


# audit_log 事件中文标签（L3/L11 渲染用；未登记事件回落原名）。
_EVENT_LABELS: dict[str, str] = {
    "rx_price_filtered": "价格合规抹除", "RBAC_DENIED": "越权拒绝",
    "MEMORY_LAYER_DENIED": "记忆越界拒绝", "risk_blocked": "风控拦截",
    "approval_required": "触发审批", "cdk_redeemed": "激活CDK",
    "route_to_sales": "转销售", "route_to_client": "转客户",
    "route_to_cockpit": "转经营", "route_to_iris": "转客户", "route_to_aria": "转销售",
}
# L11 只聚合「合规/风控/治理」类事件（元数据·无内容）。
_AUDIT_EVENTS = ("rx_price_filtered", "RBAC_DENIED", "MEMORY_LAYER_DENIED",
                 "risk_blocked", "approval_required")


async def _src_employee_recent(scope: MemScope, _query: str) -> str:
    """L3 员工近期 ← audit_log 按发起人聚合近 7 天活动（元数据·只统计事件类型，不碰内容）。"""
    try:
        oid = (scope.operator or "").strip()
        if not oid:
            return ""
        from poc_pharma.db import db_client

        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT event, COUNT(*) AS cnt FROM audit_log "
                "WHERE fields->>'operator' = $1 AND ts >= NOW() - INTERVAL '7 days' "
                "GROUP BY event ORDER BY cnt DESC LIMIT 6", oid)
        parts = [f"{_EVENT_LABELS.get(r['event'], r['event'])}×{r['cnt']}" for r in (rows or [])]
        return ("你近期在做：" + "、".join(parts)) if parts else ""
    except Exception:  # noqa: BLE001
        return ""


async def _src_audit(scope: MemScope, _query: str) -> str:
    """    多租户按 fields->>'enterprise_id' 过滤；单实例私有部署（eid=None）即本库全量。
    """
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant

        # 多租户无法归属 → 空（绝不聚合全部企业留痕·对齐 memory_context/digest fail-closed）。
        if await tenant.is_multi_tenant() and scope.enterprise_id is None:
            return ""
        params: list[Any] = [list(_AUDIT_EVENTS)]
        ent_clause = ""
        if scope.enterprise_id is not None:
            ent_clause = " AND fields->>'enterprise_id' = $2"
            params.append(str(scope.enterprise_id))
        async with db_client.get_connection() as conn:
            rows = await conn.fetch(
                "SELECT event, COUNT(*) AS cnt FROM audit_log "
                "WHERE event = ANY($1::text[]) AND ts >= NOW() - INTERVAL '7 days'"
                f"{ent_clause} GROUP BY event ORDER BY cnt DESC", *params)
        parts = [f"{_EVENT_LABELS.get(r['event'], r['event'])}×{r['cnt']}" for r in (rows or [])]
        return ("近 7 天合规/风控留痕：" + "、".join(parts)) if parts else ""
    except Exception:  # noqa: BLE001
        return ""


_DEFAULTS_WIRED = False


def wire_default_sources() -> None:
    """把已就绪的层接到真子系统（幂等·服务启动时调一次）。未接的层保持 stub 空。

    L0 是 no-op（当前轮已在 live messages）；其余 L1..L11 全部接上真子系统。
    """
    global _DEFAULTS_WIRED
    if _DEFAULTS_WIRED:
        return
    register_source("chat_memory", _src_chat_memory)
    register_source("session_topics", _src_session_topics)
    register_source("digest", _src_digest)
    register_source("customer_profile", _src_customer)
    register_source("org_shared", _src_org)
    register_source("kb", _src_kb)
    register_source("project_board", _src_project)
    register_source("experience", _src_experience)
    register_source("employee_profile", _src_employee_profile)
    register_source("employee_recent", _src_employee_recent)
    register_source("audit", _src_audit)
    _DEFAULTS_WIRED = True


# ───────────────────── 注入接缝（prime 预取 → cached_system 追加）─────────────────────
# 仿 memory_context：各 Agent 异步 prime 预取塞 contextvar，llm_cache.cached_system 同步读取追加（常驻层）；每轮会变的
# 层（TURN_LAYERS）由 llm_cache.turn_request 合进本轮用户消息末尾。
_MEM: contextvars.ContextVar[str] = contextvars.ContextVar("qk_memrouter_ctx", default="")
_TURN: contextvars.ContextVar[str] = contextvars.ContextVar("qk_memrouter_turn", default="")
_HEADER = "以下是分层记忆（供你了解来龙去脉，不必主动复述，除非相关或被问起）：\n"

# 每 Agent 的默认意图（决定按需拉哪些层）；未登记→default（保守·只近期+召回+画像）。
_AGENT_DEFAULT_INTENT: dict[str, str] = {
    "sales": "quote", "aria": "quote",
    "client": "follow", "iris": "follow",
    "cockpit": "biz", "atlas": "biz",
    "concierge": "kb", "concierge_in": "kb",
}


async def prime(agent: str, chat_id: str | None, query: str = "",
                intent: str | None = None) -> None:
    """预取本 (agent, chat_id, operator) 的分层记忆并塞进 contextvar（常驻层供 cached_system·会变的层供 turn_request）。

    operator/role 自动从 operator_context + rbac 取（治理层 L11 据此角色门）。**全程 fail-open**：
    FF 关/无 chat_id/任何异常 → 不注入。无 chat_id 时不动 contextvar（同 memory_context，保父级嵌套记忆）。
    """
    try:
        if not _enabled() or not chat_id:
            return
        wire_default_sources()   # 幂等：首次把真子系统接上
        wire_redis_archive()     # 幂等：L12 冷库换 Redis（跨容器共享·溢出/召回共用）
        op = ""
        try:
            from poc_pharma.shared.operator_context import get_operator
            op = get_operator() or ""
        except Exception:  # noqa: BLE001
            op = ""
        role = ""
        try:
            if op:
                from poc_pharma.shared import rbac
                role = rbac.role_of(op) or ""
        except Exception:  # noqa: BLE001
            role = ""
        scope = resolve_scope(chat_id=chat_id, operator=op or None, role=role or None)
        it = intent or _AGENT_DEFAULT_INTENT.get(agent, "default")
        keep, turn = await assemble_parts(agent, scope, intent=it, query=query or "")
        _MEM.set(keep)
        _TURN.set(turn)
    except Exception:  # noqa: BLE001
        _MEM.set("")
        _TURN.set("")


def context_block() -> list[dict[str, object]]:
    """给 system 追加的「分层记忆」块（同步·读 contextvar·常驻层）。空 → []（零影响前缀缓存）。"""
    text = _MEM.get()
    if not text:
        return []
    return [{"type": "text", "text": _HEADER + text}]


def turn_block() -> list[dict[str, object]]:
    """每轮会变的那几层（TURN_LAYERS·llm_cache.turn_request 合进本轮用户消息末尾）。空 → []。
    块首与常驻块同一句（对外客服公网面这几块照旧排在 system 末尾时与改前逐字节一致）。"""
    text = _TURN.get()
    return [{"type": "text", "text": _HEADER + text}] if text else []


def reset() -> None:
    """清空当前上下文的分层记忆（防御：非 prime 路径不残留上一请求值）。"""
    _MEM.set("")
    _TURN.set("")
