-- 0046 计算沙箱·指标口径库（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/compute_metrics 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- compute_metrics：毛利、销售额、回款这些指标怎么算（老板 / 经理定·全公司一致·同事写程序算数时自动带上）。
--   metric_key = 英文短键（同一企业同一时刻只有一行在用·archived_at 为空）；name / definition / formula = 名字 / 大白话口径 / 算法；
--   aliases = 别名列表；sensitive = 涉及毛利 / 成本 / 出厂价等（只给老板 / 经理看·自动判定）；version 每改一次 +1；
--   archived_at 非空 = 已停用（不删·留痕）。
CREATE TABLE IF NOT EXISTS compute_metrics (
    metric_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    metric_key VARCHAR(40) NOT NULL,
    name VARCHAR(40) NOT NULL,
    definition TEXT NOT NULL DEFAULT '',
    formula TEXT NOT NULL DEFAULT '',
    aliases JSONB NOT NULL DEFAULT '[]'::jsonb,
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    version INTEGER NOT NULL DEFAULT 1,
    updated_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_compute_metrics_live ON compute_metrics (COALESCE(enterprise_id, 0), metric_key) WHERE archived_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_compute_metrics_ent ON compute_metrics (enterprise_id, archived_at);
