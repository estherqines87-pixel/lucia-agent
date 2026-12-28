-- 0061 业务全景（统一业务视图：实体对齐 / 断言账本 / 字段级权威来源 / 凭证驱动的业务状态 / 集团多主体）。
-- 客户机与中央都跑·按企业隔离（enterprise_id）。代码侧 shared/bizview_store 每进程首次读写前也会幂等建这些表
-- （三保险：schema.sql / 本文件 / 代码自愈同一份 DDL·ddl_guard 排队逐句执行）。
-- 断言只追加（作废只打标记）；手机 / 邮箱 / 渠道身份只存 HMAC 指纹；受管制品类的金额存的时候就抹掉。
CREATE TABLE IF NOT EXISTS bizview_entities ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, kind VARCHAR(16) NOT NULL, display_name VARCHAR(200) NOT NULL DEFAULT '', norm_name VARCHAR(200) NOT NULL DEFAULT '', core_name VARCHAR(200) NOT NULL DEFAULT '', owner_uid BIGINT, merged_into BIGINT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_bizview_entities_name ON bizview_entities (enterprise_id, kind, core_name);
CREATE INDEX IF NOT EXISTS idx_bizview_entities_owner ON bizview_entities (enterprise_id, owner_uid);
CREATE TABLE IF NOT EXISTS bizview_links ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, entity_id BIGINT NOT NULL, kind VARCHAR(16) NOT NULL, key_type VARCHAR(24) NOT NULL, key_value VARCHAR(200) NOT NULL, source VARCHAR(40) NOT NULL DEFAULT '', linked_by VARCHAR(16) NOT NULL DEFAULT 'auto', confidence REAL NOT NULL DEFAULT 1, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS uq_bizview_links_key ON bizview_links (enterprise_id, kind, key_type, key_value);
CREATE INDEX IF NOT EXISTS idx_bizview_links_entity ON bizview_links (entity_id);
CREATE TABLE IF NOT EXISTS bizview_relations ( enterprise_id INTEGER NOT NULL DEFAULT 0, child_id BIGINT NOT NULL, parent_id BIGINT NOT NULL, rel VARCHAR(24) NOT NULL DEFAULT 'customer', source VARCHAR(40) NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (enterprise_id, child_id, parent_id, rel));
CREATE INDEX IF NOT EXISTS idx_bizview_rel_parent ON bizview_relations (enterprise_id, parent_id);
CREATE TABLE IF NOT EXISTS bizview_assertions ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, entity_id BIGINT NOT NULL, source VARCHAR(40) NOT NULL, source_ref VARCHAR(160) NOT NULL DEFAULT '', field VARCHAR(80) NOT NULL, value_json TEXT NOT NULL DEFAULT 'null', value_fp VARCHAR(64) NOT NULL DEFAULT '', evidence_enc TEXT NOT NULL DEFAULT '', as_of TIMESTAMPTZ, confidence REAL, tainted BOOLEAN NOT NULL DEFAULT FALSE, masked BOOLEAN NOT NULL DEFAULT FALSE, by_uid BIGINT, legal_entity VARCHAR(32) NOT NULL DEFAULT '', currency VARCHAR(8) NOT NULL DEFAULT '', voided_at TIMESTAMPTZ, void_reason VARCHAR(120) NOT NULL DEFAULT '', recorded_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_bizview_assert_entity ON bizview_assertions (enterprise_id, entity_id, field, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_bizview_assert_src ON bizview_assertions (enterprise_id, source, source_ref);
CREATE TABLE IF NOT EXISTS bizview_pending ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, kind VARCHAR(16) NOT NULL, entity_a BIGINT NOT NULL, entity_b BIGINT NOT NULL, score REAL NOT NULL DEFAULT 0, reasons TEXT NOT NULL DEFAULT '', status VARCHAR(12) NOT NULL DEFAULT 'pending', created_at TIMESTAMPTZ NOT NULL DEFAULT now(), decided_at TIMESTAMPTZ, decided_by BIGINT);
CREATE UNIQUE INDEX IF NOT EXISTS uq_bizview_pending_pair ON bizview_pending (enterprise_id, entity_a, entity_b);
CREATE INDEX IF NOT EXISTS idx_bizview_pending_status ON bizview_pending (enterprise_id, status, created_at DESC);
CREATE TABLE IF NOT EXISTS bizview_rules ( id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, rule_json TEXT NOT NULL, status VARCHAR(12) NOT NULL DEFAULT 'active', created_by BIGINT, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS idx_bizview_rules_ent ON bizview_rules (enterprise_id, status);
CREATE TABLE IF NOT EXISTS bizview_settings ( enterprise_id INTEGER PRIMARY KEY, settings_json TEXT NOT NULL DEFAULT '{}', updated_by BIGINT, updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS bizview_sync_state ( enterprise_id INTEGER NOT NULL DEFAULT 0, source_ref VARCHAR(160) NOT NULL, digest VARCHAR(64) NOT NULL DEFAULT '', updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (enterprise_id, source_ref));
