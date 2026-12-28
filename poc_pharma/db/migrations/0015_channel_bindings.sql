-- 0015 海外 IM 通道绑定列：对内模式下员工在 WhatsApp / Telegram / Messenger / Instagram
-- 发「绑定 <认领码>」，把平台身份写到自己的账号上（与 wecom_userid 同构：一个平台身份只认一个账号）。
-- 代码侧 channels/bindings.ensure_columns 也会 ADD COLUMN IF NOT EXISTS 自愈（旧库没跑迁移也不崩）。
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS whatsapp_id     VARCHAR(120) DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS telegram_id     VARCHAR(120) DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS messenger_psid  VARCHAR(120) DEFAULT '';
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS instagram_igsid VARCHAR(120) DEFAULT '';
