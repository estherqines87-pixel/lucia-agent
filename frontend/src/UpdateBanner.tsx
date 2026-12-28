// 网页版自动更新：轮询后端公布版本，比本地构建版本(__APP_VERSION__)新 → 顶部一键刷新升级。桌面端不显示（走
// electron-updater 自动下载安装）。/api/version 为 public，无需登录。
import { useEffect, useState } from "react";
import { api, hasBackend } from "./api";
import { t, useLang } from "./i18n";

const isDesktop = (() => { try { return !!(window as any).qkDesktop; } catch { return false; } })();

// a 是否比 b 新（语义化数字比较，如 >）
function newer(a: string, b: string) {
  const pa = String(a).split(".").map((x) => parseInt(x, 10) || 0);
  const pb = String(b).split(".").map((x) => parseInt(x, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) > (pb[i] || 0);
  }
  return false;
}

export default function UpdateBanner() {
  useLang();
  const [latest, setLatest] = useState("");
  const cur = __APP_VERSION__;
  useEffect(() => {
    if (isDesktop || !hasBackend()) return;   // 桌面端 / 未配后端不轮询
    let alive = true;
    const check = async () => {
      try {
        const r: any = await api.clientVersion();
        const v = String(r?.client_version || "");
        if (alive && v) setLatest(v);
      } catch { /* 静默：取不到就不提示 */ }
    };
    check();
    const id = setInterval(check, 180000);   // 每 3 分钟核一次
    return () => { alive = false; clearInterval(id); };
  }, []);
  if (!latest || !cur || !newer(latest, cur)) return null;
  return (
    <div onClick={() => location.reload()} title={t("点此刷新升级")}
      style={{
        position: "fixed", top: 0, left: 0, right: 0, zIndex: 9999, cursor: "pointer",
        display: "flex", alignItems: "center", justifyContent: "center", gap: 8,
        padding: "9px 16px", fontSize: 13, fontWeight: 600, color: "#3a1c08",
        fontFamily: "'Hanken Grotesk', sans-serif", letterSpacing: 0.3,
        background: "linear-gradient(135deg,#ffd9a0,#e88c4a)",
        boxShadow: "0 6px 20px rgba(0,0,0,.3)",
      }}>
      ✨ {t("有新版本")} v{latest} · {t("点此刷新升级")}
    </div>
  );
}
