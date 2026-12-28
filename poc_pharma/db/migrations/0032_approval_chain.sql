-- 0032 审批按上级逐级走（组织架构·客户机与中央都跑）。
-- approval_requests 现在只由代码自愈建表（shared/approval_gate._SCHEMA_SQL）：全新装机先跑迁移时表还不存在，
-- 所以本文件先写一遍与代码相同的建表与补列，再加 的三列与 approval_steps（三保险：本文件 / schema.sql / 代码同一份·逐句锁）。
-- route_mode：legacy=只老板批（原来的样子·默认）/ chain=按上级逐级；assignee_uid：当前这一级该谁批（空=老板层）；
-- measure：能比的数（额度用·恒空）。approval_steps 每一级一行：approver_uid 空=老板层；acting_uid=实际点的人
-- （老板越级 / 代批）；decision=pending/forwarded/approved/rejected/skipped/auto_quota/reassigned/timeout_up；
-- started_at=这一级开始等人的时间、reminded_at=催过这一级的时间（24 小时催当前这一级、满 step_timeout_h 自动上送都按它算）。
-- 单子状态不新增：中间那几级只写 approval_steps，到终审批准才变 APPROVED（之后的回执 / 续办 / 核销一行不改）。
CREATE TABLE IF NOT EXISTS approval_requests (
    ticket_id   SERIAL PRIMARY KEY,
    chat_id     VARCHAR(80) DEFAULT '',
    agent       VARCHAR(20) NOT NULL,
    task_text   TEXT NOT NULL,
    reason      VARCHAR(200) NOT NULL,
    status      VARCHAR(10) DEFAULT 'PENDING',
    requester   VARCHAR(120) DEFAULT '',
    decided_by  VARCHAR(80) DEFAULT '',
    comment     VARCHAR(500) DEFAULT '',
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    decided_at  TIMESTAMPTZ,
    reminded_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_approval_status ON approval_requests(status);
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS requester VARCHAR(120) DEFAULT '';
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS enterprise_id BIGINT;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS reminded_at TIMESTAMPTZ;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS payload JSONB;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS is_test BOOLEAN DEFAULT FALSE;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS requester_uid BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_approval_pending
ON approval_requests(chat_id, md5(task_text)) WHERE status='PENDING';
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS route_mode VARCHAR(10) DEFAULT 'legacy';
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS assignee_uid BIGINT;
ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS measure JSONB;
CREATE INDEX IF NOT EXISTS idx_approval_assignee ON approval_requests (enterprise_id, assignee_uid) WHERE status = 'PENDING';
CREATE TABLE IF NOT EXISTS approval_steps ( ticket_id INTEGER NOT NULL REFERENCES approval_requests(ticket_id), step_no SMALLINT NOT NULL, approver_uid BIGINT, acting_uid BIGINT, delegation_id BIGINT, power JSONB, decision VARCHAR(12) NOT NULL DEFAULT 'pending', comment VARCHAR(500) NOT NULL DEFAULT '', started_at TIMESTAMPTZ, reminded_at TIMESTAMPTZ, decided_at TIMESTAMPTZ, PRIMARY KEY (ticket_id, step_no));
CREATE INDEX IF NOT EXISTS idx_approval_steps_pending ON approval_steps (ticket_id) WHERE decision = 'pending';
