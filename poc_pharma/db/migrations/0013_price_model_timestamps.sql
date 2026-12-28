-- 价格数据模型（九连问定案·全系统时间戳批）：
--   prices 加「失效日/作废/操作人」→ 活动价有起止、撤回只打标记不删、谁改的留痕；
--   products 加「上下架状态/恢复日/更新时间」→ 下架不删记录、AI 不报价、单据跳过；
--   customer_agreements 加「作废/操作人」→ 临时改协议价=插一条更窄区间、旧协议不动。
-- 全部幂等、可空：存量行 effective_to/voided_at 恒 NULL = 旧行为（正常价·永不失效）。
-- 活动价四格可留空（留空=沿用正常价那一格），因此三格基础价放开 NOT NULL；正常价行
-- 三格必填由写入口（价格维护工具）保证，查价合并后仍恒有值。
ALTER TABLE prices ADD COLUMN IF NOT EXISTS effective_to DATE;
ALTER TABLE prices ADD COLUMN IF NOT EXISTS voided_at   TIMESTAMPTZ;
ALTER TABLE prices ADD COLUMN IF NOT EXISTS changed_by  VARCHAR(120) DEFAULT '';
ALTER TABLE prices ADD COLUMN IF NOT EXISTS note        VARCHAR(200) DEFAULT '';
ALTER TABLE prices ALTER COLUMN factory_price   DROP NOT NULL;
ALTER TABLE prices ALTER COLUMN wholesale_price DROP NOT NULL;
ALTER TABLE prices ALTER COLUMN retail_price    DROP NOT NULL;
CREATE INDEX IF NOT EXISTS idx_prices_effective ON prices(product_id, effective_from DESC);

ALTER TABLE products ADD COLUMN IF NOT EXISTS status          VARCHAR(16) DEFAULT 'on_sale';
ALTER TABLE products ADD COLUMN IF NOT EXISTS off_shelf_until DATE;
ALTER TABLE products ADD COLUMN IF NOT EXISTS updated_at      TIMESTAMPTZ DEFAULT NOW();

ALTER TABLE customer_agreements ADD COLUMN IF NOT EXISTS voided_at  TIMESTAMPTZ;
ALTER TABLE customer_agreements ADD COLUMN IF NOT EXISTS changed_by VARCHAR(120) DEFAULT '';
ALTER TABLE customer_agreements ADD COLUMN IF NOT EXISTS note       VARCHAR(200) DEFAULT '';
