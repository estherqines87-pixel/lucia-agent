-- F3：老业务表按 enterprise_id 架构级隔离（中央多租户栈防串）。
-- 幂等 + 可空：单租户客户机上 enterprise_id 恒 NULL、查询不加过滤 = 零改动。
-- 只有多租户中央栈(FF_MULTI_TENANT=1)且解析出调用者 eid 时，读写才按企业隔离。
ALTER TABLE products            ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;
ALTER TABLE customers           ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;
ALTER TABLE prices              ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;
ALTER TABLE customer_agreements ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;
ALTER TABLE orders              ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;

CREATE INDEX IF NOT EXISTS idx_products_ent  ON products(enterprise_id);
CREATE INDEX IF NOT EXISTS idx_customers_ent ON customers(enterprise_id);
CREATE INDEX IF NOT EXISTS idx_prices_ent    ON prices(enterprise_id);
CREATE INDEX IF NOT EXISTS idx_cagr_ent      ON customer_agreements(enterprise_id);
CREATE INDEX IF NOT EXISTS idx_orders_ent    ON orders(enterprise_id);

-- 单租户回填：库里恰好一家企业 → 历史无归属行归给它（多租户/空库 → 不动，保持 NULL 待运行时归因）。
DO $$
DECLARE only_eid INTEGER;
BEGIN
  IF (SELECT COUNT(*) FROM enterprises) = 1 THEN
    SELECT enterprise_id INTO only_eid FROM enterprises LIMIT 1;
    UPDATE products            SET enterprise_id = only_eid WHERE enterprise_id IS NULL;
    UPDATE customers           SET enterprise_id = only_eid WHERE enterprise_id IS NULL;
    UPDATE prices              SET enterprise_id = only_eid WHERE enterprise_id IS NULL;
    UPDATE customer_agreements SET enterprise_id = only_eid WHERE enterprise_id IS NULL;
    UPDATE orders              SET enterprise_id = only_eid WHERE enterprise_id IS NULL;
  END IF;
END $$;
