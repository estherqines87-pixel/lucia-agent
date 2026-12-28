-- 0022 用量台账带归属企业。
-- 问题：服务器算力（出片 / 素材识别 / 资料识别）的用量行没有发起人 open_id（operator 空），服务方后台「按企业拆账」只能靠
-- operator→app_users 归企业 → 这些积分与成本全部落「系统 / 未归属」，按企业的利润少算。
-- 修法：加 enterprise_id 列（NULL=仍按 operator 归），算力行写入企业号；聚合查询 COALESCE(v.enterprise_id, u.enterprise_id)。
-- 代码侧 shared/usage_tracker.ensure_columns 每进程首次写前也会幂等补这一列（迁移不自动跑·旧库没跑迁移也不崩）——
-- 三保险同 cache_write_tokens（schema.sql / 本文件 / 代码自愈同一份 DDL）。不改主键、不动存量行。
ALTER TABLE vendor_usage ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;
