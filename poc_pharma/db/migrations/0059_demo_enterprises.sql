-- 0059 演示 / 练习企业登记（客户机与中央都跑·只有中央托管栈真的会建演示企业）。
-- 代码侧 shared/demo_enterprise 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 一行 = 一家演示 / 练习企业（它在 enterprises 里是独立的一行·plan='demo'·名字前缀【演示】/【练习】）：
--   purpose = sales_demo（销售演示）/ practice（新员工练手）；parent_eid = 练习企业挂在哪家真实企业名下（老板看得到邀请码）；
--   expires_at 到期停用；status = active / expired / deleted；reset_at = 最近一次重置（清业务数据重新灌假数据）。
-- 清数据（重置 / 删除 / 退订演练）只认这张表里有的企业（shared/enterprise_wipe.is_demo）。
CREATE TABLE IF NOT EXISTS demo_enterprises (
    enterprise_id INTEGER PRIMARY KEY,
    purpose VARCHAR(16) NOT NULL DEFAULT 'sales_demo',
    label VARCHAR(60) NOT NULL DEFAULT '',
    parent_eid INTEGER,
    created_by VARCHAR(80) NOT NULL DEFAULT '',
    seed_version INTEGER NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    reset_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS demo_enterprises_parent_idx ON demo_enterprises (parent_eid);
