// 公告横幅（前端半场）：中央脱离发版对存量客户端喊话。数据源 /api/dashboard/announcements（登录前也可拉·后端 10 分钟缓
// 存+失败负缓存）。过滤：日期窗 from/until + 版本正则 version_re（对 __APP_VERSION__）；按 id 记住「已关」。内容防御：
// 只取白名单字段、纯文本渲染（React 默认转义）、长度截断——中央源即使被塞脏数据也只会显示一段截断文本，绝无 HTML/脚本注
// 入面。
import { useEffect, useState } from "react";
import { api, hasBackend } from "./api";
import { t, useLang } from "./i18n";

type Ann = { id: string; text: string; level: string };

const DISMISS_KEY = "qk_ann_dismissed";

function dismissed(): string[] {
  try { return JSON.parse(localStorage.getItem(DISMISS_KEY) || "[]"); } catch { return []; }
}

function pickAnns(raw: any): Ann[] {
  const cur = __APP_VERSION__;
  const now = Date.now();
  const out: Ann[] = [];
  const seen = dismissed();
  for (const a of (Array.isArray(raw?.announcements) ? raw.announcements : []).slice(0, 5)) {
    try {
      const id = String(a?.id ?? "").slice(0, 64);
      const text = String(a?.text ?? "").slice(0, 200).trim();
      if (!id || !text || seen.includes(id)) continue;
      if (a?.from && now < Date.parse(String(a.from))) continue;      // 日期窗
      if (a?.until && now > Date.parse(String(a.until))) continue;
      if (a?.version_re) {                                            // 版本正则（只对命中版本显示）
        try { if (!new RegExp(String(a.version_re)).test(cur)) continue; } catch { /* 坏正则=不按版本过滤 */ }
      }
      out.push({ id, text, level: String(a?.level || "info") });
    } catch { /* 单条坏数据跳过 */ }
  }
  return out.slice(0, 2);   // 最多同屏两条，不刷屏
}

export default function AnnouncementBanner() {
  useLang();
  const [anns, setAnns] = useState<Ann[]>([]);
  useEffect(() => {
    if (!hasBackend()) return;
    let alive = true;
    const pull = async () => {
      try {
        const r: any = await api.announcements();
        if (alive) setAnns(pickAnns(r));
      } catch { /* 静默：拉不到就不显示 */ }
    };
    pull();
    const id = setInterval(pull, 600000);   // 与后端缓存同拍：10 分钟
    return () => { alive = false; clearInterval(id); };
  }, []);
  if (!anns.length) return null;
  return (
    <div style={{ position: "fixed", top: 40, left: 0, right: 0, zIndex: 9990, pointerEvents: "none" }}>
      {anns.map((a) => (
        <div key={a.id} style={{
          pointerEvents: "auto", margin: "6px auto", maxWidth: 720, display: "flex",
          alignItems: "center", gap: 10, padding: "8px 14px", fontSize: 12.5, borderRadius: 10,
          color: a.level === "warn" ? "#4a2408" : "#233043",
          background: a.level === "warn" ? "rgba(255,222,168,.96)" : "rgba(228,236,248,.96)",
          boxShadow: "0 4px 16px rgba(0,0,0,.18)", backdropFilter: "blur(6px)",
        }}>
          <span style={{ flex: "0 0 auto" }}>{a.level === "warn" ? "⚠️" : "📢"}</span>
          <span style={{ flex: 1, lineHeight: 1.5 }}>{a.text}</span>
          <span onClick={() => {
            try { localStorage.setItem(DISMISS_KEY, JSON.stringify([...dismissed(), a.id].slice(-50))); } catch { /* 忽略 */ }
            setAnns((xs) => xs.filter((x) => x.id !== a.id));
          }} style={{ cursor: "pointer", flex: "0 0 auto", opacity: .65, padding: "0 4px" }}>
            {t("知道了")}
          </span>
        </div>
      ))}
    </div>
  );
}
