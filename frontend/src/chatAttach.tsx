// 对话中枢附件：拖放 / 「+」选文件 / 粘贴 共用一条上传路。
// 2.0 对话中枢（LiquidChat）与旧版（ChatHub）都用这一个钩子——两边行为一致，不再各写一套。
// 纯逻辑在 chatDrop.ts（node 对拍）；这里只管状态、提示文字与放置提示的样子。
import { useEffect, useRef, useState, type ClipboardEvent as RClipboardEvent, type DragEvent as RDragEvent } from "react";
import { api, chatChunkDeps, chatUploads } from "./api";
import { fmtSize, pastedFiles, planUploads, readDrop } from "./chatDrop";
import { desktopSource, uploadChunked, webSource, type UpSource, type UpView } from "./chunkUpload";
import { hasFiles } from "./dropGuard";
import { getLang, t, td, tf } from "./i18n";

// 单请求上传：与后端 dashboard_api 的单文件上限（DASH_UPLOAD_MAX_MB 默认 100）/ 一次最多 10 个对齐；
// 一批总量压在 80MB（经 Cloudflare 单请求上限 100MB·多个文件一起传时原来会整批被拒）
export const SINGLE_MAX = 100 * 1024 * 1024;
export const BATCH_FILES = 10;
export const BATCH_BYTES = 80 * 1024 * 1024;
// 超过这个大小才去问服务端「大文件分片」开没开（真正的门槛以服务端 big_at 为准）
const BIG_PROBE = 64 * 1024 * 1024;

// 大文件分片续传（10-4）：服务端开没开 / 门槛 / 现在最多能收多大（按服务器暂存盘余量与企业配额现算）——缓存 60 秒；
// 旧后端没有这个接口（404）→ 记 5 分钟、按原来的 100MB 上限走
type Limits = { enabled: boolean; big_at: number; chunk_size: number; single_max: number; max_bytes: number; reason?: string };
let _lim: { at: number; v: Limits | null } | null = null;
async function chatLimits(): Promise<Limits | null> {
  const now = Date.now();
  if (_lim && now - _lim.at < (_lim.v ? 60_000 : 300_000)) return _lim.v;
  let v: Limits | null = null;
  try { v = (await chatUploads.limits()) as Limits; } catch { v = null; }
  _lim = { at: now, v };
  return v;
}

/** 一个正在分片上传 / 读取的大文件（界面一行：进度 + 取消 / 继续）。 */
export type BigUp = {
  k: string; name: string; size: number; frac: number; bps: number;
  phase: "wait" | "send" | "verify" | "read" | "paused" | "error"; err: string; kind: string; sid?: string;
};
const VIDEO_EXT = /\.(mp4|mov|m4v|avi|mkv|webm|wmv|flv|mpg|mpeg|ts|mts|m2ts|mxf|3gp|3g2|insv|lrv|vob|dv|ogv)$/i;
const AUDIO_EXT = /\.(mp3|wav|m4a|aac|ogg|oga|opus|flac|amr|awb|wma|aif|aiff|caf|m4b|3ga|spx|weba)$/i;
const kindOf = (f: { name?: string; type?: string }) => {
  const n = String(f?.name || ""), ty = String(f?.type || "");
  return ty.startsWith("video/") || VIDEO_EXT.test(n) ? "video" : ty.startsWith("audio/") || AUDIO_EXT.test(n) ? "audio" : "file";
};

export type AttachOpts = {
  demo: boolean;
  /** 当前会话号（只做原件留存的登记·可空） */
  conv: () => string | undefined;
  /** 识别好的附件（多模态块 + 派生文字）→ 放进待发 */
  onItems: (items: any[]) => void;
  hint: (msg: string, ms?: number) => void;
  /** 旧版对话中枢（ChatHub）：根容器平时不接鼠标（底下是沉浸首页），文件拖进窗口时才「武装」成整块放置区 */
  arm?: boolean;
};

// 几个文件名连起来（中文用顿号·英 / 马用逗号）
const joinNames = (xs: string[]) => xs.filter(Boolean).join(getLang() === "zh" ? "、" : ", ");
const names = (fs: Array<{ name?: string }>) => joinNames(fs.map((f) => String(f?.name || "")));
const joinNotes = (xs: string[]) => xs.filter(Boolean).join(getLang() === "zh" ? "；" : "; ");

export function useChatAttach(o: AttachOpts) {
  const oRef = useRef(o);
  oRef.current = o;
  const alive = useRef(true);
  const [busy, setBusy] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [bigs, setBigs] = useState<BigUp[]>([]);
  const [armed, setArmed] = useState(false);
  const dragTimer = useRef<number>(0);
  // 大文件的取消开关 / 上传源 / 桌面端文件凭证 / 服务端阶段——不放进渲染状态
  const ctrls = useRef(new Map<string, AbortController>());
  const srcs = useRef(new Map<string, { src: UpSource; fid?: string; mime: string }>());
  const stages = useRef(new Map<string, string>());
  const sids = useRef(new Map<string, string>());   // 服务端上传编号（异步回调里读·不靠渲染快照）
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      window.clearTimeout(dragTimer.current);
      // 离开对话中枢：停下正在传的（服务端那次上传留着——再拖一次同一个文件会接着传，24 小时内有效）
      ctrls.current.forEach((c) => { try { c.abort(); } catch { /* ignore */ } });
      ctrls.current.clear();
    };
  }, []);
  // arm：文件拖进窗口（任意位置）就武装、拖出窗口 / 放下 / 按 Esc 停了 400ms 就解除（dragover 悬停期间持续触发）
  useEffect(() => {
    if (!o.arm) return;
    let tm = 0;
    const on = (e: DragEvent) => {
      if (!hasFiles(e.dataTransfer)) return;
      setArmed(true);
      window.clearTimeout(tm);
      tm = window.setTimeout(() => { if (alive.current) setArmed(false); }, 400);
    };
    const off = () => { window.clearTimeout(tm); setArmed(false); };
    window.addEventListener("dragenter", on);
    window.addEventListener("dragover", on);
    window.addEventListener("drop", off);
    window.addEventListener("dragend", off);
    return () => {
      window.clearTimeout(tm);
      window.removeEventListener("dragenter", on);
      window.removeEventListener("dragover", on);
      window.removeEventListener("drop", off);
      window.removeEventListener("dragend", off);
    };
  }, [o.arm]);
  const upd = (k: string, p: Partial<BigUp>) => { if (alive.current) setBigs((xs) => xs.map((x) => (x.k === k ? { ...x, ...p } : x))); };
  const forgetGrant = (k: string) => {
    const fid = srcs.current.get(k)?.fid;
    srcs.current.delete(k); stages.current.delete(k); ctrls.current.delete(k); sids.current.delete(k);
    if (fid) { try { (window as any).qkDesktop?.files?.forget?.(fid); } catch { /* ignore */ } }
  };

  // 拖进 / 选中的文件 → 上传源：桌面端能拿到本地路径的交给主进程直读（读片与整文件校验都在本机算·不占界面内存）
  const sourceOf = async (f: File): Promise<{ src: UpSource; fid?: string }> => {
    const dk: any = (window as any).qkDesktop;
    if (dk?.files?.fromDropped) {
      try { const it = await dk.files.fromDropped(f); if (it?.fid) return { src: desktopSource(dk, it), fid: it.fid }; } catch { /* 退回网页读法 */ }
    }
    return { src: webSource(f) };
  };

  // 一个大文件：分片续传（新建或接着上次）→ 服务端核对 + 读取（视频抽画面、转写声音）→ 附件进待发
  const runBig = async (k: string, existing?: string) => {
    const s = srcs.current.get(k); if (!s) return;
    const ctrl = new AbortController();
    ctrls.current.set(k, ctrl);
    upd(k, { phase: "send", err: "" });
    const onView = (v: UpView) => {
      if (!v) return;
      if (v.id) { sids.current.set(k, v.id); upd(k, { sid: v.id }); }
      if (v.stage) stages.current.set(k, v.stage);
      if (v.kind) upd(k, { kind: v.kind });
    };
    try {
      const r = await uploadChunked(s.src, chatChunkDeps({ mime: s.mime, conv: oRef.current.conv() },
        (sid) => { sids.current.set(k, sid); upd(k, { sid }); }, onView), {
        existing: existing ? ({ id: existing } as UpView) : null, signal: ctrl.signal,
        onProgress: (p) => upd(k, {
          frac: p.total ? p.sent / p.total : 0, bps: p.bps,
          phase: p.phase === "send" ? "send" : (stages.current.get(k) === "read" ? "read" : "verify"),
        }),
      });
      let item = r.item;
      if (!item && r.upload?.id) item = (await chatUploads.get(r.upload.id))?.item;   // 上次已读完、这次直接认回
      if (!alive.current) return;
      if (item) {
        oRef.current.onItems([item]);
        if (item.note) oRef.current.hint(td(item.note), 7000);
      }
      setBigs((xs) => xs.filter((x) => x.k !== k));
      forgetGrant(k);
    } catch (e: any) {
      ctrls.current.delete(k);
      if (!alive.current || !srcs.current.has(k)) return;          // 用户点了取消 / 已离开
      const st = Number(e?.status || 0);
      let why = String(e?.detail || "");
      // 并行的几片里，服务端已经因为别的原因把这次上传标失败了（比如第一片按内容看不是视频）：这一片报 404/409——取服务端写下的原因
      const sid = sids.current.get(k);
      if ((st === 404 || st === 409) && sid) {
        try { const v = await chatUploads.get(sid); if (v?.upload?.error) why = String(v.upload.error); } catch { /* 取不到就用原来的 */ }
      }
      if (!alive.current || !srcs.current.has(k)) return;
      if (e?.name === "AbortError") upd(k, { phase: "paused", err: "" });
      else if (st === 0 || (st >= 500 && st !== 507)) upd(k, { phase: "paused", err: t("网络中断，已暂停") });
      else upd(k, { phase: "error", err: td(why) || tf("「{x}」没传上去，请重试", { x: s.src.name }) });
    }
  };
  // 几个大文件：先都列出来（排队中），再一个一个传（每个文件内部 3 片并行）——不同时抢上行带宽
  const addBigs = async (fs: File[]): Promise<void> => {
    const keys: string[] = [];
    for (const f of fs) {
      const k = `${f.name}:${f.size}:${Math.random().toString(36).slice(2)}`;
      srcs.current.set(k, { ...(await sourceOf(f)), mime: f.type || "" });
      keys.push(k);
      if (alive.current) setBigs((xs) => [...xs, { k, name: f.name, size: f.size, frac: 0, bps: 0, phase: "wait", err: "", kind: kindOf(f) }]);
    }
    for (const k of keys) { if (!alive.current) return; await runBig(k); }
  };
  /** 取消一个大文件：停下、删掉服务端那次上传（传了一半的当场删；读取中的停下、结果不要）。 */
  const cancelBig = (k: string) => {
    const sid = sids.current.get(k) || bigs.find((x) => x.k === k)?.sid;
    try { ctrls.current.get(k)?.abort(); } catch { /* ignore */ }
    forgetGrant(k);
    setBigs((xs) => xs.filter((x) => x.k !== k));
    if (sid) chatUploads.cancel(sid).catch(() => { /* 过期了也没关系 */ });
  };
  /** 暂停（断网）后继续：只补缺的片。 */
  const resumeBig = (k: string) => {
    const row = bigs.find((x) => x.k === k);
    if (!row || (row.phase !== "paused" && row.phase !== "error")) return;
    void runBig(k, row.phase === "paused" ? (sids.current.get(k) || row.sid) : undefined);
  };

  const uploadBatch = async (files: File[]): Promise<void> => {
    const r = await api.upload(files, oRef.current.conv());
    const items = Array.isArray(r?.files) ? r.files : [];
    if (alive.current && items.length) oRef.current.onItems(items);
    const notes = items.map((x: any) => x?.note).filter(Boolean).map((x: any) => td(x));
    if (notes.length) oRef.current.hint(joinNotes(notes), 7000);
  };

  /** 「+」选中的 / 拖进来的 / 粘贴的文件 → 上传识别。folders=拖进来的文件夹名（只提示不展开）。 */
  const addFiles = async (list: FileList | File[] | null, folders: string[] = []): Promise<void> => {
    const { demo, hint } = oRef.current;
    const files = Array.from(list || []);
    const notes: string[] = [];
    if (folders.length) notes.push(tf("「{x}」是文件夹——对话框只收文件，请打开文件夹选中要发的文件再拖进来", { x: joinNames(folders) }));
    if (!files.length) { if (notes.length) hint(joinNotes(notes), 8000); return; }
    if (demo) { hint(t("演示模式暂不支持发文件，请登录后使用")); return; }
    // 有大文件才去问服务端：大文件分片开没开、现在最多能收多大（按服务器暂存盘余量与企业配额现算）
    const lim = files.some((f) => f.size > BIG_PROBE) ? await chatLimits() : null;
    const bigOn = !!lim?.enabled;
    const plan = planUploads(files, {
      batchFiles: BATCH_FILES, batchBytes: BATCH_BYTES, singleMax: SINGLE_MAX,
      bigAt: bigOn ? Math.max(1, Number(lim!.big_at) || BIG_PROBE) : 0, bigMax: bigOn ? Math.max(0, Number(lim!.max_bytes) || 0) : 0,
    });
    if (plan.empty.length) notes.push(tf("「{x}」是空文件，没有发送", { x: names(plan.empty) }));
    for (const f of plan.tooBig) {
      if (bigOn && f.size > SINGLE_MAX) {
        // 服务端收大文件，但此刻放不下（暂存盘余量 / 本公司正在传的总量）——如实说能收多大，不假装收下
        notes.push(tf("「{x}」有 {y}，服务器现在最多能收 {z}——请稍后再发，或剪短 / 压缩后再发",
          { x: f.name, y: fmtSize(f.size), z: fmtSize(Number(lim!.max_bytes) || 0) }));
      } else {
        notes.push(tf("「{x}」超过 {y}，没有发送——请压缩或拆分后再发", { x: f.name, y: fmtSize(SINGLE_MAX) }));
      }
    }
    if (notes.length) hint(joinNotes(notes), 9000);
    const bigRuns = plan.big.length ? addBigs(plan.big) : Promise.resolve();
    if (plan.batches.length) {
      setBusy((n) => n + 1);
      try {
        for (const b of plan.batches) await uploadBatch(b);
      } catch (e: any) {
        hint(e?.status === 402 ? t("积分不足，请到「我的积分」充值后再传附件") : td(e?.detail || t("附件上传失败，请重试")), 6000);
      } finally {
        if (alive.current) setBusy((n) => Math.max(0, n - 1));
      }
    }
    await bigRuns;
  };

  // 放置区：dragover 会在悬停期间持续触发——每次续 300ms，停了（拖出去 / 按 Esc 取消）自己收起，不会闪
  const keep = () => {
    setDragging(true);
    window.clearTimeout(dragTimer.current);
    dragTimer.current = window.setTimeout(() => { if (alive.current) setDragging(false); }, 300);
  };
  const dropBind = {
    "data-qk-dropzone": "chat",
    onDragEnter: (e: RDragEvent<HTMLElement>) => { if (!hasFiles(e.dataTransfer)) return; e.preventDefault(); keep(); },
    onDragOver: (e: RDragEvent<HTMLElement>) => {
      if (!hasFiles(e.dataTransfer)) return;
      e.preventDefault();
      try { e.dataTransfer.dropEffect = "copy"; } catch { /* ignore */ }
      keep();
    },
    onDragLeave: (e: RDragEvent<HTMLElement>) => {
      const to = e.relatedTarget as Node | null;
      if (to && e.currentTarget.contains(to)) return;   // 在放置区里面换了个元素：不算离开
      window.clearTimeout(dragTimer.current);
      setDragging(false);
    },
    onDrop: (e: RDragEvent<HTMLElement>) => {
      if (!hasFiles(e.dataTransfer)) return;
      e.preventDefault();
      window.clearTimeout(dragTimer.current);
      setDragging(false);
      const pick = readDrop(e.dataTransfer);   // 必须在事件里同步读
      void addFiles(pick.files, pick.folders);
    },
  };

  // 粘贴（挂在输入框上＝只在输入框聚焦时生效）：剪贴板里有截图 / 复制的文件 → 走同一条上传路；普通文字粘贴照旧
  const onPaste = (e: RClipboardEvent<HTMLElement>) => {
    const fs = pastedFiles(e.clipboardData);
    if (!fs.length) return;
    e.preventDefault();
    void addFiles(fs);
  };

  // 「附件还在传 / 读」：小文件那批 + 排队 / 正在传 / 正在核对读取的大文件（暂停 / 出错的不挡发送——它们不会随这条消息走）
  const bigActive = bigs.some((b) => b.phase === "wait" || b.phase === "send" || b.phase === "verify" || b.phase === "read");
  return { uploading: busy > 0 || bigActive, smallBusy: busy > 0, armed, dragging, addFiles, dropBind, onPaste, bigs, cancelBig, resumeBig };
}

// ── 放置提示（2.0 白色瓷面 / 像素：一张平面白卡 + 紫色虚线 + 像素「往上传」图标·不做立体感·无吉祥物）──
const ICON = [
  "....#....",
  "...###...",
  "..#####..",
  "....#....",
  "....#....",
  "#...#...#",
  "#.......#",
  "#########",
];
function PixelUp({ on, off }: { on: string; off: string }) {
  const S = 4, P = 6;
  return (
    <svg width={ICON[0].length * P - (P - S)} height={ICON.length * P - (P - S)} aria-hidden="true" style={{ display: "block", margin: "0 auto 14px" }}>
      {ICON.flatMap((row, y) => row.split("").map((c, x) => (
        <rect key={`${x}-${y}`} x={x * P} y={y * P} width={S} height={S} fill={c === "#" ? on : off} />
      )))}
    </svg>
  );
}

export function DropVeil({ show, dark }: { show: boolean; dark?: boolean }) {
  if (!show) return null;
  return (
    <div aria-hidden="true" style={{ position: "absolute", inset: 0, zIndex: 60, pointerEvents: "none", display: "flex", alignItems: "center",
      justifyContent: "center", borderRadius: 20, background: dark ? "rgba(22,20,30,.62)" : "rgba(244,244,247,.84)",
      animation: "qkDropIn .16s ease both" }}>
      <div style={{ padding: "26px 40px 24px", borderRadius: 20, textAlign: "center", maxWidth: "min(440px, 86%)",
        background: dark ? "rgba(40,36,52,.92)" : "#ffffff", border: `1.5px dashed ${dark ? "rgba(196,181,253,.7)" : "#a78bfa"}` }}>
        <PixelUp on={dark ? "#c4b5fd" : "#7c3aed"} off={dark ? "rgba(255,255,255,.08)" : "#ece8f7"} />
        <div style={{ fontSize: 16, fontWeight: 600, color: dark ? "#f2eefc" : "#1d1b26" }}>{t("松手就发给同事")}</div>
        <div style={{ fontSize: 13, marginTop: 6, color: dark ? "rgba(242,238,252,.66)" : "#6b6878" }}>
          {t("图片、视频、录音、文档都可以，一次能放好几个")}
        </div>
      </div>
      <style>{"@keyframes qkDropIn{from{opacity:0}to{opacity:1}}@media (prefers-reduced-motion: reduce){[aria-hidden][style*=qkDropIn]{animation:none!important}}"}</style>
    </div>
  );
}

// ── 大文件进度（10-4）：一行一个文件——名字 · 大小 · 像素进度条 · 状态 · 继续 / 取消（白色平面·像素格·无立体感）──
function PxBar({ frac, on, off }: { frac: number; on: string; off: string }) {
  const N = 24, S = 4, P = 6;
  const lit = Math.max(0, Math.min(N, Math.floor((Number(frac) || 0) * N + 1e-9)));
  return (
    <svg width={N * P - (P - S)} height={S} aria-hidden="true" style={{ display: "block", flex: "0 0 auto" }}>
      {Array.from({ length: N }, (_, i) => <rect key={i} x={i * P} y={0} width={S} height={S} fill={i < lit ? on : off} />)}
    </svg>
  );
}
export function bigStatus(u: BigUp): string {
  if (u.phase === "wait") return t("排队中");
  if (u.phase === "send") {
    const pct = Math.min(99, Math.floor((u.frac || 0) * 100));
    return tf("正在上传 {p}%", { p: pct }) + (u.bps > 0 ? ` · ${fmtSize(u.bps)}/s` : "");
  }
  if (u.phase === "verify") return t("正在核对文件…");
  if (u.phase === "read") return u.kind === "video" ? t("正在读取视频：抽画面、转写声音…") : u.kind === "audio" ? t("正在转写录音…") : t("正在读取文件…");
  if (u.phase === "paused") return u.err || t("已暂停");
  return u.err;
}
export function BigUploads({ list, onCancel, onResume, dark }: {
  list: BigUp[]; onCancel: (k: string) => void; onResume: (k: string) => void; dark?: boolean;
}) {
  if (!list.length) return null;
  const ink = dark ? "#f2eefc" : "#1d1b26", ink3 = dark ? "rgba(242,238,252,.6)" : "#6b6878";
  const btn = { fontSize: 12, padding: "3px 10px", borderRadius: 8, cursor: "pointer", flex: "0 0 auto",
    background: dark ? "rgba(255,255,255,.06)" : "#fff", color: ink, border: `1px solid ${dark ? "rgba(255,255,255,.16)" : "#d9d5e3"}` } as const;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6, padding: "0 2px 8px" }}>
      {list.map((u) => (
        <div key={u.k} role="status" style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 12.5, padding: "7px 12px", borderRadius: 12,
          background: dark ? "rgba(40,36,52,.72)" : "#ffffff", border: `1px solid ${dark ? "rgba(255,255,255,.12)" : "#ebe9f1"}`, color: ink }}>
          <span style={{ minWidth: 0, maxWidth: "34%", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={u.name}>{u.name}</span>
          <span style={{ color: ink3, flex: "0 0 auto" }}>{fmtSize(u.size)}</span>
          <PxBar frac={u.phase === "verify" || u.phase === "read" ? 1 : u.frac} on={u.phase === "error" ? "#d6453a" : (dark ? "#c4b5fd" : "#7c3aed")} off={dark ? "rgba(255,255,255,.08)" : "#ece8f7"} />
          <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
            color: u.phase === "error" ? "#c2392f" : ink3 }} title={bigStatus(u)}>{bigStatus(u)}</span>
          {(u.phase === "paused" || u.phase === "error") && (
            <button type="button" style={btn} onClick={() => onResume(u.k)}>{u.phase === "paused" ? t("继续") : t("重试")}</button>
          )}
          <button type="button" style={btn} onClick={() => onCancel(u.k)}>{t("取消")}</button>
        </div>
      ))}
    </div>
  );
}
