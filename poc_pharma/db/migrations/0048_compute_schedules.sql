-- 0048 计算沙箱·定时重算（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/compute_schedules 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- compute_schedules：老板 / 经理确认后锁定的程序（program = algo:编号 / tpl:编号·code_sha256 = 当时确认的程序指纹·变了就停）
--   按 cadence（daily / weekly / monthly）+ weekday（0=周一）/ monthday / hour 跑；inputs = 系统数据集（live:… / snapshot:latest:…）；
--   每次跑按 owner_uid 的身份重新判权限；status = active / paused（paused_reason 写原因）/ stopped（删除·留痕）；
--   last_files = 结果文件在加密生成文件库里的引用（只本人取）；fail_count 连续失败次数（到 3 次自动暂停）。删除账户连带删。
CREATE TABLE IF NOT EXISTS compute_schedules (
    sched_id TEXT PRIMARY KEY,
    enterprise_id INTEGER,
    owner_uid BIGINT NOT NULL,
    name VARCHAR(40) NOT NULL,
    program VARCHAR(60) NOT NULL,
    code_sha256 TEXT NOT NULL,
    params JSONB NOT NULL DEFAULT '{}'::jsonb,
    inputs JSONB NOT NULL DEFAULT '[]'::jsonb,
    cadence VARCHAR(10) NOT NULL,
    weekday SMALLINT,
    monthday SMALLINT,
    hour SMALLINT NOT NULL DEFAULT 7,
    lang VARCHAR(4) NOT NULL DEFAULT 'zh',
    status VARCHAR(10) NOT NULL DEFAULT 'active',
    paused_reason TEXT NOT NULL DEFAULT '',
    next_run_at TIMESTAMPTZ NOT NULL,
    last_run_at TIMESTAMPTZ,
    last_run_id TEXT NOT NULL DEFAULT '',
    last_status VARCHAR(24) NOT NULL DEFAULT '',
    last_summary TEXT NOT NULL DEFAULT '',
    last_files JSONB NOT NULL DEFAULT '[]'::jsonb,
    fail_count INTEGER NOT NULL DEFAULT 0,
    confirmed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_compute_sched_due ON compute_schedules (status, next_run_at);
CREATE INDEX IF NOT EXISTS idx_compute_sched_ent ON compute_schedules (enterprise_id);
CREATE INDEX IF NOT EXISTS idx_compute_sched_owner ON compute_schedules (owner_uid);
