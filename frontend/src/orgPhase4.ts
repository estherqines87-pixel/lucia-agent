// 组织架构 的前端常量：「批准并在本对话破例」/ 管理员范围能选的额度项与能力组。与后端 shared/quota_items.WIRED、
// shared/capability_policy.GROUPS 同一组（锁 test_org_phase4_1112 逐项核对 key 与中文名）。
export const EXC_QUOTA: Array<[string, string, string]> = [
  ["discount_pct", "让价幅度", "%"], ["deal_amount", "单笔成交金额", "¥"], ["price_change_pct", "改正常价幅度", "%"], ["gift_spend", "客情单笔", "¥"],
];
export const EXC_CAPS: Array<[string, string]> = [
  ["quote", "报价与产品资料"], ["price_edit", "改价与上下架"], ["customers", "客户资料与跟进"], ["outreach", "批量触达与客情"],
  ["biz_data", "经营数据与报表"], ["content", "内容与发布"], ["research", "深度研究"], ["web", "联网查询"],
  ["company_files", "公司文件"], ["projects", "项目与流程"], ["hr", "招聘简历"], ["helpers", "子助手拆活"], ["compute", "写程序算数"],
  ["docs", "单据与表格识别"],
  ["bizview", "业务全景"],
  ["docs", "单据与表格识别"], ["voucher", "凭证起草"],
];
