// AI 同事月报的数字怎么显示。不 import 任何东西：node 能直接跑测试。后端每一路独立兜底：某一路读不到就把名字放进
// unavailable（done / approvals / reviewer_fixed / points / points_total）——读不到的列一律显示「—」，绝不当成 0 加进去。
// 原来「被纠正」= corrected + reviewer_fixed，reviewer_fixed 读不到时照样加 0；积分一路读不到时合计还显示 0。
export const DASH = "—";

/** 这一列这套部署统计不到吗（没办成 / 被拦下与「办成的事」同一路；被纠正含审查员改稿那一路）。 */
export function missOf(un: readonly string[] | null | undefined, k: string): boolean {
  const u = un || [];
  if (k === "failed" || k === "blocked") return u.includes("done");
  if (k === "corrected") return u.includes("reviewer_fixed");
  if (k === "points") return u.includes("points") || u.includes("points_total");
  return u.includes(k);
}

const fmt = (n: number): string => Number(n || 0).toLocaleString();

/** 一行 / 合计里某一列的显示文字。 */
export function cellText(r: Record<string, any> | null | undefined, k: string, un: readonly string[] | null | undefined): string {
  if (missOf(un, k)) return DASH;
  const x = r || {};
  if (k === "corrected") return fmt(Number(x.corrected || 0) + Number(x.reviewer_fixed || 0));
  return fmt(Number(x[k] || 0));
}

/** 合计积分：读不到（任一路）或后端给 null → 「—」。 */
export function pointsTotalText(tot: Record<string, any> | null | undefined, un: readonly string[] | null | undefined): string {
  if (missOf(un, "points") || tot?.points == null) return DASH;
  return fmt(Number(tot.points));
}
