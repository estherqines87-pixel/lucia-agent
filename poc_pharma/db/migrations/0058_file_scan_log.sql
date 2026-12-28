-- 0058 查毒记录（外来文件查病毒·客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/file_guard 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 每份外来文件（知识库 / 简历 / 对话中枢 / 飞书 / 企业微信 / 海外渠道）识别之前查一次 → 一行：
--   name_enc = 文件名（有 CONVO_ENC_KEY 加密存；没钥匙存「mask:首字…扩展名」打码名）；sha256 = 文件指纹；
--   state = clean / infected / suspicious / skipped（没配查毒引擎）/ error / too_large / disabled；
--   findings = 结构风险（可执行程序伪装 / 压缩包藏程序 / 宏 / PDF 脚本…）；blocked = 是否拦下。
-- 保存 FILE_SCAN_LOG_DAYS（默认 180）天；删除账户时 user_id 置空、文件名换打码名。
CREATE TABLE IF NOT EXISTS file_scan_log (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    user_id BIGINT,
    source VARCHAR(16) NOT NULL DEFAULT '',
    name_enc TEXT NOT NULL DEFAULT '',
    ext VARCHAR(16) NOT NULL DEFAULT '',
    size_bytes BIGINT NOT NULL DEFAULT 0,
    sha256 VARCHAR(64) NOT NULL DEFAULT '',
    state VARCHAR(16) NOT NULL DEFAULT '',
    engine VARCHAR(32) NOT NULL DEFAULT '',
    engine_version VARCHAR(80) NOT NULL DEFAULT '',
    db_version VARCHAR(32) NOT NULL DEFAULT '',
    signature VARCHAR(160) NOT NULL DEFAULT '',
    findings JSONB NOT NULL DEFAULT '[]'::jsonb,
    blocked BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS file_scan_log_ent_idx ON file_scan_log (enterprise_id, created_at DESC);
CREATE INDEX IF NOT EXISTS file_scan_log_user_idx ON file_scan_log (user_id);
