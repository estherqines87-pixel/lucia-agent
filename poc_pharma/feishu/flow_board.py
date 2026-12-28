"""业务流程台账（飞书镜像，best-effort）——借鉴④ SOP 引擎。

权威源是本地表 flow_instances（shared/flow_engine.py）；这张飞书台账只是给人看的
可视化镜像：按「客户+流程」upsert，写失败/无凭据/mock 一律静默吞掉，绝不阻断引擎
（同 profile_board 模式）。价格红线正交：只镜像流程元信息，无任何价格字段。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import now_ms


def _app_token() -> str:
    return _ws.ledger_app_token()


def board_url() -> str:
    return _ws.ledger_base_url()


_TABLE_NAME = "业务流程台账"
_FIELDS = [
    {"field_name": "客户", "type": 1}, {"field_name": "流程", "type": 1},
    {"field_name": "当前步骤", "type": 1}, {"field_name": "进度", "type": 1},
    {"field_name": "状态", "type": 1}, {"field_name": "更新时间", "type": 5},
]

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
    print(f"[flow_board] 已自动创建台账表 {_TABLE_NAME} → {tid}")
    return tid


async def _find_record(fc: Any, tid: str, subject: str, flow_name: str) -> str | None:
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client
    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}"}

    def _txt(v: Any) -> str:
        return v if isinstance(v, str) else (v[0].get("text") if isinstance(v, list) and v else "")
    page = ""
    for _ in range(20):    # 复核:跟满分页(≤1万行),否则超500条后 upsert 退化成重复插行
        url = f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables/{tid}/records?page_size=500"
        if page:
            url += f"&page_token={page}"
        data = (await get_client().get(url, headers=headers, timeout=15.0)).json().get("data", {})
        for r in data.get("items", []):
            f = r.get("fields", {})
            if (_txt(f.get("客户")) or "").strip() == subject and (_txt(f.get("流程")) or "").strip() == flow_name:
                return r.get("record_id")
        page = data.get("page_token") or ""
        if not data.get("has_more") or not page:
            break
    return None


async def mirror_flow(subject: str, flow_name: str, current_step: str,
                      progress: str, status: str) -> bool:
    """流程状态镜像到飞书台账（按 客户+流程 upsert）。best-effort——失败只 log 绝不抛。"""
    try:
        if not (subject or "").strip():
            return False
        fc = _client()
        tid = await _ensure_table(fc)
        fields = {"客户": subject, "流程": flow_name, "当前步骤": current_step or "—",
                  "进度": progress, "状态": status, "更新时间": now_ms()}
        rid = await _find_record(fc, tid, subject, flow_name)
        if rid:
            from poc_pharma.feishu.client import FEISHU_BASE
            from poc_pharma.shared.http_client import get_client
            token = await fc.get_tenant_access_token()
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            await get_client().put(
                f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables/{tid}/records/{rid}",
                headers=headers, json={"fields": fields}, timeout=15.0)
        else:
            await fc.write_bitable_records(_app_token(), tid, [fields])
        return True
    except Exception as exc:  # noqa: BLE001 - 镜像失败绝不影响本地权威流程
        print(f"[flow_board] 流程镜像失败(忽略，本地已写): {exc!r}")
        return False
