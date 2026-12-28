"""客户画像台账（飞书镜像，best-effort）——ay59。

权威源是本地表 customer_profiles（db/customer_profile.py，Agent 直接查）；这张飞书台账只是
**给人看/编 + 将来 Dashboard 预留**的可视化镜像：按「客户」名 upsert，写失败/无凭据/mock 一律
静默吞掉,绝不阻断本地画像写入(参考 project_board 的按名 upsert + visit_board 的 best-effort)。

价格红线正交：只镜像画像字段,绝不写药品价格。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.db.customer_profile import LABELS, PROFILE_FIELDS
from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms


# 审计补漏：ledger token 改**函数时**现读（import 时固化 = 先启动后配飞书恒空，
# 12 个写入器时漏了这个）。销售业务台账 base（与拜访/项目台账同库，老板一处看全）。
def _app_token() -> str:
    return _ws.ledger_app_token()


def board_url() -> str:
    return _ws.ledger_base_url()
_TABLE_NAME = "客户画像台账"
# 字段：客户(主键文本) + 各画像维度(文本) + 更新人(人员) + 更新时间(日期)
_FIELDS = [{"field_name": "客户", "type": 1}]
_FIELDS += [{"field_name": LABELS[f], "type": 1} for f in PROFILE_FIELDS]
_FIELDS += [{"field_name": "更新人", "type": 11}, {"field_name": "更新时间", "type": 5}]

_table_id_box: dict[str, str] = {}


def _client() -> Any:
    from poc_pharma.feishu.client import FeishuClient

    return FeishuClient(app_id=os.getenv("FEISHU_APP_ID"),
                        app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)


async def _ensure_table(fc: Any) -> str:
    if "tid" in _table_id_box:
        return _table_id_box["tid"]
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    app_token = _app_token()
    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = await get_client().get(
        f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables?page_size=100",
        headers=headers, timeout=15.0)
    for t in resp.json().get("data", {}).get("items", []):
        if t.get("name") == _TABLE_NAME:
            _table_id_box["tid"] = t["table_id"]
            return t["table_id"]
    resp = await get_client().post(
        f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables",
        headers=headers, json={"table": {"name": _TABLE_NAME, "fields": _FIELDS}}, timeout=15.0)
    tid = resp.json()["data"]["table_id"]
    _table_id_box["tid"] = tid
    print(f"[profile_board] 已自动创建台账表 {_TABLE_NAME} → {tid}")
    return tid


async def _find_record(fc: Any, tid: str, customer: str) -> str | None:
    """按「客户」名找 record_id；无 → None。

    普查#14：原来只查第一页 500 行（"量小"是假设不是检查）——客户破 500 后，第 501 个起
    每次更新画像都在台账里新增一行，upsert 退化成 append。改成翻页查全量（抄 kb_board
    已写对的循环：HTTP 失败/body code≠0 → 抛，宁可这次不镜像也不盲新建重复行）。"""
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}"}
    page_token = ""
    for _ in range(20):
        url = (f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables/{tid}/records"
               f"?page_size=500" + (f"&page_token={page_token}" if page_token else ""))
        resp = await get_client().get(url, headers=headers, timeout=15.0)
        resp.raise_for_status()
        body = resp.json()
        if body.get("code") not in (0, None):
            raise RuntimeError(f"feishu bitable list code={body.get('code')}")
        data = body.get("data", {}) or {}
        for r in data.get("items", []) or []:
            val = r.get("fields", {}).get("客户")
            text = val if isinstance(val, str) else (val[0].get("text") if isinstance(val, list) and val else "")
            if (text or "").strip() == customer:
                return r.get("record_id")
        page_token = data.get("page_token") or ""
        if not data.get("has_more") or not page_token:
            break
    return None


async def _update_record(fc: Any, tid: str, record_id: str, fields: dict[str, Any]) -> None:
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    await get_client().put(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables/{tid}/records/{record_id}",
        headers=headers, json={"fields": fields}, timeout=15.0)


async def mirror_profile(customer_name: str, merged: dict[str, Any]) -> bool:
    """把（已合并的）画像镜像到飞书台账：按客户名 upsert。best-effort——任何失败返回 False、只 log。

    Args:
        customer_name: 客户名（主键）
        merged: 已合并的画像字段（PROFILE_FIELDS → 值）
    """
    try:
        from poc_pharma.shared.operator_context import operator_field_value

        customer = (customer_name or "").strip()
        if not customer:
            return False
        fc = _client()
        tid = await _ensure_table(fc)
        fields: dict[str, Any] = {"客户": customer, "更新时间": now_ms()}
        for f in PROFILE_FIELDS:
            fields[LABELS[f]] = str(merged.get(f, "") or "")
        op_field = operator_field_value()
        if op_field is not None:
            fields["更新人"] = op_field
        rid = await _find_record(fc, tid, customer)
        if rid:
            await _update_record(fc, tid, rid, fields)
        else:
            await fc.write_bitable_records(_app_token(), tid, [fields])
        return True
    except Exception as exc:  # noqa: BLE001 - 镜像失败绝不影响本地权威画像
        print(f"[profile_board] 画像镜像失败(忽略，本地已写): {exc!r}")
        return False
