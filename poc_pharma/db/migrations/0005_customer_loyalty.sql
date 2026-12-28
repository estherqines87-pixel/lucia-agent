-- 0005 客户身份分级（VIP 建档）：画像表加 loyalty 人工覆盖列。
-- 空=按成交自动判（新客/老客/VIP/流失）；非空=人工锁定。customer_profiles 由模块 ensure 建，这里补列。
CREATE TABLE IF NOT EXISTS customer_profiles (customer_name VARCHAR(120) PRIMARY KEY);
ALTER TABLE customer_profiles ADD COLUMN IF NOT EXISTS loyalty TEXT NOT NULL DEFAULT '';
