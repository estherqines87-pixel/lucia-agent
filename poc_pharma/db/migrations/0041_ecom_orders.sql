-- 0041 电商订单统一模型（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/ecom_orders 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 来源 = 手动导入（各平台导出文件）或接口同步（目前只有 Shopify）；同一「企业 × 平台 × 订单号」只一行（重复导入覆盖更新）。
-- 买家昵称 / 手机号 field_crypto 加密（没加密密钥就不存）+ 指纹；商品只存名称 / SKU / 数量，**不存单价**；amount = 实付金额。
CREATE TABLE IF NOT EXISTS ecom_orders (
    id             BIGSERIAL     PRIMARY KEY,
    enterprise_id  INTEGER       NOT NULL DEFAULT 0,
    platform       VARCHAR(20)   NOT NULL,
    shop           VARCHAR(80)   NOT NULL DEFAULT '',
    order_no       VARCHAR(80)   NOT NULL,
    status         VARCHAR(20)   NOT NULL DEFAULT 'unknown',
    buyer_enc      TEXT          NOT NULL DEFAULT '',
    buyer_hash     TEXT          NOT NULL DEFAULT '',
    phone_enc      TEXT          NOT NULL DEFAULT '',
    amount         NUMERIC(14,2),
    currency       VARCHAR(8)    NOT NULL DEFAULT 'CNY',
    items          JSONB         NOT NULL DEFAULT '[]'::jsonb,
    tracking_no    VARCHAR(60)   NOT NULL DEFAULT '',
    carrier        VARCHAR(40)   NOT NULL DEFAULT '',
    created_pf     TIMESTAMPTZ,
    paid_at        TIMESTAMPTZ,
    shipped_at     TIMESTAMPTZ,
    source         VARCHAR(20)   NOT NULL DEFAULT 'import',
    imported_at    TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ecom_orders_no ON ecom_orders (enterprise_id, platform, order_no);
CREATE INDEX IF NOT EXISTS idx_ecom_orders_paid ON ecom_orders (enterprise_id, paid_at DESC);
