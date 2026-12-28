'use strict';
// 动作（creates）：每个都是 Lucia 开放接口 /v1 的一个接口（权限 / 价格红线 / 审批 / 积分都在 Lucia 那边照旧）。
const http = require('../lib/http');
const { makeCreate } = require('../lib/action');
const { buildMultipart } = require('../lib/multipart');

const clean = (o) => Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== ''));

const ask = makeCreate({
  key: 'ask', noun: 'Answer', label: 'Ask an AI Colleague',
  description: 'Hand a request to an AI colleague in your Lucia, just like typing it in the chat hub.',
  inputFields: [
    { key: 'message', label: 'Message', required: true, type: 'text' },
    { key: 'conversation', label: 'Conversation ID', required: false, helpText: 'Reuse the same ID to continue a conversation.' },
    { key: 'agent', label: 'Colleague', required: false, choices: ['nova', 'aria', 'iris', 'atlas', 'esther', 'ann'] },
  ],
  path: '/v1/ask',
  body: (d) => clean({ message: d.message, conversation: d.conversation, agent: d.agent }),
  sample: { ok: true, reply: 'Customer C001 placed 2 orders this month.', conversation: 'erp1', attachments: [] },
});

const kbSearch = makeCreate({
  key: 'kb_search', noun: 'Result', label: 'Search Knowledge Base',
  description: 'Search your company knowledge base (confidential files never appear).',
  inputFields: [{ key: 'query', label: 'Query', required: true }],
  path: '/v1/kb/search',
  body: (d) => ({ query: d.query }),
  sample: { ok: true, hits: [{ source: 'Return policy.pdf', text: 'Returns are accepted within 7 days.', score: 0.91 }] },
});

const translate = makeCreate({
  key: 'translate', noun: 'Translation', label: 'Translate Text',
  description: 'Translate between Chinese and English / Malay.',
  inputFields: [
    { key: 'text', label: 'Text', required: true, type: 'text' },
    { key: 'to', label: 'Language', required: true, choices: ['en', 'ms'], default: 'en' },
  ],
  path: '/v1/translate',
  body: (d) => ({ text: d.text, to: d.to || 'en' }),
  sample: { ok: true, to: 'en', translation: 'The goods will ship tomorrow.' },
});

const approvalCreate = makeCreate({
  key: 'approval_create', noun: 'Approval Request', label: 'Create Approval Request',
  description: 'Submit an approval request in Lucia. Only people can approve it, inside Lucia.',
  inputFields: [
    { key: 'title', label: 'Title', required: true },
    { key: 'detail', label: 'Details', required: false, type: 'text' },
    { key: 'reason', label: 'Reason', required: false },
    { key: 'amount', label: 'Amount', required: false, type: 'number' },
    { key: 'currency', label: 'Currency', required: false },
    { key: 'external_ref', label: 'External reference', required: false },
  ],
  path: '/v1/approvals',
  body: (d) => clean({ title: d.title, detail: d.detail, reason: d.reason,
    amount: d.amount === undefined || d.amount === '' ? undefined : Number(d.amount), currency: d.currency, external_ref: d.external_ref }),
  sample: { ok: true, ticket_id: 123, status: 'pending' },
});

const contentCheck = makeCreate({
  key: 'content_check', noun: 'Check', label: 'Check Content Before Publishing',
  description: 'Check outgoing text for restricted-product prices, internal terms and absolute claims.',
  inputFields: [
    { key: 'title', label: 'Title', required: false },
    { key: 'body', label: 'Body', required: true, type: 'text' },
    { key: 'lang', label: 'Language', required: false, choices: ['zh', 'en', 'ms'], default: 'zh' },
  ],
  path: '/v1/content/check',
  body: (d) => clean({ title: d.title, body: d.body, lang: d.lang }),
  sample: { ok: true, publishable: true, blocked: [], warnings: [] },
});

const priceLookup = makeCreate({
  key: 'price_lookup', noun: 'Price', label: 'Look Up Price',
  description: 'Look up price tiers by product ID (restricted products never show a price).',
  inputFields: [
    { key: 'product_id', label: 'Product ID', required: true },
    { key: 'customer_id', label: 'Customer ID', required: false },
  ],
  path: '/v1/price/lookup',
  body: (d) => clean({ product_id: d.product_id, customer_id: d.customer_id }),
  sample: { ok: true, product_id: 'P001', applicable_price: 80, applicable_tier: 'wholesale' },
});

// 单据识别：Zapier 给的是文件地址 → 下载 → 按 multipart 交给 /v1/doc/extract（超过 5MB 自动用异步，回任务号）
const docExtract = {
  key: 'doc_extract', noun: 'Document',
  display: { label: 'Recognise Document', description: 'Turn a photo or scan of an invoice, delivery note, etc. into fields (saved for review in Lucia).' },
  operation: {
    inputFields: [
      { key: 'file', label: 'File', required: true, type: 'file' },
      { key: 'doc_type', label: 'Document type', required: true, helpText: 'One of the types listed by GET /v1/doc/types.' },
      { key: 'filename', label: 'File name', required: false },
    ],
    perform: async (z, bundle) => {
      const d = bundle.inputData || {};
      const fileResp = await z.request({ url: d.file, raw: true });
      const data = Buffer.from(typeof fileResp.buffer === 'function' ? await fileResp.buffer() : (fileResp.content || ''));
      const big = data.length > 5 * 1024 * 1024;
      const mp = buildMultipart({ doc_type: d.doc_type, mode: big ? 'async' : 'sync' },
        { field: 'file', name: d.filename || 'document', data });
      const resp = await z.request({ method: 'POST', url: http.url(bundle, '/v1/doc/extract'), body: mp.body,
        headers: { 'Content-Type': mp.contentType } });
      return resp.json !== undefined ? resp.json : JSON.parse(resp.content || '{}');
    },
    sample: { ok: true, record_id: 42, doc_type: 'invoice', fields: [{ label: 'Amount', value: '1000', status: 'ok' }] },
  },
};

module.exports = { ask, kbSearch, translate, approvalCreate, contentCheck, priceLookup, docExtract };
