-- 0060 演练记录（客户退订演练 / 常设攻防演练 / 自动化流程试跑共用·客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/drill_runs 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- kind = exit / attack / flow；status = passed / failed / partial / error；summary = 结构化结果（不含客户原文与价格）。
-- 保存 DRILL_RUNS_DAYS（默认 365）天。
CREATE TABLE IF NOT EXISTS drill_runs (
    id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    kind VARCHAR(16) NOT NULL DEFAULT '',
    status VARCHAR(16) NOT NULL DEFAULT '',
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_by VARCHAR(80) NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS drill_runs_ent_idx ON drill_runs (enterprise_id, kind, created_at DESC);
