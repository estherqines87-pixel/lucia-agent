"""知识库检索工具：4 Agent 共用的 search_knowledge_base 工具 schema + 执行函数。

会话 chat_id（知识库的隔离作用域）通过 contextvar 传递——在 service_base 的 /ask 入口
设一次，工具函数深处读取，避免改 4 个 agent 的 run_tool 签名（各不相同）。
"""

from __future__ import annotations

import contextvars
import os
import re
from datetime import datetime
from typing import Any

from poc_pharma.shared import knowledge_base as kb
from poc_pharma.shared.price_patterns import MULTI_CCY

# /ask 入口设置；KB 工具执行时读取。默认空串 = 无作用域 = 查不到（优雅）。
current_chat_id: contextvars.ContextVar[str] = contextvars.ContextVar("kb_chat_id", default="")


async def _internal_scope(base_internal: str, conv_chat_id: str) -> str:
    """内部库检索 scope（企业隔离）。

    **安全设计（对部署客户零改动）**：
    - 单租户客户机（is_multi_tenant=False）→ 裸 base（原样·一个字节不动·绝不弄坏客户已有知识库）；
    - 中央多租户（≥2 企业挤一套库）→ base:{eid}，eid 从会话/operator 精确派生 →
      A 企业只搜 internal:{A}，绝不命中 B 的 internal:{B}；派生不出 → base:__none__（匹配空·fail-closed）。
    检索端与上传端（dashboard _kb_scope）同口径。
    """
    try:
        from poc_pharma.shared import operator_context, tenant
        if not await tenant.is_multi_tenant():
            return base_internal                       # 客户机单租户 → 不变
        op = ""
        try:
            op = operator_context.get_operator() or ""
        except Exception:  # noqa: BLE001
            op = ""
        eid = await tenant.current_eid(chat_id=conv_chat_id or None, operator=op or None)
        if eid is None:
            return f"{base_internal}:__none__"         # 中央无法归属 → 匹配空，绝不读别家
        return tenant.scope_kb(base_internal, eid)
    except Exception:  # noqa: BLE001
        # F3 次要缺口修补：中央多租户下解析异常**fail-closed**(匹配空)——原先回落裸 scope 会命中未命名空间的存量共享文档
        # (fail-open 泄漏面)。客户单租户仍回落裸 scope(保客户不破库·行为不变)。
        try:
            from poc_pharma.shared import tenant as _t
            if _t.is_multi_tenant_sync():
                return f"{base_internal}:__none__"
        except Exception:  # noqa: BLE001
            pass
        return base_internal

# ── 价格红线补口：KB 存的是文档原文片段，不带 is_prescription 结构化标记，
# 上传资料里若含处方药价格 → 检索片段进 prompt → LLM 复述 → 出口 filter_rx_price 因无标记不触发 = 绕行。这里在检索侧补
# 标记：命中片**同时**含 Rx 品名和价格 pattern 时，给工具返回体附 is_prescription/compliance_note —— 出口过滤即自动接管。
# 注意必须「名+价同片」才标，否则仅提及 Rx 品名就标会把含 OTC 价的正常回复整条误杀。价格 pattern 与
# rx_filter._PRICE_PATTERNS 同口径（本地副本，不动价格红线文件）。后面接多币种（知识库打受管制标记这条承重路径原来只认
# 人民币）
_PRICE_PAT = re.compile(
    r"[¥￥]\s*\d|\d+(?:\.\d+)?\s*元|(?:出厂价|批发价|零售价|协议价|VIP\s*价|单价)\s*[:：]?\s*\d"
    + "|" + MULTI_CCY
)
_RX_KB_NOTE = "检索片段涉及受管制/敏感品类价格信息，依规不得在回复中透露任何价格数字。"
_rx_names_cache: set[str] | None = None
_rx_names_ts: float = 0.0
_RX_NAMES_TTL = float(os.getenv("KB_RX_NAMES_TTL", "60"))  # 与查价链 refresh 循环同量级


async def _rx_product_names() -> set[str]:
    """处方药/管制/麻醉品类的产品名清单（进程内 TTL 缓存）。

    第13轮红⑦/⑨：原来「缓存一次终身不刷」且**空集也缓存死**——老板事后加红线品类/
    新导入处方品后，KB 检索标记层（含 topic_pages/rx_scrub/deep_research/team_asset 五个
    消费方）失明直到重启；新装机在产品导入前只要有一次 KB 查询，这层保险整进程焊死在
    关闭态。改 TTL=60s（空集同样到点重查），查询失败保留旧名单（旧名单只多不少保护，
    读旧好过读空）。价格红线文件零改动（本层是标记侧，非判定承重层）。"""
    global _rx_names_cache, _rx_names_ts
    import time
    now = time.monotonic()
    if _rx_names_cache is not None and now - _rx_names_ts < _RX_NAMES_TTL:
        return _rx_names_cache
    try:
        from poc_pharma.db.db_client import get_connection
        from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories

        await refresh_extra()  # 拉企业叠加名单(价格红线可配)
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT product_name FROM products WHERE category = ANY($1::text[])",
                list(sensitive_categories()),
            )
        _rx_names_cache = {str(r["product_name"]) for r in rows}
        _rx_names_ts = now
    except Exception:
        return _rx_names_cache or set()  # 失败保留旧名单；无旧名单→空集(不缓存,下次重试)
    return _rx_names_cache


# ── 时间感(全系统时间戳批)：资料过期提示 ──
# kb.search 命中片带 created_at/last_hit_at（这次命中**之前**的最近命中）。资料上传超过 KB_STALE_DAYS且（从没人查过 或
# 上次被查也超过 KB_STALE_DAYS）→ 标题后加「（上传·一年多没人查过，可能过时）」。只加一句提示文字、不动命中片正文；价格
# 红线标记(is_prescription)看的是 hits 的 text，与此无关。全程 fail-soft：时间字段缺/异形 → 不标注。
def _stale_days() -> int:
    try:
        v = int(os.getenv("KB_STALE_DAYS", "365") or "365")
        return v if v > 0 else 365
    except (TypeError, ValueError):
        return 365


def _span_cn(days: int) -> str:
    """「多久没人查过」人话：≥1 年 →「一年多」/「N 年多」；不足一年 →「N 个月」。"""
    years = days // 365
    if years >= 1:
        return "一年多" if years == 1 else f"{years} 年多"
    return f"{max(1, days // 30)} 个月"


def _age_note(hit: dict[str, Any]) -> str:
    """按资料上传/命中时间算过期提示；不该标或算不出 → 空串。"""
    try:
        from poc_pharma.shared import clock
        created = hit.get("created_at")
        if not isinstance(created, datetime):
            return ""
        stale = _stale_days()
        c_days = clock.days_ago(created)
        if c_days is None or c_days <= stale:
            return ""
        last = hit.get("last_hit_at")
        ref_days = c_days                       # 从没人查过 → 按上传时间算「多久没人查」
        if isinstance(last, datetime):
            l_days = clock.days_ago(last)
            if l_days is None or l_days <= stale:
                return ""                       # 近期有人查过 → 不算过时
            ref_days = l_days
        c_local = created.astimezone(clock.tz()) if created.tzinfo else created
        return f"（上传于 {c_local.strftime('%Y-%m-%d')}·{_span_cn(ref_days)}没人查过，可能过时）"
    except Exception:  # noqa: BLE001 - 提示层非承重
        return ""


def _annotate_age(hits: list[dict[str, Any]]) -> None:
    """给命中片贴 age_note（format_hits 渲染在标题后）。失败整体静默。"""
    try:
        for h in hits:
            note = _age_note(h)
            if note:
                h["age_note"] = note
    except Exception:  # noqa: BLE001
        pass


KB_TOOL_SCHEMA: dict[str, Any] = {
    "name": "search_knowledge_base",
    "description": (
        "查阅本企业知识库——员工/老板之前上传、发过的资料/文档/文件（PDF、Word、Excel、文本等）。"
        "当用户问的是「我之前发的/传的那个资料」「文档/手册/方案/合同/政策里写了什么」"
        "「根据上传的文件回答」这类需要查阅已存档资料的问题时调用。"
        "返回最相关的资料片段，你据此用人话回答；找不到就如实说没查到。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "要在知识库里检索的问题或关键词"},
        },
        "required": ["query"],
    },
}


# ── 送判断引擎「够不够回答」的资料节选（实测修）────────────────────────────────────
# 原来直接截 formatted 前 1500 字：生产 top5×约 500 字必被截，答案在第 4、5 片时 Jev 看不到 → 误标「资料不够」（测试集
# 59 条里 9 条·让 AI 少答）。1500 字是 隐私边界（只送脱敏节选），**不加大**，只在上限内重组：放得下 → 原样（与改前逐字
# 节相同）；放不下 → 每片均分额度，片内以问题里「在本片最少见」的两字组为锚取窗口。
_JUDGE_CAP = 1500


def _anchor_window(text: str, query: str, width: int) -> str:
    """片内取 width 字窗口：锚=问题里在本片最少见的两字组首次出现处（放窗口前 1/3）；没有重合（如跨语种）→ 取开头。"""
    if len(text) <= width:
        return text
    q = "".join(ch for ch in query if not ch.isspace())
    found = [(text.count(g), text.find(g)) for g in dict.fromkeys(q[i:i + 2] for i in range(len(q) - 1)) if g in text]
    if not found:
        return text[:width - 1] + "…"
    pos = min(found)[1]
    start = max(0, min(pos - width // 3, len(text) - (width - 2)))
    return ("…" if start else "") + text[start:start + width - 2] + ("…" if start + width - 2 < len(text) else "")


def judge_excerpt(query: str, formatted: str, blocks: list[tuple[str, str]], cap: int = _JUDGE_CAP) -> str:
    """送 Jev 的资料节选（≤cap 字）。blocks=[(片标题, 片正文)]。放得下 → formatted 原样。"""
    if len(formatted) <= cap or not blocks:
        return formatted[:cap]
    budget = cap - sum(len(h) for h, _ in blocks) - 2 * (len(blocks) - 1)
    # 均分额度；短片用不完的余量匀给长片（注水法）——同样 ≤cap 字，长片能多给判断引擎一点上下文
    widths = [0] * len(blocks)
    left = list(range(len(blocks)))
    while left:
        share = max(60, budget // len(left))
        short = [i for i in left if len(blocks[i][1]) <= share]
        if not short:
            for i in left:
                widths[i] = share
            break
        for i in short:
            widths[i] = len(blocks[i][1])
            budget -= widths[i]
        left = [i for i in left if i not in short]
    return "\n\n".join(h + _anchor_window(t, query, w) for (h, t), w in zip(blocks, widths))[:cap]


def judge_material(query: str, formatted: str, hits: list[dict[str, Any]],
                   topic_page: dict[str, Any] | None = None) -> str:
    """search_knowledge_base 与评测脚本共用的唯一组织方式（片标题与 knowledge_base.format_hits 同形）。"""
    blocks = [(f"【资料：{h.get('source_name', '')}{h.get('age_note') or ''} #{h.get('chunk_idx', 0)}】", str(h.get("text") or ""))
              for h in hits]
    if topic_page:
        blocks.insert(0, (f"【主题页:{topic_page.get('topic', '')}】", str(topic_page.get("content") or "")))
    return judge_excerpt(query, formatted, blocks)


async def search_knowledge_base(query: str, chat_id: str | None = None) -> dict[str, Any]:
    """检索知识库。返回命中片 + 拼好的资料文本。

    作用域：
    - **显式传 chat_id**（Ann 对客库 concierge_kb）→ 只搜这一个 scope，物理隔离绝不串内部资料；
    - **不传 chat_id**（内部 Agent Aria/Iris/Atlas）→ 搜「公司知识库(KB_INTERNAL_SCOPE 共享)」+「本会话群专属资料」
      两个 scope 合并。原来只用会话 chat_id 当 scope，而 Dashboard 上传落在 internal → 永远查不到公司库。
    """
    import os

    from poc_pharma.shared.feature_flags import ff
    if not ff("KB_SEARCH"):  # 杀开关：库坏/检索带偏时单独关，Agent 如实说没查到
        return {"hits": [], "note": "知识库检索暂时维护中。"}
    # 专项小助手：助手对话只在挂的资料里找——不挂 = 不查；挑几份 = 只认这几份的命中。不是助手对话 / 显式作用域（Ann 对客）→
    # None，下面逐字节同原来。
    _only: frozenset[str] | None = None
    if chat_id is None:
        try:
            from poc_pharma.shared import custom_assistants
            _flt = custom_assistants.kb_filter()
        except Exception:  # noqa: BLE001
            _flt = None
        if _flt is not None and _flt[0] == "none":
            return {"hits": [], "note": "这个专项助手没有挂公司资料。"}
        if _flt is not None and _flt[0] == "selected":
            _only = _flt[1]
    if chat_id is not None:
        scopes = [chat_id]                                # 显式(Ann 对客)：只此一个，隔离
    else:
        # 企业命名空间化：内部库 scope internal → internal:{eid}，eid 从会话/操作者派生（单租户落自己企业·中央多租户按调用者精
        # 确归属·派生不出=裸 internal 向后兼容）。飞书群 conv(oc_) 本就全局唯一天然隔离，不动。检索端与上传端（dashboard
        # _kb_scope）同口径。
        base_internal = os.getenv("KB_INTERNAL_SCOPE", "internal")
        conv = current_chat_id.get("")
        internal = await _internal_scope(base_internal, conv)
        scopes = [internal] + ([conv] if conv and conv != internal and conv != base_internal else [])
    scopes = [s for s in scopes if s]
    if not scopes:
        return {"hits": [], "note": "当前没有可检索的知识库资料。"}
    try:
        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for sc in scopes:
            for h in await kb.search(sc, query, top_k=5 if _only is None else 30):
                if _only is not None and str(h.get("source_name", "")) not in _only:
                    continue
                key = (str(h.get("source_name", "")), str(h.get("text", ""))[:80])
                if key in seen:
                    continue
                seen.add(key)
                merged.append(h)
        hits = sorted(merged, key=lambda h: h.get("score", 0), reverse=True)[:5]
    except Exception as exc:  # 检索失败不崩工具链
        return {"hits": [], "note": f"知识库检索暂时不可用（{type(exc).__name__}）。"}
    # 计费只按积分；价格红线标记在下面照旧补）。主题页优先（KB2.0·定案v2）：问题点到了某页主题 → 先给"编译好的一页"（权威/
    # 干净），细节仍附原文命中片；页缺/差/读失败 → 纯原始检索（回退=今天的行为，绝不更差）。
    topic_page = None
    try:
        from poc_pharma.shared import topic_pages
        for sc in (scopes if _only is None else []):   # 挑几份资料的助手：主题页可能取自别的资料 → 不用
            topic_page = await topic_pages.match_page(sc, query)
            if topic_page:
                break
    except Exception:  # noqa: BLE001 - 主题页任何失败 → 回退原始检索
        topic_page = None
    if not hits and not topic_page:
        return {"hits": [], "note": "知识库里没找到相关资料。"}
    _annotate_age(hits)   # 时间感(C2)：过期资料标题后带「上传于…·一年多没人查过，可能过时」
    result: dict[str, Any] = {
        "hits": [{"source": h["source_name"], "text": h["text"], "score": h["score"]} for h in hits],
        "formatted": kb.format_hits(hits),
    }
    if topic_page:
        result["topic_page"] = {"topic": topic_page["topic"], "content": topic_page["content"]}
        head = (f"【主题页:{topic_page['topic']}】(依据:{topic_page.get('source_names', '')})\n"
                f"{topic_page['content']}")
        tail = f"\n\n—— 以下为原文命中片段 ——\n{result['formatted']}" if hits else ""
        result["formatted"] = head + tail
    # Jev「够不够回答」（做）：资料明显答不了这个问题 → 给模型一句硬提示「只引用资料里确有的、缺的如实说没查到、别补推测」。
    # 只做加法（仅在明显不够时标 False）。送出去的是检索命中片段的**脱敏节选**（judge.mask 打码·上限 1500 字·超长时每片均分
    # 取窗口），不是整库；没接/出错 → 不加。
    try:
        from poc_pharma.shared.judge_slots import kb_sufficient
        if await kb_sufficient(query, judge_material(query, result["formatted"], hits, topic_page)) is False:
            result["sufficient"] = False
            result["note"] = ("检索到的资料可能不足以回答这个问题：只引用资料里确有的内容，"
                              "缺的部分如实告诉用户没查到，不要补充推测。")
    except Exception:  # noqa: BLE001 判断层非承重
        pass
    # 价格红线标记（见模块头注释）：Rx 品名 + 价格 pattern 同片命中 → 附结构化标记
    # 主题页文本也进检查（写侧已清洗，这里是第二道保险）
    rx_names = await _rx_product_names()
    _texts = [h["text"] for h in hits] + ([topic_page["content"]] if topic_page else [])
    if rx_names and any(
        _PRICE_PAT.search(t) and any(n in t for n in rx_names) for t in _texts
    ):
        result["is_prescription"] = True
        result["compliance_note"] = _RX_KB_NOTE
    return result
