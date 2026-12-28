-- 0004 建库向导。
-- 喂资料→AI 自动分类(对外/对内/机密/业务/人设)+抽FAQ+标密级→管理员确认→入库。
-- 提案加密(含文档内容)。确认后入对应 scope；机密/业务/人设不入 KB(只建议)。

CREATE TABLE IF NOT EXISTS kb_intake_jobs (
    id             BIGSERIAL PRIMARY KEY,
    enterprise_id  INTEGER,
    status         TEXT NOT NULL DEFAULT 'draft',  -- draft（待确认）/ done（已入库）
    doc_count      INTEGER NOT NULL DEFAULT 0,
    proposals_enc  TEXT NOT NULL,                  -- 加密的分类提案 JSON（含文档正文）
    ingested_count INTEGER NOT NULL DEFAULT 0,
    created_by     TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    done_at        TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_kbjob_ent ON kb_intake_jobs(enterprise_id, created_at DESC);
