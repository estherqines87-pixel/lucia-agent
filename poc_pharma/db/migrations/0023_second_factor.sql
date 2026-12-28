-- 0023 二次验证（之一：老板/经理账号 TOTP 二次验证 + 高危操作再验身）。
-- 代码侧 shared/second_factor.ensure_tables 每进程首次读写前也会幂等建这张表（迁移不自动跑·旧库没跑迁移也不崩）——
-- 三保险同 0016 / 0021 / 0022（schema.sql / 本文件 / 代码自愈同一份 DDL）。不动 app_users、不动存量行。
-- user_second_factor：一人一行。secret_enc=验证器密钥（field_crypto 加密·CONVO_ENC_KEY·没钥匙拒开，库被拖走也读不出）；
-- enabled=是否生效（输入一次验证码确认后才 TRUE）；pending_secret_enc/pending_at=「开始设置」后待确认的密钥（15 分钟内要确认）；
-- confirmed_at=开启时刻；recovery_hashes=8 个一次性恢复码的 sha256 清单（JSON 文本·码本身只显示一次绝不落库·用一个删一个）；
-- last_step=最近一次验过的 30 秒步号（防重放：不大于它的码一律拒）。错次锁定在 Redis（5 分钟 5 次锁 15 分钟），不进库。
CREATE TABLE IF NOT EXISTS user_second_factor (
    user_id            INTEGER PRIMARY KEY,
    enterprise_id      INTEGER,
    secret_enc         TEXT        NOT NULL DEFAULT '',
    enabled            BOOLEAN     NOT NULL DEFAULT FALSE,
    pending_secret_enc TEXT        NOT NULL DEFAULT '',
    pending_at         TIMESTAMPTZ,
    confirmed_at       TIMESTAMPTZ,
    recovery_hashes    TEXT        NOT NULL DEFAULT '[]',
    last_step          BIGINT      NOT NULL DEFAULT 0,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
