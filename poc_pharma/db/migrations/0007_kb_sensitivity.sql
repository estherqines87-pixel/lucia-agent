-- 0007 知识库密级分级：kb_sources/kb_chunks 加 sensitivity。
-- public/internal=Agent 可检索；confidential=机密(Agent 检索不到·只 Dashboard 可见)。
-- kb_sources/kb_chunks 由 ensure_kb_schema 建，这里补列(既有库)。
CREATE TABLE IF NOT EXISTS kb_sources (source_id SERIAL PRIMARY KEY);
CREATE TABLE IF NOT EXISTS kb_chunks (chunk_id SERIAL PRIMARY KEY);
ALTER TABLE kb_sources ADD COLUMN IF NOT EXISTS sensitivity VARCHAR(16) DEFAULT 'internal';
ALTER TABLE kb_chunks  ADD COLUMN IF NOT EXISTS sensitivity VARCHAR(16) DEFAULT 'internal';
