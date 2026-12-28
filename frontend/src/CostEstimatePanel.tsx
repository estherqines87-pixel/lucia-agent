// 隔离与演练 ›「开功能前算成本」（只老板·只读）+ 员工与权限页打开开关前的那一问（confirmFlagCost）。只按积分口径：每月
// 大约多用多少积分 + 依据；算不出就如实写「算不出来」和原因。
import { useCallback, useEffect, useState } from "react";
import { uiConfirm } from "./confirm";
import { t, td, useLang } from "./i18n";
import { iso } from "./isolationApi";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsCard, QsDot, QsPill, QsRow, QsSkelRow } from "./SysUI";

const fmt = (lo: number, hi: number) => (lo === hi ? `${lo}` : `${lo}~${hi}`);

/** 员工与权限页「打开」一个开关之前问一句（只对估算表里会用积分的开关问；读不到估算 / 不扣积分 → 直接放行，不挡开关）。 */
export async function confirmFlagCost(flag: string, label: string): Promise<boolean> {
  let r: any;
  try { r = await iso.costEstimate(flag); } catch { return true; }
  if (!r || r.name === "" || (r.known && Number(r.points_high || 0) === 0)) return true;
  const msg = r.known
    ? `${t("打开「")}${t(label)}${t("」后，估计每月多用")} ${fmt(Number(r.points_low), Number(r.points_high))} ${t("积分")}（${td(String(r.basis || ""))}）。${t("确定打开吗？")}`
    : `${t("打开「")}${t(label)}${t("」每月要多用多少积分，暂时算不出来")}（${td(String(r.basis || ""))}）。${t("确定打开吗？")}`;
  return uiConfirm(msg);
}

export default function CostEstimatePanel({ demo }: { demo?: boolean }) {
  useLang();
  const [items, setItems] = useState<any[]>([]);
  const [ls, setLs] = useState<"loading" | "ok" | "old" | "err">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    if (demo) { setItems([{ feature: "FF_AUTO_MEMORY", name: "自动记忆", on: true, known: false, points_low: 0, points_high: 0, basis: "还没有足够的用量数据，算不出来" }]); setLs("ok"); return; }
    try { const r = await iso.costEstimateAll(); setItems(r?.items || []); setLs("ok"); }
    catch (e: any) { setLs(e?.status === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, [demo]);
  useEffect(() => { load(); }, [load]);
  return (
    <QsCard title={t("开功能前算成本")} sub={t("每个开关打开后，每月大约多用多少积分；在「员工与权限」打开开关前也会先问一句")}>
      {ls === "loading" ? [0, 1].map((i) => <QsSkelRow key={i} i={i} />)
        : ls === "old" ? <div className="qs-note">{t("需要升级服务端后才能使用这个功能")}</div>
        : ls === "err" ? <LoadFail msg={err} onRetry={() => { setLs("loading"); void load(); }} color="var(--qs-warn)" />
        : items.map((x, i) => (
          <QsRow key={x.feature} i={i} first={i === 0} lead={<QsDot state={x.known ? (Number(x.points_high) ? "wait" : "ok") : "na"} />}
            title={t(x.name)} tag={x.on == null ? undefined : <span style={{ marginLeft: 8 }}><QsPill tone={x.on ? "ok" : "off"}>{t(x.on ? "已开" : "已关")}</QsPill></span>}
            desc={td(String(x.basis || ""))}
            right={<span style={{ fontSize: 13.5, whiteSpace: "nowrap" }}>{x.known ? `${fmt(Number(x.points_low), Number(x.points_high))} ${t("积分/月")}` : t("算不出来")}</span>} />
        ))}
    </QsCard>
  );
}
