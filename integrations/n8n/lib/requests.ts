// 纯函数（不依赖 n8n-workflow·离线可测）：每个操作 → Lucia 开放接口 /v1 的请求；回调签名校验；multipart 拼装。
// 只用可擦除的 TS 语法（node --test 直接跑这个文件）。
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';

export type LuciaRequest = { method: 'GET' | 'POST' | 'DELETE'; path: string; body?: Record<string, unknown> };

export const OPERATIONS = ['ask', 'kbSearch', 'translate', 'createApproval', 'getApproval', 'checkContent', 'lookupPrice',
  'getJob', 'recogniseDocument'] as const;
export const EVENTS = ['job.finished', 'approval.decided', 'inquiry.created'] as const;

const clean = (o: Record<string, unknown>): Record<string, unknown> =>
  Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== ''));

export function normalizeBase(raw: string): string {
  const s = String(raw || '').trim().replace(/\/+$/, '');
  if (!/^https:\/\//i.test(s)) throw new Error('Lucia address must start with https://');
  return s;
}

export function buildRequest(operation: string, p: Record<string, unknown>): LuciaRequest {
  switch (operation) {
    case 'ask':
      return { method: 'POST', path: '/v1/ask', body: clean({ message: p.message, conversation: p.conversation, agent: p.agent }) };
    case 'kbSearch':
      return { method: 'POST', path: '/v1/kb/search', body: { query: p.query } };
    case 'translate':
      return { method: 'POST', path: '/v1/translate', body: { text: p.text, to: p.to || 'en' } };
    case 'createApproval':
      return { method: 'POST', path: '/v1/approvals', body: clean({ title: p.title, detail: p.detail, reason: p.reason,
        amount: p.amount === undefined || p.amount === '' ? undefined : Number(p.amount), currency: p.currency,
        external_ref: p.externalRef }) };
    case 'getApproval':
      return { method: 'GET', path: '/v1/approvals/' + encodeURIComponent(String(p.ticketId)) };
    case 'checkContent':
      return { method: 'POST', path: '/v1/content/check', body: clean({ title: p.title, body: p.body, lang: p.lang }) };
    case 'lookupPrice':
      return { method: 'POST', path: '/v1/price/lookup', body: clean({ product_id: p.productId, customer_id: p.customerId }) };
    case 'getJob':
      return { method: 'GET', path: '/v1/jobs/' + encodeURIComponent(String(p.jobId)) };
    default:
      throw new Error('Unknown operation: ' + operation);
  }
}

export function subscribeRequest(event: string, url: string): LuciaRequest {
  if (!(EVENTS as readonly string[]).includes(event)) throw new Error('Unknown event: ' + event);
  return { method: 'POST', path: '/v1/hooks', body: { event, url } };
}

export function unsubscribeRequest(hookId: string): LuciaRequest {
  return { method: 'DELETE', path: '/v1/hooks/' + encodeURIComponent(String(hookId || '')) };
}

export function findHook(list: Array<{ hook_id: string; event: string; url: string }>, event: string, url: string): string {
  const h = (list || []).find((x) => x.event === event && x.url === url);
  return h ? h.hook_id : '';
}

// 回调签名：X-Lucia-Signature: t=<秒>,v1=hex(HMAC-SHA256(secret, "<t>.<原始请求体>"))；超过 maxAgeSec（默认 300）算太旧
export function verifySignature(secret: string, rawBody: string | Buffer, header: string, nowSec?: number, maxAgeSec = 300): boolean {
  if (!secret || !header) return false;
  const parts: Record<string, string> = {};
  for (const seg of String(header).split(',')) {
    const i = seg.indexOf('=');
    if (i > 0) parts[seg.slice(0, i).trim()] = seg.slice(i + 1).trim();
  }
  if (!parts.t || !parts.v1 || !/^[0-9a-f]+$/i.test(parts.v1)) return false;
  const now = nowSec === undefined ? Math.floor(Date.now() / 1000) : nowSec;
  if (Math.abs(now - Number(parts.t)) > maxAgeSec) return false;
  const body = Buffer.isBuffer(rawBody) ? rawBody : Buffer.from(String(rawBody || ''), 'utf8');
  const mac = createHmac('sha256', secret).update(parts.t + '.').update(body).digest();
  const got = Buffer.from(parts.v1, 'hex');
  return got.length === mac.length && timingSafeEqual(got, mac);
}

export function buildMultipart(fields: Record<string, string>, file: { name: string; data: Buffer; contentType?: string }):
  { body: Buffer; contentType: string } {
  const boundary = '----LuciaN8n' + randomBytes(12).toString('hex');
  const esc = (s: string) => String(s).replace(/"/g, '%22').replace(/[\r\n]/g, ' ');
  const chunks: Buffer[] = [];
  for (const [k, v] of Object.entries(fields)) {
    if (v === undefined || v === null || v === '') continue;
    chunks.push(Buffer.from(`--${boundary}\r\nContent-Disposition: form-data; name="${esc(k)}"\r\n\r\n${v}\r\n`, 'utf8'));
  }
  chunks.push(Buffer.from(`--${boundary}\r\nContent-Disposition: form-data; name="file"; filename="${esc(file.name || 'document')}"\r\n` +
    `Content-Type: ${file.contentType || 'application/octet-stream'}\r\n\r\n`, 'utf8'));
  chunks.push(file.data, Buffer.from(`\r\n--${boundary}--\r\n`, 'utf8'));
  return { body: Buffer.concat(chunks), contentType: 'multipart/form-data; boundary=' + boundary };
}

export function docMode(size: number): 'sync' | 'async' {
  return size > 5 * 1024 * 1024 ? 'async' : 'sync';
}
