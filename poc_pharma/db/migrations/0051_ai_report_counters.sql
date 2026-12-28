-- 0051 AI 同事月度表现报告·计数表（客户机与中央都建）
-- 代码侧 shared/ai_report 首次计数前也会幂等建（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 一行 = 某月 × 某企业 × 某位同事 × 某个指标的次数：handoff 转给真人 / corrected 被用户明确纠正。只有次数，没有任何对话原文。
CREATE TABLE IF NOT EXISTS ai_report_counters (
    month          CHAR(7)      NOT NULL,
    enterprise_id  INTEGER      NOT NULL DEFAULT 0,
    agent          VARCHAR(24)  NOT NULL,
    metric         VARCHAR(24)  NOT NULL,
    n              BIGINT       NOT NULL DEFAULT 0,
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (month, enterprise_id, agent, metric)
);
