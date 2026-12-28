-- team_assets 补企业列。
-- 背景： 因本表无 enterprise_id，多租户栈上「团队资产」端点只能整页 fail-closed 空
-- 老板一条资产都看不到。补列后按企业过滤，fail-closed 收窄为"只显示自己家的"。
-- 幂等 + 可空：单租户客户机上 enterprise_id 回填为本企业、查询过滤片段恒空 = 零改动。
ALTER TABLE team_assets ADD COLUMN IF NOT EXISTS enterprise_id INTEGER;
CREATE INDEX IF NOT EXISTS idx_team_assets_ent ON team_assets(enterprise_id);

-- 单租户回填：库里恰好一家企业 → 历史无归属资产归给它（多租户/空库 → 不动，保持 NULL）。
DO $$
DECLARE only_eid INTEGER;
BEGIN
  IF (SELECT COUNT(*) FROM enterprises) = 1 THEN
    SELECT enterprise_id INTO only_eid FROM enterprises LIMIT 1;
    UPDATE team_assets SET enterprise_id = only_eid WHERE enterprise_id IS NULL;
  END IF;
END $$;

-- 唯一键改造：原 UNIQUE(kind,title) 是全局唯一——多租户下 A 企业存"话术/开场白"会覆盖
-- B 企业同名资产（跨租户写覆盖）。改为 (企业, 类型, 标题) 复合唯一；NULL 归 0 参与判重，
-- 单租户（已回填 eid）行为不变。
ALTER TABLE team_assets DROP CONSTRAINT IF EXISTS team_assets_kind_title_key;
CREATE UNIQUE INDEX IF NOT EXISTS uq_team_assets_ent_kind_title
    ON team_assets (COALESCE(enterprise_id, 0), kind, title);
