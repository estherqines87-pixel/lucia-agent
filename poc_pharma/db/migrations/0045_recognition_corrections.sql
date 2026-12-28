-- 0045 识别纠正（改过就越用越准·客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/recognition_corrections 首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 一条 = 某类识别（认字 / 转写 / 画面标签 / 认商品 / 图纸 / 画面文字）里「认错的写法 → 正确写法」；confirmers = 改过的账号号；
-- by_manager = 老板或经理改过（改过即生效）；其他人改的要两个不同的人都改过才生效。
CREATE TABLE IF NOT EXISTS recognition_corrections (
    enterprise_id  INTEGER     NOT NULL,
    kind           TEXT        NOT NULL,
    key_hash       TEXT        NOT NULL,
    original       TEXT        NOT NULL,
    corrected      TEXT        NOT NULL,
    confirmers     JSONB       NOT NULL DEFAULT '[]'::jsonb,
    by_manager     BOOLEAN     NOT NULL DEFAULT FALSE,
    hits           INTEGER     NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, kind, key_hash)
);
CREATE INDEX IF NOT EXISTS idx_recog_corr_ent ON recognition_corrections (enterprise_id, kind);
