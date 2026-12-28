"""群发预演：群发前先看 3 个真实客户各自收到的样子。只读、不发送、不调用 AI、不扣积分。

能预演的两种：
- **营销外呼一轮**（`kind=团购 / 活动 / 回访`）：与 Iris 的 `run_vip_outreach` 同一套挑人规则（VIP / 老客 / 流失·新客不打扰）与同一套话术模板
  （`agents/client/capabilities/outreach._SCRIPTS`）。注意：这一轮**实际是发一条提醒清单到销售群**（还没有直接发给客户的通道），预演里如实说；
- **自己写的一段群发文字**（`kind=custom`）：可用占位 {客户名} {联系人} {省份} {等级} {身份}，按 3 个真实客户各填一遍。

每一份都过和对外发布同一套检查：先 `filter_rx_price`、再 `rx_scrub.scrub_text`（价格红线·受管制品名与价格同现抹价），再 `publish_guard.check`
（受管制品带价 / 内部用语 / 绝对化用语 / 密钥 / 模型名——命中就标「会被拦」；不请输出审查员 = 不扣积分）。
挑哪 3 个：尽量 VIP / 老客 / 流失各一个（覆盖不同话术），不够再按名字顺序补。客户名只给老板本人看（本来就是他的客户）。
"""
from __future__ import annotations

import re
from typing import Any

KINDS = ("团购", "活动", "回访", "custom")
PLACEHOLDERS = ("客户名", "联系人", "省份", "等级", "身份")
SAMPLE_MAX = 5
MSG: dict[str, str] = {
    "bad_kind": "群发类型只认团购 / 活动 / 回访，或自己写的一段文字",
    "no_template": "请先写要群发的文字",
    "too_long": "群发文字太长了（最多 2000 字）",
    "no_customers": "还没有客户资料，没法预演",
    "outreach_note": "这一轮实际是发一条提醒清单到销售群，让销售去联系（还没有直接发给客户的通道）；新客不打扰。",
    "custom_note": "这段文字现在没有直接发给客户的通道，预演只给你看填进去之后的样子和会不会被拦。",
}
_RX = re.compile(r"\{(" + "|".join(PLACEHOLDERS) + r")\}")


class PreviewError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message, self.status = message, status


def render(template: str, c: dict[str, Any]) -> str:
    vals = {"客户名": c.get("customer_name") or "", "联系人": c.get("contact_person") or "", "省份": c.get("province") or "",
            "等级": c.get("tier") or "", "身份": c.get("loyalty") or ""}
    return _RX.sub(lambda m: str(vals.get(m.group(1)) or ""), template)


def pick(rows: list[dict[str, Any]], n: int, targets: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    """尽量每种身份一个，不够按原顺序补。targets 给了只从这些身份里挑。"""
    pool = [r for r in rows if targets is None or r.get("loyalty") in targets]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in pool:
        if r.get("loyalty") not in seen:
            out.append(r)
            seen.add(str(r.get("loyalty")))
        if len(out) >= n:
            return out
    for r in pool:
        if r not in out:
            out.append(r)
        if len(out) >= n:
            break
    return out


async def _customers(eid: int | None) -> list[dict[str, Any]]:
    from poc_pharma.db import customer_loyalty, db_client
    from poc_pharma.shared import tenant
    loy = {r["customer_name"]: r["loyalty"] for r in await customer_loyalty.list_by_loyalty(limit=200, eid=eid)}
    async with db_client.get_connection() as conn:
        p: list[Any] = []
        tc = tenant.tenant_and(eid, p)
        rows = await conn.fetch("SELECT customer_id, customer_name, contact_person, province, tier FROM customers"
                                f" WHERE 1=1{tc} ORDER BY customer_name LIMIT 500", *p)
    return [{**dict(r), "loyalty": loy.get(r["customer_name"], "")} for r in rows]


async def _guard(text: str, eid: int | None) -> tuple[str, dict[str, Any]]:
    from poc_pharma.shared import publish_guard
    from poc_pharma.shared.rx_filter import filter_rx_price
    from poc_pharma.shared.rx_scrub import scrub_text
    safe = await scrub_text(filter_rx_price(text, text))
    rep = await publish_guard.check({"正文": text}, eid=eid, review=False)
    return safe, {"ok": bool(rep.get("ok")), "blocked": [{"label": b.get("label", ""), "snippet": b.get("snippet", "")}
                                                         for b in rep.get("blocked") or []],
                  "warnings": [w.get("label", "") for w in rep.get("warnings") or [] if w.get("rule") != "reviewer_unavailable"]}


async def preview(eid: int | None, kind: str, template: str = "", *, sample: int = 3) -> dict[str, Any]:
    if kind not in KINDS:
        raise PreviewError(MSG["bad_kind"])
    n = max(1, min(SAMPLE_MAX, int(sample or 3)))
    rows = await _customers(eid)
    if not rows:
        raise PreviewError(MSG["no_customers"], 409)
    if kind == "custom":
        tpl = str(template or "").replace("\x00", "").strip()
        if not tpl:
            raise PreviewError(MSG["no_template"])
        if len(tpl) > 2000:
            raise PreviewError(MSG["too_long"])
        chosen, total, note = pick(rows, n), len(rows), MSG["custom_note"]
    else:
        from poc_pharma.agents.client.capabilities import outreach
        targets = tuple(outreach._DEFAULT_TARGETS)
        chosen = pick(rows, n, targets)
        total = sum(1 for r in rows if r.get("loyalty") in targets)
        note = MSG["outreach_note"]
    out: list[dict[str, Any]] = []
    for c in chosen:
        if kind == "custom":
            text = render(tpl, c)
        else:
            from poc_pharma.agents.client.capabilities import outreach
            scripts = outreach._SCRIPTS.get(kind, outreach._SCRIPTS["回访"])
            text = scripts.get(str(c.get("loyalty") or ""), "按客户实际情况灵活对接。")
        safe, rep = await _guard(text, eid)
        out.append({"customer": str(c.get("customer_name") or ""), "loyalty": str(c.get("loyalty") or ""),
                    "text": safe, "changed": safe != text, **rep})
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("broadcast_preview", enterprise_id=eid, kind=kind, samples=len(out), total=total)
    except Exception:  # noqa: BLE001
        pass
    return {"kind": kind, "total_recipients": total, "samples": out, "note": note,
            "blocked_any": any(not s["ok"] for s in out)}


__all__ = ["KINDS", "MSG", "PLACEHOLDERS", "PreviewError", "pick", "preview", "render"]
