"""飞书云空间 - Mock

飞书组件 7/30
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from poc_pharma.feishu.client import FeishuClient


class FeishuDrive:
    """飞书云空间"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def upload_file(
        self,
        file_path: str,
        parent_folder: str | None = None,
    ) -> dict[str, Any]:
        """上传文件到云空间"""
        file_name = Path(file_path).name
        file_token = f"box_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        file_size = Path(file_path).stat().st_size if Path(file_path).exists() else 0
        await self.client.call_api("POST", "/open-apis/drive/v1/files/upload_all", {"file_name": file_name})
        return {
            "file_token": file_token,
            "file_name": file_name,
            "file_size": file_size,
            "url": f"https://feishu.cn/file/{file_token}",
        }

    async def create_folder(self, name: str, parent_folder: str | None = None) -> dict[str, Any]:
        """创建文件夹"""
        folder_token = f"folder_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {"folder_token": folder_token, "name": name}

    async def list_files(self, folder_token: str | None = None) -> list[dict[str, Any]]:
        """列出文件"""
        return [
            {"file_token": "box_001", "name": "报价单.pdf", "size": 3500},
            {"file_token": "box_002", "name": "营销方案.docx", "size": 36400},
            {"file_token": "box_003", "name": "经营报告.pptx", "size": 33100},
        ]
