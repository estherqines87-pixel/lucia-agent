-- 0017 ：内容草稿库。
-- 代码侧 shared/content_store.ensure_table 也会幂等建表（迁移不自动跑·旧库没跑迁移也不崩）——三保险同 0016。
-- 一行 = 一条要对外发布的内容（图文帖 post / 短视频 video）。eid 必填：单租户客户机也写自己那家企业，
-- 所有读写一律按 eid 过滤（新表没有历史 NULL 行，不需要 tenant_and 的单租户放宽）。
-- status 状态机（代码 content_store._TRANSITIONS 强制）：
--   draft → checking → blocked | ready → pending(已提交审批) → approved | rejected
--   → published | partially_published | failed；改了内容 = 回到 draft（审批作废要重提）。
-- media / video / guard / results 为 JSONB：素材清单、成片规格与产物、最近一次安全闸报告、各平台发布结果。
-- 媒体文件本身不进库：放持久卷 content/{eid}/{draft_id}/（绝不放 72 小时自动清的生成目录）。
CREATE TABLE IF NOT EXISTS content_drafts (
    id              BIGSERIAL PRIMARY KEY,
    eid             INTEGER NOT NULL,
    created_by      TEXT NOT NULL DEFAULT '',
    created_by_name TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'post' CHECK (kind IN ('post', 'video')),
    title           TEXT NOT NULL DEFAULT '',
    body            TEXT NOT NULL DEFAULT '',
    hashtags        TEXT[] NOT NULL DEFAULT '{}',
    lang            TEXT NOT NULL DEFAULT 'zh',
    channels        TEXT[] NOT NULL DEFAULT '{}',
    media           JSONB NOT NULL DEFAULT '[]'::jsonb,
    video           JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'draft',
    guard           JSONB,
    approval_id     BIGINT,
    content_hash    TEXT,
    scheduled_at    TIMESTAMPTZ,
    results         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_content_drafts_eid_status ON content_drafts(eid, status);
CREATE INDEX IF NOT EXISTS idx_content_drafts_eid_updated ON content_drafts(eid, updated_at DESC);
