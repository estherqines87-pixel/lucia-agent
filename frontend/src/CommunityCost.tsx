// 社区版的「成本与用量」：不收积分，模型费直接付给模型厂商——这里给估算花费（美元）与按同事的次数。
// 数据＝/api/dashboard/cost-overview 的 cost_usd（只有社区版后端给）。旧版面板与 2.0 外壳共用这一份。
import { t, tn, useLang } from "./i18n";

const NAMES: Record<string, string> = { orchestrator: "Nova", sales: "Aria", client: "Iris", cockpit: "Atlas", concierge: "Ann", secretary: "Esther" };

const usd = (v: unknown): string => {
  const n = Number(v) || 0;
  return `US$ ${n > 0 && n < 0.01 ? "<0.01" : n.toFixed(2)}`;
};

export default function CommunityCost({ data }: { data: any }) {
  useLang();
  const c = data?.cost_usd;
  return (
    <div>
      <div style={{ fontSize: 13, color: "#8d8a99", lineHeight: 1.7, margin: "4px 0 12px" }}>
        {t("社区版不收积分。花费按各模型公开价目估算，实际以模型厂商的账单为准。")}</div>
      {!c ? <div style={{ fontSize: 13.5, color: "#8d8a99" }}>{t("暂时读不到用量，请稍后再试")}</div> : <>
        <div style={{ fontSize: 13, color: "#8d8a99" }}>{t("近 30 天估算花费")}</div>
        <div style={{ fontSize: 28, fontWeight: 600, margin: "2px 0 10px" }}>{usd(c.total)}</div>
        {(c.by_agent || []).map((a: any) => (
          <div key={a.agent} style={{ display: "flex", gap: 12, padding: "9px 0", borderTop: "1px solid rgba(24,23,29,.08)", fontSize: 13.5 }}>
            <span style={{ flex: 1, minWidth: 0 }}>{NAMES[a.agent] || t(String(a.agent || ""))}</span>
            <span style={{ color: "#8d8a99" }}>{tn(Number(a.calls || 0), "次")}</span>
            <span>{usd(a.usd)}</span>
          </div>))}
      </>}
    </div>
  );
}
