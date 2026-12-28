-- 0042 支付和银行流水对账（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/recon 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 一笔导入的流水一行（来源 bank / wechat / alipay / other·txn_key = 交易单号或内容指纹·同一笔不重复记）；
-- amount 收入为正、支出 / 退款为负；对方户名与备注 field_crypto 加密；status 见 shared/recon.STATUSES；
-- order_ref = 配上的订单（orders:<单号> / ecom:<平台>:<单号>）；candidates = 多个候选时的候选订单。
CREATE TABLE IF NOT EXISTS recon_txns (
    id               BIGSERIAL     PRIMARY KEY,
    enterprise_id    INTEGER       NOT NULL DEFAULT 0,
    source           VARCHAR(10)   NOT NULL,
    txn_key          VARCHAR(80)   NOT NULL,
    txn_time         TIMESTAMPTZ,
    amount           NUMERIC(14,2) NOT NULL,
    counterparty_enc TEXT          NOT NULL DEFAULT '',
    memo_enc         TEXT          NOT NULL DEFAULT '',
    ref_no           VARCHAR(80)   NOT NULL DEFAULT '',
    status           VARCHAR(12)   NOT NULL DEFAULT 'unmatched',
    rule             VARCHAR(12)   NOT NULL DEFAULT '',
    order_ref        VARCHAR(120)  NOT NULL DEFAULT '',
    candidates       JSONB         NOT NULL DEFAULT '[]'::jsonb,
    confirmed_by     BIGINT,
    imported_at      TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_recon_txns_key ON recon_txns (enterprise_id, source, txn_key);
CREATE INDEX IF NOT EXISTS idx_recon_txns_status ON recon_txns (enterprise_id, status);
