-- 0068 CRM 连接器（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/crm_store 每进程首次读写前也会幂等建这三张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- crm_records：从 HubSpot / Salesforce / Zoho / Pipedrive / Dynamics 365 / 纷享销客 / 销售易同步来的统一模型记录
--   （客户 / 联系人 / 商机 / 跟进 / 任务）；联系人手机号邮箱不明文落库——field_crypto 加密 + 本实例密钥指纹 + 打码显示；
--   客户自己加的自定义字段原样留在 data.custom（个人信息同样只留打码 + 指纹）。
-- crm_links：CRM 客户 ↔ Lucia 客户名册的对应关系（只建对应·绝不改 customers 表）。
-- crm_writes：回写台账（AI 起草 → 确认卡 → 人点确认才写进 CRM）。
-- crm_sync_log：同步日志（哪次同步·拉了多少·失败原因·没翻完的下一轮接着翻）。
CREATE TABLE IF NOT EXISTS crm_records (
    id                BIGSERIAL     PRIMARY KEY,
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    kind              VARCHAR(12)   NOT NULL,
    external_id       VARCHAR(128)  NOT NULL,
    name              VARCHAR(200)  NOT NULL DEFAULT '',
    data              JSONB         NOT NULL DEFAULT '{}'::jsonb,
    refs              JSONB         NOT NULL DEFAULT '{}'::jsonb,
    pii_enc           TEXT          NOT NULL DEFAULT '',
    email_fp          VARCHAR(64)   NOT NULL DEFAULT '',
    phone_fp          VARCHAR(64)   NOT NULL DEFAULT '',
    rx_hit            BOOLEAN       NOT NULL DEFAULT FALSE,
    tainted           BOOLEAN       NOT NULL DEFAULT FALSE,
    remote_updated_at TIMESTAMPTZ,
    synced_at         TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_crm_records ON crm_records (enterprise_id, provider, kind, external_id);
CREATE INDEX IF NOT EXISTS idx_crm_records_name ON crm_records (enterprise_id, kind, name);
CREATE TABLE IF NOT EXISTS crm_links (
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    external_id       VARCHAR(128)  NOT NULL,
    customer_id       VARCHAR(64)   NOT NULL,
    method            VARCHAR(20)   NOT NULL DEFAULT 'name',
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, provider, external_id)
);
CREATE TABLE IF NOT EXISTS crm_writes (
    id                BIGSERIAL     PRIMARY KEY,
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    action            VARCHAR(20)   NOT NULL,
    target_kind       VARCHAR(12)   NOT NULL DEFAULT '',
    target_ext_id     VARCHAR(128)  NOT NULL DEFAULT '',
    payload           JSONB         NOT NULL DEFAULT '{}'::jsonb,
    status            VARCHAR(20)   NOT NULL DEFAULT 'proposed',
    result_ext_id     VARCHAR(128)  NOT NULL DEFAULT '',
    error             VARCHAR(200)  NOT NULL DEFAULT '',
    by_uid            BIGINT,
    chat_id           VARCHAR(200)  NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    done_at           TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_crm_writes_ent ON crm_writes (enterprise_id, created_at DESC);
CREATE TABLE IF NOT EXISTS crm_sync_log (
    id                BIGSERIAL     PRIMARY KEY,
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    run_by            VARCHAR(12)   NOT NULL DEFAULT 'auto',
    started_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    finished_at       TIMESTAMPTZ,
    ok                BOOLEAN,
    kind              VARCHAR(40)   NOT NULL DEFAULT '',
    got               JSONB         NOT NULL DEFAULT '{}'::jsonb,
    pending           BOOLEAN       NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_crm_sync_log ON crm_sync_log (enterprise_id, provider, started_at DESC);
