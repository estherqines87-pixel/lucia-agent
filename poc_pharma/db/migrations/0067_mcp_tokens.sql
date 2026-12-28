-- 0067 员工个人接入令牌（客户机与中央都跑·按企业隔离）：员工在自己常用的、支持 MCP 的 AI 工具里接入 Lucia（/mcp）。
-- 代码侧 shared/mcp_tokens.DDL 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 库里只存令牌的哈希（secret_hash）；权限 = 令牌主人自己的权限（user_uid）；调用留痕记在 open_api_calls（endpoint = mcp.<工具>）。
CREATE TABLE IF NOT EXISTS mcp_tokens (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    token_id VARCHAR(24) NOT NULL UNIQUE,
    secret_hash VARCHAR(64) NOT NULL,
    user_uid INTEGER NOT NULL,
    name VARCHAR(60) NOT NULL DEFAULT '',
    status VARCHAR(12) NOT NULL DEFAULT 'active',
    expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    last_used_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS mcp_tokens_user_idx ON mcp_tokens (enterprise_id, user_uid, status);
