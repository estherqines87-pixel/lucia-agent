#!/usr/bin/env python3
"""WorkBuddy 秘书 ↔ 飞书团队 MCP 桥。

跑在 WorkBuddy 所在的机器上（thin 桥·只 HTTPS 调我们后端端点，不导入项目后端）。
WorkBuddy 把本 MCP server 加为「工具/MCP」后，它自带的秘书 Agent 就拥有这几个工具：
  - ask_team(message, agent)   把你的指令转给飞书 5 个 AI 同事（默认 Nova Nova 分诊）
  - list_agents()              列出飞书团队成员（Nova/Aria/Iris/Atlas/Ann）
  - check_team_updates()       拉取飞书团队主动推来的消息（出图完成/紧急提醒/审批待办），取走即清

价格红线/权限正交：转发经我们后端 /ask 进来，照样过价格红线(处方药0价)+RBAC，与本桥无关。

配置（env）：
  PHARMA_API_BASE   后端地址（默认 http://localhost:8000）
  SECRETARY_TOKEN   与后端 .env 的 SECRETARY_TOKEN（或按来源的 SECRETARY_TOKEN_<来源>）一致（鉴权·必填）
  SECRETARY_BRIDGE_SOURCE  这座桥是哪条渠道（workbuddy / wechat / openclaw…·默认 workbuddy）——后端按它分开会话、
                    令牌与代办身份（微信那条桥用不了 WorkBuddy 的令牌和会话）
超时：ask_team 等后端最多 330 秒（后端转发团队最长 300 秒）——原来 120 秒先超时，AI 一重试后端就再办一遍。
后端对「同一来源 + 同一发送人 + 同一句话」做了短时去重：正在办 → 回「正在办」，刚办完 → 回同一结果。
运行：
  pip install mcp httpx
  PHARMA_API_BASE=http://localhost:8000 SECRETARY_TOKEN=xxx python workbuddy_mcp_server.py
然后在 WorkBuddy 里把它添加为 MCP/工具（stdio）。
"""
from __future__ import annotations

import os

import httpx

API_BASE = os.getenv("PHARMA_API_BASE", "http://localhost:8000").rstrip("/")
TOKEN = os.getenv("SECRETARY_TOKEN", "")
SOURCE = (os.getenv("SECRETARY_BRIDGE_SOURCE", "") or "workbuddy").strip().lower()
ASK_TIMEOUT = 330   # 必须 ≥ 后端 /api/secretary/ask 的转发超时 300 秒，否则这边先超时、AI 重试=重复执行
_AGENTS = {
    "orchestrator": "Nova （中控/分诊·默认）",
    "sales": "Aria （销售助理：报价/方案/合同/出图）",
    "client": "Iris （客户管家：跟进/画像/拜访）",
    "cockpit": "Atlas （经营驾驶舱：库存/销售/经营建议）",
    "concierge": "Ann （对外客服）",
}


def _headers() -> dict[str, str]:
    # 来源一起带上：后端按来源认令牌（配了 SECRETARY_TOKEN_<来源> 的桥，拉消息也只认那一把）
    return {"X-Secretary-Token": TOKEN, "X-Secretary-Source": SOURCE}


def _err_detail(r: httpx.Response) -> str:
    try:
        return str((r.json() or {}).get("detail") or "")
    except Exception:  # noqa: BLE001
        return ""


async def ask_team(message: str, agent: str = "secretary", sender: str = "") -> str:
    """【优先调用】把老板的话转给「Esther」——老板的私人 AI 秘书,由她去协调飞书团队拿回**真实结果**。

    ⚠️ 重要：凡涉及 销售 / 报价 / 产品 / 组合方案 / 合同 / PPT / 出图 / 客户跟进 / 客户画像 /
    拜访 / 经营数据 / 销售额 / 库存 / 经营建议 / 项目进度,或老板说的任何业务/指令——**一律调用本工具
    转给 Esther;绝不要自己回答、更不要扮演任何角色**（你不掌握这家公司的真实数据,自己编=错）。
    把老板的原话/意图直接当 message 传进来即可。

    agent **默认 secretary(Esther·统一入口,几乎总是用它)**;Esther 会自己去协调对口同事。除非老板明确点名
    某位,否则**不要**自己改成 sales/client/cockpit——交给 Esther 统筹。
    可选值:secretary(Esther·默认) / orchestrator(Nova) / sales(Aria) / client(Iris) / cockpit(Atlas) / concierge(Ann)。

    sender:发这句话的人在本渠道的标识(例如微信号);渠道能提供就原样填,拿不到就留空。后端会核对白名单,
    不在名单里会被拒绝——**绝不要编造或替别人填**。
    如果回复说「正在办」,说明同一句话已经在处理,过一会儿再用同一句话问就能拿到结果,不会重复执行。
    """
    try:
        async with httpx.AsyncClient(timeout=ASK_TIMEOUT) as c:
            r = await c.post(f"{API_BASE}/api/secretary/ask", headers=_headers(),
                             json={"message": message, "agent": agent, "source": SOURCE,
                                   "sender": (sender or "").strip()})
        if r.status_code != 200:
            return f"（团队没接住：{_err_detail(r) or f'HTTP {r.status_code}'}）"
        return (r.json() or {}).get("reply", "（无回复）")
    except Exception as exc:  # noqa: BLE001
        return f"（连不上团队：{type(exc).__name__}）"


async def list_agents() -> str:
    """列出飞书团队的 AI 同事及各自职责。"""
    return "飞书团队（可在 ask_team 的 agent 参数里指定）：\n" + "\n".join(
        f"  · {k} = {v}" for k, v in _AGENTS.items())


async def check_team_updates() -> str:
    """拉取飞书团队主动推来的消息（出图完成/紧急提醒/审批待办等）。取走即清。"""
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.get(f"{API_BASE}/api/secretary/updates", headers=_headers())
        if r.status_code != 200:
            return f"（拉取失败：HTTP {r.status_code}）"
        ups = (r.json() or {}).get("updates", [])
        if not ups:
            return "（暂无新消息）"
        return "\n".join(f"【{u.get('from', 'team')}】{u.get('text', '')}" for u in ups)
    except Exception as exc:  # noqa: BLE001
        return f"（连不上团队：{type(exc).__name__}）"




def main() -> None:
    """启动 MCP server（stdio）。mcp 包仅此处需要——懒导入，便于本文件被静态检查/复用工具函数。"""
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP("pharma-secretary")
    mcp.tool()(ask_team)
    mcp.tool()(list_agents)
    mcp.tool()(check_team_updates)
    mcp.run()


if __name__ == "__main__":
    main()
