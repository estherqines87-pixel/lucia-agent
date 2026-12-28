"""市场观察台账（市场调研三件套之③「持续跟踪」）。

调研结论不是一次性的。本台账就是那张「市场观察清单/机会池」：Atlas 随手记观察（record_market_watch），老板问「市场最近
有什么变化/机会池里有什么」→ list_market_watch 拉清单出变化摘要，由 Atlas 判断是否影响原有调研结论、要不要提醒老板重估。

设计（照 visit_board 模式：逐条发生的事件 → append；表不存在自动建·幂等）：
- 与业务台账同 base，自动建表「市场观察台账」。
- 登记人=发起人（operator_context 人员字段）；定时/无发起人 → 留空。
- 变化摘要**按需生成**（老板问了才拉才总结），不加定时任务——控成本，绝不自转烧积分。

价格红线正交：观察对象是外部市场情报（公开动态/行业趋势），与本企业处方药价格红线两码事；本台账无价格字段，Atlas 输出
层 filter_rx_price 照兜。
"""

from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms


def _app_token() -> str:
    return _ws.ledger_app_token()


def _board_url() -> str:
    return _ws.ledger_base_url()


def _board_link() -> str:
    u = _board_url()
    return f"[市场观察台账]({u})" if u else "市场观察台账（链接暂不可用，请先在后台完成飞书接入）"


_TABLE_NAME = "市场观察台账"
KINDS = ("竞品动态", "行业趋势", "政策变化", "用户反馈", "市场数据", "机会点")
STATUSES = ("观察中", "需重估结论", "已吸收", "已关闭")
_FIELDS = [
    {"field_name": "观察对象", "type": 1},
    {"field_name": "类型", "type": 3, "property": {"options": [
        {"name": k, "color": i} for i, k in enumerate(KINDS)]}},
    {"field_name": "摘要", "type": 1},
    {"field_name": "影响判断", "type": 1},
    {"field_name": "来源", "type": 1},
    {"field_name": "状态", "type": 3, "property": {"options": [
        {"name": s, "color": i} for i, s in enumerate(STATUSES)]}},
    {"field_name": "登记人", "type": 11},
    {"field_name": "登记时间", "type": 5},
]
_COLUMNS = ("观察对象", "类型", "摘要", "影响判断", "来源", "状态")

_table_id_box: dict[str, str] = {}


def _client() -> Any:
    from poc_pharma.feishu.client import FeishuClient

    return FeishuClient(app_id=os.getenv("FEISHU_APP_ID"),
                        app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)


async def _ensure_table(fc: Any) -> str:
    """同名表存在→复用；不存在→建（幂等，进程内缓存 table_id）。"""
    if "tid" in _table_id_box:
        return _table_id_box["tid"]
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = await get_client().get(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables?page_size=100",
        headers=headers, timeout=15.0)
    for t in resp.json().get("data", {}).get("items", []):
        if t.get("name") == _TABLE_NAME:
            _table_id_box["tid"] = t["table_id"]
            return t["table_id"]
    resp = await get_client().post(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables",
        headers=headers, json={"table": {"name": _TABLE_NAME, "fields": _FIELDS}}, timeout=15.0)
    tid = resp.json()["data"]["table_id"]
    _table_id_box["tid"] = tid
    print(f"[market_watch] 已自动创建台账表 {_TABLE_NAME} → {tid}")
    return tid


async def record_market_watch(subject: str, kind: str = "竞品动态", summary: str = "",
                              impact: str = "", source: str = "") -> dict[str, Any]:
    """记一条市场观察进台账（append）。

    Args:
        subject: 观察对象（名/行业主题/政策名·必填）kind: 类型（动态/行业趋势/政策变化/用户反馈/市场数据/机会点）
        summary: 一句话摘要（发生了什么）
        impact: 影响判断（是否影响原有结论·可先留空后补）
        source: 来源（链接/报告名/渠道·尽量填，便于复核）
    """
    subject = (subject or "").strip()
    if not subject:
        return {"error": "观察对象不能为空"}
    kind = kind if kind in KINDS else "竞品动态"

    from poc_pharma.shared.operator_context import operator_field_value

    fc = _client()
    tid = await _ensure_table(fc)
    record: dict[str, Any] = {
        "观察对象": subject,
        "类型": kind,
        "摘要": str(summary or "").strip(),
        "影响判断": str(impact or "").strip(),
        "来源": str(source or "").strip(),
        "状态": "观察中",
        "登记时间": now_ms(),
    }
    op_field = operator_field_value()
    if op_field is not None:
        record["登记人"] = op_field
    await fc.write_bitable_records(_app_token(), tid, [record])
    reply = (f"✅ 已记入市场观察：「{subject}」· {kind}"
             + (f" · {summary[:50]}" if summary else "")
             + f"\n📊 详情见飞书{_board_link()}")
    return {"reply": reply, "subject": subject, "kind": kind, "board_url": _board_url()}


def _human(col: str, v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, dict):
        return str(v.get("text") or v.get("name") or "")
    if isinstance(v, list):
        return " ".join(_human(col, x) for x in v)
    return str(v)


async def _company_industry() -> str:
    """本企业登记的行业（enterprises.industry）；拿不到 → 空串。"""
    try:
        from poc_pharma.db.db_client import _resolve_eid, get_connection
        eid = await _resolve_eid(None)
        if eid is None:
            return ""
        async with get_connection() as conn:
            v = await conn.fetchval("SELECT industry FROM enterprises WHERE enterprise_id=$1", int(eid))
        return str(v or "").strip()
    except Exception:  # noqa: BLE001
        return ""


async def list_market_watch(keyword: str = "", limit: int = 30) -> dict[str, Any]:
    """拉市场观察清单（新→旧·可按关键词过滤）。Atlas 拿它出「变化摘要」并判断是否影响原结论。"""
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    fc = _client()
    tid = await _ensure_table(fc)
    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}"}
    rows: list[dict[str, Any]] = []
    page_token = ""
    for _ in range(20):   # 翻页读全量（同 project_board 口径·防 200 行截断）
        url = (f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables/{tid}/records"
               f"?page_size=200" + (f"&page_token={page_token}" if page_token else ""))
        resp = await get_client().get(url, headers=headers, timeout=15.0)
        data = resp.json().get("data", {})
        rows += data.get("items") or []
        page_token = data.get("page_token") or ""
        if not data.get("has_more") or not page_token:
            break
    items = []
    for r in rows:
        f = r.get("fields", {})
        it = {c: _human(c, f.get(c)).strip() for c in _COLUMNS}
        it["登记时间"] = f.get("登记时间") or 0
        if it["观察对象"]:
            items.append(it)
    kw = (keyword or "").strip()
    if kw:
        items = [i for i in items if any(kw in (i[c] or "") for c in _COLUMNS)]
    items.sort(key=lambda x: -(x.get("登记时间") or 0))
    items = items[: max(1, int(limit))]
    for i in items:
        i.pop("登记时间", None)
    empty_hint = "清单为空——还没记过市场观察，看到竞品/行业动态就让我记一条"
    if not items:   # 台账空时 Atlas 说「没拿到公司行业」只能反问——把公司行业带上，让它直接按行业上网扫
        ind = await _company_industry()
        if ind:
            empty_hint = (f"清单为空。公司行业：{ind}。老板问市场变化时，直接按这个行业用 web_lookup 上网扫最近一个月的动态"
                          "（政策、头部企业、价格、渠道），给他看，再问要不要记进台账；不要反问公司做什么。")
    return {"items": items, "count": len(items), "board_url": _board_url(),
            "hint": (empty_hint if not items else
                     "按需给老板出变化摘要：先分组(竞品/行业/政策)讲变化，再逐条判断是否影响原有调研结论；"
                     "需要重估的点明说，并提醒老板可更新原报告")}
