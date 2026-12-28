-- 0043 单据识别记录（客户机与中央都跑）：识别结果先落「待确认」，标黄字段由人确认后才入台账。
-- 代码侧 shared/doc_records 每进程首次用前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- payload_enc / preview_enc 经 field_crypto 加密（识别内容含来源文件名、电话、地址、税号）；确认 / 放弃时清掉预览图，
-- 放弃时识别内容也清掉；待确认超过 30 天自动放弃。status = pending / confirmed / discarded；ledger = written / skipped / failed。
CREATE TABLE IF NOT EXISTS doc_records (
    id            BIGSERIAL    PRIMARY KEY,
    enterprise_id BIGINT,
    user_id       BIGINT       NOT NULL,
    doc_type      VARCHAR(32)  NOT NULL,
    status        VARCHAR(16)  NOT NULL DEFAULT 'pending',
    payload_enc   TEXT         NOT NULL DEFAULT '',
    preview_enc   TEXT         NOT NULL DEFAULT '',
    engine        VARCHAR(16)  NOT NULL DEFAULT '',
    n_check       INTEGER      NOT NULL DEFAULT 0,
    ledger        VARCHAR(16)  NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    decided_at    TIMESTAMPTZ,
    decided_by    BIGINT
);
CREATE INDEX IF NOT EXISTS idx_doc_records_ent_status ON doc_records(enterprise_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_doc_records_user ON doc_records(user_id, created_at DESC);
