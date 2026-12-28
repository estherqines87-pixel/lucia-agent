-- 0034 知识库「段落背景」（客户机与中央都跑）：云端 AI 给非机密资料每段写的一句背景 + 处理状态。
-- 代码侧 shared/kb_contextual 每进程首次用前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- 一行 = 一份资料（chat_id=资料库 scope × source_name）：
--   source_id=这行状态对应的 kb_sources.source_id（资料重传会换号 → 重新判）；content_hash=写背景时那一版内容的指纹
--   （资料名 + 各段原文·同内容重传直接复用 notes·不再花积分）；notes=JSON 数组，第 i 项=第 i 段的背景
--   （null=还没写·空串=写过但没拿到可用的一句；入库前已过注入中和 + 价格清洗 + 去换行 + 截长）；
--   state=applied 已用上 / waiting 等下次再看（next_try_at）/ skipped 这一版不写（排版还原不出、云端拒写）；
--   applied=这份资料的向量现在带不带背景（关开关 / 转机密时后台改回原样）；embed_model=用的哪个本机向量模型。
-- 机密资料 / AI 沉淀件（research·experience）/ 自动客户画像（icp）永远不会有背景；资料删除时这一行一并删。
CREATE TABLE IF NOT EXISTS kb_contextual (
    chat_id      VARCHAR(80)  NOT NULL,
    source_name  VARCHAR(300) NOT NULL,
    source_id    INTEGER,
    content_hash VARCHAR(64)  NOT NULL DEFAULT '',
    notes        TEXT         NOT NULL DEFAULT '',
    state        VARCHAR(16)  NOT NULL DEFAULT 'waiting',
    applied      BOOLEAN      NOT NULL DEFAULT FALSE,
    embed_model  VARCHAR(120) NOT NULL DEFAULT '',
    gen_version  VARCHAR(16)  NOT NULL DEFAULT '',
    tries        INTEGER      NOT NULL DEFAULT 0,
    next_try_at  TIMESTAMPTZ,
    reason       VARCHAR(40)  NOT NULL DEFAULT '',
    updated_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (chat_id, source_name)
);
CREATE INDEX IF NOT EXISTS idx_kb_contextual_applied ON kb_contextual(applied) WHERE applied;
