'use strict';
// 离线单测：假 z 记录请求，不连网、不需要 zapier-platform-core。运行：node --test test/*.test.js
const test = require('node:test');
const assert = require('node:assert');
const crypto = require('crypto');
const app = require('../index');
const http = require('../lib/http');
const { buildMultipart } = require('../lib/multipart');

class ZErr extends Error { constructor(msg, type, status) { super(msg); this.type = type; this.status = status; } }

function fakeZ(reply) {
  const calls = [];
  return {
    calls,
    errors: { Error: ZErr },
    request: async (opts) => { calls.push(opts); return reply ? reply(opts) : { status: 200, json: { ok: true } }; },
  };
}
const bundle = (inputData = {}, extra = {}) => ({ authData: { base_url: 'https://lucia.example.com/', api_key: 'lk_abc' }, inputData, ...extra });

test('结构：三个触发器 / 七个动作 / 两个查找，认证用钥匙并带 https 地址', () => {
  assert.deepStrictEqual(Object.keys(app.triggers).sort(), ['approval_decided', 'inquiry_created', 'job_finished']);
  assert.deepStrictEqual(Object.keys(app.creates).sort(),
    ['approval_create', 'ask', 'content_check', 'doc_extract', 'kb_search', 'price_lookup', 'translate']);
  assert.deepStrictEqual(Object.keys(app.searches).sort(), ['find_approval', 'find_job']);
  assert.strictEqual(app.authentication.type, 'custom');
  assert.ok(app.authentication.fields.find((f) => f.key === 'api_key' && f.type === 'password'));
});

test('beforeRequest 带 Bearer 钥匙；地址必须 https', () => {
  const r = http.addAuth({ headers: {} }, null, bundle());
  assert.strictEqual(r.headers.Authorization, 'Bearer lk_abc');
  assert.throws(() => http.baseUrl({ authData: { base_url: 'http://x' } }));
});

test('afterResponse：Lucia 的人话错误原样抛出，401 标成认证错', () => {
  const z = fakeZ();
  assert.throws(() => http.handleErrors({ status: 429, json: { ok: false, error: { code: 'rate_min', message: '太频繁' } } }, z),
    (e) => e.message === '太频繁' && e.type === 'rate_min' && e.status === 429);
  assert.throws(() => http.handleErrors({ status: 401, json: { ok: false, error: { code: 'bad_key', message: '钥匙不对' } } }, z),
    (e) => e.type === 'AuthenticationError');
});

test('动作：问 AI 同事 → POST /v1/ask，空字段不发', async () => {
  const z = fakeZ(() => ({ status: 200, json: { ok: true, reply: 'hi' } }));
  const out = await app.creates.ask.operation.perform(z, bundle({ message: '查订单', conversation: '', agent: 'atlas' }));
  assert.strictEqual(out.reply, 'hi');
  assert.strictEqual(z.calls[0].method, 'POST');
  assert.strictEqual(z.calls[0].url, 'https://lucia.example.com/v1/ask');
  assert.deepStrictEqual(z.calls[0].body, { message: '查订单', agent: 'atlas' });
});

test('动作：建审批单金额转数字；查价 / 检索 / 翻译 / 发布检查路径正确', async () => {
  const z = fakeZ();
  await app.creates.approval_create.operation.perform(z, bundle({ title: '采购', amount: '2500' }));
  assert.deepStrictEqual(z.calls[0].body, { title: '采购', amount: 2500 });
  for (const [k, path] of [['price_lookup', '/v1/price/lookup'], ['kb_search', '/v1/kb/search'], ['translate', '/v1/translate'],
    ['content_check', '/v1/content/check']]) {
    await app.creates[k].operation.perform(z, bundle({ product_id: 'P1', query: 'q', text: 't', body: 'b' }));
    assert.strictEqual(z.calls[z.calls.length - 1].url, 'https://lucia.example.com' + path, k);
  }
});

test('单据识别：下载文件后 multipart 上传，超 5MB 自动 async', async () => {
  const small = Buffer.from('PNGDATA');
  const z = fakeZ((o) => (o.raw ? { status: 200, content: small, buffer: async () => small } : { status: 200, json: { ok: true, record_id: 1 } }));
  const out = await app.creates.doc_extract.operation.perform(z, bundle({ file: 'https://files.example.com/a.png', doc_type: 'invoice', filename: 'a.png' }));
  assert.strictEqual(out.record_id, 1);
  const up = z.calls[1];
  assert.strictEqual(up.url, 'https://lucia.example.com/v1/doc/extract');
  assert.match(up.headers['Content-Type'], /^multipart\/form-data; boundary=/);
  const body = up.body.toString('utf8');
  assert.ok(body.includes('name="doc_type"\r\n\r\ninvoice') && body.includes('name="mode"\r\n\r\nsync') && body.includes('PNGDATA'));
  const mp = buildMultipart({ a: '1', skip: '' }, { name: 'x"y.pdf', data: Buffer.from('X') });
  assert.ok(!mp.body.toString().includes('name="skip"') && mp.body.toString().includes('filename="x%22y.pdf"'));
});

test('触发器：订阅 / 取消订阅走 /v1/hooks，样例取 /v1/hooks/sample', async () => {
  const z = fakeZ((o) => ({ status: 200, json: o.method === 'POST' ? { ok: true, hook_id: 'hook_1' } : { ok: true, samples: [{ event: 'job.finished', job_id: 'job_1' }] } }));
  const t = app.triggers.job_finished.operation;
  const sub = await t.performSubscribe(z, bundle({}, { targetUrl: 'https://hooks.zapier.com/abc' }));
  assert.strictEqual(sub.hook_id, 'hook_1');
  assert.deepStrictEqual(z.calls[0].body, { event: 'job.finished', url: 'https://hooks.zapier.com/abc' });
  await t.performUnsubscribe(z, bundle({}, { subscribeData: { hook_id: 'hook_1' } }));
  assert.strictEqual(z.calls[1].method, 'DELETE');
  assert.strictEqual(z.calls[1].url, 'https://lucia.example.com/v1/hooks/hook_1');
  const list = await t.performList(z, bundle());
  assert.strictEqual(list[0].id, 'job_1');
});

test('触发器：填了签名密钥就校验，不对 / 太旧的丢弃；事件名对不上也丢', () => {
  const secret = 'whsec_test';
  const body = JSON.stringify({ event: 'approval.decided', ticket_id: 5, status: 'approved' });
  const t = Math.floor(Date.now() / 1000);
  const mac = crypto.createHmac('sha256', secret).update(`${t}.`).update(body).digest('hex');
  const op = app.triggers.approval_decided.operation;
  const mk = (sig) => ({ authData: { hook_secret: secret }, cleanedRequest: JSON.parse(body),
    rawRequest: { content: body, headers: { 'Http-X-Lucia-Signature': sig } } });
  assert.strictEqual(op.perform(null, mk(`t=${t},v1=${mac}`))[0].id, '5');
  assert.deepStrictEqual(op.perform(null, mk(`t=${t},v1=${'0'.repeat(64)}`)), []);
  const old = t - 3600;
  const mac2 = crypto.createHmac('sha256', secret).update(`${old}.`).update(body).digest('hex');
  assert.deepStrictEqual(op.perform(null, mk(`t=${old},v1=${mac2}`)), []);
  assert.deepStrictEqual(app.triggers.job_finished.operation.perform(null, { authData: {}, cleanedRequest: JSON.parse(body) }), []);
});

test('认证测试调 GET /v1/me', async () => {
  const z = fakeZ(() => ({ status: 200, json: { ok: true, key: { name: 'OA' } } }));
  const j = await app.authentication.test(z, bundle());
  assert.strictEqual(z.calls[0].url, 'https://lucia.example.com/v1/me');
  assert.strictEqual(app.authentication.connectionLabel(z, { inputData: j }), 'OA');
});
