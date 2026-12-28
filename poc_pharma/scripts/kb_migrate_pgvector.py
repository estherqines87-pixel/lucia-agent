"""把知识库从 array 后端迁到 pgvector（上规模时用）。一次性、幂等、安全。

前置：Postgres 必须是带 pgvector 扩展的镜像（如 pgvector/pgvector:pg16）。
  现网 poc_pharma_postgres 是 postgres:16-alpine（无扩展）——要先在 example 的
  docker-compose.poc.yml 把镜像换成 pgvector/pgvector:pg16 并重启（同 PG16，数据卷兼容、不丢）。

步骤：建扩展 → kb_chunks.embedding 从 REAL[] 原地转 vector(DIM)（保留数据，无需重嵌）→ 建 HNSW 索引。
迁完把所有用到知识库的服务 env 设 KB_BACKEND=pgvector 重启即可。

用法：docker exec poc_pharma_main python -m poc_pharma.scripts.kb_migrate_pgvector
"""

from __future__ import annotations

import asyncio

from dotenv import load_dotenv

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared.embeddings import EMBED_DIM


async def main() -> int:
    load_dotenv()
    async with get_connection() as conn:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        col_type = await conn.fetchval(
            "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
            "WHERE a.attrelid='kb_chunks'::regclass AND a.attname='embedding'"
        )
        print(f"当前 embedding 列类型：{col_type}")
        if col_type and col_type.startswith("vector"):
            print("已是 vector 类型，无需迁移。")
        else:
            # REAL[] '{...}' → '[...]' → vector，原地转换保留数据（无需重新嵌入）
            print(f"转换 embedding → vector({EMBED_DIM})（保留现有向量，不重嵌）…")
            await conn.execute(
                f"ALTER TABLE kb_chunks ALTER COLUMN embedding TYPE vector({EMBED_DIM}) "
                "USING (replace(replace(embedding::text,'{','['),'}',']'))::vector;"
            )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_kb_chunks_vec "
            "ON kb_chunks USING hnsw (embedding vector_cosine_ops);"
        )
        n = await conn.fetchval("SELECT COUNT(*) FROM kb_chunks")
    print(f"✅ 迁移完成：{n} 片已在 pgvector + HNSW 索引下。")
    print("下一步：把 KB_BACKEND=pgvector 设进各服务 env 并重启。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
