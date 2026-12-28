-- 0006 知识库自测（每企业按自己资料出题自测）：存每次自测的分数。
CREATE TABLE IF NOT EXISTS kb_self_tests (
    id            BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    scope         TEXT NOT NULL DEFAULT '',
    n_questions   INTEGER NOT NULL DEFAULT 0,
    top_k         INTEGER NOT NULL DEFAULT 3,
    recall        REAL NOT NULL DEFAULT 0,
    mrr           REAL NOT NULL DEFAULT 0,
    created_by    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_kbselftest_ent ON kb_self_tests(enterprise_id, created_at DESC);
