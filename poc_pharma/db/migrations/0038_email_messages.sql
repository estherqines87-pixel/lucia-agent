-- 0038 邮件通道（客户机与中央都跑·按企业隔离）。
-- 代码侧 channels/email_store 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 一封来信一行：发件人 / 主题 / 正文 / 起草稿全部 field_crypto 加密（*_enc·没配加密密钥整个邮件通道不运行）；
-- from_hash = 发件地址指纹（同一个发件人的会话号用它·不存明文）；附件只记名字 / 类型 / 大小；
-- status 见 email_store.STATUSES；approval_ticket = 碰到风控词提交的审批单；expires_at 到期整行删（默认 90 天）。
CREATE TABLE IF NOT EXISTS email_messages (
    id              BIGSERIAL    PRIMARY KEY,
    enterprise_id   INTEGER,
    mailbox         VARCHAR(200) NOT NULL DEFAULT '',
    uidvalidity     BIGINT       NOT NULL DEFAULT 0,
    uid             BIGINT       NOT NULL,
    message_id      TEXT         NOT NULL DEFAULT '',
    in_reply_to     TEXT         NOT NULL DEFAULT '',
    refs            TEXT         NOT NULL DEFAULT '',
    from_enc        TEXT         NOT NULL DEFAULT '',
    from_hash       TEXT         NOT NULL DEFAULT '',
    subject_enc     TEXT         NOT NULL DEFAULT '',
    body_enc        TEXT         NOT NULL DEFAULT '',
    attachments     JSONB        NOT NULL DEFAULT '[]'::jsonb,
    received_at     TIMESTAMPTZ,
    auto_reason     TEXT         NOT NULL DEFAULT '',
    injection       TEXT         NOT NULL DEFAULT 'none',
    rule_action     TEXT         NOT NULL DEFAULT '',
    status          TEXT         NOT NULL DEFAULT 'new',
    draft_enc       TEXT         NOT NULL DEFAULT '',
    draft_by        TEXT         NOT NULL DEFAULT '',
    draft_at        TIMESTAMPTZ,
    approval_ticket BIGINT,
    sent_at         TIMESTAMPTZ,
    sent_by         BIGINT,
    note            TEXT         NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ  NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_email_messages_uid ON email_messages (mailbox, uidvalidity, uid);
CREATE INDEX IF NOT EXISTS idx_email_messages_ent ON email_messages (enterprise_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_email_messages_exp ON email_messages (expires_at);
