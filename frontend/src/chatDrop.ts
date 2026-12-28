// 对话中枢拖放 / 粘贴 / 分批上传的纯逻辑。不碰界面、不碰网络：给 chatAttach.tsx 用，node 直接跑它做对拍（
// test_b10_chat_drop）。

export type DropPick = {
  files: File[];
  /** 拖进来的文件夹名字（对话框只收文件——说清楚，不静默丢） */
  folders: string[];
};

/** 放下时的 DataTransfer → 文件 + 文件夹名。必须在 drop 事件里同步调用（事件过后 items 就读不到了）。
 *  Chromium / Safari / Firefox 都有 webkitGetAsEntry：能认出文件夹；没有 items 的老浏览器退回 files。 */
export function readDrop(dt: any): DropPick {
  const out: DropPick = { files: [], folders: [] };
  if (!dt) return out;
  const items = dt.items;
  if (items && typeof items.length === "number" && items.length) {
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      if (!it || it.kind !== "file") continue;
      let en: any = null;
      try { en = typeof it.webkitGetAsEntry === "function" ? it.webkitGetAsEntry() : null; } catch { en = null; }
      if (en && en.isDirectory) { out.folders.push(String(en.name || "")); continue; }
      const f = typeof it.getAsFile === "function" ? it.getAsFile() : null;
      if (f) out.files.push(f);
    }
    return out;
  }
  const fs = dt.files;
  if (fs && typeof fs.length === "number") for (let i = 0; i < fs.length; i++) if (fs[i]) out.files.push(fs[i]);
  return out;
}

export type PlanOpts = {
  /** 单个请求一起传的文件数上限（与后端 _UPLOAD_MAX_FILES 一致） */
  batchFiles: number;
  /** 单个请求一起传的总字节上限（经 Cloudflare 单请求 100MB·留余量） */
  batchBytes: number;
  /** 单请求上传的单文件上限（后端 DASH_UPLOAD_MAX_MB） */
  singleMax: number;
  /** 超过这个大小走分片续传（服务端不支持 / 没开 = 0） */
  bigAt: number;
  /** 分片续传单文件上限（按服务器磁盘余量与企业配额现算·0 = 不支持） */
  bigMax: number;
};
export type Plan = {
  /** 小文件：分成若干批，每批一个请求 */
  batches: File[][];
  /** 大文件：一个一个分片续传 */
  big: File[];
  /** 太大（服务端不支持大文件 / 超过磁盘与配额）：如实告诉用户，不传 */
  tooBig: File[];
  /** 空文件（0 字节·也可能是没认出来的文件夹）：不传，说清楚 */
  empty: File[];
};

/** 一次拖进 / 选中 / 粘贴的文件 → 怎么传。顺序保持用户给的顺序。 */
export function planUploads(files: ArrayLike<File>, o: PlanOpts): Plan {
  const p: Plan = { batches: [], big: [], tooBig: [], empty: [] };
  let cur: File[] = [], curBytes = 0;
  const flush = () => { if (cur.length) p.batches.push(cur); cur = []; curBytes = 0; };
  for (let i = 0; i < files.length; i++) {
    const f = files[i];
    if (!f) continue;
    const n = Number(f.size) || 0;
    if (n <= 0) { p.empty.push(f); continue; }
    if (o.bigAt > 0 && n > o.bigAt) {
      if (o.bigMax > 0 && n <= o.bigMax) p.big.push(f); else p.tooBig.push(f);
      continue;
    }
    if (n > o.singleMax) { p.tooBig.push(f); continue; }
    if (cur.length && (cur.length >= o.batchFiles || curBytes + n > o.batchBytes)) flush();
    cur.push(f); curBytes += n;
  }
  flush();
  return p;
}

/** 给人看的大小（与内容中心 fmtSize 同口径：整数不带 .0·≥1TB 用 TB）。 */
export function fmtSize(n: number): string {
  const v = Math.max(0, Number(n) || 0);
  const num = (x: number) => (Math.abs(x - Math.round(x)) < 0.05 ? String(Math.round(x)) : x.toFixed(1));
  if (v >= 1024 ** 4) return `${num(v / 1024 ** 4)} TB`;
  if (v >= 1024 ** 3) return `${num(v / 1024 ** 3)} GB`;
  if (v >= 1024 ** 2) return `${Math.max(1, Math.round(v / 1024 ** 2))} MB`;
  return `${Math.max(1, Math.round(v / 1024))} KB`;
}

// ── 粘贴（10-3）：Ctrl+V / Cmd+V 粘贴截图或复制的文件 ──
// 截图 / 网页上复制的图片在剪贴板里都叫 image.png（连粘几张同名、对话里分不清）
const GENERIC_IMG = /^image\.(png|jpe?g|gif|webp|bmp|tiff?)$/i;
function isGenericImage(f: { name?: string; type?: string }): boolean {
  const n = String(f?.name || "");
  return GENERIC_IMG.test(n) || (!n && /^image\//i.test(String(f?.type || "")));
}
function shotName(f: { name?: string; type?: string }, now: Date, i: number): string {
  const ext = (String(f?.name || "").split(".").pop() || String(f?.type || "").split("/")[1] || "png").toLowerCase().replace("jpeg", "jpg");
  const p = (x: number) => String(x).padStart(2, "0");
  const stamp = `${now.getFullYear()}${p(now.getMonth() + 1)}${p(now.getDate())}-${p(now.getHours())}${p(now.getMinutes())}${p(now.getSeconds())}`;
  return `screenshot-${stamp}${i ? `-${i + 1}` : ""}.${ext}`;
}
function renamed(f: File, name: string): File {
  try { return new File([f], name, { type: f.type, lastModified: f.lastModified }); } catch { return f; }
}

/** 粘贴事件的 clipboardData → 要上传的文件；没有文件（普通文字粘贴）→ []（调用方别拦，照旧粘文字）。
 *  从表格 / 网页 / Word 复制一段文字时，剪贴板里常顺带一张「这段内容的截图」（名字叫 image.png）——
 *  有文字且文件全是这种截图 → 当文字粘贴，不把截图传上去。 */
export function pastedFiles(cd: any, now: Date = new Date()): File[] {
  if (!cd) return [];
  const out: File[] = [];
  const items = cd.items;
  if (items && typeof items.length === "number" && items.length) {
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      if (!it || it.kind !== "file" || typeof it.getAsFile !== "function") continue;
      const f = it.getAsFile();
      if (f) out.push(f);
    }
  } else if (cd.files && typeof cd.files.length === "number") {
    for (let i = 0; i < cd.files.length; i++) if (cd.files[i]) out.push(cd.files[i]);
  }
  if (!out.length) return [];
  let text = "";
  try { text = typeof cd.getData === "function" ? String(cd.getData("text/plain") || "") : ""; } catch { text = ""; }
  if (text.trim() && out.every(isGenericImage)) return [];
  let k = 0;
  return out.map((f) => (isGenericImage(f) ? renamed(f, shotName(f, now, k++)) : f));
}
