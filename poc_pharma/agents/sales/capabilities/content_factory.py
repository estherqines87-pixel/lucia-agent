"""内容工厂（立项、全清令落地·Aria 能力）。

把单件生成升级成**批量流水线**：给一段产品/活动简介（或直接给选题清单）→ 批量出稿 +
**多渠道改写**（同一选题产出 公众号长文 / 朋友圈短文 / 海报文案 三种版本）→ 贴企业口径
（知识库里的品牌/口径资料 best-effort 注入）→ 台账留痕（「内容工厂台账」幂等 upsert）。

价格红线/合规双闸（清单逐字要求）：每篇成稿出口 = filter_rx_price（结构化承重门）→rx_scrub（品名+价格同现抹价）→
claim_guard.soften_absolute_claims（绝对化用语软化·防瞎编卖点）。上限硬闸：选题≤6、渠道≤3、总稿≤18（防一句话打爆积分）。
权限：营销物料=销售组（RBAC 与 generate_marketing_ppt 同组）。全程 fail-open 不装成功。内容中心：每篇成稿同时落草稿库
（content_drafts），回复带草稿编号——对外发布另走发布安全闸 + 老板确认的审批单，这里只出稿不发布。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.shared import brain_tiers as _bt

_MODEL = os.getenv("CONTENT_FACTORY_MODEL") or _bt.LITE
_MAX_TOPICS, _MAX_CHANNELS, _MAX_PIECES = 6, 3, 18
# （超时按新旗舰重估）：整批是在 Aria 一次作答里串行写的（Aria 单次作答上限 110 秒·先想再答关着 90 秒）。指派成新一代旗
# 舰时每篇都要想一下：显式 effort low + 每篇单次 45 秒；整批超过 75 秒就不再开新的一篇（已写好的照常交、没写的如实列进
# 「没写成」）——原来超过 Aria 的上限会连已写好的一起丢掉。env CONTENT_FACTORY_BUDGET_S 可调。
_PIECE_TIMEOUT_V55 = 45.0


def _budget_s() -> float:
    try:
        return max(10.0, float(os.getenv("CONTENT_FACTORY_BUDGET_S", "75")))
    except ValueError:
        return 75.0

_CHANNEL_STYLES: dict[str, str] = {
    "公众号": "公众号长文：500-800 字，小标题分段，开头一句话钩子，结尾行动引导；口吻专业亲和。",
    "朋友圈": "朋友圈短文：80 字以内，口语化，最多 2 个 emoji，带一句行动号召。",
    "海报": "海报文案：主标题≤12 字 + 副标题≤20 字 + 一句行动号召，三行分别给出。",
}

_client: Any = None


def _client_get() -> Any:
    global _client
    if _client is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        _client = AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY", ""))
    return _client


async def _brand_context() -> str:
    """知识库里的品牌/口径资料（best-effort·没有=空串零影响）。

    scope 必须走 kb_tool._internal_scope：单租户客户机=裸 internal（行为不变），
    中央多租户=internal:{eid}、派生不出则 __none__ fail-closed——直传裸 internal 会
    重新打开 F3 修补关掉的 fail-open 面（命中未命名空间化的存量共享文档）。
    """
    try:
        from poc_pharma.shared import kb_tool, knowledge_base
        scope = await kb_tool._internal_scope("internal", kb_tool.current_chat_id.get(""))
        hits = await knowledge_base.search(scope, "品牌 口径 规范 定位", top_k=3)
        return "\n".join(str(h.get("content") or "")[:300] for h in hits or [])[:900]
    except Exception:  # noqa: BLE001
        return ""


async def _polish(text: str) -> str:
    """成稿出口三重闸：价格红线双保险 + 绝对化用语软化。任何一层失败都不放生稿。"""
    from poc_pharma.shared import claim_guard, rx_scrub
    from poc_pharma.shared.rx_filter import filter_rx_price
    t = await rx_scrub.scrub_text(filter_rx_price(text, ""))
    return claim_guard.soften_absolute_claims(t)


async def produce_content_batch(
    brief: str, topics: list[str] | None = None,
    channels: list[str] | None = None, count: int = 3,
) -> dict[str, Any]:
    """批量出稿。brief=产品/活动简介；topics 缺省=按 brief 自拟 count 个选题。"""
    b = (brief or "").strip()
    if not b and not topics:
        return {"ok": False, "error": "请给一段产品/活动简介，或直接给选题清单"}
    chs = [c for c in (channels or list(_CHANNEL_STYLES)) if c in _CHANNEL_STYLES][:_MAX_CHANNELS]
    if not chs:
        chs = list(_CHANNEL_STYLES)
    tps = [str(t).strip() for t in (topics or []) if str(t).strip()][:_MAX_TOPICS]
    dropped_note = ""
    if topics and len(topics) > _MAX_TOPICS:
        dropped_note = f"（选题超上限，只取前 {_MAX_TOPICS} 个）"
    if not tps:
        tps = await _draft_topics(b, max(1, min(int(count or 3), _MAX_TOPICS)))
        if not tps:
            return {"ok": False, "error": "选题拟不出来（服务繁忙），请稍后再试或直接给选题"}
    brand = await _brand_context()
    pieces: list[dict[str, str]] = []
    failed: list[str] = []
    import time as _time
    t0, budget, out_of_time = _time.monotonic(), _budget_s(), 0
    for tp in tps:
        for ch in chs:
            if len(pieces) >= _MAX_PIECES:
                break
            if _time.monotonic() - t0 > budget:   # 时间到：不再开新的一篇（已写好的照常交）
                failed.append(f"{tp}·{ch}")
                out_of_time += 1
                continue
            text = await _write_piece(b, tp, ch, brand)
            if text:
                pieces.append({"topic": tp, "channel": ch, "text": text})
            else:
                failed.append(f"{tp}·{ch}")
    logged = await _log_ledger(pieces) if pieces else False
    saved = await _save_drafts(pieces) if pieces else {"ids": [], "note": ""}
    note = f"共 {len(pieces)} 篇（{len(tps)} 选题 × {len(chs)} 渠道）{dropped_note}"
    if failed:
        note += f"；{len(failed)} 篇没写成（{('、'.join(failed[:5]))}）——如实报告，可单独重试"
        if out_of_time:
            note += f"（其中 {out_of_time} 篇是这次时间到了没来得及写）"
    if saved.get("note"):
        note += f"；{saved['note']}"
    return {"ok": bool(pieces), "pieces": pieces, "topics": tps, "channels": chs,
            "ledger_logged": logged, "draft_ids": list(saved.get("ids") or []), "note": note}


async def _save_drafts(pieces: list[dict[str, str]]) -> dict[str, Any]:
    """出稿同时落内容中心草稿库：每篇一条草稿，回草稿编号与「去内容中心审核」指引。落库失败如实说「没存上」，绝不拖累出稿本身。"""
    try:
        from poc_pharma.agents.sales.capabilities.content_center import save_factory_drafts
        return await save_factory_drafts(pieces)
    except Exception:  # noqa: BLE001
        return {"ids": [], "note": "草稿库暂时没存上，文稿请从这里复制"}


async def _draft_topics(brief: str, n: int) -> list[str]:
    """按简介自拟 n 个选题（一行一个）。失败 → []。"""
    try:
        from poc_pharma.shared.model_compat import light_kwargs
        from poc_pharma.shared.model_registry import follow_assigned
        _m = follow_assigned(_MODEL)
        msg = await _client_get().messages.create(
            model=_m, max_tokens=300,          # 跟着服务方后台指派走（没指派＝原便宜档）
            **light_kwargs(_m, timeout=_PIECE_TIMEOUT_V55),   # 新旗舰显式 effort low + 单次时限；别的型号不变
            messages=[{"role": "user", "content":
                       f"围绕这段简介拟 {n} 个内容选题（面向客户的营销角度·一行一个·只回选题）：\n{brief[:800]}"}])
        # 托管直连原来不入账——积分明细写「内容创作」
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(msg, "content")
        raw = "".join(x.text for x in msg.content if getattr(x, "type", "") == "text")
        tps = [ln.strip(" -·0123456789.、") for ln in raw.splitlines() if ln.strip()][:n]
        # 选题也是 LLM 自由发挥的纯文本，会随返回体回到用户面 → 同样过价格红线文本闸
        # （成稿走 _polish 三重闸，选题此前零清洗=缺口）。
        from poc_pharma.shared import rx_scrub
        return [await rx_scrub.scrub_text(t) for t in tps]
    except Exception:  # noqa: BLE001
        return []


async def _write_piece(brief: str, topic: str, channel: str, brand: str) -> str:
    """写一篇（选题×渠道）。失败 → 空串（调用方如实计入 failed）。"""
    style = _CHANNEL_STYLES[channel]
    brand_blk = f"\n企业口径参考（贴着写·不要照抄）：{brand}" if brand else ""
    prompt = (
        f"写一篇「{channel}」渠道的内容。选题：{topic}\n背景简介：{brief[:800]}{brand_blk}\n"
        f"渠道要求：{style}\n"
        "合规底线：不承诺效果、不用绝对化用语（最/第一/永久等）、不编造数据与资质、"
        "不出现任何具体价格数字。只回正文。")
    try:
        from poc_pharma.shared.model_compat import light_kwargs
        from poc_pharma.shared.model_registry import follow_assigned
        _m = follow_assigned(_MODEL)
        msg = await _client_get().messages.create(
            model=_m, max_tokens=1200,         # 跟着服务方后台指派走（没指派＝原便宜档）
            **light_kwargs(_m, timeout=_PIECE_TIMEOUT_V55),   # 新旗舰显式 effort low + 单次时限；别的型号不变
            messages=[{"role": "user", "content": prompt}])
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(msg, "content")
        text = "".join(x.text for x in msg.content if getattr(x, "type", "") == "text").strip()
        return (await _polish(text))[:3000] if text else ""
    except Exception:  # noqa: BLE001
        return ""


async def _log_ledger(pieces: list[dict[str, str]]) -> bool:
    """「内容工厂台账」留痕（幂等·best-effort·失败如实 False 不阻断出稿）。中央多租户·托管企业：台账在中央自家飞书 → 不写，如
    实 False。"""
    try:
        from poc_pharma.feishu.client import FeishuClient
        from poc_pharma.feishu.ledger_tables import upsert_ledger, write_allowed
        if not write_allowed():
            return False
        fc = FeishuClient(app_id=os.getenv("FEISHU_APP_ID"),
                          app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)
        records = [{"标题": f"{p['topic']}·{p['channel']}", "渠道": p["channel"],
                    "选题": p["topic"], "字数": len(p["text"]), "状态": "已出稿"}
                   for p in pieces]
        await upsert_ledger(fc, "content_factory", records, "标题")
        return True
    except Exception:  # noqa: BLE001
        return False
