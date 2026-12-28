-- 0036 业务小单据统一表：专项小助手 / 面谈纪要 / 询盘 / 自动触发规则 / 小应用与记录 / 会议问题 / 潜在客户 / 客服预约。
-- 代码侧 shared/biz_store 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 并行分支合并撞号时顺延；内容全是 IF NOT EXISTS，重复执行无害。
-- kind=单据类型；status=状态（各类型自己定）；owner_uid=负责人 / 发起人账号；ref=关联键；due_at=到期 / 提醒时间；data=其余字段（JSON 文本）。
CREATE TABLE IF NOT EXISTS biz_docs (
    id             BIGSERIAL    PRIMARY KEY,
    enterprise_id  INTEGER,
    kind           VARCHAR(24)  NOT NULL,
    status         VARCHAR(16)  NOT NULL DEFAULT '',
    owner_uid      BIGINT,
    ref            VARCHAR(80)  NOT NULL DEFAULT '',
    data           TEXT         NOT NULL DEFAULT '{}',
    due_at         TIMESTAMPTZ,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_biz_docs_kind  ON biz_docs (enterprise_id, kind, status);
CREATE INDEX IF NOT EXISTS idx_biz_docs_owner ON biz_docs (enterprise_id, kind, owner_uid);
CREATE INDEX IF NOT EXISTS idx_biz_docs_ref   ON biz_docs (enterprise_id, kind, ref);
CREATE INDEX IF NOT EXISTS idx_biz_docs_due   ON biz_docs (kind, due_at) WHERE due_at IS NOT NULL;
