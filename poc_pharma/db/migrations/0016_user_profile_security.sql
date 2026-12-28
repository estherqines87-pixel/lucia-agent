-- 0016 个人资料 + 账户安全（同日追加账户/设备/动态头像）。
-- 代码侧 shared/user_profile.ensure_columns 与 shared/account_security.ensure_tables 也会幂等补齐
-- （迁移不自动跑·旧库没跑迁移也不崩）——三保险同 0015。
-- app_users 个人资料列：全名/称呼/职务（展示标签·与 RBAC 角色无关）/头像版本键/个人指令/资料更新时间/
-- 本人开关「要求使用受信任的设备」。个人指令属个人数据：不进日志、不进匿名统计、删除账户时一并清除。
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS display_name          VARCHAR(80)  DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS preferred_name        VARCHAR(60)  DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS job_role              VARCHAR(24)  DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS avatar_key            VARCHAR(80)  DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS personal_instructions TEXT         DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS profile_updated_at    TIMESTAMPTZ;
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS require_trusted_device BOOLEAN     DEFAULT FALSE;

-- 头像字节（服务端重编码后的干净图·按用户一行·上传新的即覆盖=旧的随之删除）。
-- enterprise_id 冗余存一份，读取时与请求者企业比对（多租户隔离·只给同企业登录用户）。
CREATE TABLE IF NOT EXISTS user_avatars (
    user_id       INTEGER PRIMARY KEY,
    enterprise_id INTEGER,
    mime          VARCHAR(20) NOT NULL DEFAULT 'image/webp',
    data          BYTEA NOT NULL,
    still         BYTEA,
    animated      BOOLEAN NOT NULL DEFAULT FALSE,
    version       VARCHAR(24) NOT NULL DEFAULT '',
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 设备登记：一台设备（浏览器/桌面端）= 一个随机设备号（只存哈希）。本机应用/受信任的设备两张表都从这里出。
CREATE TABLE IF NOT EXISTS user_devices (
    id            BIGSERIAL PRIMARY KEY,
    user_id       INTEGER NOT NULL,
    enterprise_id INTEGER,
    device_hash   VARCHAR(64) NOT NULL,
    client        VARCHAR(16) NOT NULL DEFAULT 'browser',
    label         VARCHAR(80) NOT NULL DEFAULT '',
    platform      VARCHAR(40) NOT NULL DEFAULT '',
    trusted       BOOLEAN NOT NULL DEFAULT FALSE,
    trusted_at    TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, device_hash)
);
CREATE INDEX IF NOT EXISTS idx_user_devices_user ON user_devices(user_id);
