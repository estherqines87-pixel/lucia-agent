"""员工权限台账：员工→角色名单的飞书多维表格。

价值：在飞书里直接改"谁是什么角色"，不用动 .env / 重启容器。RBAC 运行时读本表的进程内缓存判定（见 shared/rbac.py 的
refresh_roles_from_bitable）。

定位铁律（重要）：这是【我们自己的角色表】，只是借飞书多维表格当**可视化载体**——绝不调飞书通讯录(contact) API 反查职位。
表里的 open_id 由 从飞书组织架构一次性填入/导入即可（open_id 可在"客户拜访台账/操作者"等人员字段里对到人）。

价格红线正交：本表只存 姓名/open_id/角色/备注，与价格链路无关。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws


# 台账 token 每次现读（env→Redis），绝不 import 时固化（同 project_board 修复）。
def _app_token() -> str:
    return _ws.ledger_app_token()


_TABLE_NAME = "员工权限台账"
_ROLES = ("boss", "manager", "sales", "ops", "default")
_FIELDS = [
    {"field_name": "姓名", "type": 1},
    {"field_name": "open_id", "type": 1},
    {"field_name": "角色", "type": 3, "property": {
        "options": [{"name": r, "color": i} for i, r in enumerate(_ROLES)]}},
    {"field_name": "备注", "type": 1},
]

_table_id_box: dict[str, str] = {}


def _client() -> Any:
    from poc_pharma.feishu.client import FeishuClient

    return FeishuClient(app_id=os.getenv("FEISHU_APP_ID"),
                        app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)


def _field_text(value: Any) -> str:
    """多维表格字段值 → str（单选可能是字符串或分段列表，统一还原）。"""
    if isinstance(value, list):
        return "".join(str(seg.get("text", seg.get("name", "")))
                       for seg in value if isinstance(seg, dict))
    return str(value or "")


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
    print(f"[rbac_board] 已自动创建台账表 {_TABLE_NAME} → {tid}")
    return tid


async def load_member_roles() -> dict[str, str]:
    """读台账 → {open_id: role}。只收 open_id 与角色都填了的行；其余忽略。"""
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    fc = _client()
    tid = await _ensure_table(fc)
    token = await fc.get_tenant_access_token()
    resp = await get_client().get(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables/{tid}/records?page_size=500",
        headers={"Authorization": f"Bearer {token}"}, timeout=15.0)
    rows = resp.json().get("data", {}).get("items", []) or []
    mapping: dict[str, str] = {}
    for r in rows:
        f = r.get("fields", {})
        oid = _field_text(f.get("open_id")).strip()
        role = _field_text(f.get("角色")).strip()
        if oid and role in _ROLES:
            mapping[oid] = role
    return mapping
