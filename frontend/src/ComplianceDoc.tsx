// 安全与合规说明。且 AI 现编的说明不可核对。现在=静态、可核对的产品事实（每一条都对得上代码里的真实机制），确定性渲染，
// 可复制全文、可导出 PDF（浏览器/桌面端打印另存为 PDF，不调 AI、不发请求）。诚实边界：数据出境是否需办手续——待法务确认，
// 如实标注，不替法务下结论；对话内容会送模型服务处理——如实写明。客户可见面：不出现内部代号/模型名/供应商名/tokens（铁律）。
import { useState } from "react";
import { t, useLang } from "./i18n";
import { copyText } from "./copyText";
import { COMMUNITY_SECTIONS } from "./complianceCommunity";
import { QsBtn, QsIcon, QsModal, QsX, mountOverlay } from "./SysUI";

type Sec = { icon: string; title: string; items: Array<string | { todo: string }> };
export const COMPLIANCE_SECTIONS: Sec[] = COMMUNITY_SECTIONS;
const DOC_TITLE = "安全与合规说明";
const DOC_NOTE = "本说明描述开源版默认的安全机制，按代码现状写成，不构成法律意见；你改过代码或配置的，以你的实际情况为准。";

const txt = (x: string | { todo: string }) => (typeof x === "string" ? t(x) : t(x.todo));
export function complianceText(): string {
  const lines = [t(DOC_TITLE), ""];
  for (const s of COMPLIANCE_SECTIONS) {
    lines.push(t(s.title));
    for (const it of s.items) lines.push(`  · ${txt(it)}`);
    lines.push("");
  }
  lines.push(t(DOC_NOTE));
  return lines.join("\n");
}
const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

// 导出 PDF：隐藏 iframe 里排一版干净的打印稿 → 系统打印对话框（选「另存为 PDF」）。不开新窗口（桌面端会拦）。
function printPdf(): void {
  const html = `<!doctype html><html><head><meta charset="utf-8"><title>${esc(t(DOC_TITLE))}</title><style>
    body{font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#18171d;margin:40px 48px;line-height:1.7}
    h1{font-size:22px;margin:0 0 4px}.sub{color:#8d8a99;font-size:12px;margin-bottom:24px}
    h2{font-size:15px;margin:22px 0 6px;padding-bottom:4px;border-bottom:1px solid #ebe9f1}
    li{font-size:13px;color:#33313b}.todo{color:#c2410c}.note{margin-top:28px;font-size:12px;color:#8d8a99}
    @page{margin:18mm}</style></head><body>
    <h1>${esc(t(DOC_TITLE))}</h1><div class="sub">Lucia · ${esc(new Date().toISOString().slice(0, 10))}</div>
    ${COMPLIANCE_SECTIONS.map((s) => `<h2>${esc(t(s.title))}</h2><ul>${s.items.map((it) =>
      `<li${typeof it === "string" ? "" : ' class="todo"'}>${esc(txt(it))}</li>`).join("")}</ul>`).join("")}
    <div class="note">${esc(t(DOC_NOTE))}</div></body></html>`;
  const f = document.createElement("iframe");
  f.style.cssText = "position:fixed;right:0;bottom:0;width:0;height:0;border:0;visibility:hidden";
  document.body.appendChild(f);
  const d = f.contentWindow?.document;
  if (!d) { f.remove(); return; }
  d.open(); d.write(html); d.close();
  window.setTimeout(() => {
    try { f.contentWindow?.focus(); f.contentWindow?.print(); } catch { /* ignore */ }
    window.setTimeout(() => f.remove(), 1500);
  }, 120);
}

function ComplianceSheet({ onClose }: { onClose: () => void }) {
  useLang();
  const [copied, setCopied] = useState(false);
  const copy = () => {
    // await 复制结果——权限被拒时不再先亮「已复制」再抛未处理 rejection
    void copyText(complianceText()).then((ok) => { if (ok) { setCopied(true); window.setTimeout(() => setCopied(false), 1600); } });
  };
  return (
    <QsModal onClose={onClose} width={680} label={t(DOC_TITLE)}>
      <div className="qs-modal-hd" style={{ borderBottom: "1px solid var(--qs-line)" }}>
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><QsIcon name="shield" size={20} /></span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 17, fontWeight: 600, lineHeight: "24px" }}>{t(DOC_TITLE)}</div>
          <div style={{ fontSize: 13, color: "var(--qs-ink3)", marginTop: 2 }}>{t("产品默认安全机制 · 每一条均可核对")}</div>
        </div>
        <QsX onClick={onClose} />
      </div>
      <div className="qs-modal-bd qs-doc">
        {COMPLIANCE_SECTIONS.map((s, i) => (
          <div key={s.title} className="qs-in" style={{ ["--i" as any]: i }}>
            <h3><QsIcon name={s.icon} />{t(s.title)}</h3>
            <ul>{s.items.map((it, j) => <li key={j} className={typeof it === "string" ? undefined : "qs-doc-todo"}>{txt(it)}</li>)}</ul>
          </div>
        ))}
        <div style={{ fontSize: 12.5, color: "var(--qs-ink3)", lineHeight: 1.6, margin: "18px 0 8px" }}>{t(DOC_NOTE)}</div>
      </div>
      <div className="qs-modal-ft">
        <QsBtn icon={copied ? "check" : "copy"} onClick={copy}>{copied ? t("已复制") : t("复制全文")}</QsBtn>
        <QsBtn icon="download" onClick={printPdf}>{t("导出 PDF")}</QsBtn>
        <span style={{ flex: 1 }} />
        <QsBtn kind="pri" onClick={onClose}>{t("完成")}</QsBtn>
      </div>
    </QsModal>
  );
}

/** 打开「安全与合规说明」（确定性·不调 AI）。 */
export function openComplianceDoc(): void {
  mountOverlay((close) => <ComplianceSheet onClose={close} />);
}
