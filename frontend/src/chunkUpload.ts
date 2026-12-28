// 大文件分片断点续传（专业视频全做·G1「素材进来」）。协议（后端 poc_pharma/shared/content_upload.py·
// content_upload_api.py）：建上传 POST /uploads {name,size,fp,source} → 按片号 POST /uploads/{id}/chunks/{i}（原始字节·
// 每片 ≤ 90MB 过 Cloudflare）→ 收尾 POST /uploads/{id}/complete {sha256: 整个文件} → 后台核对与入库 → 轮询 GET
// /uploads/{id} 到 done/failed。断网/关页面后再选同一个文件：同一个指纹（名字+大小+修改时间）后端认回原来那次，只补缺的
// 片。本文件只管「怎么传」（纯逻辑·网络与读文件都由调用方注入）——node 直接跑它做对拍（test_v1020_upload）。
import { Sha256 } from "./sha256";

export type UpView = {
  id: string; label?: string; size: number; chunk_size: number; n_chunks: number; received_ranges: number[][];
  received_bytes: number; state: string; error?: string; media_id?: string; source?: string; fp?: string;
  progress?: number; kind?: string; fmt_label?: string; expires_at?: number | null; created_at?: string | null;
  stage?: string;   // 对话中枢大文件：verify=核对整文件 / read=读取（抽画面·转写）
};
/** 一个要传的文件：网页=浏览器 File（按需切片读，不整个读进内存）；桌面端=主进程按凭证读本地文件。 */
export type UpSource = {
  name: string; size: number; lastModified: number; kind: "web" | "desktop";
  read: (offset: number, length: number) => Promise<Uint8Array>;
  /** 桌面端：主进程原生算整文件 sha256（快）；网页端没有 → 边读边用 Sha256 算 */
  sha256?: (onDone?: (bytes: number) => void) => Promise<string>;
};
export type UpDeps = {
  create: (b: { name: string; size: number; fp: string; source: string }) => Promise<UpView>;
  get: (id: string) => Promise<{ upload: UpView; draft?: any; item?: any }>;   // item：对话中枢大文件读完的附件
  chunk: (id: string, index: number, data: Uint8Array, sha: string, onLoaded: (n: number) => void, signal?: AbortSignal) => Promise<void>;
  complete: (id: string, sha256: string) => Promise<{ upload: UpView }>;
  /** 逐片校验值（WebCrypto·可选；没有就不带·后端照样收） */
  digest?: (data: Uint8Array) => Promise<string>;
  sleep?: (ms: number) => Promise<void>;
};
export type UpProgress = { phase: "send" | "verify"; sent: number; total: number; bps: number };

// 可以自动重试的：断网(0)/超时/这一片坏了或不完整(422)/限流/服务端临时错误；磁盘满(507)、上传已过期(404)、状态不对(409) 不重试
export const UP_RETRY_STATUS = (st: number): boolean => st === 0 || st === 408 || st === 422 || st === 429 || (st >= 500 && st !== 507);

/** 文件指纹：名字+大小+修改时间 → 32 位十六进制（只含安全字符·后端原样存、原样比）。 */
export function fileFp(name: string, size: number, lastModified: number): string {
  return new Sha256().update(new TextEncoder().encode(`${size}:${lastModified}:${name}`)).hex().slice(0, 32);
}

export function rangesToSet(r: number[][] | null | undefined): Set<number> {
  const s = new Set<number>();
  for (const x of r || []) { if (Array.isArray(x) && x.length === 2) for (let i = x[0]; i <= x[1]; i++) s.add(i); }
  return s;
}

export class UploadError extends Error {
  status: number; detail: string;
  constructor(status: number, detail: string) { super(detail || `HTTP ${status}`); this.status = status; this.detail = detail; }
}

/** 传一个文件（新建或接着上次）。成功 → 返回最后一次 GET 的结果（含 draft）；失败/取消抛错（取消=AbortError）。 */
export async function uploadChunked(src: UpSource, deps: UpDeps, o: {
  existing?: UpView | null; onProgress?: (p: UpProgress) => void; signal?: AbortSignal;
  concurrency?: number; retries?: number; pollMs?: number;
} = {}): Promise<{ upload: UpView; draft?: any; item?: any }> {
  const sleep = deps.sleep || ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
  const conc = Math.max(1, Math.min(6, o.concurrency ?? 3));
  const retries = o.retries ?? 6;
  const aborted = () => { if (o.signal?.aborted) { const e: any = new Error("aborted"); e.name = "AbortError"; throw e; } };
  let up: UpView = o.existing?.id ? (await deps.get(o.existing.id)).upload
    : await deps.create({ name: src.name, size: src.size, fp: fileFp(src.name, src.size, src.lastModified), source: src.kind });
  if (up.state === "failed") throw new UploadError(409, up.error || "");
  if (Number(up.size) !== src.size) throw new UploadError(409, "");

  let t0 = Date.now(), b0 = 0;
  let bps = 0;
  const report = (phase: UpProgress["phase"], sent: number) => {
    const now = Date.now();
    if (now - t0 >= 1500) { bps = Math.max(0, (sent - b0) * 1000 / (now - t0)); t0 = now; b0 = sent; }
    o.onProgress?.({ phase, sent: Math.min(sent, src.size), total: src.size, bps });
  };

  if (up.state === "receiving") {
    for (let round = 0; round < 3; round++) {
      const have = rangesToSet(up.received_ranges);
      const n = up.n_chunks, cs = up.chunk_size;
      const len = (i: number) => Math.min(cs, src.size - i * cs);
      let sent = 0;
      have.forEach((i) => { sent += len(i); });
      b0 = sent;
      const loaded = new Map<number, number>();
      const cur = () => { let x = sent; loaded.forEach((v) => { x += v; }); return x; };
      const native = src.sha256 ? src.sha256() : null;
      native?.catch(() => { /* 结果在收尾时 await（那时再抛） */ });
      const hasher = native ? null : new Sha256();
      const inflight = new Set<Promise<void>>();
      let failure: any = null;

      const sendOne = async (i: number, data: Uint8Array) => {
        const sha = deps.digest ? await deps.digest(data).catch(() => "") : "";
        for (let a = 0; ; a++) {
          aborted();
          try {
            await deps.chunk(up.id, i, data, sha, (b) => { loaded.set(i, b); report("send", cur()); }, o.signal);
            loaded.delete(i); sent += data.length; report("send", cur());
            return;
          } catch (e: any) {
            loaded.delete(i);
            aborted();
            const st = Number(e?.status || 0);
            if (!UP_RETRY_STATUS(st) || a >= retries) throw e;
            await sleep(Math.min(30000, 1000 * 2 ** a));
          }
        }
      };

      for (let i = 0; i < n; i++) {
        aborted();
        if (failure) throw failure;
        const need = !have.has(i);
        if (!need && !hasher) continue;                  // 桌面端整文件校验另算：已传的片不用再读
        const data = await src.read(i * cs, len(i));
        if (data.length !== len(i)) throw new UploadError(0, "");
        if (hasher) await hasher.updateAsync(data);
        if (!need) { report("send", cur()); continue; }
        while (inflight.size >= conc) { await Promise.race(inflight); if (failure) throw failure; }
        const p: Promise<void> = sendOne(i, data).catch((e) => { failure = failure || e; })
          .finally(() => { inflight.delete(p); });
        inflight.add(p);
      }
      await Promise.all(inflight);
      if (failure) throw failure;
      const whole = native ? await native : hasher!.hex();
      try {
        up = (await deps.complete(up.id, whole)).upload;
        break;
      } catch (e: any) {
        if (Number(e?.status) !== 409 || round >= 2) throw e;   // 缺片（并发里有片没落上）：重读一次进度把缺的补上
        up = (await deps.get(up.id)).upload;
        if (up.state !== "receiving") break;
      }
    }
  }
  let last: { upload: UpView; draft?: any; item?: any } = { upload: up };
  for (;;) {
    if (last.upload.state === "done") return last;
    if (last.upload.state === "failed") throw new UploadError(409, last.upload.error || "");
    aborted();
    report("verify", Number(last.upload.progress || 0));
    await sleep(o.pollMs ?? 1500);
    last = await deps.get(up.id);
  }
}

/** 浏览器 File → 上传源（按需切片读·不把整个文件读进内存）。 */
export function webSource(f: File): UpSource {
  return {
    name: f.name, size: f.size, lastModified: f.lastModified || 0, kind: "web",
    read: async (off, len) => new Uint8Array(await f.slice(off, off + len).arrayBuffer()),
  };
}

/** 桌面端主进程给的文件凭证 → 上传源（读与整文件校验都在主进程按凭证做）。 */
export function desktopSource(dk: any, it: { fid: string; name: string; size: number; lastModified: number }): UpSource {
  return {
    name: it.name, size: it.size, lastModified: it.lastModified || 0, kind: "desktop",
    read: async (off, len) => new Uint8Array(await dk.files.read(it.fid, off, len)),
    sha256: () => dk.files.sha256(it.fid),
  };
}
