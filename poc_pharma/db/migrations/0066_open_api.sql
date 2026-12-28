-- 0066 开放接口（客户机与中央都跑·按企业隔离）：接口钥匙 / 调用留痕 / 异步任务。
-- 代码侧 shared/open_api_keys.DDL、shared/open_api_jobs.DDL 每进程首次读写前也会幂等建这几张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- open_api_keys：库里只存钥匙的哈希（secret_hash）；回调签名密钥 hook_secret 用 field_crypto 加密（没配加密钥匙 = 空 = 回调不可用）。
-- open_api_calls：一次调用一行（钥匙编号 / 接口 / 结果码 / 耗时 / 是否计费 / 任务号），不记请求原文，保存 90 天。
-- open_api_jobs：长任务（音视频转写 / 大单据识别 / 异步问答）的状态与结果（结果 field_crypto 加密·保存 7 天）。
-- open_api_hooks：事件订阅（REST Hook·给自动化平台的触发器用：任务做完 / 审批有结果 / 新询盘）。
CREATE TABLE IF NOT EXISTS open_api_keys (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    key_id VARCHAR(24) NOT NULL UNIQUE,
    secret_hash VARCHAR(64) NOT NULL,
    name VARCHAR(60) NOT NULL DEFAULT '',
    subject_uid INTEGER NOT NULL,
    scopes JSONB NOT NULL DEFAULT '[]'::jsonb,
    per_min INTEGER NOT NULL DEFAULT 30,
    per_day INTEGER NOT NULL DEFAULT 2000,
    ip_allow JSONB NOT NULL DEFAULT '[]'::jsonb,
    expires_at TIMESTAMPTZ,
    status VARCHAR(12) NOT NULL DEFAULT 'active',
    hook_secret TEXT NOT NULL DEFAULT '',
    created_by_uid INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    revoked_by_uid INTEGER,
    rotated_from VARCHAR(24) NOT NULL DEFAULT '',
    last_used_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS open_api_keys_ent_idx ON open_api_keys (enterprise_id, status);
CREATE TABLE IF NOT EXISTS open_api_calls (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    key_id VARCHAR(24) NOT NULL DEFAULT '',
    endpoint VARCHAR(40) NOT NULL DEFAULT '',
    status_code INTEGER NOT NULL DEFAULT 0,
    ms INTEGER NOT NULL DEFAULT 0,
    billable BOOLEAN NOT NULL DEFAULT FALSE,
    job_id VARCHAR(40) NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS open_api_calls_key_idx ON open_api_calls (enterprise_id, key_id, created_at DESC);
CREATE TABLE IF NOT EXISTS open_api_jobs (
    id BIGSERIAL PRIMARY KEY,
    job_id VARCHAR(40) NOT NULL UNIQUE,
    enterprise_id INTEGER NOT NULL,
    key_id VARCHAR(24) NOT NULL DEFAULT '',
    kind VARCHAR(24) NOT NULL DEFAULT '',
    status VARCHAR(12) NOT NULL DEFAULT 'queued',
    result TEXT NOT NULL DEFAULT '',
    error VARCHAR(300) NOT NULL DEFAULT '',
    callback_url TEXT NOT NULL DEFAULT '',
    callback_state VARCHAR(12) NOT NULL DEFAULT '',
    callback_attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS open_api_jobs_ent_idx ON open_api_jobs (enterprise_id, key_id, created_at DESC);
CREATE TABLE IF NOT EXISTS open_api_hooks (
    id BIGSERIAL PRIMARY KEY,
    hook_id VARCHAR(40) NOT NULL UNIQUE,
    enterprise_id INTEGER NOT NULL,
    key_id VARCHAR(24) NOT NULL DEFAULT '',
    event VARCHAR(40) NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS open_api_hooks_ent_idx ON open_api_hooks (enterprise_id, event);
