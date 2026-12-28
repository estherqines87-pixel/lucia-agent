-- 0037 新增 IM 通道的员工绑定（客户机与中央都跑）。
-- 海外四通道沿用 app_users 上的身份列（0015）；钉钉 / LINE / Zalo / Slack / Teams 不再一个通道加两列，
-- 统一记在这张表：一个平台身份只认一个账号（主键）、一个账号在一个通道只绑一个身份（唯一索引）。
-- 代码侧 channels/bindings 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- ext_id = 平台给的用户编号（钉钉 staffId / LINE userId / Zalo user_id / Slack user / Teams aadObjectId）——只来自平台事件，
-- 从不调任何一家的通讯录接口；删账户时连带删。
CREATE TABLE IF NOT EXISTS channel_bindings (
    channel   VARCHAR(24)  NOT NULL,
    ext_id    VARCHAR(160) NOT NULL,
    user_id   BIGINT       NOT NULL,
    bound_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (channel, ext_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_channel_bindings_user ON channel_bindings (channel, user_id);
