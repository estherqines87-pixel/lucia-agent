'use strict';
// 查找（searches）：查一张这把钥匙建的审批单 / 查一个异步任务。
const http = require('../lib/http');

const findApproval = {
  key: 'find_approval', noun: 'Approval Request',
  display: { label: 'Find Approval Request', description: 'Check the result of an approval request created by this key.' },
  operation: {
    inputFields: [{ key: 'ticket_id', label: 'Ticket ID', required: true, type: 'integer' }],
    perform: async (z, bundle) => {
      const j = await http.call(z, bundle, 'GET', '/v1/approvals/' + encodeURIComponent(String(bundle.inputData.ticket_id)));
      return [{ id: j.ticket_id, ...j }];
    },
    sample: { id: 123, ok: true, ticket_id: 123, status: 'approved' },
  },
};

const findJob = {
  key: 'find_job', noun: 'Job',
  display: { label: 'Find Job', description: 'Check an async job (transcription, large document, async ask).' },
  operation: {
    inputFields: [{ key: 'job_id', label: 'Job ID', required: true }],
    perform: async (z, bundle) => {
      const j = await http.call(z, bundle, 'GET', '/v1/jobs/' + encodeURIComponent(String(bundle.inputData.job_id)));
      return [{ id: j.job_id, ...j }];
    },
    sample: { id: 'job_0123456789abcdef01234567', ok: true, job_id: 'job_0123456789abcdef01234567', status: 'done' },
  },
};

module.exports = { findApproval, findJob };
