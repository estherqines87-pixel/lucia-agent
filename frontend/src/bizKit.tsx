// 「助手与自动化」各块共用的小部件：页面里的确认卡（确认走 /api/dashboard/sys-actions/{id}/confirm·再验身由 withReauth 统一弹）。
import { useState } from "react";
import { api } from "./api";
import { t, td, useLang } from "./i18n";
import { QsBtn } from "./SysUI";

export type SysCard = { id: string; title: string; lines: string[] };

/** 一张确认卡：标题 + 几行说明 + 确认 / 取消。确认成功 → onDone(true)；取消 → onDone(false)。 */
export function ConfirmCardBox({ card, notify, onDone }: { card: SysCard; notify: (m: string) => void; onDone: (ok: boolean) => void }) {
  useLang();
  const [busy, setBusy] = useState(false);
  const go = async (ok: boolean) => {
    if (busy) return;
    setBusy(true);
    try {
      if (ok) { await api.sysActionConfirm(card.id); notify(t("已生效")); }
      else await api.sysActionCancel(card.id);
      onDone(ok);
    } catch (e: any) { if (!e?.cancelled) notify(td(String(e?.detail || "")) || t("操作没成功，请稍后再试")); }
    finally { setBusy(false); }
  };
  return (
    <div role="group" aria-label={td(card.title)}
      style={{ border: "1px solid var(--qs-line2)", borderRadius: 12, padding: 12, display: "grid", gap: 6, background: "#fff" }}>
      <b style={{ fontSize: 14 }}>{td(card.title)}</b>
      {card.lines.map((ln, i) => <div key={i} style={{ fontSize: 13, color: "var(--qs-ink2)" }}>{td(ln)}</div>)}
      <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
        <QsBtn kind="pri" sm disabled={busy} onClick={() => go(true)}>{t("确认")}</QsBtn>
        <QsBtn sm disabled={busy} onClick={() => go(false)}>{t("取消")}</QsBtn>
      </div>
    </div>
  );
}
