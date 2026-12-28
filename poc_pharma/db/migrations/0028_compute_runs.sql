-- 0028 计算沙箱运行记录（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/compute_runs 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 每次运行（含被拒的）一行：status=ok/static_rejected/timeout/error/memory/crashed/unavailable/rate_limited/disabled/...；
-- code_enc / purpose_enc = 程序原文与用途（field_crypto 加密·没配钥匙就是空串=不存）；code_sha256 / code_len 恒在；
-- inputs / outputs = 元数据（原件编号与带钥匙的内容校验值、工具名、文件名、类型、大小、sha256、行列数、置空格数、扣下的文件与原因）；
-- rx_context = 本次运行出现过受管制名；names_available=false = 当时读不到受管制名单（按从严处理）；
-- expires_at = created_at + 30 天（COMPUTE_CODE_DAYS）：到期整行删；删除账户时连带删。程序输出原文从不入库。
CREATE TABLE IF NOT EXISTS compute_runs (
    run_id           TEXT        PRIMARY KEY,
    enterprise_id    INTEGER,
    user_id          BIGINT      NOT NULL,
    agent            TEXT        NOT NULL DEFAULT '',
    conv_hash        TEXT        NOT NULL DEFAULT '',
    status           TEXT        NOT NULL DEFAULT '',
    purpose_enc      TEXT        NOT NULL DEFAULT '',
    code_enc         TEXT        NOT NULL DEFAULT '',
    code_sha256      TEXT        NOT NULL DEFAULT '',
    code_len         INTEGER     NOT NULL DEFAULT 0,
    inputs           JSONB       NOT NULL DEFAULT '[]'::jsonb,
    outputs          JSONB       NOT NULL DEFAULT '{}'::jsonb,
    static_hits      JSONB       NOT NULL DEFAULT '[]'::jsonb,
    rx_context       BOOLEAN     NOT NULL DEFAULT FALSE,
    names_available  BOOLEAN     NOT NULL DEFAULT TRUE,
    rc               INTEGER,
    timed_out        BOOLEAN     NOT NULL DEFAULT FALSE,
    wall_ms          INTEGER     NOT NULL DEFAULT 0,
    cpu_ms           INTEGER     NOT NULL DEFAULT 0,
    maxrss_mb        INTEGER     NOT NULL DEFAULT 0,
    leftover_killed  INTEGER     NOT NULL DEFAULT 0,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at       TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_compute_runs_ent ON compute_runs (enterprise_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_compute_runs_user ON compute_runs (user_id);
CREATE INDEX IF NOT EXISTS idx_compute_runs_exp ON compute_runs (expires_at);
