-- 0009_resume_screener.sql — HR 智能简历筛选器（批次 + 候选人）
-- 隐私设计：候选人 PII（姓名/联系方式/简历正文/原始文件）一律 field_crypto 加密存，
-- DB dump 泄露也解不开；评分结果（非 PII）明文存便于排序/聚合。原始文件 30 天自动清理。
-- 多租户：enterprise_id 隔离（单实例可空）。价格红线正交：与敏感品类价格红线无关，不碰价格表。

CREATE TABLE IF NOT EXISTS resume_batches (
    id            BIGSERIAL PRIMARY KEY,
    enterprise_id BIGINT,                          -- 多租户隔离（单实例部署可空）
    job_key       TEXT NOT NULL,                   -- 岗位模板键，或 'custom'
    job_title     TEXT NOT NULL,                   -- 岗位名（展示）
    jd            TEXT,                            -- 自定义岗位描述（可空，用模板时为空）
    operator      TEXT,                            -- 发起人（谁筛的）
    candidate_n   INT NOT NULL DEFAULT 0,          -- 本批候选人数
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS resume_candidates (
    id              BIGSERIAL PRIMARY KEY,
    batch_id        BIGINT NOT NULL REFERENCES resume_batches(id) ON DELETE CASCADE,
    file_name       TEXT,
    -- ── PII 加密存（field_crypto；HR 授权可见、DB dump 解不开）──
    name_enc        TEXT,                          -- 候选人姓名（加密）
    contact_enc     TEXT,                          -- 联系方式 电话/邮箱（加密）
    resume_text_enc TEXT,                          -- 简历正文（加密，含 PII）
    raw_file_enc    TEXT,                          -- 原始文件 base64（加密，30 天后清空）
    -- ── 评分结果（非 PII，明文便于排序/聚合）──
    score           INT,                           -- 综合分 0-100
    match_level     TEXT,                          -- 高/中/低
    recommendation  TEXT,                          -- 强烈推荐/推荐/待定/不匹配
    result_json     JSONB,                         -- 完整评分（维度分/亮点/风险/理由）
    status          TEXT NOT NULL DEFAULT 'done',  -- parsing/scoring/done/error
    error_note      TEXT,                          -- 解析/打分失败原因（status=error 时）
    expires_at      TIMESTAMPTZ,                   -- 原始文件清理时点（30 天）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_resume_cand_batch   ON resume_candidates(batch_id);
CREATE INDEX IF NOT EXISTS idx_resume_cand_score   ON resume_candidates(batch_id, score DESC);
CREATE INDEX IF NOT EXISTS idx_resume_cand_expires ON resume_candidates(expires_at)
    WHERE raw_file_enc IS NOT NULL;
