"""主题页蒸馏层(KB2.0·定案v2)——每产品/每政策「编译好的一页」。

痛点:答案质量全押在「检索有没有命中对的块」上,文档一多,"上传了但答不准"是客诉高发。做法:AI 把散在多份文件里关于同一主
题的信息汇编成干净一页(员工手册思路,一事一页);答问时**先读主题页**(权威/干净/一页讲清),细节再查原文;页面缺/差 → **回退
原始检索**——所以它坏了最多"质量差一点"。

归属(定案v2·计费只按积分):
- 蒸馏(distill_topic)由「过一遍/进化」按键或主题页「重蒸」触发,用了按积分扣;检索注入(kb_tool)对所有企业照常读。
- 存储/读取/回退=系统(本模块);"写什么怎么整合"=LLM+规则,可迭代。

价格红线正交:内容落库前过 _sanitize(Rx 品名+价格同现 → 价格数字抹成合规占位),
处方药 0 价在任何蒸馏物中依然成立;读路径 kb_tool 的 Rx 标记检查覆盖主题页文本。
fail-open:任何读写失败 → 回退原始检索,绝不阻断答问主链路。
"""
from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared.content_pack import text as content_text
from poc_pharma.shared.price_patterns import FMT_MORE, MULTI_CCY

_PAGE_CLIP = int(os.getenv("TOPIC_PAGE_MAX_CHARS", "2500"))   # 单页上限(一页讲清·防膨胀)
_DISTILL_DEADLINE = float(os.getenv("TOPIC_PAGE_DEADLINE", "45"))

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS kb_topic_pages (\n"
    "    page_id      SERIAL PRIMARY KEY,\n"
    "    chat_id      VARCHAR(120) NOT NULL,\n"      # scope 与 KB 同口径(internal:{eid} 等·天然隔离)
    "    topic        VARCHAR(200) NOT NULL,\n"      # 主题名(产品/政策)
    "    content      TEXT NOT NULL,\n"              # 编译好的一页(落库前已过价格红线清洗)
    "    source_names TEXT DEFAULT '',\n"            # 依据哪几篇(分号分隔·可追溯)
    "    quality      VARCHAR(12) DEFAULT 'ok',\n"   # ok/poor(poor=读路径跳过→回退原始检索)
    "    updated_at   TIMESTAMPTZ DEFAULT NOW(),\n"
    "    UNIQUE(chat_id, topic)\n"
    ");\n"
    "CREATE INDEX IF NOT EXISTS idx_topic_pages_chat ON kb_topic_pages(chat_id);\n"
)
_schema_ready = False

# 与 kb_tool._PRICE_PAT 同口径(本地副本·不动价格红线文件)
_PRICE_PAT = re.compile(
    FMT_MORE + "|"   # E11 价格写法补全放最前：同一位置先试前面的分支，才能整段抹（原有分支认到「¥1」就停）
    r"[¥￥]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*元|(?:出厂价|批发价|零售价|协议价|VIP\s*价|单价)\s*[:：]?\s*\d+(?:\.\d+)?"
    + "|" + MULTI_CCY   # 多币种
)

_SYS_DISTILL = content_text("knowledge.topic_page_sys")


async def _ensure_schema() -> None:
    global _schema_ready
    if _schema_ready:
        return
    async with get_connection() as conn:
        await conn.execute(_SCHEMA)
    _schema_ready = True


async def _sanitize(content: str) -> str:
    """价格红线清洗(写侧兜底):Rx 品名与价格同现 → 价格数字抹成合规占位。

    正常 OTC 主题页不受影响;识别错的方向=多抹(安全侧)。"""
    try:
        from poc_pharma.shared.kb_tool import _rx_product_names
        rx_names = await _rx_product_names()
    except Exception:  # noqa: BLE001
        rx_names = set()
    if rx_names and any(n in content for n in rx_names) and _PRICE_PAT.search(content):
        return _PRICE_PAT.sub("【依规不显示】", content)
    return content


async def upsert_page(chat_id: str, topic: str, content: str, source_names: str = "") -> dict:
    """写/更新一页主题页(蒸馏产物落库唯一入口——价格红线清洗在此焊死)。"""
    topic = (topic or "").strip()[:200]
    content = (content or "").strip()[:_PAGE_CLIP]
    if not (chat_id and topic and content):
        return {"ok": False, "skipped": "empty"}
    if len(topic) < _MIN_TOPIC:   # 写侧焊死:过短主题区分度不够,入库=万能错答
        return {"ok": False, "skipped": "topic_too_short"}
    # 污染会话（注入命中/含联网材料）不蒸馏——防注入文本借主题页持久化后被检索复读。fail-open：查询失败按未污染（下方
    # _sanitize 价格红线清洗仍执行）。
    try:
        from poc_pharma.shared import taint
        if await taint.is_tainted(chat_id):
            return {"ok": False, "skipped": "tainted"}
    except Exception:  # noqa: BLE001
        pass
    content = await _sanitize(content)
    await _ensure_schema()
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO kb_topic_pages(chat_id, topic, content, source_names, quality, updated_at) "
            "VALUES($1,$2,$3,$4,'ok',NOW()) "
            "ON CONFLICT (chat_id, topic) DO UPDATE SET "
            "content=EXCLUDED.content, source_names=EXCLUDED.source_names, "
            "quality='ok', updated_at=NOW()",
            chat_id, topic, content, source_names)
    return {"ok": True, "topic": topic, "chars": len(content)}


_NOISE = re.compile(r"[（(【\[].*?[)）】\]]|\d{4}年|\d{1,2}月|第?[一二三四五六七八九十]季度"
                    r"|v?\d+(?:\.\d+)*|最终版?|修订版?|定稿|正式版?|草案|副本|final|draft", re.I)
_SPLIT = re.compile(r"[\s\-_·、,，/\\|]+")


_MIN_TOPIC = 3   # 主题名最短长度:短于它=区分度不够,当主题会命中一切提问(复审抓到「报」)


def clean_topic(name: str) -> str:
    """文件名/标题 → 干净主题名(剥日期/版本/括号噪声)。与 match_page 的匹配口径同源。

    《2026年第三季度渠道价格政策(修订版)》→「渠道价格政策」。

    剥完若太短(如「2026年6月报」→「报」)必须**回退原名**——否则「报」当主题名,任何含「报」字的提问(报价/上报/报告)都会
    命中它,等于给知识库装了个万能错答。"""
    s = _NOISE.sub(" ", name or "")
    s = " ".join(t for t in _SPLIT.split(s) if t).strip()
    if len(s) < _MIN_TOPIC:
        return (name or "").strip()
    return s


def _tokens(s: str) -> set[str]:
    """主题名 → 核心词集合:剥掉日期/版本/括号噪声后按分隔符切,再补 2-gram 兜中文连写。"""
    clean = _NOISE.sub(" ", s or "").strip()
    toks = {t for t in _SPLIT.split(clean) if len(t) >= 2}
    for t in list(toks):        # 中文常连写("渠道价格政策"),补 2-gram 便于与问句求交
        if len(t) > 4:
            toks |= {t[i:i + 2] for i in range(len(t) - 1)}
    return toks


async def match_page(chat_id: str, query: str) -> dict | None:
    """读路径:问题命中哪页主题 → 回那一页;poor 质量页跳过(回退原始检索)。
    任何失败 → None(回退),绝不炸检索。

    (命中率):原先要求**整串主题名出现在问句里**,而主题名来自文件名(《2026年第三季度渠道价格政策(修订版).docx》),现实中
    永远不会整串出现 → 主题页只写不读、白烧积分。改成:①整串包含(最强,优先);②剥掉日期/版本/括号噪声后的核心词与问句求交,
    交集≥2 或覆盖率≥60% 才算命中(宁可不命中回退原始检索,也不要答非所问)。"""
    query = (query or "").strip()
    if not (chat_id and query):
        return None
    try:
        await _ensure_schema()
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT topic, content, source_names FROM kb_topic_pages "
                "WHERE chat_id=$1 AND quality='ok' ORDER BY updated_at DESC LIMIT 100", chat_id)
        best, best_score = None, 0.0
        for r in rows:
            topic = r["topic"] or ""
            if not topic:
                continue
            # ① 整串命中=最强信号,直接回。**但短主题不走这条捷径**——
            # 「报」in「帮我出个报价单」会命中,必须交给②的核心词判定。
            if len(topic) >= _MIN_TOPIC and topic in query:
                return dict(r)
            toks = _tokens(topic)
            if not toks:
                continue
            hit = {t for t in toks if t in query}    # ② 核心词交集
            score = len(hit) / len(toks)
            if (len(hit) >= 2 or score >= 0.6) and score > best_score:
                best, best_score = dict(r), score
        return best
    except Exception:  # noqa: BLE001 回退原始检索
        return None


async def list_pages(chat_id: str) -> list[dict]:
    await _ensure_schema()
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT topic, quality, source_names, updated_at, length(content) AS chars "
            "FROM kb_topic_pages WHERE chat_id=$1 ORDER BY updated_at DESC", chat_id)
    return [dict(r) for r in rows]


async def mark_poor(chat_id: str, topic: str) -> dict:
    """标一页质量差 → 读路径跳过、回退原始检索(不删,重蒸即复活)。"""
    await _ensure_schema()
    async with get_connection() as conn:
        await conn.execute(
            "UPDATE kb_topic_pages SET quality='poor' WHERE chat_id=$1 AND topic=$2",
            chat_id, topic)
    return {"ok": True}


async def invalidate_by_source(chat_id: str, source_name: str) -> dict:
    """源资料失效 → 依赖它的主题页立刻停用(审计红级修复·失效通道)。

    触发时机(三处): 资料被取代链打入遗忘分区 / 被删除 / 被转成机密。
      ①**价格红线/正确性**——刚把作废政策打入冷库,的主题页却拿它的冻结副本以「权威页」身份排在原文之前答客户,取代链白做
      ②**PIPL 删除权**——老板删了含 PII/错误内容的资料,主题页里的副本还在被 AI 引用。做法:标 quality='poor'(读路径自动
    跳过),不删页——下次蒸馏会用现存有效资料重建;误判时 revalidate_by_source 可恢复。"""
    if not (chat_id and source_name):
        return {"ok": False, "skipped": "empty"}
    try:
        await _ensure_schema()
        async with get_connection() as conn:
            r = await conn.execute(
                "UPDATE kb_topic_pages SET quality='poor' "
                "WHERE chat_id=$1 AND position($2 in source_names) > 0 AND quality='ok'",
                chat_id, source_name)
        try:
            n = int(str(r).rsplit(" ", 1)[-1])
        except ValueError:
            n = 0
        return {"ok": True, "invalidated": n}
    except Exception:  # noqa: BLE001 失效钩子绝不阻断删除/取代主链路
        return {"ok": False, "error": "invalidate_failed"}


async def revalidate_by_source(chat_id: str, source_name: str) -> dict:
    """源资料捞回/转回非机密 → 依赖它的页**在其余依赖源都健在时**才恢复可用。

    复审红线(6 个审计员独立发现):原先「任一来源被捞回就整页翻回 ok」——一份资料捞回,会把「因**别的**资料被删除/转机密而
    停用」的页一并放出 →刚建的 PIPL 删除权与机密隔离当场被自己拆掉(已删内容的蒸馏副本复活成权威页)。改成:逐页核对
    source_names 里**每一个**依赖源的现状(还在库里、未被取代、非机密),全都健在才恢复;有任一不满足 → 保持 poor(下次蒸馏
    会用现存有效资料重建)。"""
    if not (chat_id and source_name):
        return {"ok": False, "skipped": "empty"}
    try:
        await _ensure_schema()
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT topic, source_names FROM kb_topic_pages "
                "WHERE chat_id=$1 AND position($2 in source_names) > 0 AND quality='poor'",
                chat_id, source_name)
            restored = 0
            for r in rows:
                deps = [s.strip() for s in str(r["source_names"] or "").split(";") if s.strip()]
                if not deps:
                    continue
                # 每个依赖源都必须:仍在库、未被取代、非机密
                alive = await conn.fetchval(
                    "SELECT count(*) FROM kb_sources WHERE chat_id=$1 AND source_name = ANY($2::text[]) "
                    "AND superseded_at IS NULL AND sensitivity <> 'confidential'",
                    chat_id, deps)
                if int(alive or 0) != len(set(deps)):
                    continue      # 还有别的源没恢复 → 这页继续停用
                await conn.execute(
                    "UPDATE kb_topic_pages SET quality='ok' WHERE chat_id=$1 AND topic=$2",
                    chat_id, r["topic"])
                restored += 1
        return {"ok": True, "restored": restored}
    except Exception:  # noqa: BLE001
        return {"ok": False}


async def delete_page(chat_id: str, topic: str) -> dict:
    await _ensure_schema()
    async with get_connection() as conn:
        await conn.execute(
            "DELETE FROM kb_topic_pages WHERE chat_id=$1 AND topic=$2", chat_id, topic)
    return {"ok": True}


async def distill_topic(chat_id: str, topic: str, client: Any = None) -> dict:
    """蒸馏一页:检索该主题的原文片段 → LLM 编译成一页 → upsert(价格红线清洗在 upsert 里)。

    调用方=「过一遍/进化」按键 / 主题页「重蒸」(按积分扣·积分闸在端点)——本函数只管把活干对;失败 → {"ok": False}(页面保
    持旧版或不存在,读路径自动回退原始检索)。"""
    try:
        from poc_pharma.shared import knowledge_base as kb
        hits = await kb.search(chat_id, topic, top_k=8)
        if not hits:
            return {"ok": False, "skipped": "no_material"}
        material = "\n\n".join(f"【{h['source_name']}】{h['text']}" for h in hits)
        if client is None:
            from poc_pharma.shared.llm_client import AsyncAnthropic
            client = AsyncAnthropic(internal=True)
        from poc_pharma.shared.model_registry import default_model, effective_model
        try:   # 行业视角(通用行业=空串零变化)
            from poc_pharma.shared.industry_packs import industry_hint
            _hint = industry_hint()
        except Exception:  # noqa: BLE001
            _hint = ""
        resp = await asyncio.wait_for(
            client.messages.create(
                model=effective_model(default_model()), max_tokens=1200,
                system=_SYS_DISTILL.format(topic=topic) + _hint,
                messages=[{"role": "user", "content": material[:8000]}]),
            timeout=_DISTILL_DEADLINE)
        try:
            from poc_pharma.shared.llm_cache import log_cache_usage
            log_cache_usage(resp, "topic_pages")   # 计费归因(走积分)
        except Exception:  # noqa: BLE001
            pass
        content = "".join(getattr(b, "text", "") for b in resp.content
                          if getattr(b, "type", "") == "text").strip()
        if not content:
            return {"ok": False, "skipped": "empty_distill"}
        srcs = ";".join(dict.fromkeys(h["source_name"] for h in hits))
        return await upsert_page(chat_id, topic, content, source_names=srcs)
    except Exception:  # noqa: BLE001 蒸馏失败=页面不变·读路径回退原始检索
        return {"ok": False, "error": "distill_failed"}


__all__ = [
    "delete_page",
    "distill_topic",
    "list_pages",
    "mark_poor",
    "match_page",
    "upsert_page",
]
