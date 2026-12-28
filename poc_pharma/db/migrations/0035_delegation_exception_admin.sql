-- 0035 代批 / 临时破例 / 管理员 + 能力设置的「谁设的」（组织架构·客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/capability_policy._DDL + shared/org_grants._DDL 每进程首次读写前也会幂等建（三保险：schema.sql / 本文件 / 代码自愈同一份）。
-- capability_policy 原来只由代码自愈建表：这里先写一遍与代码相同的建表（全新装机先跑迁移也不失败），再补 granted_by_uid：
--   granted_by_uid 空 = 老板设的（与原来完全一样）；不空 = 管理员 / 上级下发（判定时再和授予人此刻能不能用取「且」）。
-- approval_delegations 代批：delegator_uid 把审批交给 delegate_uid，starts_at ~ ends_at（默认 30 天·最长 90 天·判定时实时算）；
--   caps = 代批额度 {"deal_amount": 200000, "discount_pct": 8}（没写的项 = 不能代批这一项）；allow_unmeasured = 能不能代批没有数字的单；
--   revoked_at / revoked_by / revoke_reason（manual / expired / left / moved / disabled / deleted / bulk）；一人同时只交给一个人（唯一索引）。
-- temp_exceptions 临时破例：只在 chat_id 这个对话、只对 grantee_uid 本人有效；kind = capability 能力 / quota 额度；key = 能力组或额度项；
--   value = 额度类的临时额度；from_ticket = 从哪张审批单上开的；max_uses 空 = 有效期内不限次；expires_at 到点即失效（最长 24 小时）。
-- org_admins 管理员：老板指定；scope = {"dept_ids": [...], "can_edit_org": bool, "can_import": bool, "cap_groups": [...], "quota_caps": {...}}。
-- 三张表都空、没有 granted_by_uid 的行 = 一切按原来的规则走。
CREATE TABLE IF NOT EXISTS capability_policy (
    enterprise_id INTEGER NOT NULL, subject TEXT NOT NULL, group_key TEXT NOT NULL,
    allowed BOOLEAN NOT NULL, updated_by TEXT DEFAULT '', updated_at TIMESTAMPTZ DEFAULT now(),
    PRIMARY KEY (enterprise_id, subject, group_key)
);
ALTER TABLE capability_policy ADD COLUMN IF NOT EXISTS granted_by_uid BIGINT;
CREATE TABLE IF NOT EXISTS approval_delegations (
    delegation_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    delegator_uid BIGINT NOT NULL,
    delegate_uid BIGINT NOT NULL CHECK (delegate_uid <> delegator_uid),
    starts_at TIMESTAMPTZ NOT NULL,
    ends_at TIMESTAMPTZ NOT NULL CHECK (ends_at > starts_at),
    caps JSONB NOT NULL DEFAULT '{}',
    allow_unmeasured BOOLEAN NOT NULL DEFAULT FALSE,
    created_by_uid BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    revoked_by VARCHAR(80) NOT NULL DEFAULT '',
    revoke_reason VARCHAR(16) NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_delegation_active
    ON approval_delegations (enterprise_id, delegator_uid) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_delegation_delegate
    ON approval_delegations (enterprise_id, delegate_uid) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS temp_exceptions (
    exception_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    grantee_uid BIGINT NOT NULL,
    granter_uid BIGINT NOT NULL CHECK (granter_uid <> grantee_uid),
    chat_id VARCHAR(120) NOT NULL,
    kind VARCHAR(10) NOT NULL,
    key VARCHAR(32) NOT NULL,
    value NUMERIC(14,4),
    from_ticket INTEGER NOT NULL,
    reason VARCHAR(200) NOT NULL DEFAULT '',
    max_uses INTEGER,
    used_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    revoked_by VARCHAR(80) NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_temp_exc_chat ON temp_exceptions (enterprise_id, chat_id) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS org_admins (
    enterprise_id INTEGER NOT NULL,
    user_id BIGINT NOT NULL,
    scope JSONB NOT NULL,
    created_by_uid BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ,
    PRIMARY KEY (enterprise_id, user_id)
);
