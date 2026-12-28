-- 0014 全系统时间戳：企业叠加敏感词名单带「上次复核时间」。
-- 只加一列、不动判定：谁加的/什么时候加的原来就有，缺的是「多久没人回头看过这条还准不准」。
-- 代码侧 rx_categories.mark_reviewed 也会 ADD COLUMN IF NOT EXISTS 自愈（旧库没跑迁移也不崩）。
ALTER TABLE sensitive_terms ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ;
