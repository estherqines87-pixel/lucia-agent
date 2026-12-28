-- 0030 组织架构·（客户机与中央都跑·按企业隔离）。只是数据，不改任何判定。
-- 代码侧 shared/org 每进程首次读写前也会幂等建这几张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- org_departments：多级部门（公司本身是根、不存行；parent_id 为空 = 第一层）；撤销 = 归档（archived_at），不删。
-- org_people：组织里的一个人；user_id 为空 = 占位（表格里有、还没开账号：能出现在树上、不能登录、审批时跳过）；
--   manager_person_id = 主上级（空 = 直接向老板汇报）；dotted_person_id = 第二上级（只记录只展示）；
--   title = 职务（只展示，与权限角色无关）；ext_key_hash = 导入唯一标识的 HMAC（重导认人）；
--   match_hashes = 手机 / 邮箱规范化后的 HMAC（只用来对上账号·不存明文）。
-- org_settings：审批方式（逐级 / 直达）、超时自动上送小时数（出厂 48·0 = 只催办）等；只存不用。
-- org_import_batches：表格导入批次；preview_enc（加密·24 小时清空）/ before_enc（生效前快照·7 天清空）。
-- org_import_templates：每个来源上次确认过的列对应（下次自动套用）。
CREATE TABLE IF NOT EXISTS org_departments (
    dept_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    name VARCHAR(80) NOT NULL,
    parent_id BIGINT REFERENCES org_departments(dept_id),
    head_person_id BIGINT,
    sort_no INTEGER NOT NULL DEFAULT 0,
    source VARCHAR(12) NOT NULL DEFAULT 'manual',
    ext_path TEXT NOT NULL DEFAULT '',
    archived_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_org_dept_name
    ON org_departments (enterprise_id, COALESCE(parent_id, 0), name) WHERE archived_at IS NULL;
CREATE TABLE IF NOT EXISTS org_people (
    person_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    user_id BIGINT,
    display_name VARCHAR(80) NOT NULL DEFAULT '',
    dept_id BIGINT REFERENCES org_departments(dept_id),
    extra_dept_ids BIGINT[] NOT NULL DEFAULT '{}',
    manager_person_id BIGINT REFERENCES org_people(person_id),
    dotted_person_id BIGINT REFERENCES org_people(person_id),
    title VARCHAR(80) NOT NULL DEFAULT '',
    status VARCHAR(8) NOT NULL DEFAULT 'active',
    left_at TIMESTAMPTZ,
    ext_platform VARCHAR(12) NOT NULL DEFAULT '',
    ext_key_hash VARCHAR(64) NOT NULL DEFAULT '',
    match_hashes TEXT[] NOT NULL DEFAULT '{}',
    source VARCHAR(12) NOT NULL DEFAULT 'manual',
    updated_by VARCHAR(80) NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_org_people_user
    ON org_people (enterprise_id, user_id) WHERE user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_org_people_mgr ON org_people (enterprise_id, manager_person_id);
CREATE INDEX IF NOT EXISTS idx_org_people_dept ON org_people (enterprise_id, dept_id);
CREATE TABLE IF NOT EXISTS org_settings (
    enterprise_id INTEGER PRIMARY KEY,
    route_mode VARCHAR(10) NOT NULL DEFAULT 'stepwise',
    step_timeout_h INTEGER NOT NULL DEFAULT 48,
    self_quota_autopass BOOLEAN NOT NULL DEFAULT FALSE,
    superiors_can_grant BOOLEAN NOT NULL DEFAULT FALSE,
    superiors_can_delegate BOOLEAN NOT NULL DEFAULT FALSE,
    updated_by VARCHAR(80) NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS org_import_batches (
    batch_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    platform VARCHAR(12) NOT NULL,
    filename_enc TEXT NOT NULL DEFAULT '',
    file_sha256 VARCHAR(64) NOT NULL,
    column_map JSONB NOT NULL,
    preview_enc TEXT NOT NULL DEFAULT '',
    summary JSONB NOT NULL DEFAULT '{}',
    before_enc TEXT NOT NULL DEFAULT '',
    status VARCHAR(10) NOT NULL DEFAULT 'preview',
    created_by_uid BIGINT,
    applied_by_uid BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    applied_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_org_import_ent ON org_import_batches (enterprise_id, batch_id DESC);
CREATE INDEX IF NOT EXISTS idx_org_import_sha ON org_import_batches (enterprise_id, file_sha256);
CREATE TABLE IF NOT EXISTS org_import_templates (
    enterprise_id INTEGER NOT NULL,
    platform VARCHAR(12) NOT NULL,
    column_map JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, platform)
);
