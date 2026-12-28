-- 0027 对话中枢·对话连续性：一个对话一份完整记录（客户机与中央都跑）。
-- 代码侧 shared/hub_transcript 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 只记网页 / 桌面对话中枢的会话（dash:{企业}:{账号}:{会话}）；飞书 / 企业微信 / 海外渠道 / 对外客服不进这张表。
-- kind=turn 每轮一行：user_enc=用户原话 + 本轮文件读出的文字 + 诚实提示，reply_enc=用户实际看到的最终回复，
--   speakers=应答同事（逗号分隔），files_enc=本轮带的文件 [{vault_id|null, name, kind, ok}]（内容与文件名 field_crypto 加密）；
-- kind=summary 前情摘要：user_enc=摘要正文，covers_upto=覆盖到哪一行 id（含）。chars=明文字数（压缩判断不用解密）。
-- created_at=本轮开始时刻（上线前的老对话从 conversation_store 补齐时按它切，不重复）。
CREATE TABLE IF NOT EXISTS hub_transcript (
    id             BIGSERIAL   PRIMARY KEY,
    enterprise_id  INTEGER     NOT NULL,
    user_id        BIGINT      NOT NULL,
    conv_id        TEXT        NOT NULL,
    kind           TEXT        NOT NULL DEFAULT 'turn' CHECK (kind IN ('turn', 'summary')),
    user_enc       TEXT        NOT NULL DEFAULT '',
    reply_enc      TEXT        NOT NULL DEFAULT '',
    speakers       TEXT        NOT NULL DEFAULT '',
    files_enc      TEXT        NOT NULL DEFAULT '',
    covers_upto    BIGINT,
    chars          INTEGER     NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_hub_transcript_conv ON hub_transcript (enterprise_id, user_id, conv_id, id);
CREATE INDEX IF NOT EXISTS idx_hub_transcript_ent_time ON hub_transcript (enterprise_id, created_at);
CREATE INDEX IF NOT EXISTS idx_hub_transcript_user ON hub_transcript (user_id);
-- 删掉的会话号永久记在服务器上（前端删会话的墓碑满 180 天 / 超 500 条会被前端清掉——光靠它，删掉的对话日后会又被读到 / 搜出来）。
-- deleted_at=删除时刻（同一会话号被重新用上时，之后的新记录照常；之前的一律不读）；删除账户时这个人的行一并删。
CREATE TABLE IF NOT EXISTS hub_conv_deleted (
    enterprise_id  INTEGER     NOT NULL,
    user_id        BIGINT      NOT NULL,
    conv_id        TEXT        NOT NULL,
    deleted_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, conv_id)
);
