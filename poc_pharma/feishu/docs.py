"""飞书云文档 - 真实 API 接入
关键 know-how（验证）：
- 创建文档：POST /docx/v1/documents
- 写入内容：POST /docx/v1/documents/{doc_id}/blocks/{doc_id}/children?document_revision_id=-1
  * POST 不是 PATCH
  * ?document_revision_id=-1 是飞书云文档写入必需参数
  * block_id 在 URL 里用 document_id 自己（根block）
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu.client import FEISHU_BASE, FeishuClient

# tenant 子域名（内部资产·外置到 env·A）
TENANT_SUBDOMAIN = os.getenv("FEISHU_LEDGER_TENANT", "")


def doc_url(doc_id: str) -> str:
    """飞书文档链接。没配企业子域名时原来拼成「https://.feishu.cn/docx/…」——非法链接（告警发现）。（更正：当时台账报的
    1254069 AttachFieldConvFail 真因是「文档链接」列被预建成附件列，见 ledger_tables.fit_url_fields。）没配 → 用通用域
    名（飞书 www.feishu.cn / 海外 Lark www.larksuite.com），打开后飞书自己跳到企业域名。"""
    sub = (TENANT_SUBDOMAIN or "").strip().strip(".")
    lark = "lark" in (os.getenv("FEISHU_DOMAIN") or "").lower()
    root = "larksuite.com" if lark else "feishu.cn"
    host = f"{sub}.{root}" if sub else f"www.{root}"
    return f"https://{host}/docx/{doc_id}"


class FeishuDocs:
    """飞书云文档 - 真实 API"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient(
            app_id=os.getenv("FEISHU_APP_ID"),
            app_secret=os.getenv("FEISHU_APP_SECRET"),
            mock_mode=False,
        )

    async def create_doc_with_content(
        self,
        title: str,
        content: str,
    ) -> dict[str, Any]:
        """创建云文档并写入文本内容（一站式）。
        content 按行切，每行一个段落块。
        Returns:
            {"document_id": str, "url": str}
        """
        token = await self.client.get_tenant_access_token()
        h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        from poc_pharma.shared.http_client import get_client  # 共享连接池+统一超时

        client = get_client()
        # 步骤1：创建空文档
        r1 = await client.post(
            f"{FEISHU_BASE}/docx/v1/documents",
            headers=h,
            json={"title": title},
        )
        d1 = r1.json()
        if d1.get("code") != 0:
            raise RuntimeError(f"创建文档失败: {d1.get('msg')}")
        doc_id = d1["data"]["document"]["document_id"]

        # 步骤2：把 content 按段落写入
        paragraphs = [p for p in content.split("\n") if p.strip()]
        children = [
            {
                "block_type": 2,
                "text": {
                    "elements": [{"text_run": {"content": p}}],
                    "style": {},
                },
            }
            for p in paragraphs
        ]

        r2 = await client.post(
            f"{FEISHU_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children?document_revision_id=-1",
            headers=h,
            json={"children": children, "index": 0},
        )
        d2 = r2.json()
        if d2.get("code") != 0:
            raise RuntimeError(f"写入文档失败: {d2.get('msg')}")

        return {
            "document_id": doc_id,
            "url": doc_url(doc_id),
        }
