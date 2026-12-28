"""飞书审批流 - Mock 版本

飞书组件 4/18
- 大订单 → 老板审批
- 业界对照: 飞书审批 + 钉钉审批
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.feishu.client import FeishuClient

# 审批模板
APPROVAL_TEMPLATES = {
    "big_order": {
        "name": "大订单审批",
        "code": "approval_big_order",
        "threshold": 50000.0,  # 5 万以上需审批
    },
    "discount": {
        "name": "折扣审批",
        "code": "approval_discount",
        "threshold": 20,  # 20% 以上折扣需审批
    },
    "contract": {
        "name": "合同签订审批",
        "code": "approval_contract",
        "threshold": 0,  # 所有合同都审批
    },
}


# Mock 审批实例存储
_approval_store: dict[str, dict[str, Any]] = {}


class FeishuApproval:
    """飞书审批流"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def create_approval(
        self,
        template_type: str,
        applicant_id: str,
        approver_id: str,
        form_data: dict[str, Any],
    ) -> dict[str, Any]:
        """创建审批实例"""
        if template_type not in APPROVAL_TEMPLATES:
            return {"error": f"未知审批模板: {template_type}"}

        template = APPROVAL_TEMPLATES[template_type]
        instance_code = f"INSTANCE-{template_type}-{datetime.now().strftime('%Y%m%d%H%M%S')}"

        instance = {
            "instance_code": instance_code,
            "template_type": template_type,
            "template_name": template["name"],
            "applicant_id": applicant_id,
            "approver_id": approver_id,
            "status": "PENDING",
            "form_data": form_data,
            "created_at": datetime.now().isoformat(),
            "approved_at": None,
        }
        _approval_store[instance_code] = instance

        # 调飞书 API（Mock）
        await self.client.call_api(
            "POST",
            "/open-apis/approval/v4/instances",
            {"approval_code": template["code"], "form": form_data},
        )

        return instance

    async def approve(
        self,
        instance_code: str,
        approver_id: str,
        comment: str = "同意",
    ) -> dict[str, Any]:
        """批准审批"""
        if instance_code not in _approval_store:
            return {"error": f"审批 {instance_code} 不存在"}

        instance = _approval_store[instance_code]
        instance["status"] = "APPROVED"
        instance["approved_at"] = datetime.now().isoformat()
        instance["approver_comment"] = comment

        return instance

    async def reject(
        self,
        instance_code: str,
        approver_id: str,
        reason: str,
    ) -> dict[str, Any]:
        """拒绝审批"""
        if instance_code not in _approval_store:
            return {"error": f"审批 {instance_code} 不存在"}

        instance = _approval_store[instance_code]
        instance["status"] = "REJECTED"
        instance["approved_at"] = datetime.now().isoformat()
        instance["approver_comment"] = reason

        return instance

    async def get_instance(self, instance_code: str) -> dict[str, Any]:
        """查询审批实例"""
        if instance_code not in _approval_store:
            return {"error": f"审批 {instance_code} 不存在"}
        return _approval_store[instance_code]

    async def list_instances(
        self,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """列出审批实例"""
        instances = list(_approval_store.values())
        if status:
            instances = [i for i in instances if i["status"] == status]
        return instances
