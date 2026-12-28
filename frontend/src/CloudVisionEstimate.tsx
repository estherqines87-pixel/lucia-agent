// 云端识别先估成本：「资料云端看图」开关下面一行——打开后大概每月多用多少积分。估算由服务端按近 30 天的资料量算（的估算
// 模块）；估不出就如实说估不出，绝不编数；只按积分口径。读不到分三态：404 = 需要升级服务端；其它 = 暂时读不到；读到才显
// 示。
import { useEffect, useState } from "react";
import { forceSignedOut, getApiBase, sessionToken } from "./api";
import { t, td, tf, useLang } from "./i18n";

type Est = { points_low: number; points_high: number; basis: string; known: boolean };

export default function CloudVisionEstimate({ color }: { color?: string }) {
  useLang();
  const [st, setSt] = useState<"loading" | "ok" | "old" | "err">("loading");
  const [d, setD] = useState<Est | null>(null);
  useEffect(() => {
    let live = true;
    (async () => {
      const base = getApiBase();
      if (!base) { setSt("err"); return; }
      try {
        const headers: Record<string, string> = {};
        const tok = sessionToken(); if (tok) headers["X-Session-Token"] = tok;
        const r = await fetch(`${base}/api/dashboard/kb/vision-cloud-estimate`, { headers, credentials: "include" });
        if (r.status === 401) { forceSignedOut(); return; }
        if (!live) return;
        if (r.status === 404) { setSt("old"); return; }
        if (!r.ok) { setSt("err"); return; }
        setD(await r.json()); setSt("ok");
      } catch { if (live) setSt("err"); }
    })();
    return () => { live = false; };
  }, []);
  const c = color || "#6b6878";
  if (st === "loading") return null;
  if (st === "old") return <div style={{ fontSize: 12.5, color: c, marginTop: 4 }}>{t("需要升级服务端后才能看到费用估算")}</div>;
  if (st === "err" || !d) return <div style={{ fontSize: 12.5, color: "#b45309", marginTop: 4 }}>{t("费用估算暂时读不到")}</div>;
  if (!d.known) return <div style={{ fontSize: 12.5, color: c, marginTop: 4 }}>{t("打开后每月多用多少积分：暂时估不出")}</div>;
  return (
    <div style={{ fontSize: 12.5, color: c, marginTop: 4 }}>
      {tf("打开后预计每月多用约 {n}–{d} 积分", { n: d.points_low, d: d.points_high })}
      {d.basis ? <span>{" ("}{td(d.basis)}{")"}</span> : null}
    </div>
  );
}
