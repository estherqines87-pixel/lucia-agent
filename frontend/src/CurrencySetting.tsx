// 设置页「本币」：界面金额用哪种货币的符号和写法。老板可改，经理只读；员工不显示这一行。只换显示，**不换算任何金额**——
// 数据按什么币种录入就还是什么。积分不是货币，不受影响。读接口三态：404 = 需要升级服务端 / 其它失败 = LoadFail + 重试 /
// 读到才显示（读不到绝不显示成「人民币」）。演示模式（没连后端 / 公开演示版）：只显示此刻演示用的币种，不发请求。两个设
// 置页共用（2.0 LiquidApp「偏好设置」/ 旧版深色 SettingsPanel「通用」），调用方给行标题与配色。
import { useEffect, useState, type CSSProperties } from "react";
import { api } from "./api";
import { uiConfirm } from "./confirm";
import { t, td, tf, useLang } from "./i18n";
import { CURRENCIES, currencyCode, useCurrency } from "./money";
import { LoadFail, loadErrMsg } from "./panelState";

type View = { currency: string; source: string; region?: string; can_edit?: boolean };
// 此刻的本币是怎么来的（后端 shared/ent_currency.resolve 的 source）
const SRC: Record<string, string> = {
  set: "老板设定",
  env: "按本机配置的价格币种",
  region: "跟随公司所在地区",
  default: "没设过 · 默认人民币",
};

/** 「RM · 马来西亚令吉」：符号 + 按界面语言的名字。 */
export function currencyLabel(code: string): string {
  const c = CURRENCIES[code];
  return c ? `${c[0]} · ${t(c[2])}` : code;
}

export default function CurrencySetting({ demo, muted, selStyle }: {
  demo: boolean; muted?: string; selStyle?: CSSProperties;
}) {
  useLang();
  useCurrency();
  const [v, setV] = useState<View | null>(null);
  const [st, setSt] = useState<"loading" | "old" | "err" | "ok">(demo ? "ok" : "loading");
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const load = () => {
    if (demo) return;
    setSt("loading");
    api.entCurrency().then((r: any) => { setV(r); setSt("ok"); })
      .catch((e: any) => { if (e?.status === 404) setSt("old"); else { setErr(loadErrMsg(e)); setSt("err"); } });
  };
  useEffect(load, [demo]);
  const dim = { fontSize: 12.5, color: muted || "inherit", opacity: muted ? 1 : 0.7 } as const;

  if (demo) {
    return (<span style={{ display: "inline-flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
      <span>{currencyLabel(currencyCode())}</span><span style={dim}>{t("演示模式 · 登录后老板可改")}</span>
    </span>);
  }
  if (st === "loading") return <span style={dim}>{t("正在读取…")}</span>;
  if (st === "old") return <span style={{ ...dim, color: "#b45309", opacity: 1 }}>{t("当前服务器版本暂不支持此功能，升级后即可使用")}</span>;
  if (st === "err" || !v) return <LoadFail msg={err} onRetry={load} style={{ padding: 0 }} />;

  const change = async (code: string) => {
    if (busy) return;
    const ok = await uiConfirm(code
      ? tf("把界面金额的符号换成「{x}」？只换显示，不换算任何金额——数据按什么币种录入就还是什么。", { x: currencyLabel(code) })
      : t("恢复默认的本币？没设过的企业按人民币显示（新开通的企业按公司所在地区）。只换显示，不换算任何金额。"));
    if (!ok) return;
    setBusy(true); setMsg("");
    try {
      const r: any = await api.setEntCurrency(code);
      setV(r);
      setMsg(code ? tf("本币已改为 {x}", { x: currencyLabel(String(r?.currency || code)) }) : t("已恢复默认"));
    } catch (e: any) {
      setMsg(loadErrMsg(e) ? td(loadErrMsg(e)) : t("保存失败，请重试"));
    } finally { setBusy(false); }
  };
  const how = t(SRC[v.source] || SRC.default);
  return (
    <span style={{ display: "inline-flex", flexWrap: "wrap", gap: 10, alignItems: "center", minWidth: 0 }}>
      {v.can_edit ? (
        <select value={v.currency} disabled={busy} aria-label={t("本币")} onChange={(e) => void change(e.target.value)}
          style={{ height: 30, borderRadius: 8, padding: "0 8px", fontSize: 13, fontFamily: "inherit", cursor: busy ? "default" : "pointer", ...selStyle }}>
          {Object.keys(CURRENCIES).map((c) => <option key={c} value={c}>{`${c} · ${currencyLabel(c)}`}</option>)}
        </select>
      ) : <span>{`${v.currency} · ${currencyLabel(v.currency)}`}</span>}
      <span style={dim}>{how}{v.can_edit ? "" : ` · ${t("只有老板能改")}`}</span>
      {v.can_edit && v.source === "set" && (
        <button type="button" className="qk-link" onClick={() => void change("")} disabled={busy}
          style={{ fontSize: 12.5, background: "none", border: "none", padding: 0, cursor: busy ? "default" : "pointer", color: "inherit", textDecoration: "underline", fontFamily: "inherit" }}>{t("恢复默认")}</button>
      )}
      {msg && <span role="status" style={dim}>{msg}</span>}
    </span>
  );
}
