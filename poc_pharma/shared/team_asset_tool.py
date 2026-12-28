"""团队资产工具：save_team_asset（攒）+ find_team_assets（复用）——多 Agent 共用。

团队用 AI 产出的好东西存成资产、全团队共享、越攒越多；Agent 可直接「找之前的模板来和员工老板说」。save 由产出方(销售/
运营)调，find 全员可用（含小秘转达给老板）。

价格红线正交：find 返回的资产文本进 prompt → Agent 回复 → 出口 filter_rx_price 兜底。这里复用
kb_tool 的「Rx 名+价同片」补口标记（团队模板/话术一般无价格数字；万一有人手填了 Rx 价，命中即标，
出口过滤接管）——处方药仍 0 价。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.db import team_assets as ta

SAVE_ASSET_SCHEMA: dict[str, Any] = {
    "name": "save_team_asset",
    "description": (
        "把刚产出的、以后还能复用的好东西存进【团队资产库】（全团队共享，越攒越值钱）。"
        "适用：一份写得好的报价/方案模板、一段管用的推广话术、一个流程 SOP、一套经营分析口径等。"
        "用户说『把这个存成模板/存起来下次用/收进资产库/沉淀下来』时调用。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "description": "资产类型：模板/话术/SOP/方案/经营口径/其他"},
            "title": {"type": "string", "description": "简短标题，便于以后检索（如『连锁客户报价模板』）"},
            "content": {"type": "string", "description": "资产正文（模板/话术/SOP 的实际内容）"},
            "tags": {"type": "string", "description": "可选标签，逗号分隔（如『报价,连锁,模板』）"},
        },
        "required": ["title", "content"],
    },
}

FIND_ASSETS_SCHEMA: dict[str, Any] = {
    "name": "find_team_assets",
    "description": (
        "在【团队资产库】里找之前沉淀的模板/话术/SOP/方案来复用。"
        "当要做的事『之前可能做过、有现成模板/话术可套』时，先查一下、拿来改改再用，别每次从零写。"
        "用户说『有没有现成的XX模板/上次那套话术/参照之前的方案』，或你要给员工/老板一份规范产出时，先调本工具。"
        "返回最相关的资产，你据此复用；没有就如实说没有、再从头做。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "要找的资产关键词（如『报价模板』『复购话术』）"},
            "kind": {"type": "string", "description": "可选：限定类型 模板/话术/SOP/方案/经营口径"},
        },
        "required": ["query"],
    },
}


async def save_team_asset(kind: str = "模板", title: str = "", content: str = "", tags: str = "") -> dict[str, Any]:
    """存一条团队资产；created_by 自动取当前操作者（operator_context）。"""
    from poc_pharma.shared.operator_context import get_operator
    saved = await ta.save_team_asset_db(kind=kind, title=title, content=content, tags=tags, created_by=get_operator())
    if saved.get("error"):
        return saved
    return {"ok": True, "saved": {"id": saved.get("id"), "kind": saved.get("kind"), "title": saved.get("title")},
            "note": "已存进团队资产库，全团队以后可复用。"}


async def find_team_assets(query: str = "", kind: str = "") -> dict[str, Any]:
    """检索可复用的团队资产。命中片附价格红线补口标记（同 kb_tool）。"""
    try:
        hits = await ta.find_team_assets_db(query=query, kind=kind, limit=6)
    except Exception as exc:  # 检索失败不崩工具链
        return {"hits": [], "note": f"团队资产库暂时不可用（{type(exc).__name__}）。"}
    if not hits:
        return {"hits": [], "note": "团队资产库里还没有相关的现成模板，可以从头做、做好后存进资产库。"}
    # 计费只按积分。
    result: dict[str, Any] = {
        "hits": [{"kind": h["kind"], "title": h["title"], "content": h["content"],
                  "tags": h.get("tags", ""), "use_count": h.get("use_count", 0)} for h in hits],
    }
    # 记忆引用闭环：命中登记进近况环——回复出口若真出现标题才记 cited（非承重遥测）
    try:
        from poc_pharma.shared.memory_usage import note_hits
        note_hits([(h["id"], h["title"]) for h in hits if h.get("id")])
    except Exception:  # noqa: BLE001
        pass
    # 价格红线补口：复用 kb_tool 的「Rx 名 + 价格 pattern 同片」检查
    try:
        from poc_pharma.shared import kb_tool
        rx_names = await kb_tool._rx_product_names()
        if rx_names and any(
            kb_tool._PRICE_PAT.search(h["content"]) and any(n in h["content"] for n in rx_names) for h in hits
        ):
            result["is_prescription"] = True
            result["compliance_note"] = kb_tool._RX_KB_NOTE
    except Exception:
        pass  # 补口失败不影响检索；源头 null + 出口过滤仍在
    return result
