// 「渠道与数据」页（只 2.0 外壳·老板 + 经理）：邮件 / 短信 / 电商订单 / 收款对账 / 电商客服 等页签。每个页签一个独立文
// 件（邮件 = EmailInbox.tsx），这里只管页签切换；后续页签随各项加进 TABS。
import { useState } from "react";
import EcomKefu from "./EcomKefu";
import EcomOrders from "./EcomOrders";
import EmailInbox from "./EmailInbox";
import ErpImport from "./ErpImport";
import { t, useLang } from "./i18n";
import OmniIdentityPanel from "./OmniIdentityPanel";
import ReconPanel from "./ReconPanel";
import SegSlide from "./SegSlide";
import SmsPanel from "./SmsPanel";

type Tab = "email" | "sms" | "ecom" | "recon" | "kefu" | "identity" | "erp";
// 「客户身份」= 跨渠道认出同一位客户（待确认的在这里点认）C4「数据导入」：进销存 / 财务软件导出文件 + 官方接口（只读）
const TABS: Array<[Tab, string]> = [["email", "邮件"], ["sms", "短信"], ["ecom", "电商订单"], ["recon", "收款对账"], ["kefu", "电商客服"],
  ["identity", "客户身份"], ["erp", "数据导入"]];

export default function DataHub({ demo, isBoss, notify }: { demo?: boolean; isBoss?: boolean; notify: (m: string) => void; narrow?: boolean }) {
  useLang();
  const [tab, setTab] = useState<Tab>("email");
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
      {TABS.length > 1 && <SegSlide value={tab} onChange={setTab} options={TABS.map(([k, l]) => [k, t(l)])} />}
      {tab === "email" && <EmailInbox demo={demo} isBoss={isBoss} notify={notify} />}
      {tab === "sms" && <SmsPanel demo={demo} isBoss={isBoss} notify={notify} />}
      {tab === "ecom" && <EcomOrders demo={demo} isBoss={isBoss} notify={notify} />}
      {tab === "recon" && <ReconPanel demo={demo} isBoss={isBoss} notify={notify} />}
      {tab === "kefu" && <EcomKefu demo={demo} isBoss={isBoss} notify={notify} />}
      {tab === "identity" && <OmniIdentityPanel demo={demo} isBoss={isBoss} notify={notify} />}
      {tab === "erp" && <ErpImport demo={demo} isBoss={isBoss} notify={notify} />}
    </div>
  );
}
