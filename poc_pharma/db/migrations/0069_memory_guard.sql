-- 0069 记忆把关（客户机与中央都用·按企业隔离）。
-- 代码侧 shared/memory_guard 每进程首次读写前也会幂等建这两张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- biz_practice_inbox：同事在对话里说到的业务做法（怎么对待客户 / 合同 / 钱 / 交期 / 审批 / 对外口径）不存成记忆，
--   排在这里等老板处理（定成公司规矩 / 纠正 / 忽略）。summary＝提炼的一句、quote＝原话节选，两段入库前都过注入中和与价格清洗；
--   只老板可见；删账号连带删（owner_key / speaker_uid）；处理过的留 30 天、没人理的 90 天后清掉。
-- memory_rule_conflicts：个人记忆 / 相处习惯和公司规矩冲突的记录（不存记忆原文·只存指纹、那条规矩和涉及的话题）；
--   冲突中的那条不再带给 AI；老板点「不算冲突」→ dismissed。
CREATE TABLE IF NOT EXISTS biz_practice_inbox (
    id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER, owner_key VARCHAR(96) NOT NULL DEFAULT '', speaker_uid BIGINT,
    summary TEXT NOT NULL, quote TEXT NOT NULL DEFAULT '', content_hash VARCHAR(32) NOT NULL,
    source_agent VARCHAR(32) NOT NULL DEFAULT '', via VARCHAR(8) NOT NULL DEFAULT 'rule',
    status VARCHAR(12) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','adopted','corrected','ignored')),
    seen_count INTEGER NOT NULL DEFAULT 1, decided_by_uid BIGINT, decided_at TIMESTAMPTZ, rule_memory_id BIGINT,
    delivered BOOLEAN, notified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_biz_practice_inbox_ent ON biz_practice_inbox (enterprise_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_biz_practice_inbox_owner ON biz_practice_inbox (owner_key);
CREATE UNIQUE INDEX IF NOT EXISTS uq_biz_practice_inbox_pending ON biz_practice_inbox
    (COALESCE(enterprise_id, -1), owner_key, content_hash) WHERE status = 'pending';
CREATE TABLE IF NOT EXISTS memory_rule_conflicts (
    id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER, mem_kind VARCHAR(8) NOT NULL, mem_id BIGINT NOT NULL,
    owner_key VARCHAR(96), mem_hash VARCHAR(32) NOT NULL, rule_hash VARCHAR(32) NOT NULL,
    rule_text TEXT NOT NULL DEFAULT '', rule_src VARCHAR(12) NOT NULL DEFAULT '', topics VARCHAR(120) NOT NULL DEFAULT '',
    via VARCHAR(8) NOT NULL DEFAULT 'rule',
    status VARCHAR(12) NOT NULL DEFAULT 'conflict' CHECK (status IN ('conflict','dismissed')),
    decided_by_uid BIGINT, notified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS uq_memory_rule_conflicts ON memory_rule_conflicts
    (COALESCE(enterprise_id, -1), mem_kind, mem_id);
CREATE INDEX IF NOT EXISTS idx_memory_rule_conflicts_owner ON memory_rule_conflicts (owner_key);
