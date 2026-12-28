-- 0040 短信退订名单（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/sms 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 只存手机号指纹（带本机钥匙的 HMAC·号码空间小、裸哈希可穷举）；营销短信发送前按它跳过；source = reply（上行回复退订）/ manual（老板手动加）。
CREATE TABLE IF NOT EXISTS sms_optout (
    phone_hash    VARCHAR(64) NOT NULL,
    enterprise_id INTEGER     NOT NULL DEFAULT 0,
    source        TEXT        NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, phone_hash)
);
