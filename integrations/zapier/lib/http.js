'use strict';
// 共用：钥匙认证、地址拼接、统一错误（Lucia 开放接口回包：成功 {ok:true,...}，失败 {ok:false,error:{code,message}}）。
// 不依赖 zapier-platform-core（离线单测用假 z 跑）。

const crypto = require('crypto');

function baseUrl(bundle) {
  const raw = String((bundle.authData && bundle.authData.base_url) || '').trim().replace(/\/+$/, '');
  if (!/^https:\/\//i.test(raw)) {
    throw new Error('Lucia address must start with https://');
  }
  return raw;
}

function url(bundle, path) {
  return baseUrl(bundle) + path;
}

// beforeRequest：每个请求带钥匙（Authorization: Bearer lk_…）
function addAuth(request, z, bundle) {
  const key = String((bundle.authData && bundle.authData.api_key) || '').trim();
  request.headers = request.headers || {};
  if (key) request.headers.Authorization = 'Bearer ' + key;
  return request;
}

// afterResponse：失败一律抛出 Lucia 给的人话（不吞错）
function handleErrors(response, z) {
  if (response.status >= 400) {
    let msg = 'Lucia returned HTTP ' + response.status;
    let code = 'http_' + response.status;
    try {
      const j = typeof response.json === 'object' && response.json ? response.json : JSON.parse(response.content || '{}');
      if (j && j.error) {
        msg = j.error.message || msg;
        code = j.error.code || code;
      }
    } catch (e) { /* 不是 JSON：用通用说明 */ }
    if (response.status === 401) throw new z.errors.Error(msg, 'AuthenticationError', 401);   // 钥匙不对 / 作废：连接要重配
    throw new z.errors.Error(msg, code, response.status);
  }
  return response;
}

async function call(z, bundle, method, path, body) {
  const resp = await z.request({ method, url: url(bundle, path), body: body === undefined ? undefined : body,
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' } });
  return resp.json !== undefined ? resp.json : JSON.parse(resp.content || '{}');
}

// 回调签名校验：X-Lucia-Signature: t=<秒>,v1=hex(HMAC-SHA256(secret, "<t>.<原始请求体>"))；maxAgeSec 防重放
function verifySignature(secret, rawBody, header, nowSec, maxAgeSec) {
  if (!secret || !header) return false;
  const parts = {};
  String(header).split(',').forEach((p) => { const i = p.indexOf('='); if (i > 0) parts[p.slice(0, i).trim()] = p.slice(i + 1).trim(); });
  if (!parts.t || !parts.v1) return false;
  const now = nowSec === undefined ? Math.floor(Date.now() / 1000) : nowSec;
  if (Math.abs(now - Number(parts.t)) > (maxAgeSec || 300)) return false;
  const mac = crypto.createHmac('sha256', secret).update(parts.t + '.').update(Buffer.isBuffer(rawBody) ? rawBody : Buffer.from(String(rawBody || ''), 'utf8')).digest('hex');
  const a = Buffer.from(mac, 'hex');
  const b = Buffer.from(parts.v1, 'hex');
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

function headerOf(headers, name) {
  const want = String(name).toLowerCase();
  for (const [k, v] of Object.entries(headers || {})) {
    const kk = String(k).toLowerCase().replace(/^http-/, '');
    if (kk === want) return Array.isArray(v) ? v[0] : v;
  }
  return '';
}

module.exports = { baseUrl, url, addAuth, handleErrors, call, verifySignature, headerOf };
