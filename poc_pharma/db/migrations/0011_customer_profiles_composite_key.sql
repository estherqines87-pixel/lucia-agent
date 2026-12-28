-- F3 残差收口：customer_profiles 唯一键 customer_name → 复合 (COALESCE(enterprise_id,0), customer_name)。
-- 中央多租户栈两家企业的同名客户（如都叫「协和医院」）各归各行、互不抢写；
-- 单租户 enterprise_id 恒 NULL→COALESCE 归 0，唯一性与原「客户名即主键」逐字等价=零改动。
-- 顺序=先建复合唯一索引、再摘旧单列主键：任一时刻都有唯一约束在位（并发写不留真空窗口）。
-- （表由 0005 建；运行时 ensure_table 也带同套幂等 DDL 自愈——客户机不跑迁移框架也能收口。）
ALTER TABLE customer_profiles ADD COLUMN IF NOT EXISTS enterprise_id BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_customer_profiles_ent_name
    ON customer_profiles (COALESCE(enterprise_id, 0), customer_name);
ALTER TABLE customer_profiles DROP CONSTRAINT IF EXISTS customer_profiles_pkey;
