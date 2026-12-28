-- 0019 素材自动识别（专业视频全做）：素材识别结果的人工点选 + 「同机型同设置」企业级记忆。
-- 代码侧 shared/media_library.ensure_table 也会幂等建这张表（迁移不自动跑·旧库没跑迁移也不崩）——三保险同 0017。
-- scope='file'   key=「草稿号:素材号」：这一个素材的人工选择（机型/色彩/帧率意图/变形倍率）；
-- scope='preset' key=识别签名（机型+编码+位深+色度+分辨率+帧率+传递特性+SAR 的哈希）：同机型同设置的新素材自动套用。
-- 识别结果本身（probe）写在 content_drafts.media 的素材条目里（不进内容指纹）；这里只存「人说了算」的部分。
CREATE TABLE IF NOT EXISTS media_probe_choices (
    eid             INTEGER NOT NULL,
    scope           TEXT NOT NULL CHECK (scope IN ('file', 'preset')),
    key             TEXT NOT NULL,
    choice          JSONB NOT NULL DEFAULT '{}'::jsonb,
    label           TEXT NOT NULL DEFAULT '',
    set_by          TEXT NOT NULL DEFAULT '',
    set_by_name     TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (eid, scope, key)
);
