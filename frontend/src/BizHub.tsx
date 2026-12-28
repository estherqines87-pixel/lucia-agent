// 「助手与自动化」页（只做 2.0 外壳）：一页多块，每块一个功能。每块右上角是这项功能的总开关（只老板看得到·与「员工与权
// 限」的功能开关同一份数据 /api/dashboard/flags）。读接口失败三态：404＝需要升级服务端 / 其它＝LoadFail（后端说明 + 重
// 试）/ 读到才显示——读不到绝不显示成「没有数据」。
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { api, useMyRole } from "./api";
import { t, td, useLang } from "./i18n";
import { QsSwitch } from "./SysUI";
import SegSlide from "./SegSlide";
import AssistantsPanel from "./AssistantsPanel";
import FaceMeetingPanel from "./FaceMeetingPanel";
import InquiryPanel from "./InquiryPanel";
import TriggersPanel from "./TriggersPanel";
import MiniAppsPanel from "./MiniAppsPanel";
import IssuesPanel from "./IssuesPanel";
import BookingPanel from "./BookingPanel";
import ProspectsPanel from "./ProspectsPanel";
import CallQaPanel from "./CallQaPanel";   // C10-3 销售通话质检（整个功能由 FF_CALL_QA 控制·出厂关）

type Tab = { key: string; label: string; flag: string; render: (p: PanelProps) => ReactNode; roles?: string[] };   // roles：只给这些角色看（不写=都看）
export type PanelProps = { demo?: boolean; notify: (m: string) => void; narrow?: boolean; role: string };

const TABS: Tab[] = [
  { key: "assistants", label: "专项小助手", flag: "FF_CUSTOM_ASSISTANTS", render: (p) => <AssistantsPanel {...p} /> },
  { key: "meetings", label: "线下面谈", flag: "FF_FACE_MEETING", render: (p) => <FaceMeetingPanel {...p} /> },
  { key: "inquiries", label: "询盘", flag: "FF_INQUIRY_ROUTING", render: (p) => <InquiryPanel {...p} /> },
  { key: "booking", label: "预约", flag: "FF_BOOKING", render: (p) => <BookingPanel {...p} /> },
  { key: "issues", label: "会议问题", flag: "FF_MEETING_ISSUES", render: (p) => <IssuesPanel {...p} /> },
  { key: "apps", label: "小应用", flag: "FF_MINI_APPS", render: (p) => <MiniAppsPanel {...p} /> },
  { key: "triggers", label: "自动触发", flag: "FF_AUTO_TRIGGERS", render: (p) => <TriggersPanel {...p} />, roles: ["boss", "manager"] },
  { key: "prospects", label: "潜在客户", flag: "FF_PROSPECTS", render: (p) => <ProspectsPanel {...p} />, roles: ["boss"] },
  { key: "callqa", label: "通话质检", flag: "FF_CALL_QA", render: (p) => <CallQaPanel {...p} />, roles: ["boss", "manager"] },
];

export default function BizHub({ demo, notify, narrow }: { demo?: boolean; notify: (m: string) => void; narrow?: boolean }) {
  useLang();
  const role = useMyRole();
  const [tab, setTab] = useState(TABS[0].key);
  const [flags, setFlags] = useState<Record<string, boolean> | null>(null);
  const boss = role === "boss";
  const loadFlags = useCallback(async () => {
    if (demo || !boss) return;
    try { const r: any = await api.flags(); setFlags(r?.flags || {}); } catch { setFlags(null); }
  }, [demo, boss]);
  useEffect(() => { void loadFlags(); }, [loadFlags]);
  const tabs = TABS.filter((x) => demo || !x.roles || x.roles.includes(role));
  const cur = tabs.find((x) => x.key === tab) || tabs[0];
  const flip = async () => {
    if (!flags || demo) return;
    const on = !flags[cur.flag];
    try { await api.setFlag(cur.flag, on); setFlags({ ...flags, [cur.flag]: on }); notify(on ? t("已打开") : t("已关闭")); }
    catch (e: any) { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("切换失败")); }
  };
  return (
    <div className={`qs qs-page${narrow ? " qs-one" : ""}`}>
      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <SegSlide value={tab} options={tabs.map((x) => [x.key, t(x.label)] as [string, ReactNode])} onChange={setTab} label={t("助手与自动化")} />
        {boss && flags && (
          <span style={{ marginLeft: "auto", display: "inline-flex", alignItems: "center", gap: 8, fontSize: 13, color: "var(--qs-ink2)" }}>
            {t("这项功能")}<QsSwitch on={!!flags[cur.flag]} onChange={flip} label={t(cur.label)} />
          </span>
        )}
      </div>
      {cur.render({ demo, notify, narrow, role })}
    </div>
  );
}
