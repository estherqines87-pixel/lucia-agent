-- 0062 自动化治理（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/governance（四张规矩表）与 shared/ai_worklog（AI 工作日志）每进程首次读写前也会幂等建表
-- （三保险：schema.sql / 本文件 / 代码自愈同一份 DDL·锁 test_c6_governance）。
-- gov_action_risk：企业把某个自动动作调得更严（只能比平台默认更严）；
-- gov_settings：企业调低的风控大额审批线（只能比 env APPROVAL_AMOUNT_CNY 更低）；
-- approval_rules：审批规则积木（条件 → 指定审批人 / 追加一级 / 需要会签）；
-- gov_breaker：自动化熔断（每类自动操作每小时 / 每天上限 + 暂停状态）；
-- ai_work_log：AI 自动办的每一件事（谁 / 做了什么 / 为什么 / 依据 / 结果 / 能否撤销·撤销 30 天内有效·保存 180 天）。
CREATE TABLE IF NOT EXISTS gov_action_risk (
    enterprise_id INTEGER NOT NULL,
    action_key VARCHAR(48) NOT NULL,
    level VARCHAR(8) NOT NULL,
    updated_by_uid BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, action_key)
);
CREATE TABLE IF NOT EXISTS gov_settings (
    enterprise_id INTEGER PRIMARY KEY,
    risk_amount_line NUMERIC(14,2),
    updated_by_uid BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS approval_rules (
    rule_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER NOT NULL,
    name VARCHAR(80) NOT NULL DEFAULT '',
    cond JSONB NOT NULL DEFAULT '{}'::jsonb,
    action VARCHAR(16) NOT NULL,
    approver_uids BIGINT[] NOT NULL DEFAULT '{}',
    sort_no INTEGER NOT NULL DEFAULT 0,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_by_uid BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_approval_rules_ent ON approval_rules (enterprise_id, enabled, sort_no);
CREATE TABLE IF NOT EXISTS gov_breaker (
    enterprise_id INTEGER NOT NULL,
    category VARCHAR(24) NOT NULL,
    per_hour INTEGER,
    per_day INTEGER,
    paused BOOLEAN NOT NULL DEFAULT FALSE,
    paused_reason VARCHAR(200) NOT NULL DEFAULT '',
    paused_at TIMESTAMPTZ,
    updated_by_uid BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, category)
);
CREATE TABLE IF NOT EXISTS ai_work_log (
    log_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    action_key VARCHAR(48) NOT NULL,
    category VARCHAR(24) NOT NULL DEFAULT '',
    level VARCHAR(8) NOT NULL DEFAULT 'low',
    actor VARCHAR(40) NOT NULL DEFAULT '',
    actor_uid BIGINT,
    owner_uid BIGINT,
    summary TEXT NOT NULL DEFAULT '',
    why TEXT NOT NULL DEFAULT '',
    basis TEXT NOT NULL DEFAULT '',
    ok BOOLEAN NOT NULL DEFAULT TRUE,
    result VARCHAR(200) NOT NULL DEFAULT '',
    undo_kind VARCHAR(48) NOT NULL DEFAULT '',
    undo_args TEXT NOT NULL DEFAULT '',
    undo_status VARCHAR(10) NOT NULL DEFAULT 'none',
    undo_until TIMESTAMPTZ,
    undone_by_uid BIGINT,
    undone_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ai_work_log_ent ON ai_work_log (enterprise_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_work_log_cat ON ai_work_log (enterprise_id, category, created_at DESC);
