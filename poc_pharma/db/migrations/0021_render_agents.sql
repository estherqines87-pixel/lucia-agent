-- 0021 本机出片。
-- 代码侧 shared/local_render._PgBackend 也会幂等建这张表（迁移不自动跑·旧库没跑迁移也不崩）——三保险同 0017 / 0019 / 0020。
-- render_agents：员工电脑上的应用端登记（一台电脑一行）。info=电脑名 / 平台 / 应用版本 / 引擎能力 / 登记人的归属键与角色；
-- state=插着电没有 / 最近有人在用的时间 / 用户暂停了本机出片；key_hash=电脑密钥的 sha256（密钥本身只在登记时返回一次）；
-- seen_at=最近一次心跳（epoch 秒·在线判定）。派单状态本身写在 content_drafts.video.render（where / agent / job / 租约）。
CREATE TABLE IF NOT EXISTS render_agents (
    agent_id        TEXT PRIMARY KEY,
    eid             INTEGER NOT NULL,
    user_id         INTEGER NOT NULL,
    info            JSONB NOT NULL DEFAULT '{}'::jsonb,
    state           JSONB NOT NULL DEFAULT '{}'::jsonb,
    key_hash        TEXT NOT NULL,
    seen_at         DOUBLE PRECISION NOT NULL DEFAULT 0,
    revoked         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_render_agents_eid_seen ON render_agents(eid, seen_at DESC);
