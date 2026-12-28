-- 0001 会话历史库+ 企业留存设置。全部 IF NOT EXISTS，可重复跑。
-- 设计：把「快」(Redis 热缓存 L0) 与「久」(此处 Postgres 永久底账 L1) 拆开。
-- 内容列存的是 field_crypto 加密后的密文（plain:/enc: 前缀），DB dump 泄露也读不出。

-- 一次「会话」= (chat_id, agent) 下、间隔不超过 session-gap 的一段连续对话。
CREATE TABLE IF NOT EXISTS conversations (
    id            BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,                       -- 归属企业（写入时尽力解析；空=未归属/系统）
    chat_id       TEXT NOT NULL,                 -- 飞书会话 id（私聊/群）
    agent         TEXT NOT NULL,                 -- sales/client/cockpit/orchestrator/concierge/secretary
    operator      TEXT,                          -- 发起人飞书 open_id（权限可见/归属/PIPL 定向删除用）
    title         TEXT,                          -- 首条用户话截断，当列表标题
    msg_count     INTEGER NOT NULL DEFAULT 0,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_conv_lookup ON conversations(chat_id, agent, last_at DESC);
CREATE INDEX IF NOT EXISTS idx_conv_ent    ON conversations(enterprise_id, last_at DESC);
CREATE INDEX IF NOT EXISTS idx_conv_op     ON conversations(operator, last_at DESC);

-- 每条消息（user / assistant）。content_enc = 加密后的内容（绝不明文落库，除非未配密钥）。
CREATE TABLE IF NOT EXISTS chat_messages (
    id              BIGSERIAL PRIMARY KEY,
    conversation_id BIGINT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            TEXT NOT NULL,               -- user / assistant
    content_enc     TEXT NOT NULL,               -- field_crypto 密文（plain:/enc: 前缀）
    operator        TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON chat_messages(conversation_id, id);

-- 每家企业的留存策略（私有化部署，企业自定；默认永久不删）。
CREATE TABLE IF NOT EXISTS enterprise_settings (
    enterprise_id        INTEGER PRIMARY KEY,
    convo_retention_days INTEGER NOT NULL DEFAULT 0,      -- 0 = 永久不删（企业自己决定）
    history_visibility   TEXT    NOT NULL DEFAULT 'role', -- role: 老板全看 / 其余看自己
    archive_after_days   INTEGER NOT NULL DEFAULT 90,     -- 多少天前转冷归档（L6 摘要层用，Phase 2）
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
