"""Iris 定时营销外呼：给 VIP/老客/流失客户定时推团购/活动 + 老客回访。

建在现成 VIP 功能(vip.py·set_customer_loyalty/vip_customer_brief)之上：按客户身份分级(customer_loyalty)挑目标 → 生成"
由头+话术" → 经**渠道分发框架**送达。

渠道（A/B/C 一起做）：
- A `feishu_sales`  真发：汇总成一条飞书消息提醒销售去发/去联系（现成·无外部依赖）。
- B `sms`          留接口：短信/公众号——要第三方平台+资质，2.0 接真的。
- C `phone`        留接口：真·外呼——要语音/呼叫中心 API+资质+合规(骚扰电话法规)，2.0 接真的。

**价格红线正交**：话术只给"由头/关怀"、**绝不带处方药单价**（团购价=让销售去谈·价格红线在报价链路守）；
每条话术仍过 `filter_rx_price` 兜底。全程 fail-open：任何异常 → 空计划/不发，绝不影响主链路。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

# 目标身份（默认对这三类做营销/回访；新客不主动打扰）
_DEFAULT_TARGETS = ("VIP", "老客", "流失")

# 话术模板 _SCRIPTS[kind][loyalty]：只有"由头/关怀"，无任何价格（价格红线安全）。
_SCRIPTS: dict[str, dict[str, str]] = {
    "团购": {
        "VIP": "VIP 专属团购档期开放，主动联系送专属政策与优先配货（价格当面谈，受管制品类依规不报价）。",
        "老客": "新一轮团购档期，按其常购品类给组合建议、推关联品类复购。",
        "流失": "以团购优惠为由头低压力唤回，先问近况再谈合作。",
    },
    "活动": {
        "VIP": "有新活动/新品，第一时间知会 VIP，附专属关怀。",
        "老客": "活动周知 + 复购提醒，关注满意度。",
        "流失": "借活动重建联系，了解上次中断原因。",
    },
    "回访": {
        "VIP": "定期专属回访：记得其偏好，问使用/库存情况，给续约/扩品建议。",
        "老客": "周期回访：提醒复购、问满意度，往 VIP 培育。",
        "流失": "唤回回访：了解为何中断、给回归关怀由头。",
    },
}


async def build_outreach_plan(kind: str = "回访",
                              targets: tuple[str, ...] = _DEFAULT_TARGETS) -> list[dict[str, Any]]:
    """挑目标客户 + 生成"由头/话术"（价格红线过滤）。fail-open → []。"""
    try:
        from poc_pharma.db import customer_loyalty
        from poc_pharma.shared.rx_filter import filter_rx_price

        rows = await customer_loyalty.list_by_loyalty(limit=200)
        scripts = _SCRIPTS.get(kind, _SCRIPTS["回访"])
        plan: list[dict[str, Any]] = []
        for r in rows:
            loy = r.get("loyalty", "")
            if loy not in targets:
                continue
            raw = scripts.get(loy, "按客户实际情况灵活对接。")
            safe = filter_rx_price(raw, raw)   # 价格红线兜底：话术绝不带 Rx 价
            plan.append({"customer": r.get("customer_name", ""), "loyalty": loy,
                         "kind": kind, "script": safe})
        return plan
    except Exception:  # noqa: BLE001
        return []


# ── 渠道分发框架 ─────────────────────────────────────────────
async def _send_feishu(text: str) -> bool:
    """把提醒发到**受控**收件群（沿用 Iris 定时任务的发送方式）。fail-open。可被测试 monkeypatch。
    第12轮红①：外呼提醒含客户名，收件判定与 _send_to_feishu 同源走 report_chat_id
    （env→AI 团队群·bot+老板专属），绝不回退「最近活跃群」。"""
    try:
        from poc_pharma.agents.client.scheduled_jobs import _send_to_feishu  # noqa
        from poc_pharma.feishu.team_chat import report_chat_id
        chat_id = await report_chat_id()
        if not chat_id:
            print(f"[Iris 营销外呼] 无受控收件群（env/AI 团队群都未知），未发送 | len={len(text)}")
            return False
        await _send_to_feishu(text)
        return True
    except Exception:  # noqa: BLE001
        return False


async def _ch_feishu_sales(plan: list[dict[str, Any]]) -> dict[str, Any]:
    """A（真发）：把该营销/回访的客户汇总成一条消息，提醒销售去发/去联系。"""
    if not plan:
        return {"channel": "feishu_sales", "dispatched": False, "count": 0, "note": "无目标客户"}
    kind = plan[0].get("kind", "回访")
    lines = [f"• {p['customer']}（{p['loyalty']}）— {p['script']}" for p in plan[:30]]
    more = f"\n（还有 {len(plan) - 30} 位未列）" if len(plan) > 30 else ""
    text = (f"📣 本轮「{kind}」营销/回访清单（共 {len(plan)} 位）\n\n"
            + "\n".join(lines) + more
            + "\n\n请销售按话术主动联系；受管制品类只谈品名/服务、价格走正规报价（合规红线）。\n\n—— 客户管家 Iris")
    sent = await _send_feishu(text)
    return {"channel": "feishu_sales", "dispatched": sent, "count": len(plan), "message": text}


async def _ch_stub(name: str, note: str, plan: list[dict[str, Any]]) -> dict[str, Any]:
    """B/C（留接口·2.0）：不真发，只回"已规划、渠道未接入"。"""
    return {"channel": name, "dispatched": False, "count": len(plan), "note": note}


async def _ch_sms(plan: list[dict[str, Any]]) -> dict[str, Any]:
    return await _ch_stub("sms", "短信/公众号触达还在筹备中，先用飞书或邮件联系客户哈", plan)


async def _ch_phone(plan: list[dict[str, Any]]) -> dict[str, Any]:
    return await _ch_stub("phone", "电话外呼还在筹备中（涉及资质合规），先用飞书或邮件联系客户哈", plan)


_CHANNELS: dict[str, Callable[[list[dict[str, Any]]], Any]] = {
    "feishu_sales": _ch_feishu_sales,   # A·真发
    "sms": _ch_sms,                     # B·留接口
    "phone": _ch_phone,                 # C·留接口
}


async def run_outreach(kind: str = "回访", channel: str = "feishu_sales",
                       targets: tuple[str, ...] = _DEFAULT_TARGETS) -> dict[str, Any]:
    """一次营销外呼：挑客户+生成话术(价格红线过滤) → 经指定渠道分发。供定时任务 + Iris 工具调。"""
    try:
        plan = await build_outreach_plan(kind, targets)
        ch = _CHANNELS.get(channel, _ch_feishu_sales)
        result = await ch(plan)
        result["kind"] = kind
        return result
    except Exception as exc:  # noqa: BLE001
        return {"channel": channel, "kind": kind, "dispatched": False, "count": 0,
                "error": f"{type(exc).__name__}"}
