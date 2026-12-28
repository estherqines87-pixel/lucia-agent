"""沉淀多轮审核 + 「过一遍/进化」引擎(KB2.0·定案v2)。

沉淀流水线(三轮不同视角,不是同一问题问三遍):
  第1轮=提炼(experience_engine.analyze·已有) →
  第2轮=独立复核(本模块·专挑毛病:可信?废话?混敏感内容?) →
  第3轮=交叉核对(本模块·对照已沉淀经验:重复?矛盾?) →
  全过 → 储备(draft·「进化」一键吸收);任一轮拿不准 → 收件箱(inbox·老板过目再入)。

**审核铁律(fail-to-human)**:审核链任何一步失败 → 全部条目转收件箱找老板,
绝不"审核挂了就当过了"自动入库——审核不能出任何差错,出不了 AI 就交给人。

按键语义:
- 「过一遍」sweep = 手动触发(取代每晚自动跑·老板不喜欢被动烧钱),按前 estimate 预告积分;
- 「进化」evolve = 把储备(AI 三轮全过的)一键吸收进经验库/团队资产/人设配置,≥1 条即可按;
- 计费只按积分:原来的买断门已取消,端点只过积分闸(dashboard_api._points_gate),用了按积分扣。

价格红线正交:提炼层已过 filter_rx_price;第2轮再把"混价格/敏感信息"当毛病挑(双保险)。
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

_DEADLINE = float(os.getenv("DEPOSIT_REVIEW_DEADLINE", "40"))
_POINTS_PER_CONV = int(os.getenv("EVOLUTION_POINTS_PER_CONV", "5"))   # 积分预告粗估·可调

_SYS_R2 = content_text("knowledge.deposit_check_sys")
_SYS_R3 = content_text("knowledge.deposit_cross_sys")


async def _round(client: Any, system: str, body: str, n_items: int) -> list[dict]:
    """跑一轮审核,返回 verdicts。解析不出/条数对不上 → 抛(上层转人工)。"""
    from poc_pharma.shared.model_registry import default_model, effective_model
    resp = await asyncio.wait_for(
        client.messages.create(
            model=effective_model(default_model()), max_tokens=1500, system=system,
            messages=[{"role": "user", "content": body}]),
        timeout=_DEADLINE)
    try:
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "deposit_review")
    except Exception:  # noqa: BLE001
        pass
    raw = "".join(getattr(b, "text", "") for b in resp.content
                  if getattr(b, "type", "") == "text").strip()
    if raw.startswith("```"):
        raw = raw.split("```", 2)[1].lstrip("json").strip() if "```" in raw[3:] else raw.strip("`")
    verdicts = json.loads(raw).get("verdicts", [])
    by_idx = {int(v.get("idx", -1)): v for v in verdicts if isinstance(v, dict)}
    if not all(i in by_idx for i in range(n_items)):
        raise ValueError("verdicts incomplete")
    return [by_idx[i] for i in range(n_items)]


def _fmt_items(items: list[dict]) -> str:
    return "\n".join(f"{i}. 【{it.get('title', '')}】{it.get('content', '')[:300]}"
                     for i, it in enumerate(items))


async def review_items(items: list[dict], existing_titles: list[str],
                       client: Any = None) -> dict[str, Any]:
    """第2+3轮审核。返回 {"passed":[item...], "unsure":[{**item,"reason":...}...], "reviewed":bool}。

    **fail-to-human**:任何异常 → 全部 unsure(reviewed=False)——审核出不了结论就交老板。"""
    if not items:
        return {"passed": [], "unsure": [], "reviewed": True}
    # Jev 预筛：四问皆稳=pass、任一问明显不过=unsure（定型原因），其余才进下面两轮大模型。没接/出错 → 空字典 → 全部走原路。
    pre: dict[int, str] = {}
    try:
        from poc_pharma.shared.judge_slots import deposit_prepass
        pre = await deposit_prepass(items, existing_titles)
    except Exception:  # noqa: BLE001 判断层非承重
        pre = {}
    passed = [it for i, it in enumerate(items) if pre.get(i) == "pass"]
    unsure = [{**it, "reason": pre[i]} for i, it in enumerate(items) if i in pre and pre[i] != "pass"]
    items = [it for i, it in enumerate(items) if i not in pre]
    if not items:
        return {"passed": passed, "unsure": unsure, "reviewed": True}
    try:
        if client is None:
            from poc_pharma.shared.llm_client import AsyncAnthropic
            client = AsyncAnthropic(internal=True)
        # 行业视角(按行业判断什么有用·行业关键信号绝不遗漏);通用行业=空串零变化
        try:
            from poc_pharma.shared.industry_packs import industry_hint
            hint = industry_hint()
        except Exception:  # noqa: BLE001
            hint = ""
        v2 = await _round(client, _SYS_R2 + hint, _fmt_items(items), len(items))
        titles = "、".join(existing_titles[:50]) or "(暂无)"
        body3 = f"【已沉淀经验标题】{titles}\n\n【新条目】\n{_fmt_items(items)}"
        v3 = await _round(client, _SYS_R3 + hint, body3, len(items))
        for i, it in enumerate(items):
            bad = [v for v in (v2[i], v3[i]) if str(v.get("verdict", "")) != "pass"]
            if bad:
                reason = "；".join(str(v.get("reason", "")).strip() or "审核拿不准" for v in bad)
                unsure.append({**it, "reason": reason})
            else:
                passed.append(it)
        return {"passed": passed, "unsure": unsure, "reviewed": True}
    except Exception:  # noqa: BLE001 审核链失败 → 剩余全转人工,绝不当过了（预筛已定的保留）
        return {"passed": passed,
                "unsure": unsure + [{**it, "reason": "自动审核未完成,请老板过目"} for it in items],
                "reviewed": False}


async def _existing_titles(enterprise_id: int | None) -> list[str]:
    try:
        from poc_pharma.shared import experience_engine
        reports = await experience_engine.list_reports(enterprise_id, limit=50)
        return [str(r.get("title", "")) for r in (reports or []) if r.get("title")]
    except Exception:  # noqa: BLE001
        return []


async def _split_report(report_id: int, enterprise_id: int | None,
                        passed: list[dict], unsure: list[dict]) -> None:
    """按审核结果拆报告:原报告只留通过条目(=储备);拿不准的另立 inbox 报告(=收件箱)。

    (fail-to-human 漏气):
    ①**报告正文从未进过审核**——第2/3轮只看条目。若一条都没过(passed 空),整份报告必须
      转 inbox 交人工,不能留在 draft 让「进化」把未过审正文整篇吸进经验库。
    ②draft 有两种来源(手动提炼 / 三轮全过),原先「进化」一律当成过审。给过审的打显式
      reviewed 标记,evolve_all 只吸这一类。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import experience_engine, field_crypto
    await experience_engine._ensure_reviewed_column()   # 进程内一次(DDL 不上热路径)
    async with db_client.get_connection() as conn:
        # UPDATE 与 INSERT 原是两步裸写——中间崩掉=原报告已改成只剩通过条目、存疑条目的收件箱报告没建出来 → 存疑内容整批人间蒸发。
        # 同事务原子化。
        async with conn.transaction():
            if passed:
                await conn.execute(
                    "UPDATE experience_reports SET items_enc=$2, reviewed=TRUE WHERE id=$1",
                    report_id, field_crypto.encrypt(json.dumps(passed, ensure_ascii=False)))
            else:
                # 一条都没过 → 正文也没人审过 → 整份转收件箱等老板,绝不留给「进化」
                await conn.execute(
                    "UPDATE experience_reports SET items_enc=$2, reviewed=FALSE, status='inbox' "
                    "WHERE id=$1", report_id, field_crypto.encrypt("[]"))
            if unsure:
                note = ("以下条目自动审核拿不准,请老板过目:确认无误点「确认沉淀」,有问题直接删除。\n\n"
                        + "\n".join(f"- 【{u.get('title', '')}】{u.get('content', '')}\n"
                                    f"  ⚠ 存疑原因:{u.get('reason', '')}" for u in unsure))
                await conn.execute(
                    "INSERT INTO experience_reports(enterprise_id, title, won_count, lost_count, "
                    "report_enc, items_enc, status, created_by) VALUES($1,$2,0,0,$3,$4,'inbox',$5)",
                    enterprise_id, f"待老板确认·{len(unsure)}条存疑",
                    field_crypto.encrypt(note),
                    field_crypto.encrypt(json.dumps(
                        [{k: v for k, v in u.items() if k != "reason"} for u in unsure],
                        ensure_ascii=False)), "沉淀审核")


async def estimate(enterprise_id: int | None, days: int = 7) -> dict[str, Any]:
    """「过一遍」按前预告:要分析几段对话、预计消耗多少积分(粗估·env 可调)。

    (口径不实):原先把**全部近期对话**都算进预告,而实际只提炼命中「成交/流失」的那一小撮 → 报「180 段」实际只处理 6 段,
    老板会觉得被骗。改成用同一套分桶逻辑真数命中数,并把扫描总数一并回给前端(话术:近 7 天 180 段里有 6 段可提炼)。"""
    scanned, n = 0, 0
    try:
        from poc_pharma.shared import experience_engine
        corpus = await experience_engine.pull_corpus(enterprise_id, days=days, limit=200)
        n = len(corpus.get("won") or []) + len(corpus.get("lost") or [])
        scanned = int(corpus.get("total") or 0) or n
    except Exception:  # noqa: BLE001
        scanned, n = 0, 0
    return {"conversations": n, "scanned": scanned,
            "points_estimate": (n * _POINTS_PER_CONV) if n else 0,
            "note": ("实际消耗按真实用量结算,以积分账单为准" if n
                     else "近期没有可提炼的成交/流失对话——多积累些对话再来")}


async def sweep(enterprise_id: int | None, *, days: int = 7, created_by: str = "",
                client: Any = None) -> dict[str, Any]:
    """说明见下方代码。"""
    from poc_pharma.shared import experience_engine
    r = await experience_engine.analyze_from_history(
        enterprise_id, days=days, created_by=created_by, anthropic_client=client)
    if not isinstance(r, dict) or r.get("error") or not r.get("report_id"):
        return r if isinstance(r, dict) else {"error": "提炼失败"}
    titles = await _existing_titles(enterprise_id)
    review = await review_items(r.get("items") or [], titles, client=client)
    await _split_report(int(r["report_id"]), enterprise_id,
                        review["passed"], review["unsure"])
    try:   # 温和提醒计时(采纳):记住这次「过一遍」时间,一周没过前端轻提醒一句
        import time as _t

        from poc_pharma.shared import webauth as _wa
        _r = await _wa._get_redis()
        await _r.set(f"evolution:last_sweep:{enterprise_id or 0}", str(int(_t.time())))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "report_id": r["report_id"], "title": r.get("title", ""),
            "passed": len(review["passed"]), "unsure": len(review["unsure"]),
            "reviewed": review["reviewed"]}


async def reserve_status(enterprise_id: int | None) -> dict[str, Any]:
    """储备计数(「进化」按钮:≥1 即可按·不设门槛)+收件箱计数(顶栏弹窗提醒用)。"""
    # 原来拿「最近 100 份(全状态)」再过滤——确认过的报告攒多后，老 draft/inbox被挤出窗口 → 计数偏小、收件箱"消失"。改按
    # status 各自查全量（有界 500）。
    try:
        from poc_pharma.shared import experience_engine
        _drafts = await experience_engine.list_reports(enterprise_id, limit=500, status="draft") or []
        inbox = await experience_engine.list_reports(enterprise_id, limit=500, status="inbox") or []
    except Exception:  # noqa: BLE001
        _drafts, inbox = [], []
    # 与 evolve_all 同口径:只有三轮全过(reviewed)的 draft 才算「可进化的储备」
    reserve = [r for r in _drafts if r.get("reviewed")]
    items = 0
    for r in reserve[:20]:   # 储备份数少·逐份取真实条目数(list_reports 不带)
        try:
            from poc_pharma.shared import experience_engine as _ee
            rep = await _ee.get_report(int(r["id"]), enterprise_id=enterprise_id)
            items += len((rep or {}).get("items") or [])
        except Exception:  # noqa: BLE001
            continue
    # 温和提醒(采纳):距上次「过一遍」超 7 天 → 前端轻提醒一句(只提醒·绝不自动扣)
    sweep_remind = False
    try:
        import time as _t

        from poc_pharma.shared import webauth as _wa
        _r = await _wa._get_redis()
        raw = await _r.get(f"evolution:last_sweep:{enterprise_id or 0}")
        last = int(raw.decode() if isinstance(raw, bytes) else raw) if raw else 0
        sweep_remind = bool(last) and (_t.time() - last > 7 * 86400)
    except Exception:  # noqa: BLE001
        sweep_remind = False
    return {"reserve_reports": len(reserve), "reserve_items": items,
            "inbox_reports": len(inbox), "can_evolve": len(reserve) > 0,
            "sweep_remind": sweep_remind}


async def _internal_scope(enterprise_id: int | None) -> str:
    """内部库 scope(与 kb_tool 检索端同口径:单租户裸 internal·多租户 internal:{eid})。

    (fail-open → fail-closed):原先多租户下派生不出企业时回落**裸 internal**,与 kb_tool._internal_scope 已修好的
    fail-closed 口径相反 →
    ①蒸馏/沉淀写进共享命名空间(串库风险);②写进的 scope 与检索端算出的不一致 = 写 A 查 B,
    蒸出来的页/沉淀的经验读侧永远命不中(功能白做)。"""
    base = os.getenv("KB_INTERNAL_SCOPE", "internal")
    try:
        from poc_pharma.shared import tenant
        if await tenant.is_multi_tenant():
            if enterprise_id is None:
                return f"{base}:__none__"      # 多租户派生不出 → 匹配空,绝不落进共享库
            return tenant.scope_kb(base, int(enterprise_id))
    except Exception:  # noqa: BLE001 判定异常:单租户回落裸 base(客户机零影响)
        try:
            from poc_pharma.shared import tenant as _t
            if _t.is_multi_tenant_sync():
                return f"{base}:__none__"
        except Exception:  # noqa: BLE001
            pass
    return base


_EVOLVE_PAGE_CAP = int(os.getenv("EVOLVE_TOPIC_PAGES", "5"))   # 每次进化最多蒸几页(积分可控)


async def _refresh_topic_pages(enterprise_id: int | None) -> int:
    """进化顺带维护主题页(KB2.0的蒸馏触发器):重蒸已有页 + 给近期新入库的大文档建页。

    页蒸得差 → 读路径自动回退原始检索;单页失败跳过。返回刷新页数。"""
    scope = await _internal_scope(enterprise_id)
    from poc_pharma.shared import topic_pages
    topics: list[str] = []
    try:
        # list_pages 按 updated_at DESC 排,原先直接取前 N → **最近刚蒸的反复重蒸、老页永远轮不到**。改成取「最久没更新的」优先
        # 重蒸(轮转覆盖全部页)。
        pages = await topic_pages.list_pages(scope)
        topics = [p["topic"] for p in reversed(pages)]
    except Exception:  # noqa: BLE001
        topics = []
    try:   # 近期入库、块数≥3 的文档 → 建新页
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT source_name FROM kb_sources WHERE chat_id=$1 "
                "AND superseded_at IS NULL AND chunk_count>=3 "
                "AND kind NOT IN ('experience','research') "
                "ORDER BY source_id DESC LIMIT 10", scope)
        for r in rows:
            # 文件名去噪(日期/版本/括号)后当主题,别拿「2026年第三季度渠道价格政策(修订版)」这种整串当主题——读侧永远命不中。与
            # match_page 的核心词口径对齐。
            raw = str(r["source_name"]).rsplit(".", 1)[0].strip()
            topic = topic_pages.clean_topic(raw)[:60]
            if topic and topic not in topics:
                topics.append(topic)
    except Exception:  # noqa: BLE001
        pass
    done = 0
    for topic in topics[:_EVOLVE_PAGE_CAP]:
        try:
            res = await topic_pages.distill_topic(scope, topic)
            if res.get("ok"):
                done += 1
        except Exception:  # noqa: BLE001
            continue
    return done


async def evolve_all(enterprise_id: int | None, *, confirmed_by: str = "") -> dict[str, Any]:
    """「进化」:把储备(三轮全过的 draft)一键全部吸收 + 顺带重蒸主题页 → 进化报告。
    收件箱(inbox)不动,等老板。"""
    from poc_pharma.shared import experience_engine
    reports = await experience_engine.list_reports(enterprise_id, limit=500, status="draft") or []
    # 只吸「三轮全过」的储备(reviewed=True)——手动提炼的 draft 没经过审核链,要么老板在收件箱逐条确认,要么按「过一遍」走完审
    # 核,绝不由「进化」一键吞下。
    drafts = [r for r in reports if r.get("reviewed")]
    if not drafts:
        return {"error": "暂无可进化的储备,先按「过一遍」攒一些"}
    absorbed, assets = 0, 0
    for r in drafts:
        try:
            res = await experience_engine.confirm_report(
                int(r["id"]), enterprise_id=enterprise_id, confirmed_by=confirmed_by)
            if res.get("ok"):
                absorbed += 1
                assets += int(res.get("assets_saved", 0) or 0)
        except Exception:  # noqa: BLE001 单份失败跳过,其余照吸
            continue
    # 全部吸收失败(absorbed=0)原来也回「吸收 0 份…AI 更懂公司了」——什么都没吸还报喜。如实报失败，储备保持原样可重试。
    if not absorbed:
        return {"error": f"储备吸收失败（{len(drafts)} 份都没吸进去），储备未动——请稍后再按一次「进化」"}
    pages = 0
    try:   # 主题页维护失败不影响吸收主流程
        pages = await _refresh_topic_pages(enterprise_id)
    except Exception:  # noqa: BLE001
        pages = 0
    note = f"本次进化吸收 {absorbed} 份经验报告、{assets} 条团队资产"
    if len(drafts) > absorbed:
        note += f"（{len(drafts) - absorbed} 份没吸进去，下次进化会再试）"
    if pages:
        note += f",更新 {pages} 页主题手册"
    return {"ok": True, "reports_absorbed": absorbed, "assets_saved": assets,
            "topic_pages": pages, "note": note + ",AI 更懂公司了"}


__all__ = [
    "estimate",
    "evolve_all",
    "reserve_status",
    "review_items",
    "sweep",
]
