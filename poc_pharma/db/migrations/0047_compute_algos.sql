-- 0047 计算沙箱·算法库（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/compute_algos 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- compute_algos：算对了的程序起名存下来（从一次成功的运行 from_run_id 存）·同名再存 version +1（旧版本留着·定时重算钉具体版本）；
--   scope = self（只自己）/ company（共享全公司·只有老板 / 经理能共享）；sensitive = 涉及毛利 / 成本 / 出厂价（只给老板 / 经理）；
--   code_enc / purpose_enc = 程序原文与用途（field_crypto 加密·没钥匙存不了）；inputs_hint = 当时用的输入种类；
--   tool_versions = 当时计算环境里的工具版本；archived_at 非空 = 已停用（不删·留痕）；删除账户连带删。
CREATE TABLE IF NOT EXISTS compute_algos (
    algo_id TEXT PRIMARY KEY,
    enterprise_id INTEGER,
    owner_uid BIGINT NOT NULL,
    name VARCHAR(40) NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    scope VARCHAR(10) NOT NULL DEFAULT 'self',
    sensitive BOOLEAN NOT NULL DEFAULT FALSE,
    code_enc TEXT NOT NULL,
    code_sha256 TEXT NOT NULL,
    code_len INTEGER NOT NULL DEFAULT 0,
    purpose_enc TEXT NOT NULL DEFAULT '',
    inputs_hint JSONB NOT NULL DEFAULT '[]'::jsonb,
    tool_versions JSONB NOT NULL DEFAULT '{}'::jsonb,
    source TEXT NOT NULL DEFAULT '',
    from_run_id TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_compute_algos_ver ON compute_algos (COALESCE(enterprise_id, 0), owner_uid, name, version);
CREATE INDEX IF NOT EXISTS idx_compute_algos_ent ON compute_algos (enterprise_id, archived_at);
CREATE INDEX IF NOT EXISTS idx_compute_algos_owner ON compute_algos (owner_uid);
