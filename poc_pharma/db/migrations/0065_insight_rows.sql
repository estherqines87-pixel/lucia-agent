-- 0065 经营分析数据（ERP 之上的经营增值·客户机与中央都跑·按企业隔离）。
-- 导入的进销存 / 财务导出（销售明细 / 应收余额 / 库存 / 采购记录）整理成统一行，给经营提醒四栏（异常 / 补货 / 应收 / 比价）算——
-- 只读对方软件、不覆盖 Lucia 的产品 / 客户 / 订单表。代码侧 shared/insights_data 每进程首次读写前也会幂等建（三保险：
-- schema.sql / 本文件 / 代码自愈同一份 DDL）。row_key = 行内容指纹（同一行重复导入不重复记）；extra = 在途 / 安全库存 / 到期日 / 单价 / 交期 / 币种。
CREATE TABLE IF NOT EXISTS insight_rows (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    dataset VARCHAR(16) NOT NULL,
    batch_id BIGINT NOT NULL,
    row_key VARCHAR(64) NOT NULL,
    row_date DATE,
    party VARCHAR(200) NOT NULL DEFAULT '',
    item VARCHAR(200) NOT NULL DEFAULT '',
    item_code VARCHAR(80) NOT NULL DEFAULT '',
    ref_no VARCHAR(80) NOT NULL DEFAULT '',
    qty NUMERIC(18,4),
    amount NUMERIC(16,2),
    cost NUMERIC(16,2),
    extra JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_insight_rows_key ON insight_rows (COALESCE(enterprise_id, 0), dataset, row_key);
CREATE INDEX IF NOT EXISTS idx_insight_rows_ds ON insight_rows (enterprise_id, dataset, row_date);
CREATE INDEX IF NOT EXISTS idx_insight_rows_batch ON insight_rows (enterprise_id, batch_id);
