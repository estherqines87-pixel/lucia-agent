'use strict';
// 认证：企业在 Lucia「设置 → 开放接口」建的接口钥匙（lk_…）+ 这家企业自己那套 Lucia 的地址。
// 回调签名密钥（whsec_…·建钥匙时一起显示）选填：填了就校验每个触发器收到的回调签名，不对就丢弃。
const http = require('./lib/http');

module.exports = {
  type: 'custom',
  fields: [
    { key: 'base_url', label: 'Lucia address', required: true, type: 'string',
      helpText: 'Your own Lucia address, e.g. https://lucia.example.com (https only).' },
    { key: 'api_key', label: 'API key', required: true, type: 'password',
      helpText: 'Create it in Lucia: Settings → Open API. It is shown only once.' },
    { key: 'hook_secret', label: 'Callback signing secret (optional)', required: false, type: 'password',
      helpText: 'Shown together with the key. If set, every trigger payload must carry a valid signature.' },
  ],
  test: async (z, bundle) => http.call(z, bundle, 'GET', '/v1/me'),
  connectionLabel: (z, bundle) => {
    const j = bundle.inputData || {};
    return (j.key && j.key.name) || 'Lucia';
  },
};
