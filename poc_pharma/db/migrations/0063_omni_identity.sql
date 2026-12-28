-- 0063 全渠道客户身份（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/omni_link 每进程首次读写前也会幂等建这两张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- omni_identity_links：渠道身份（只存 HMAC 指纹·称呼加密存）↔ 业务视图里的客户实体；status = unlinked / pending / auto / confirmed / rejected。
-- omni_customer_owners：客户的负责人（员工在业务全景里只看自己负责的客户）。绝不调任何平台的通讯录接口。
CREATE TABLE IF NOT EXISTS omni_identity_links (
    id             BIGSERIAL    PRIMARY KEY,
    enterprise_id  INTEGER      NOT NULL DEFAULT 0,
    channel        VARCHAR(24)  NOT NULL,
    channel_uid    VARCHAR(64)  NOT NULL,
    status         VARCHAR(12)  NOT NULL DEFAULT 'unlinked',
    entity_id      BIGINT,
    confidence     REAL         NOT NULL DEFAULT 0,
    candidates     JSONB        NOT NULL DEFAULT '[]'::jsonb,
    hints          JSONB        NOT NULL DEFAULT '{}'::jsonb,
    hints_sig      VARCHAR(32)  NOT NULL DEFAULT '',
    label_enc      TEXT         NOT NULL DEFAULT '',
    first_seen     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_seen      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    resolved_at    TIMESTAMPTZ,
    decided_by     BIGINT,
    decided_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_omni_identity ON omni_identity_links (enterprise_id, channel, channel_uid);
CREATE INDEX IF NOT EXISTS idx_omni_identity_status ON omni_identity_links (enterprise_id, status);
CREATE INDEX IF NOT EXISTS idx_omni_identity_entity ON omni_identity_links (enterprise_id, entity_id);
CREATE TABLE IF NOT EXISTS omni_customer_owners (
    enterprise_id  INTEGER      NOT NULL DEFAULT 0,
    entity_id      BIGINT       NOT NULL,
    user_id        BIGINT       NOT NULL,
    via            VARCHAR(24)  NOT NULL DEFAULT '',
    first_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, entity_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_omni_owner_user ON omni_customer_owners (enterprise_id, user_id);
