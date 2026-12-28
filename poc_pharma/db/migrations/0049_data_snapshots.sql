-- 0049 定期数据快照（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/data_snapshots 每进程首次读写前也会幂等建这张表与触发器（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- data_snapshots：每天一份（period=daily）、每月 1 号另存一份月末快照（period=monthly·snap_date=上个月最后一天）；
--   dataset = inventory / customers / orders / prices（与计算输入同一份只读查询·受管制品类价格在数据层就是空的）；
--   content_enc = 内容 gzip 后 field_crypto 加密（没钥匙不存）；content_sha256 = 内容指纹；prev_sha256 = 同一条链上一份的指纹；
--   expires_at = 到期时间（日快照默认 62 天、月末快照默认 1100 天）。
-- 不能改：触发器拒绝 UPDATE、拒绝没到期的 DELETE、拒绝 TRUNCATE（到期清理只删已过期的行）。
-- 残差：数据库超级用户能关掉触发器——这一层防误操作与普通账号。
CREATE TABLE IF NOT EXISTS data_snapshots (
    snap_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    dataset VARCHAR(20) NOT NULL,
    period VARCHAR(10) NOT NULL,
    snap_date DATE NOT NULL,
    rows INTEGER NOT NULL DEFAULT 0,
    content_enc TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    prev_sha256 TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_data_snapshots ON data_snapshots (COALESCE(enterprise_id, 0), dataset, period, snap_date);
CREATE INDEX IF NOT EXISTS idx_data_snapshots_exp ON data_snapshots (expires_at);
CREATE OR REPLACE FUNCTION data_snapshots_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'data_snapshots rows cannot be changed';
    END IF;
    IF TG_OP = 'DELETE' AND OLD.expires_at > now() THEN
        RAISE EXCEPTION 'data_snapshots rows cannot be deleted before they expire';
    END IF;
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'data_snapshots cannot be truncated';
    END IF;
    RETURN OLD;
END
$$;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'data_snapshots_guard') THEN
        CREATE TRIGGER data_snapshots_guard BEFORE UPDATE OR DELETE ON data_snapshots
            FOR EACH ROW EXECUTE FUNCTION data_snapshots_guard();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'data_snapshots_no_truncate') THEN
        CREATE TRIGGER data_snapshots_no_truncate BEFORE TRUNCATE ON data_snapshots
            FOR EACH STATEMENT EXECUTE FUNCTION data_snapshots_guard();
    END IF;
END
$$;
