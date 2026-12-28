// 列表页统一做法的公共小件（审批记录为范例 → ）：按天分组（今天 / 昨天 / 10月8日 周三·行内只留时分）、日期头、人物头像、
// 类型标签、机器编号不露、状态筛选选项（带数量）。只做呈现：不发请求、不改数据；样式在 sysui.css（qs-day / qs-ava /
// qs-kind）。
import { useEffect, useState, type CSSProperties, type ReactNode } from "react";
import { getLang, t, tn } from "./i18n";
import SegSlide from "./SegSlide";

// 飞书 open_id 等机器编号绝不给人看（后端能换姓名的已换；这里兜底成不显示）
const MACHINE = /^(?:ou|on|oc|ob)_[0-9a-z]{8,}$|^[0-9a-f]{24,}$/i;
export const person = (x: unknown): string => { const v = String(x ?? "").trim(); return MACHINE.test(v) ? "" : v; };

// 「【改价】把产品…」→ ["改价", "把产品…"]：前缀做成类型标签，正文不再顶着括号
export const splitKind = (x: string): [string, string] => {
  const m = String(x || "").match(/^\s*[【\[]([^】\]]{1,8})[】\]]\s*/);
  return m ? [m[1], x.slice(m[0].length)] : ["", x];
};

// 时间统一解析：ISO 字符串 / "2026-10-08 16:55" / 秒或毫秒时间戳
export const toDate = (v: unknown): Date | null => {
  if (v == null || v === "") return null;
  if (typeof v === "number") { const d = new Date(v < 1e12 ? v * 1000 : v); return isNaN(+d) ? null : d; }
  const d = new Date(String(v).replace(" ", "T"));
  return isNaN(+d) ? null : d;
};

export function dayLabel(d: Date | null): string {
  if (!d) return "—";
  const now = new Date(), y = new Date(); y.setDate(now.getDate() - 1);
  if (d.toDateString() === now.toDateString()) return t("今天");
  if (d.toDateString() === y.toDateString()) return t("昨天");
  const lang = getLang(), other = d.getFullYear() !== now.getFullYear();
  if (lang === "zh") return `${other ? `${d.getFullYear()}年` : ""}${d.getMonth() + 1}月${d.getDate()}日 周${"日一二三四五六"[d.getDay()]}`;
  return d.toLocaleDateString(lang === "ms" ? "ms-MY" : "en-US", { month: "short", day: "numeric", weekday: "short", ...(other ? { year: "numeric" } : {}) });
}

export const hm = (d: Date | null): string => (d ? `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}` : "");

// 按天分组（保持传入顺序·通常新→旧）；没有时间的归「—」组
export function groupByDay<T>(items: T[], ts: (x: T) => unknown): Array<{ key: string; label: string; rows: T[] }> {
  const out: Array<{ key: string; label: string; rows: T[] }> = [];
  for (const it of items) {
    const d = toDate(ts(it)), key = d ? d.toDateString() : "—", g = out[out.length - 1];
    if (g && g.key === key) g.rows.push(it); else out.push({ key, label: dayLabel(d), rows: [it] });
  }
  return out;
}

// 状态筛选选项：[全部 N, 各状态 n]（只出有数据的档）
export function facetOptions<T, K extends string>(items: T[], key: (x: T) => K, order: Array<[K, string]>): Array<[K | "", string]> {
  const n = (k: K) => items.filter((x) => key(x) === k).length;
  return [["", `${t("全部")} ${items.length}`], ...order.filter(([k]) => n(k) > 0).map(([k, lb]): [K, string] => [k, `${t(lb)} ${n(k)}`])];
}

// 日期头：弹窗里吸顶（sticky），页面卡片里不吸顶
export function QsDay({ label, n, sticky }: { label: string; n?: number; sticky?: boolean }) {
  return <div className={`qs-day${sticky ? "" : " flat"}`}><b>{label}</b>{n != null && <span>{tn(n, "项")}</span>}</div>;
}
export function QsAva({ name, size }: { name: string; size?: number }) {
  return <span className="qs-ava" aria-hidden="true" style={size ? { width: size, height: size, fontSize: size * .42 } : undefined}>{(name || "·").slice(0, 1).toUpperCase()}</span>;
}
export function QsKind({ children }: { children: ReactNode }) {
  return <span className="qs-kind">{children}</span>;
}

// 一张记录列表的统一骨架（页面卡片里用）：顶部按某一列筛选（带数量·只出有数据的档·不足两档不出）→ 按天分组 → 每行由调用方画（通常是 QsRow）。
// 外层带 .qs 取设计系统色值（细分隔线/胶囊色）；不发请求、不改数据。
export function RecList<T>({ items, ts, facet, order, row, empty, max, style, accent }: {
  items: T[];
  ts?: (x: T) => unknown;                       // 给了就按天分组
  facet?: (x: T) => string;                     // 给了就出顶部筛选
  order?: Array<[string, string]>;              // 筛选档的顺序与显示名 [值, 名称]
  row: (x: T, i: number, first: boolean) => ReactNode;
  empty?: ReactNode;
  max?: number;                                 // 只画前 N 条（大列表）
  style?: CSSProperties;                        // 老面板拷贝传 QS_VARS（各壳自己的色值）
  accent?: string;                              // 筛选滑块颜色（各壳 GOLD）
}) {
  const [f, setF] = useState("");
  const opts = facet && order ? facetOptions(items, (x) => facet(x), order) : [];
  const showF = opts.length > 2;
  useEffect(() => { if (f && !opts.some(([k]) => k === f)) setF(""); });   // 那一档没数据了 → 回到「全部」
  const base = f && facet ? items.filter((x) => facet(x) === f) : items;
  // 按天分组前先按时间新→旧排（后端不一定按时间给：流程按优先级、资产按类型…不排会出现「今天 / 10月4日 / 昨天」）
  const sorted = ts ? base.map((x, i) => ({ x, i, d: +(toDate(ts(x)) || 0) })).sort((a, b) => (b.d - a.d) || (a.i - b.i)).map((o) => o.x) : base;
  const list = sorted.slice(0, max || undefined);
  let k = 0;
  return (
    <div className="qs qk-rec" style={style}>
      {showF && <div className="qk-rec-f"><SegSlide size="sm" value={f} options={opts} onChange={setF} label={t("筛选")} accent={accent} /></div>}
      {!list.length ? (empty ?? null) : ts ? groupByDay(list, ts).map((g) => (
        <section key={g.key + f} className="qs-day-grp">
          <QsDay label={g.label} n={g.rows.length} />
          {g.rows.map((x, i) => row(x, k++, i === 0))}
        </section>
      )) : list.map((x, i) => row(x, k++, i === 0))}
    </div>
  );
}
