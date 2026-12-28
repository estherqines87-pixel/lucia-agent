// 离线单测（node --test·Node 22.6+ 直接跑 TS·不需要 n8n-workflow）：请求怎么拼、订阅 / 取消、签名校验、multipart。
import test from 'node:test';
import assert from 'node:assert';
import { createHmac } from 'node:crypto';
import { buildMultipart, buildRequest, docMode, findHook, normalizeBase, OPERATIONS, subscribeRequest, unsubscribeRequest,
  verifySignature } from '../lib/requests.ts';

test('每个操作对到真实的 /v1 接口', () => {
  const want: Record<string, [string, string]> = {
    ask: ['POST', '/v1/ask'], kbSearch: ['POST', '/v1/kb/search'], translate: ['POST', '/v1/translate'],
    createApproval: ['POST', '/v1/approvals'], getApproval: ['GET', '/v1/approvals/12'], checkContent: ['POST', '/v1/content/check'],
    lookupPrice: ['POST', '/v1/price/lookup'], getJob: ['GET', '/v1/jobs/job_1'],
  };
  for (const [op, [m, p]] of Object.entries(want)) {
    const r = buildRequest(op, { ticketId: 12, jobId: 'job_1', message: 'x', query: 'q', text: 't', title: 'a', body: 'b', productId: 'P1' });
    assert.deepStrictEqual([r.method, r.path], [m, p], op);
  }
  assert.ok(OPERATIONS.includes('recogniseDocument'));
  assert.throws(() => buildRequest('dropTable', {}));
});

test('空字段不发、金额转数字、外部单号改名', () => {
  assert.deepStrictEqual(buildRequest('ask', { message: 'hi', conversation: '', agent: 'aria' }).body, { message: 'hi', agent: 'aria' });
  assert.deepStrictEqual(buildRequest('createApproval', { title: 'T', amount: '25', externalRef: 'OA-1' }).body,
    { title: 'T', amount: 25, external_ref: 'OA-1' });
});

test('地址只许 https；订阅 / 取消走 /v1/hooks；按事件 + 地址找已有订阅', () => {
  assert.strictEqual(normalizeBase('https://x.example.com//'), 'https://x.example.com');
  assert.throws(() => normalizeBase('http://x'));
  assert.deepStrictEqual(subscribeRequest('job.finished', 'https://n8n.example.com/w'),
    { method: 'POST', path: '/v1/hooks', body: { event: 'job.finished', url: 'https://n8n.example.com/w' } });
  assert.throws(() => subscribeRequest('x', 'https://a'));
  assert.deepStrictEqual(unsubscribeRequest('hook_1'), { method: 'DELETE', path: '/v1/hooks/hook_1' });
  assert.strictEqual(findHook([{ hook_id: 'h1', event: 'job.finished', url: 'u' }], 'job.finished', 'u'), 'h1');
  assert.strictEqual(findHook([{ hook_id: 'h1', event: 'job.finished', url: 'u' }], 'approval.decided', 'u'), '');
});

test('签名校验：对的通过，改一个字 / 太旧 / 缺头都不过', () => {
  const secret = 'whsec_t';
  const body = '{"event":"job.finished","job_id":"job_1"}';
  const t = 1_800_000_000;
  const mac = createHmac('sha256', secret).update(`${t}.`).update(body).digest('hex');
  assert.ok(verifySignature(secret, body, `t=${t},v1=${mac}`, t + 10));
  assert.ok(!verifySignature(secret, body + ' ', `t=${t},v1=${mac}`, t + 10));
  assert.ok(!verifySignature(secret, body, `t=${t},v1=${mac}`, t + 3600));
  assert.ok(!verifySignature(secret, body, '', t));
  assert.ok(!verifySignature('', body, `t=${t},v1=${mac}`, t));
});

test('multipart 拼装与大文件异步', () => {
  const mp = buildMultipart({ doc_type: 'invoice', mode: 'sync', skip: '' }, { name: 'a"b.png', data: Buffer.from('IMG') });
  const s = mp.body.toString('utf8');
  assert.match(mp.contentType, /^multipart\/form-data; boundary=/);
  assert.ok(s.includes('name="doc_type"\r\n\r\ninvoice') && !s.includes('name="skip"') && s.includes('filename="a%22b.png"') && s.includes('IMG'));
  assert.strictEqual(docMode(10), 'sync');
  assert.strictEqual(docMode(6 * 1024 * 1024), 'async');
});
