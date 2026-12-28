// 外来文件查毒徽章。对话中枢（两个外壳）/ 知识库上传报告 / 简历筛选回执共用：后端每份文件带 scan={state,label,blocked,
// safe,findings}。规矩：只有引擎真扫过且干净（safe=true）才显示绿色「已查毒·安全」；没配引擎如实灰色「未启用查毒」——绝
// 不假装安全。旧后端没有 scan 字段 → 不显示（不猜）。只做呈现：不发请求。
import type { CSSProperties } from "react";
import { t, td } from "./i18n";

export type ScanRes = { state?: string; label?: string; blocked?: boolean; safe?: boolean; findings?: Array<{ label?: string; level?: string }> };
export type ScanSum = { tone: "ok" | "warn" | "bad" | "off"; text: string; notes: string[] };

/** 一批文件的查毒结果 → 一行汇总（最谨慎的那个说了算）。items 里每份可以是 {scan} 或直接是 scan 结果。没有任何 scan → null。 */
export function scanSum(items: any[]): ScanSum | null {
  const scans: ScanRes[] = (items || []).map((x: any) => (x && typeof x === "object" && x.scan ? x.scan : x))
    .filter((s: any) => s && typeof s === "object" && typeof s.state === "string");
  if (!scans.length) return null;
  const notes = Array.from(new Set(scans.flatMap((s) => (s.findings || []).filter((f) => f.level !== "block").map((f) => String(f.label || "")).filter(Boolean))));
  const blocked = scans.filter((s) => s.blocked).length;
  if (blocked) return { tone: "bad", text: `${blocked} ${t("个文件有风险，已拦下")}`, notes };
  const has = (st: string) => scans.some((s) => s.state === st);
  if (scans.every((s) => s.safe)) return { tone: "ok", text: notes.length ? t("已查毒·未发现病毒") : t("已查毒·安全"), notes };
  if (has("error")) return { tone: "warn", text: t("查毒没完成·未确认安全"), notes };
  if (has("too_large")) return { tone: "off", text: t("文件太大·未查毒"), notes };
  if (has("disabled")) return { tone: "off", text: t("查毒已关闭"), notes };
  return { tone: "off", text: t("未启用查毒"), notes };
}

const TONE: Record<ScanSum["tone"], { fg: string; bg: string; bd: string }> = {
  ok: { fg: "#15803d", bg: "#f0fdf4", bd: "#bbf7d0" },
  warn: { fg: "#b45309", bg: "#fffbeb", bd: "#fde68a" },
  bad: { fg: "#b91c1c", bg: "#fef2f2", bd: "#fecaca" },
  off: { fg: "#6b6878", bg: "#f6f5f9", bd: "#e4e1ec" },
};

function Shield({ tone }: { tone: ScanSum["tone"] }) {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden style={{ flex: "0 0 auto" }}>
      <path d="M12 3l8 3v6c0 5-4 8-8 9-4-1-8-4-8-9V6z" />
      {tone === "ok" ? <path d="M8.5 12l2.5 2.5 4.5-5" /> : tone === "bad" ? <path d="M9.5 9.5l5 5M14.5 9.5l-5 5" /> : <path d="M12 8v5M12 16h.01" />}
    </svg>
  );
}

/** 小胶囊：一份文件（scan）或一批（sum）。 */
export function ScanPill({ scan, sum, title }: { scan?: ScanRes; sum?: ScanSum | null; title?: string }) {
  const s = sum || (scan ? scanSum([scan]) : null);
  if (!s) return null;
  const c = TONE[s.tone];
  const tip = [title, ...s.notes.map((n) => td(n))].filter(Boolean).join("\n");
  return (
    <span data-qk-scan={s.tone} title={tip || undefined}
      style={{ display: "inline-flex", alignItems: "center", gap: 4, fontSize: 11.5, lineHeight: "18px", padding: "0 8px", borderRadius: 999,
        color: c.fg, background: c.bg, border: `1px solid ${c.bd}`, whiteSpace: "nowrap" }}>
      <Shield tone={s.tone} />{s.text}
    </span>
  );
}

/** 消息里只存精简的查毒结果（换语言时文字按当时语言重新出）。 */
export function scanKeep(files: any[]): ScanRes[] {
  return (files || []).map((f: any) => f?.scan).filter((x: any) => x && typeof x.state === "string")
    .map((x: any) => ({ state: x.state, safe: !!x.safe, blocked: !!x.blocked,
      findings: (x.findings || []).map((f: any) => ({ label: String(f?.label || ""), level: String(f?.level || "") })) }));
}

/** 一行：汇总胶囊 + 提示（宏 / PDF 脚本「只读文字，不会运行」）。上传报告、消息气泡下面用。 */
export function ScanLine({ items, style }: { items: any[]; style?: CSSProperties }) {
  const s = scanSum(items);
  if (!s) return null;
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", ...style }}>
      <ScanPill sum={s} />
      {s.notes.slice(0, 2).map((n, i) => <span key={i} style={{ fontSize: 11.5, color: "#6b6878" }}>{td(n)}</span>)}
    </div>
  );
}
