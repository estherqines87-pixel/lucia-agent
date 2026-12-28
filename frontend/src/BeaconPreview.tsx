// 「使用情况上报」报了什么：老板在开关旁点「看看报了什么」，看到的就是每天发给服务方的那一份（后端与真正发出的同一个
// collect + 白名单：只有档位 / 是否 / 固定名单 / 功能名·不含任何姓名、账号、聊天、客户、价格、资料内容）。挂在两处同一
// 句说明下面：2.0「员工与权限 › 权限开关」与旧版「团队管理」（ModuleDetail / LiquidModules 一比一）。读接口三态：404＝
// 需要升级服务端 / 其它＝LoadFail / 读到才显示。只读：不发任何东西、不改开关。
import { useCallback, useEffect, useState } from "react";
import { c10Api } from "./c10Api";
import { t, td, tf, useLang } from "./i18n";
import { LoadFail, loadErrMsg } from "./panelState";
import { QsModal, QsX, mountOverlay } from "./SysUI";

type Preview = {
  enabled: boolean; private: boolean; window_days: number;
  payload: { version?: string; golive?: Record<string, boolean>; online?: boolean; users_active_7d?: string; users_total?: string;
    kb_chunks?: string; turns_7d?: string; channels?: string[]; features?: Record<string, string> };
  names: { features: Record<string, string>; golive: Record<string, string>; channels: Record<string, string> };
};

function Row({ k, v }: { k: string; v: string }) {
  return (
    <div style={{ display: "flex", gap: 12, padding: "5px 0", borderTop: "1px solid var(--qs-line, #eceaf2)", fontSize: 13 }}>
      <span style={{ flex: "0 0 46%", color: "#6b6878" }}>{k}</span><span style={{ minWidth: 0 }}>{v}</span>
    </div>
  );
}

function Body({ onClose }: { onClose: () => void }) {
  useLang();
  const [d, setD] = useState<Preview | null>(null);
  const [st, setSt] = useState<"loading" | "ok" | "old" | "err">("loading");
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    setSt("loading");
    try { setD(await c10Api.beaconPreview()); setSt("ok"); }
    catch (e: any) { setSt(Number(e?.status) === 404 ? "old" : "err"); setErr(loadErrMsg(e)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const p = d?.payload || {};
  const feats = Object.entries(p.features || {});
  return (
    <QsModal onClose={onClose} width={560} label={t("使用情况上报的内容")}
      top={<div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
        <b style={{ fontSize: 15 }}>{t("使用情况上报的内容")}</b><QsX onClick={onClose} /></div>}>
      {st === "loading" && <div className="qs-note">{t("正在载入…")}</div>}
      {st === "old" && <div className="qs-note" style={{ color: "#b45309" }}>{t("这个功能需要把服务端升级到最新版本后使用")}</div>}
      {st === "err" && <LoadFail msg={err} onRetry={load} />}
      {st === "ok" && d && !d.payload && (
        <div className="qs-note">{t("这套部署由服务方托管，数据本来就在服务方那里，不需要上报，所以没有上报内容可看。")}</div>
      )}
      {st === "ok" && d && d.payload && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <div className="qs-note">
            {!d.private ? t("这套部署的数据本来就在服务方那里，不需要上报；下面是同一份统计，仅供查看。")
              : d.enabled ? t("已开：每天报一次，内容就是下面这些。") : t("已关：一份都不发。下面是如果打开会报的内容。")}
          </div>
          <Row k={t("软件版本")} v={p.version || "—"} />
          <Row k={t("上线检查")} v={Object.entries(p.golive || {}).map(([k, ok]) => `${td(d.names.golive[k] || k)}${ok ? "✓" : "✗"}`).join(" ") || "—"} />
          <Row k={t("已对客上线")} v={p.online ? t("是") : t("否")} />
          <Row k={t("近 7 天活跃账号（档位）")} v={p.users_active_7d || "—"} />
          <Row k={t("账号总数（档位）")} v={p.users_total || "—"} />
          <Row k={t("资料片数（档位）")} v={p.kb_chunks || "—"} />
          <Row k={t("近 7 天 AI 处理次数（档位）")} v={p.turns_7d || "—"} />
          <Row k={t("接了哪些渠道")} v={(p.channels || []).map((c) => td(d.names.channels[c] || c)).join(t("、")) || "—"} />
          <div style={{ fontSize: 13.5, fontWeight: 600, marginTop: 6 }}>{tf("各功能使用次数（近 {n} 天·档位）", { n: d.window_days })}</div>
          {!feats.length ? <div className="qs-note">{t("这一刻统计不到功能使用次数（读不到就不报，不会报成 0）")}</div>
            : feats.map(([k, b]) => <Row key={k} k={td(d.names.features[k] || k)} v={b} />)}
          <div className="qs-note">{t("只有档位、是 / 否和功能名，不含任何姓名、账号、聊天、客户、价格和资料内容。")}</div>
        </div>
      )}
    </QsModal>
  );
}

export function openBeaconPreview(): void {
  mountOverlay((close) => <Body onClose={close} />);
}

/** 开关说明下面那一行「看看报了什么」。color 跟各壳的说明文字同色。 */
export function BeaconPreviewLink({ color }: { color?: string }) {
  useLang();
  return (
    <button type="button" onClick={openBeaconPreview}
      style={{ marginTop: 4, padding: 0, border: "none", background: "none", cursor: "pointer", fontSize: 12.5, fontFamily: "inherit",
        color: color || "#6b5bd6", textDecoration: "underline", textUnderlineOffset: 2 }}>{t("看看报了什么")}</button>
  );
}
