// 开源许可：开源组件声明 / GPL 书面要约 / 商标与免责声明。这里只读不写、不手抄。网页端 fetch 构建产物里的 legal/；桌面
// 端（file:// 下 fetch 不可用）经 preload 的 readLegal 由主进程按白名单读。渲染=小型安全 Markdown：只认标题/段落/列表/
// 表格/行内 code/粗体/链接，全部按纯文本渲染（不塞原始 HTML）。客户可见面：界面文字不出现内部代号/模型名/供应商名
// /tokens（铁律）。
import { useEffect, useMemo, useState, type ReactNode } from "react";
import "./osslicenses.css";
import { getLang, t, useLang } from "./i18n";
import { copyText } from "./copyText";   // 复制统一 await
import { QsBtn, QsIcon, QsModal, QsX, mountOverlay } from "./SysUI";

export type LegalTab = "notices" | "offer" | "trademarks";

/** 允许读取的文件（白名单·桌面端主进程另有同款正则）。 */
export const LEGAL_FILES = [
  "notices.zh.md", "notices.en.md",
  "offer.zh.md", "offer.en.md",
  "trademarks.zh.md", "trademarks.en.md",
  "manifest.json",
] as const;
export type LegalFile = (typeof LEGAL_FILES)[number];

const TABS: Array<[LegalTab, string]> = [
  ["notices", "开源组件声明"],
  ["offer", "源码获取"],
  ["trademarks", "商标与免责声明"],
];

/** 当前界面语言对应的文件：中文→.zh.md；英文与马来语→.en.md（法律文本只有中英两版）。 */
export function legalFileFor(tab: LegalTab, lang: string = getLang()): LegalFile {
  return `${tab}.${lang === "zh" ? "zh" : "en"}.md` as LegalFile;
}

/** 读取一份法律文本。桌面端走主进程（白名单），网页端读构建产物里的 legal/。 */
export async function loadLegalDoc(file: LegalFile): Promise<string> {
  if (!(LEGAL_FILES as readonly string[]).includes(file)) throw new Error("not_allowed");
  const d = (window as any).qkDesktop;
  if (d && typeof d.readLegal === "function") {
    const txt = await d.readLegal(file);
    if (typeof txt === "string" && txt) return txt;
    throw new Error("missing");
  }
  const base = String((import.meta as any).env?.BASE_URL || "./");
  const r = await fetch(`${base}legal/${file}`, { cache: "no-cache" });
  if (!r.ok) throw new Error(`http_${r.status}`);
  const txt = await r.text();
  // SPA 回落：找不到文件时有的服务器会回 index.html——当成「读不到」
  if (/^\s*<!doctype html/i.test(txt)) throw new Error("missing");
  return txt;
}

// ───────────────────────── 小型安全 Markdown ─────────────────────────
type Block =
  | { k: "h"; lv: number; text: string }
  | { k: "p"; text: string }
  | { k: "ul"; items: string[] }
  | { k: "ol"; items: string[] }
  | { k: "quote"; text: string }
  | { k: "pre"; text: string }
  | { k: "hr" }
  | { k: "table"; head: string[]; rows: string[][] };

const splitRow = (line: string): string[] => {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
  const out: string[] = [];
  let cur = "";
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === "\\" && s[i + 1] === "|") { cur += "|"; i++; continue; }
    if (c === "|") { out.push(cur.trim()); cur = ""; continue; }
    cur += c;
  }
  out.push(cur.trim());
  return out;
};
const isSep = (line: string) => /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/.test(line);

export function parseMarkdown(src: string): Block[] {
  const lines = src.replace(/\r\n?/g, "\n").split("\n");
  const out: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (/^```/.test(line)) {
      const buf: string[] = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) { buf.push(lines[i]); i++; }
      i++;
      out.push({ k: "pre", text: buf.join("\n") });
      continue;
    }
    const h = /^(#{1,6})\s+(.*)$/.exec(line);
    if (h) { out.push({ k: "h", lv: h[1].length, text: h[2].trim() }); i++; continue; }
    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { out.push({ k: "hr" }); i++; continue; }
    if (line.trim().startsWith("|") && i + 1 < lines.length && isSep(lines[i + 1])) {
      const head = splitRow(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].trim().startsWith("|")) { rows.push(splitRow(lines[i])); i++; }
      out.push({ k: "table", head, rows });
      continue;
    }
    if (/^\s*>/.test(line)) {
      const buf: string[] = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) { buf.push(lines[i].replace(/^\s*>\s?/, "")); i++; }
      out.push({ k: "quote", text: buf.join(" ") });
      continue;
    }
    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && (/^\s*[-*+]\s+/.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
        if (/^\s*[-*+]\s+/.test(lines[i])) items.push(lines[i].replace(/^\s*[-*+]\s+/, ""));
        else items[items.length - 1] += " " + lines[i].trim();
        i++;
      }
      out.push({ k: "ul", items });
      continue;
    }
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && (/^\s*\d+[.)]\s+/.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
        if (/^\s*\d+[.)]\s+/.test(lines[i])) items.push(lines[i].replace(/^\s*\d+[.)]\s+/, ""));
        else items[items.length - 1] += " " + lines[i].trim();
        i++;
      }
      out.push({ k: "ol", items });
      continue;
    }
    const buf: string[] = [line.trim()];
    i++;
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|\s*[-*+]\s+|\s*\d+[.)]\s+|\s*>|\s*\|)/.test(lines[i])
      && !/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(lines[i])) { buf.push(lines[i].trim()); i++; }
    out.push({ k: "p", text: buf.join(" ") });
  }
  return out;
}

// 行内：`code`、**粗体**、[文字](http 链接)；其余一律纯文本（React 自动转义）。
export function Inline({ text }: { text: string }): ReactNode {
  const parts: ReactNode[] = [];
  const re = /`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let n = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    if (m[1] != null) parts.push(<code key={n++}>{m[1]}</code>);
    else if (m[2] != null) parts.push(<strong key={n++}>{m[2]}</strong>);
    else parts.push(<a key={n++} href={m[4]} target="_blank" rel="noopener noreferrer">{m[3]}</a>);
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return <>{parts}</>;
}

const ROW_CAP = 120;   // 大表先出前 120 行（几百 KB 的声明首屏不卡）；过滤或点「显示全部」再全出

function TableBlock({ b, q }: { b: Extract<Block, { k: "table" }>; q: string }) {
  const [all, setAll] = useState(false);
  const rows = q ? b.rows.filter((r) => r.join(" ").toLowerCase().includes(q)) : b.rows;
  if (q && !rows.length) return null;
  const shown = all || q ? rows : rows.slice(0, ROW_CAP);
  return (
    <div className="oss-tbl-wrap">
      <table className="oss-tbl">
        <thead><tr>{b.head.map((c, i) => <th key={i}><Inline text={c} /></th>)}</tr></thead>
        <tbody>{shown.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}><Inline text={c} /></td>)}</tr>)}</tbody>
      </table>
      {!q && !all && rows.length > ROW_CAP && (
        <button type="button" className="oss-more" onClick={() => setAll(true)}>
          {t("显示全部")} · {rows.length}
        </button>
      )}
    </div>
  );
}

function DocView({ blocks, q }: { blocks: Block[]; q: string }) {
  return (
    <div className="oss-doc">
      {blocks.map((b, i) => {
        switch (b.k) {
          case "h": {
            const lv = Math.min(4, Math.max(1, b.lv));
            const Tag = (["h2", "h2", "h3", "h4"] as const)[lv - 1];
            return <Tag key={i} className={`oss-h${lv}`}><Inline text={b.text} /></Tag>;
          }
          case "p": return <p key={i}><Inline text={b.text} /></p>;
          case "ul": return <ul key={i}>{b.items.map((x, j) => <li key={j}><Inline text={x} /></li>)}</ul>;
          case "ol": return <ol key={i}>{b.items.map((x, j) => <li key={j}><Inline text={x} /></li>)}</ol>;
          case "quote": return <blockquote key={i}><Inline text={b.text} /></blockquote>;
          case "pre": return <pre key={i}>{b.text}</pre>;
          case "hr": return <hr key={i} />;
          case "table": return <TableBlock key={i} b={b} q={q} />;
          default: return null;
        }
      })}
    </div>
  );
}

type Manifest = { product_version?: string; generated?: string };

function OssSheet({ onClose, initial }: { onClose: () => void; initial: LegalTab }) {
  const lang = useLang();
  const [tab, setTab] = useState<LegalTab>(initial);
  const [docs, setDocs] = useState<Record<string, { text?: string; err?: boolean }>>({});
  const [man, setMan] = useState<Manifest | null>(null);
  const [q, setQ] = useState("");
  const [copied, setCopied] = useState(false);
  const [deskMsg, setDeskMsg] = useState("");
  const file = legalFileFor(tab, lang);
  const desk = (window as any).qkDesktop;
  const canOpenLocal = !!(desk && typeof desk.openLegal === "function");

  useEffect(() => {
    let live = true;
    loadLegalDoc("manifest.json").then((s) => { if (live) { try { setMan(JSON.parse(s)); } catch { /* 没有版本信息照样能看 */ } } }).catch(() => { /* ignore */ });
    return () => { live = false; };
  }, []);
  useEffect(() => {
    if (docs[file]) return;
    let live = true;
    loadLegalDoc(file)
      .then((text) => { if (live) setDocs((d) => ({ ...d, [file]: { text } })); })
      .catch(() => { if (live) setDocs((d) => ({ ...d, [file]: { err: true } })); });
    return () => { live = false; };
  }, [file, docs]);

  const cur = docs[file];
  const blocks = useMemo(() => (cur?.text ? parseMarkdown(cur.text) : []), [cur?.text]);
  const hasTable = blocks.some((b) => b.k === "table");
  const ql = q.trim().toLowerCase();

  const copy = () => {
    if (!cur?.text) return;
    // await 复制结果——权限被拒时不再先亮「已复制」再抛未处理 rejection
    void copyText(cur.text).then((ok) => { if (ok) { setCopied(true); window.setTimeout(() => setCopied(false), 1600); } });
  };
  const openLocal = async (which: "electron" | "chromium") => {
    setDeskMsg("");
    try {
      const ok = await desk.openLegal(which);
      if (!ok) setDeskMsg(t("本机安装目录里没有找到这份许可文件"));
    } catch { setDeskMsg(t("本机安装目录里没有找到这份许可文件")); }
  };
  const sub = [man?.product_version ? `v${man.product_version}` : "", man?.generated ? `${t("生成于")} ${man.generated}` : ""].filter(Boolean).join(" · ");

  return (
    <QsModal onClose={onClose} width={860} label={t("开源许可")}>
      <div className="qs-modal-hd" style={{ borderBottom: "1px solid var(--qs-line)", flexWrap: "wrap" }}>
        <span className="qs-glyph" style={{ width: 40, height: 40, borderRadius: 10 }}><QsIcon name="book" size={20} /></span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 17, fontWeight: 600, lineHeight: "24px" }}>{t("开源许可")}</div>
          <div style={{ fontSize: 13, color: "var(--qs-ink3)", marginTop: 2 }}>
            {t("本产品使用的开源组件、许可义务与源码索取方式")}{sub ? ` · ${sub}` : ""}
          </div>
        </div>
        <QsX onClick={onClose} />
        <div className="qs-seg oss-tabs" role="tablist" style={{ flexBasis: "100%", marginTop: 4 }}>
          {TABS.map(([k, label]) => (
            <button key={k} type="button" role="tab" aria-selected={tab === k} className={tab === k ? "on" : undefined}
              onClick={() => { setTab(k); setQ(""); }}>{t(label)}</button>
          ))}
        </div>
      </div>
      <div className="qs-modal-bd oss-bd">
        <div className="oss-note">{t("Lucia 的源码（AGPL-3.0）")} <a href="https://github.com/estherqines87-pixel/lucia-agent" target="_blank" rel="noreferrer">https://github.com/estherqines87-pixel/lucia-agent</a></div>
        {lang === "ms" && <div className="oss-note">{t("法律文本只有中文与英文两版，此处显示英文版")}</div>}
        {tab === "notices" && canOpenLocal && (
          <div className="oss-local">
            <span>{t("桌面端运行环境的许可文件")}</span>
            <QsBtn sm icon="external" onClick={() => openLocal("electron")}>{t("Electron 许可")}</QsBtn>
            <QsBtn sm icon="external" onClick={() => openLocal("chromium")}>{t("Chromium 及其组件许可")}</QsBtn>
            {deskMsg && <span className="oss-warn">{deskMsg}</span>}
          </div>
        )}
        {hasTable && (
          <div className="oss-filter">
            <input className="qs-input" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("按组件名或许可证筛选表格")} aria-label={t("按组件名或许可证筛选表格")} />
          </div>
        )}
        {!cur && <div className="oss-state">{t("正在读取…")}</div>}
        {cur?.err && <div className="oss-state oss-warn">{t("暂时读不到这份文件。请稍后重试，或联系为你部署本系统的服务方索取。")}</div>}
        {cur?.text && <DocView blocks={blocks} q={ql} />}
      </div>
      <div className="qs-modal-ft">
        <QsBtn icon={copied ? "check" : "copy"} onClick={copy} disabled={!cur?.text}>{copied ? t("已复制") : t("复制全文")}</QsBtn>
        <span style={{ flex: 1 }} />
        <QsBtn kind="pri" onClick={onClose}>{t("完成")}</QsBtn>
      </div>
    </QsModal>
  );
}

/** 打开「开源许可」（组件声明 / GPL 书面要约 / 商标与免责声明·确定性·不调 AI）。 */
export function openOssLicenses(opts?: { tab?: LegalTab }): void {
  mountOverlay((close) => <OssSheet onClose={close} initial={opts?.tab || "notices"} />);
}
