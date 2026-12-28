"""飞书知识问答 - Mock

飞书组件 15/30
飞书的 AI 知识库（基于企业内部文档自动问答）
业界对照: Notion AI / Microsoft Copilot for Microsoft 365
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.feishu.client import FeishuClient


class FeishuKnowledgeQA:
    """飞书知识问答（企业级 AI 知识库）"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def create_knowledge_base(
        self,
        name: str,
        description: str = "",
    ) -> dict[str, Any]:
        """创建知识库"""
        kb_id = f"kb_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {
            "kb_id": kb_id,
            "name": name,
            "description": description,
            "documents_count": 0,
            "url": f"https://feishu.cn/qa/{kb_id}",
        }

    async def add_document(
        self,
        kb_id: str,
        title: str,
        content: str,
        source_type: str = "docx",
    ) -> dict[str, Any]:
        """添加文档到知识库（自动向量化）"""
        doc_id = f"doc_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {
            "kb_id": kb_id,
            "doc_id": doc_id,
            "title": title,
            "source_type": source_type,
            "indexed_at": datetime.now().isoformat(),
            "status": "indexed",
        }

    async def ask(
        self,
        kb_id: str,
        question: str,
    ) -> dict[str, Any]:
        """问答（RAG 检索 + LLM 生成）"""
        # Mock 模式返回示例答案
        return {
            "kb_id": kb_id,
            "question": question,
            "answer": f"[基于知识库的回答] 关于 '{question}'，参考公司文档...",
            "references": [
                {"doc_id": "doc_001", "title": "客户服务手册 v2.3"},
                {"doc_id": "doc_002", "title": "产品 SOP"},
            ],
            "confidence": 0.85,
            "answered_at": datetime.now().isoformat(),
        }

    async def list_knowledge_bases(self) -> list[dict[str, Any]]:
        """列出知识库"""
        return [
            {"kb_id": "kb_products", "name": "产品知识库", "documents_count": 150},
            {"kb_id": "kb_sales_sop", "name": "销售 SOP", "documents_count": 32},
            {"kb_id": "kb_compliance", "name": "合规知识", "documents_count": 48},
        ]
