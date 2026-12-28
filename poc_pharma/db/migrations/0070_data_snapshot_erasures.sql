-- 0070 数据快照可以删（客户机与中央都跑·按企业隔离）。
-- 代码侧 shared/data_snapshots 每进程首次读写前也会幂等执行这一份（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- data_snapshot_erasures：每删一份快照先记一行（谁 / 何时 / 为什么 / 这一份在链上的环 link_sha256 与它的上一环 prev_sha256）；
--   reason = boss（老板删某一天 / 某一段）/ privacy（客户提出删除个人信息·含这位客户的快照整份删）；不存任何内容与客户名称。
-- 触发器函数第二版：UPDATE、TRUNCATE 照旧拒；没到期的 DELETE 只放行「有删除记录」的行（没有记录照旧拒）；到期的行照旧能删。
--   0049 的建表与触发器不动（已发布不可改），这里用同名函数覆盖。
CREATE TABLE IF NOT EXISTS data_snapshot_erasures (
    erase_id BIGSERIAL PRIMARY KEY,
    enterprise_id INTEGER,
    snap_id BIGINT NOT NULL,
    dataset VARCHAR(20) NOT NULL,
    period VARCHAR(10) NOT NULL,
    snap_date DATE NOT NULL,
    link_sha256 TEXT NOT NULL,
    prev_sha256 TEXT NOT NULL DEFAULT '',
    reason VARCHAR(20) NOT NULL DEFAULT 'boss',
    by_uid BIGINT,
    batch_id TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_data_snapshot_erasures_snap ON data_snapshot_erasures (snap_id);
CREATE INDEX IF NOT EXISTS idx_data_snapshot_erasures_ent ON data_snapshot_erasures (enterprise_id, dataset, period, snap_date);
CREATE OR REPLACE FUNCTION data_snapshots_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'data_snapshots rows cannot be changed';
    END IF;
    IF TG_OP = 'DELETE' AND OLD.expires_at > now() THEN
        IF NOT EXISTS (SELECT 1 FROM data_snapshot_erasures e WHERE e.snap_id = OLD.snap_id) THEN
            RAISE EXCEPTION 'data_snapshots rows cannot be deleted before they expire without an erasure record';
        END IF;
    END IF;
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'data_snapshots cannot be truncated';
    END IF;
    RETURN OLD;
END
$$;
