'use strict';
// 触发器（REST Hook）：订阅 Lucia 开放接口的事件（POST /v1/hooks），事件发生时 Lucia 按签名回调发到 Zapier 给的地址。
// 回调里不带结果正文（任务结果用「Find Job」去取）。填了回调签名密钥就逐条校验签名，不对的丢弃。
const http = require('../lib/http');

function hookTrigger({ key, event, noun, label, description, idField }) {
  return {
    key, noun,
    display: { label, description },
    operation: {
      type: 'hook',
      performSubscribe: async (z, bundle) => http.call(z, bundle, 'POST', '/v1/hooks', { event, url: bundle.targetUrl }),
      performUnsubscribe: async (z, bundle) => {
        const id = bundle.subscribeData && bundle.subscribeData.hook_id;
        return http.call(z, bundle, 'DELETE', '/v1/hooks/' + encodeURIComponent(String(id || '')));
      },
      perform: (z, bundle) => {
        const secret = bundle.authData && bundle.authData.hook_secret;
        if (secret) {
          const raw = (bundle.rawRequest && bundle.rawRequest.content) || '';
          const sig = http.headerOf((bundle.rawRequest && bundle.rawRequest.headers) || {}, 'X-Lucia-Signature');
          if (!http.verifySignature(secret, raw, sig)) return [];   // 签名不对 / 太旧：丢弃
        }
        const p = bundle.cleanedRequest || {};
        if (p.event && p.event !== event) return [];
        return [{ id: String(p[idField] || ''), ...p }];
      },
      performList: async (z, bundle) => {
        const j = await http.call(z, bundle, 'GET', '/v1/hooks/sample?event=' + encodeURIComponent(event));
        return (j.samples || []).map((s) => ({ id: String(s[idField] || ''), ...s }));
      },
      sample: { id: '1', event },
    },
  };
}

const jobFinished = hookTrigger({ key: 'job_finished', event: 'job.finished', noun: 'Job', idField: 'job_id',
  label: 'Job Finished', description: 'Triggers when an async job created with this key finishes.' });
const approvalDecided = hookTrigger({ key: 'approval_decided', event: 'approval.decided', noun: 'Approval Request',
  idField: 'ticket_id', label: 'Approval Decided', description: 'Triggers when an approval request created with this key is approved or rejected.' });
const inquiryCreated = hookTrigger({ key: 'inquiry_created', event: 'inquiry.created', noun: 'Inquiry', idField: 'inquiry_id',
  label: 'New Inquiry', description: 'Triggers when a new inquiry arrives (ID, grade and source only — no customer contact details).' });

module.exports = { jobFinished, approvalDecided, inquiryCreated, hookTrigger };
