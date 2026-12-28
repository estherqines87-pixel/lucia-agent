-- 0031 同事性格养成：AI 同事和这家公司、这个人处久了养成的相处习惯（客户机与中央都跑）。
-- 代码侧 shared/colleague_habits 每进程首次读写前也会幂等建这两张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- （0030 被并行分支占用；合并撞号时顺延，内容全是 IF NOT EXISTS，重复执行无害。）
-- colleague_habits 一行一条习惯：
--   agent=同事 key（orchestrator/sales/client/cockpit/concierge_in/secretary）或 '*'（全体）；Ann 对外面 / Argus 永不出现；
--   owner_key=NULL 公司级 / 'u:<账号>' 'o:<飞书 open_id>' 'w:<企业微信 id>' 个人级（与 auto_memories.owner_key 同一套键）；
--   category=八类白名单之一（tone/length/format/address/emoji/opening/proactive/timing）；habit_key=固定编号（custom:<哈希>=老板手动加）；
--   text=代码按模板生成的习惯文字（只有称呼里的名字 / 时间习惯里的时间取自原话·入库前过注入防护与价格清洗）；
--   status=candidate 候选（不注入）/ trial 试用（注入·14 天没被推翻转正）/ active 已养成 / archived 归档（被推翻/替换/淘汰/删除/重置）；
--   source=explicit 明确的话 / implicit 长期反应 / boss 老板手动加；explicit_count 明说次数；streak 同方向连续反应次数；
--   evidence=最近 5 条依据 JSON [{at, via, cue≤16 字}]——只存短线索和时间，不存整段原话；
--   locked=老板锁定（不再被替换 / 淘汰 / 淡出）；last_seen=最近一次被印证（120 天没印证就不再注入·不删）。
-- 同一桶（企业 × 同事 × 个人/公司）同一编号只能有一条没归档的（唯一索引）。删除账户时这个人的行硬删。
CREATE TABLE IF NOT EXISTS colleague_habits (
    id              BIGSERIAL   PRIMARY KEY,
    enterprise_id   INTEGER,
    agent           VARCHAR(32) NOT NULL,
    owner_key       VARCHAR(96),
    category        VARCHAR(16) NOT NULL,
    habit_key       VARCHAR(64) NOT NULL,
    text            TEXT        NOT NULL,
    status          VARCHAR(12) NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate','trial','active','archived')),
    source          VARCHAR(12) NOT NULL DEFAULT 'explicit' CHECK (source IN ('explicit','implicit','boss')),
    explicit_count  INTEGER     NOT NULL DEFAULT 0,
    streak          INTEGER     NOT NULL DEFAULT 0,
    evidence_count  INTEGER     NOT NULL DEFAULT 0,
    evidence        TEXT        NOT NULL DEFAULT '[]',
    locked          BOOLEAN     NOT NULL DEFAULT FALSE,
    created_by      VARCHAR(80) NOT NULL DEFAULT '',
    first_seen      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen       TIMESTAMPTZ NOT NULL DEFAULT now(),
    trial_since     TIMESTAMPTZ,
    archived_at     TIMESTAMPTZ,
    archive_reason  VARCHAR(16) NOT NULL DEFAULT '',
    replaced_by     BIGINT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_colleague_habits_bucket ON colleague_habits (enterprise_id, agent, owner_key, status);
CREATE INDEX IF NOT EXISTS idx_colleague_habits_owner ON colleague_habits (owner_key) WHERE owner_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_colleague_habits_live ON colleague_habits
    (COALESCE(enterprise_id, -1), agent, COALESCE(owner_key, ''), habit_key) WHERE status <> 'archived';
-- 第一次用时那句告知（「同事会慢慢记住你的说话习惯，可以在个人资料里查看和删除」）提示过没有——记在本人账号上，提示过不再弹。
CREATE TABLE IF NOT EXISTS colleague_habits_notice (
    user_id         INTEGER     PRIMARY KEY,
    enterprise_id   INTEGER,
    seen_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
