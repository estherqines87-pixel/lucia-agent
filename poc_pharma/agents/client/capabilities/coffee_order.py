"""Iris 给客户点咖啡——·客情维护，人性化。

**provider 可切换**：
- 默认 = **演示/模拟**（无需 token、不真扣钱）→ 你现在就能在飞书把整套流程跑通看效果；
- 配齐真实通道（`FF_COFFEE_LIVE=1` + `LUCKIN_MCP_TOKEN`，或将来换企业官方 API）→ 自动走真实下单。

两种模式**同一套安全闸**：下单/付款类必须 `confirm=True`（人点头）+ 单笔金额上限 `COFFEE_MAX_CNY`。
token 只从 env 取、绝不落盘/进日志。价格红线正交（点咖啡碰不到药价）。RBAC 管谁能点。
后面接真企业 API 时，只改 `_real_*` 这两个函数，其余（流程/安全闸/Iris 工具）全复用。
"""
from __future__ import annotations

import os
import re
from typing import Any

MCP_URL = os.getenv("LUCKIN_MCP_URL", "https://gwmcp.lkcoffee.com/order/user/mcp")
_MONEY_TOOL = re.compile(r"(create|place|submit|pay|checkout|order)", re.I)
_READONLY_HINT = re.compile(r"(list|search|store|product|menu|preview|query|status|detail|get)", re.I)
_AMOUNT_KEY = re.compile(r"(amount|price|pay|total|金额|应付|实付)", re.I)

# ── 演示数据（模拟模式用，固定值=可复现）──
_MOCK_STORES = [
    {"id": "S1", "name": "瑞幸咖啡(春熙路店)", "distance": "320m"},
    {"id": "S2", "name": "瑞幸咖啡(天府广场店)", "distance": "850m"},
]
# 瑞幸真实产品（名字/热量/咖啡因=事实，来自官方菜单图）；price=演示估价（图里无价，仅供模拟）。
_MOCK_MENU = [
    {"id": "P1", "name": "生椰拿铁", "price": 18, "kcal": 179, "caffeine_mg": 118.4},
    {"id": "P2", "name": "茉莉花香拿铁", "price": 18, "kcal": 76, "caffeine_mg": 236},
    {"id": "P3", "name": "拿铁", "price": 16, "kcal": 268, "caffeine_mg": 98.6},
    {"id": "P4", "name": "冰吸生椰拿铁", "price": 19, "kcal": 196, "caffeine_mg": 162.5},
    {"id": "P5", "name": "丝绒拿铁", "price": 19, "kcal": 376},
    {"id": "P6", "name": "生椰杨枝甘露", "price": 19, "kcal": 176},
    {"id": "P7", "name": "标准美式", "price": 15, "kcal": 11, "caffeine_mg": 164.3},
    {"id": "P8", "name": "加浓美式", "price": 16, "kcal": 14, "caffeine_mg": 198.9},
    {"id": "P9", "name": "橙C美式", "price": 17, "kcal": 122, "caffeine_mg": 158.4},
    {"id": "P10", "name": "苹果C冰茶", "price": 17, "kcal": 117},
    {"id": "P11", "name": "葡萄冰茶", "price": 17, "kcal": 115},
    {"id": "P12", "name": "羽衣轻体果蔬茶", "price": 17, "kcal": 94},
]
_PRICE = {p["id"]: p["price"] for p in _MOCK_MENU} | {p["name"]: p["price"] for p in _MOCK_MENU}


def _enabled() -> bool:
    return os.getenv("FF_COFFEE_LIVE", "0") == "1"


def _token() -> str:
    return os.getenv("LUCKIN_MCP_TOKEN", "").strip()


def _real_ready() -> bool:
    """真实通道是否配齐（FF 开 + 有 token）。否则走演示模拟。"""
    return _enabled() and bool(_token())


def _spend_cap() -> float:
    try:
        return float(os.getenv("COFFEE_MAX_CNY", "100"))
    except ValueError:
        return 100.0


def _is_money_tool(tool: str) -> bool:
    return bool(_MONEY_TOOL.search(tool)) and not bool(_READONLY_HINT.search(tool))


def _extract_amount(args: dict[str, Any]) -> float | None:
    for k, v in (args or {}).items():
        if _AMOUNT_KEY.search(str(k)):
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return None


def _mock_total(args: dict[str, Any]) -> float:
    """从 items 估算应付（按演示菜单价）；估不出给个默认。"""
    total = 0.0
    for it in (args.get("items") or []):
        if isinstance(it, dict):
            price = _PRICE.get(it.get("product_id") or it.get("name") or "", 0)
            total += float(price) * float(it.get("qty", 1) or 1)
    amt = _extract_amount(args)
    return total or (amt if amt is not None else 18.0)


# ── 真实 provider（瑞幸 MCP；将来换企业 API 只改这两个函数）──
async def _real_tools() -> dict[str, Any]:
    r = await _mcp("tools/list", {})
    return {"mode": "real", "tools": r.get("result", r)}


async def _real_call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    r = await _mcp("tools/call", {"name": tool, "arguments": args})
    if isinstance(r, dict) and r.get("error"):
        return {"error": str(r.get("error"))}
    return {"mode": "real", "result": r.get("result", r) if isinstance(r, dict) else r}


async def _mcp(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """JSON-RPC 调真实下单服务（streamableHttp/SSE 都兼容）。token 绝不进日志。"""
    import json

    from poc_pharma.shared.http_client import get_client
    headers = {
        "Authorization": f"Bearer {_token()}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    body = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
    resp = await get_client().post(MCP_URL, headers=headers, json=body, timeout=20.0)
    try:
        return resp.json()
    except Exception:
        for line in (resp.text or "").splitlines():
            s = line.strip()
            if s.startswith("data:"):
                try:
                    return json.loads(s[5:].strip())
                except Exception:
                    continue
    return {"error": {"message": "无法解析下单服务响应"}}


# ── 演示 provider（模拟，不碰真钱）──
def _mock_call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    t = tool.lower()
    if re.search(r"store|search", t):
        return {"mode": "mock", "result": {"stores": _MOCK_STORES},
                "reply": "(演示)附近门店：" + "、".join(s["name"] for s in _MOCK_STORES)}
    if re.search(r"menu|product", t):
        return {"mode": "mock", "result": {"menu": _MOCK_MENU}}
    if re.search(r"preview", t):
        total = _mock_total(args)
        return {"mode": "mock", "result": {"amount": total},
                "reply": f"(演示)预览：应付 ¥{total:.0f}"}
    if re.search(r"status", t):
        return {"mode": "mock", "result": {"status": "制作中", "取餐码": "8231", "eta": "约8分钟"}}
    if _is_money_tool(tool):
        total = _extract_amount(args) or _mock_total(args)
        return {"mode": "mock",
                "result": {"order_id": "MOCK-0001", "amount": total, "取餐码": "8231", "eta": "约8分钟"},
                "reply": f"(演示)已为客户模拟下单 ¥{total:.0f}，取餐码 8231，预计约 8 分钟。"
                         "这是演示单、未真实扣钱；真实下单待接入企业 API。"}
    return {"mode": "mock", "result": {}, "reply": "(演示)收到。"}


# ── 对外工具（Iris 调）──
async def coffee_tools() -> dict[str, Any]:
    """看可用功能。演示模式给固定动作清单；真实模式从下单服务发现。"""
    if not _real_ready():
        return {
            "mode": "mock",
            "tools": [
                {"name": "search_stores", "args": {"keyword": "城市或地点"}},
                {"name": "get_menu", "args": {"store_id": "门店id"}},
                {"name": "preview_order", "args": {"store_id": "", "items": [{"product_id": "", "qty": 1}]}},
                {"name": "create_order", "args": {"store_id": "", "items": [], "amount": 0}},
                {"name": "order_status", "args": {"order_id": ""}},
            ],
            "reply": "（演示模式）可用：搜门店 / 看菜单 / 预览 / 下单 / 查单。"
                     "下单是模拟、不真扣钱；真实下单待接入企业 API。",
        }
    try:
        return await _real_tools()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"连真实下单服务失败：{type(exc).__name__}"}


async def coffee_call(
    tool: str = "", arguments: dict[str, Any] | None = None, confirm: bool = False
) -> dict[str, Any]:
    """调一个功能给客户点咖啡。读类直接调；下单/付款类必须 confirm=True（人点头）+ 查金额上限。

    演示模式=模拟出单（不真扣钱）；真实模式=走下单服务。两种模式同一套安全闸。
    """
    tool = (tool or "").strip()
    if not tool:
        return {"error": "缺少功能名；先调 coffee_tools 看可用功能。"}
    arguments = arguments or {}

    if _is_money_tool(tool):
        if not confirm:
            return {
                "need_confirm": True,
                "reply": "这一步是给客户**下单付款**，需要老板点头。请把门店 / 商品 / 金额给老板确认，"
                         "老板说「确认下单」后我再下。",
            }
        amt = _extract_amount(arguments)
        if amt is None:
            amt = _mock_total(arguments)
        if amt is not None and amt > _spend_cap():
            return {"error": f"本单 ¥{amt:.0f} 超过单笔上限 ¥{_spend_cap():.0f}（COFFEE_MAX_CNY），已拦截不下单。"}
        # 客情单笔额度（组织架构）：老板给这个人 / 这个角色设的额度只能比上面的硬顶更低；超了拦下、提示找上级（客情是小额即时动
        # 作，不建审批单）。没设额度 = 与原来一样。
        from poc_pharma.shared import quota_gate
        q = await quota_gate.tool_check("gift_spend", amt)
        if q.get("status") == "needs_approval":
            from poc_pharma.shared.quota_items import fmt
            return {"error": f"本单 ¥{amt:.0f} 超过你的客情单笔额度（{fmt('gift_spend', q.get('limit'))}），"
                             "已拦截不下单；需要的话请找上级或老板来办。"}

    if not _real_ready():
        return _mock_call(tool, arguments)
    try:
        return await _real_call(tool, arguments)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"调真实下单服务失败：{type(exc).__name__}"}
