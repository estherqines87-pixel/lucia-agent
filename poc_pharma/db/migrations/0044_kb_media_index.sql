-- 0044 知识库音视频的时间索引（长视频按段找内容 + 画面文字按时间搜·客户机与中央都跑·按知识库 scope 隔离）。
-- 代码侧 shared/media_time_index 首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- speech / screen = [{s: 起秒, e: 止秒, t: 文字}]（已过注入中和与价格清洗）；body = 两者拼起来（检索用）。资料删除时连带删。
CREATE TABLE IF NOT EXISTS kb_media_index (
    scope        TEXT        NOT NULL,
    source_name  TEXT        NOT NULL,
    kind         TEXT        NOT NULL DEFAULT '',
    duration_s   REAL        NOT NULL DEFAULT 0,
    speech       JSONB       NOT NULL DEFAULT '[]'::jsonb,
    screen       JSONB       NOT NULL DEFAULT '[]'::jsonb,
    body         TEXT        NOT NULL DEFAULT '',
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (scope, source_name)
);
CREATE INDEX IF NOT EXISTS idx_kb_media_index_scope ON kb_media_index (scope);
