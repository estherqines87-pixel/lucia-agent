'use strict';
// 手拼 multipart/form-data（不另加依赖·离线可测）。fields：普通字段；file：{field, name, contentType, data: Buffer}
const crypto = require('crypto');

function buildMultipart(fields, file) {
  const boundary = '----LuciaZapier' + crypto.randomBytes(12).toString('hex');
  const chunks = [];
  const esc = (s) => String(s).replace(/"/g, '%22').replace(/[\r\n]/g, ' ');
  for (const [k, v] of Object.entries(fields || {})) {
    if (v === undefined || v === null || v === '') continue;
    chunks.push(Buffer.from(`--${boundary}\r\nContent-Disposition: form-data; name="${esc(k)}"\r\n\r\n${String(v)}\r\n`, 'utf8'));
  }
  if (file) {
    chunks.push(Buffer.from(`--${boundary}\r\nContent-Disposition: form-data; name="${esc(file.field || 'file')}"; filename="${esc(file.name || 'file')}"\r\n` +
      `Content-Type: ${file.contentType || 'application/octet-stream'}\r\n\r\n`, 'utf8'));
    chunks.push(Buffer.isBuffer(file.data) ? file.data : Buffer.from(file.data || ''));
    chunks.push(Buffer.from('\r\n', 'utf8'));
  }
  chunks.push(Buffer.from(`--${boundary}--\r\n`, 'utf8'));
  return { body: Buffer.concat(chunks), contentType: 'multipart/form-data; boundary=' + boundary };
}

module.exports = { buildMultipart };
