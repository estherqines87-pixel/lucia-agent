-- 0026 对话中枢上传原件加密留存 7 天（客户机与中央都跑）。
-- 代码侧 shared/upload_vault 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 这里只有登记信息，文件本身加密存在 main 挂的独立卷（upload_vault·不进任何备份）。
-- vault_id=128 位随机十六进制（磁盘路径只用它，原文件名不进路径）；name_enc=原文件名（AES-GCM 加密·钥匙只在本机）；
-- sha256_keyed=带钥匙的内容校验值（HMAC-SHA256·库被拖走也没法拿已知文件比对）；key_fp=存的时候钥匙的指纹（换钥匙后据此认出解不开的旧文件）；
-- deleted_at/delete_reason=删除时间与原因（user/expired/capacity/account_deleted/key_changed/unreadable/missing·删除时文件名与校验值一并清空）。
CREATE TABLE IF NOT EXISTS chat_upload_vault (
    vault_id       TEXT        PRIMARY KEY,
    enterprise_id  INTEGER,
    owner_uid      INTEGER     NOT NULL,
    conv_id        TEXT        NOT NULL DEFAULT '',
    name_enc       TEXT        NOT NULL DEFAULT '',
    mime           TEXT        NOT NULL DEFAULT '',
    size_bytes     BIGINT      NOT NULL DEFAULT 0,
    sha256_keyed   TEXT        NOT NULL DEFAULT '',
    key_fp         TEXT        NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at     TIMESTAMPTZ NOT NULL,
    deleted_at     TIMESTAMPTZ,
    delete_reason  TEXT        NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_chat_upload_vault_owner ON chat_upload_vault (owner_uid, created_at DESC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_chat_upload_vault_ent ON chat_upload_vault (enterprise_id, created_at) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_chat_upload_vault_exp ON chat_upload_vault (expires_at) WHERE deleted_at IS NULL;
