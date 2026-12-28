-- 0029 对话中枢里同事生成的文件随对话保留（客户机与中央都跑）。
-- 代码侧 shared/upload_vault 每进程首次读写前也会幂等补这一列（三保险：schema.sql / 本文件 / 代码自愈同一句）。
-- 生成的文件与上传原件共用 chat_upload_vault 这张登记表与同一个加密目录，只用 origin 区分：
--   upload=上传原件（原有行全是它·留 7 天）/ output=同事生成的表格、图片、文档（默认留 90 天·跟对话一起删）。
-- 「最近 7 天上传的文件」列表与重新读取只认 upload；企业总量上限两种一起算。
ALTER TABLE chat_upload_vault ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'upload';
