-- 0003 经验沉淀引擎。
-- 读成交/流失记录 → AI 出转化洞察报告 → 老板确认 → 沉淀进经验库+团队资产。
-- 报告内容加密（含客户语言，敏感）。原始记录不在此存（分析后即弃，只留提炼结果）。

CREATE TABLE IF NOT EXISTS experience_reports (
    id             BIGSERIAL PRIMARY KEY,
    enterprise_id  INTEGER,
    title          TEXT,
    won_count      INTEGER NOT NULL DEFAULT 0,    -- 本次分析的成交记录数
    lost_count     INTEGER NOT NULL DEFAULT 0,    -- 流失记录数
    report_enc     TEXT NOT NULL,                 -- field_crypto 加密的洞察报告(markdown)
    items_enc      TEXT NOT NULL DEFAULT '',      -- 加密的可沉淀条目(JSON：话术/避坑/SOP)
    status         TEXT NOT NULL DEFAULT 'draft', -- draft（待确认）/ confirmed（已沉淀）
    kb_source_name TEXT,                          -- 沉淀进经验库的源名
    created_by     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_exp_ent ON experience_reports(enterprise_id, created_at DESC);
