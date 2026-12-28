-- 0018 （TikTok）：草稿加「各平台专属发布选项」一列。
-- 代码侧 shared/content_store.ensure_table 也会幂等补这一列（迁移不自动跑·旧库没跑迁移也不崩）——三保险同 0017。
-- platform_opts JSONB：目前只有 {"tiktok": {...}}——可见范围（必须由人手动选·没有默认值）、允许评论/合拍/拼接、
-- 商业内容披露（自己的品牌/品牌合作）、AI 生成标注、发到 TikTok 草稿箱。这一列进内容指纹 content_hash：
-- 改了选项 = 老板要重新确认（审批时锁定的指纹对不上，批了也不执行）。没有专属选项的行保持 {}（指纹与第一、二期相同）。
ALTER TABLE content_drafts ADD COLUMN IF NOT EXISTS platform_opts JSONB NOT NULL DEFAULT '{}'::jsonb;
