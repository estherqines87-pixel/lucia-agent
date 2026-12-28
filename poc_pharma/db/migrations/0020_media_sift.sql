-- 0020 素材整理 P1 + P2（专业视频·镜头切分 / 废片 / 重复 / 画面标签 / 讲话转写）。
-- 代码侧 shared/media_organize.ensure_table 也会幂等建这两张表（迁移不自动跑·旧库没跑迁移也不崩）——三保险同 0017 / 0019。
-- 整理结果本身（镜头分段、废片结论、指纹、画面标签与描述、讲话摘要）写在 content_drafts.media 素材条目的 sift 里
-- （带条件写回·不进内容指纹·不动状态与更新时间）；这里只放两样不适合塞进草稿的：
-- media_transcripts：讲话转写全文（按段·带时间点·给「按讲话内容搜索」用·按文件指纹对得上才用）；
-- media_sift_marks：人的判断（kind=waste 不是废片 / kind=dup 保留这个·不是重复）——key=「草稿号:素材号」或「草稿号:素材号#段号」，
--                   按文件指纹生效（文件换了自动失效），重新分析不会把人的判断冲掉。
CREATE TABLE IF NOT EXISTS media_transcripts (
    eid             INTEGER NOT NULL,
    draft_id        BIGINT NOT NULL,
    media_id        TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    lang            TEXT NOT NULL DEFAULT '',
    segs            JSONB NOT NULL DEFAULT '[]'::jsonb,
    body            TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (eid, draft_id, media_id)
);
CREATE TABLE IF NOT EXISTS media_sift_marks (
    eid             INTEGER NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('waste', 'dup')),
    key             TEXT NOT NULL,
    sha256          TEXT NOT NULL DEFAULT '',
    value           TEXT NOT NULL DEFAULT '',
    set_by          TEXT NOT NULL DEFAULT '',
    set_by_name     TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (eid, kind, key)
);
