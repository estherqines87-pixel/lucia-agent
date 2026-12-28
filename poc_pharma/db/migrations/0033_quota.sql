-- 0033 额度（组织架构·客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/quota_policy 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- quota_policy：某人或某角色某一项能做多大（额度）。subject = role:sales / user:123（与 capability_policy 同形）；
--   item_key = deal_amount 单笔成交金额（元）/ discount_pct 让价幅度（0~100）/ price_change_pct 改正常价幅度（0~100）/
--   gift_spend 客情单笔（元·只能比系统硬顶更低）；limit_value = 这个数；
--   granted_by_uid 空 = 老板设的（本阶段只有老板能设）；不空 = 管理员 / 上级设的（判定时再和授予人此刻的额度取较小值）。
-- 没有任何一行 = 这一项对谁都不生效，全部按原来的规则走。
CREATE TABLE IF NOT EXISTS quota_policy (
    enterprise_id INTEGER NOT NULL,
    subject TEXT NOT NULL,
    item_key VARCHAR(32) NOT NULL,
    limit_value NUMERIC(14,4) NOT NULL,
    granted_by_uid BIGINT,
    updated_by VARCHAR(80) NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, subject, item_key)
);
