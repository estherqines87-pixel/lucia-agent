-- 0002 长期摘要记忆 L6（老板一键「整理记忆」·像 /compact·只归纳不删）。
-- 把 N 天前旧对话归纳成要点，原文一律保留（digested_at 只做标记，绝不删）。

ALTER TABLE conversations ADD COLUMN IF NOT EXISTS digested_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS conversation_digests (
    id            BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    summary_enc   TEXT NOT NULL,                 -- field_crypto 加密的归纳要点
    conv_count    INTEGER NOT NULL DEFAULT 0,    -- 本次归纳了多少次会话
    covered_from  TIMESTAMPTZ,                   -- 覆盖时间段
    covered_to    TIMESTAMPTZ,
    created_by    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_digest_ent ON conversation_digests(enterprise_id, created_at DESC);
