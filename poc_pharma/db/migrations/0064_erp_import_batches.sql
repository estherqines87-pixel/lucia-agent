-- 0064 进销存 / 财务软件导入批次（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/erp_batches.DDL 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 一行 = 一次导入（导出文件确认导入 / 官方接口同步一次）：逐行记进业务全景（bizview·参考层），不覆盖 Lucia 自己的产品 / 客户 / 订单表；
--   source = erp:<厂商>；name_enc = 文件名（有 CONVO_ENC_KEY 加密存·没钥匙存打码名）；mapping = {统一字段: 原列名}；
--   status = running / done / partial / failed / revoked；撤销 = 让业务全景把这一批断言标作废（不删）·void_state = done / pending。
CREATE TABLE IF NOT EXISTS erp_import_batches (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    source VARCHAR(40) NOT NULL DEFAULT '',
    vendor VARCHAR(40) NOT NULL DEFAULT '',
    edition VARCHAR(40) NOT NULL DEFAULT '',
    kind VARCHAR(16) NOT NULL DEFAULT '',
    via VARCHAR(8) NOT NULL DEFAULT 'file',
    name_enc TEXT NOT NULL DEFAULT '',
    sha256 VARCHAR(64) NOT NULL DEFAULT '',
    mapping JSONB NOT NULL DEFAULT '{}'::jsonb,
    rows_total INTEGER NOT NULL DEFAULT 0,
    rows_done INTEGER NOT NULL DEFAULT 0,
    assertions INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    masked INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    tainted INTEGER NOT NULL DEFAULT 0,
    status VARCHAR(16) NOT NULL DEFAULT 'running',
    void_state VARCHAR(16) NOT NULL DEFAULT '',
    voided INTEGER NOT NULL DEFAULT 0,
    created_by BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_by BIGINT,
    revoked_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS erp_import_batches_ent_idx ON erp_import_batches (enterprise_id, created_at DESC);
