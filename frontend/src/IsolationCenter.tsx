// 「隔离与演练」页（只老板）：把「先在隔离的地方试、看清楚再动真的」这一类功能放在一处——外来文件查毒记录 / 演示与练习企
// 业 / 规则试算 / AI 同事调教试验场 / 以某人的视角看 / 开功能前算成本 /群发·知识库·渠道预演 / 客户退订演练 / 隔离区状态
// / 攻防演练 / 自动化流程试跑。页面规矩同系统页（SysUI·qs-·瓷面白卡）；查看类按钮全部确定性直读接口（绝不交给 AI）；新
// 面板不用原生 prompt / confirm / alert。
import { useEffect, useState, type ReactNode } from "react";
import AttackDrillPanel from "./AttackDrillPanel";
import BroadcastPreviewPanel from "./BroadcastPreviewPanel";
import ChannelTrialPanel from "./ChannelTrialPanel";
import CostEstimatePanel from "./CostEstimatePanel";
import DemoEnterprisePanel from "./DemoEnterprisePanel";
import ExitDrillPanel from "./ExitDrillPanel";
import FileScanPanel from "./FileScanPanel";
import FlowTrialPanel from "./FlowTrialPanel";
import KbImpactPanel from "./KbImpactPanel";
import McpSourcesPanel from "./McpSourcesPanel";
import RuleSimPanel from "./RuleSimPanel";
import TrialBenchPanel from "./TrialBenchPanel";
import ViewAsPanel from "./ViewAsPanel";
import ZonesCard from "./ZonesCard";
import { t, useLang } from "./i18n";
import IsolationSwitches from "./IsolationSwitches";
import { takeIsolationTab } from "./isoNav";   // 别处直达某个页签（如渠道行「渠道试运行」）
import { QsBtn } from "./SysUI";

type Tab = { key: string; label: string; desc: string; render: (p: { demo?: boolean; notify: (m: string) => void }) => ReactNode };

const TABS: Tab[] = [
  { key: "scan", label: "查毒记录", desc: "对话、知识库、简历、各聊天渠道和识别类上传的外来文件，识别之前先查毒，每一份都有记录", render: (p) => <FileScanPanel demo={p.demo} /> },
  { key: "demo", label: "演示企业", desc: "销售演示、新员工练手用的假数据公司，和真实数据完全隔开", render: (p) => <DemoEnterprisePanel demo={p.demo} notify={p.notify} /> },
  { key: "rules", label: "规则试算", desc: "改权限、额度、审批之前，用过去 30 天的单子模拟一遍", render: (p) => <RuleSimPanel demo={p.demo} notify={p.notify} /> },
  { key: "trial", label: "试验场", desc: "改了规则、话术、资料，先试问几句再正式生效", render: (p) => <TrialBenchPanel demo={p.demo} notify={p.notify} /> },
  { key: "viewas", label: "以某人的视角看", desc: "切到某个员工的视角，看他能看什么、能让 AI 做什么", render: (p) => <ViewAsPanel demo={p.demo} /> },
  { key: "cost", label: "开功能前算成本", desc: "打开一个开关之前，估每月多花多少积分", render: (p) => <CostEstimatePanel demo={p.demo} /> },
  { key: "broadcast", label: "群发预演", desc: "群发前看 3 个真实客户各自收到的样子", render: (p) => <BroadcastPreviewPanel demo={p.demo} notify={p.notify} /> },
  { key: "kbimpact", label: "知识库影响预演", desc: "上传新资料前，看它会改变 AI 哪些回答", render: (p) => <KbImpactPanel demo={p.demo} notify={p.notify} /> },
  { key: "channel", label: "渠道试运行", desc: "可以让渠道先只接待测试名单，确认没问题再正式上线", render: (p) => <ChannelTrialPanel demo={p.demo} notify={p.notify} /> },
  { key: "exit", label: "客户退订演练", desc: "数据导出和删除流程先演练一遍", render: (p) => <ExitDrillPanel demo={p.demo} notify={p.notify} /> },
  { key: "zones", label: "隔离区状态", desc: "每个隔离区在不在跑、用了多少资源（系统页也有）", render: (p) => <ZonesCard demo={p.demo} /> },
  { key: "attack", label: "攻防演练", desc: "定期用固定的攻击手法试一遍自己的系统", render: (p) => <AttackDrillPanel demo={p.demo} notify={p.notify} /> },
  { key: "sources", label: "文件来源", desc: "NAS、SharePoint、钉钉网盘：让 AI 同事只读地查公司文件", render: (p) => <McpSourcesPanel demo={p.demo} notify={p.notify} /> },
  { key: "flow", label: "流程试跑", desc: "先用假单子把业务流程跑一遍；也是将来插件沙箱的底子", render: (p) => <FlowTrialPanel demo={p.demo} notify={p.notify} /> },
];

export default function IsolationCenter({ demo, notify, narrow }: { demo?: boolean; notify: (m: string) => void; narrow?: boolean }) {
  useLang();
  const pickTab = (w: string | null) => (w && TABS.some((x) => x.key === w) ? w : null);
  const [tab, setTab] = useState(() => pickTab(takeIsolationTab()) || TABS[0].key);
  useEffect(() => {   // 页面已经开着时别处又点了直达 → 切到那个页签
    const on = () => { const w = pickTab(takeIsolationTab()); if (w) setTab(w); };
    window.addEventListener("qk-iso-tab", on);
    return () => window.removeEventListener("qk-iso-tab", on);
  }, []);
  const cur = TABS.find((x) => x.key === tab) || TABS[0];
  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <section className="qs-hero qs-in" aria-label={t("隔离与演练")}>
        <div className="qs-hero-main" style={{ alignItems: "center" }}>
          <div style={{ minWidth: 0 }}>
            <div className="qs-hero-tt">{t("隔离与演练")}</div>
            <div className="qs-hero-sub">{t("先在隔离的地方试一遍、看清楚会发生什么，再动真的。这里的试算、预演、演练都不改真实数据。")}</div>
          </div>
        </div>
      </section>
      <IsolationSwitches demo={demo} notify={notify} />
      <div role="tablist" aria-label={t("隔离与演练")} style={{ display: "flex", flexWrap: "wrap", gap: 8, margin: "4px 0 14px" }}>
        {TABS.map((x) => (
          <QsBtn key={x.key} sm kind={x.key === cur.key ? "pri" : undefined} onClick={() => setTab(x.key)} title={t(x.desc)}>{t(x.label)}</QsBtn>
        ))}
      </div>
      <div className="qs-note" style={{ marginBottom: 10 }}>{t(cur.desc)}</div>
      <div className="qs-stack">{cur.render({ demo, notify })}</div>
    </div>
  );
}
