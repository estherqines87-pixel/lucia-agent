// 知识库「段落背景」说明与开关（后端 shared/kb_contextual·开关 FF_KB_CONTEXT 出厂开）。两壳（ModuleDetail /
// LiquidModules）知识库「上传」卡里各挂同一行 <KbContextNote ink={INK} ink3={INK3} />（色令牌由各壳传）。只调现成的
// /flags 读写（老板专用·改开关走再验身）；读不到（演示 / 没权限）就只显示说明、不给开关。读不到（没权限 / 网络 / 旧后端
// 没有这个开关）原来一律显示「已开」——现在不显示状态，说明改成「开着时……」的中性写法。
import { useEffect, useState } from "react";
import { api, hasBackend } from "./api";
import { t, td, useLang } from "./i18n";
import { QsSwitch } from "./SysUI";

export default function KbContextNote({ ink, ink3 }: { ink: string; ink3: string }) {
  useLang();
  const [on, setOn] = useState<boolean | null>(hasBackend() ? null : true);
  const [can, setCan] = useState(false);     // 读得到开关（=老板）才给切换入口
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!hasBackend()) return;
    let alive = true;
    api.flags().then((r: any) => {
      if (!alive) return;
      const v = r?.flags?.FF_KB_CONTEXT;
      if (typeof v === "boolean") { setOn(v); setCan(true); }   // 读不到这个开关：保持「不知道」，不猜
    }).catch(() => { /* 读不到：不显示状态 */ });
    return () => { alive = false; };
  }, []);
  const flip = async () => {
    if (busy || on === null) return;
    setBusy(true); setErr("");
    try {
      const r: any = await api.setFlag("FF_KB_CONTEXT", !on);
      setOn(typeof r?.on === "boolean" ? r.on : !on);
    } catch (e: any) {
      setErr(td(String(e?.detail || "")) || t("开关没改成，请稍后再试"));
    }
    setBusy(false);
  };
  return (
    <div style={{ display: "flex", alignItems: "flex-start", gap: 10, margin: "8px 0 4px" }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 13, color: ink }}>{t("资料段落背景")}
          {on !== null && <span style={{ color: ink3, fontSize: 12.5 }}> · {on ? t("已开") : t("已关")}</span>}</div>
        <div style={{ fontSize: 12.5, color: ink3, marginTop: 2, lineHeight: 1.55 }}>
          {on === false ? t("段落背景已关闭：资料只按文件名和标题帮助查找，不会请云端 AI 写背景。")
            : on === null ? t("开着时：非机密资料会请云端 AI 为每一段写一句背景，帮助更准地找到；机密资料不会上云。")
            : t("非机密资料会请云端 AI 为每一段写一句背景，帮助更准地找到；机密资料不会上云。")}</div>
        {!!err && <div role="status" style={{ fontSize: 12.5, color: ink3, marginTop: 2 }}>{err}</div>}
      </div>
      {can && on !== null && <QsSwitch on={on} disabled={busy} label={t("资料段落背景")} onChange={() => void flip()} />}
    </div>
  );
}
