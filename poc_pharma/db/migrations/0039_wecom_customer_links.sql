-- 0039 企业微信聊天侧边栏：外部联系人 ↔ 客户档案的关联（客户机与中央都跑）。
-- 代码侧 wecom/sidebar 每进程首次读写前也会幂等建这张表（三保险：schema.sql / 本文件 / 代码自愈同一份 DDL）。
-- external_userid = 企业微信 JS-SDK getCurExternalContact 给的外部联系人编号（不调「获取客户详情」接口）；
-- 客户是谁由销售在侧边栏里搜本系统客户档案关联一次；linked_by = 关联人账号。
CREATE TABLE IF NOT EXISTS wecom_customer_links (
    external_userid VARCHAR(80) PRIMARY KEY,
    enterprise_id   INTEGER,
    customer_id     VARCHAR(20) NOT NULL,
    linked_by       BIGINT,
    linked_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_wecom_customer_links_cust ON wecom_customer_links (customer_id);
