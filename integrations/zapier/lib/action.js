'use strict';
// 生成「动作」定义的小工厂：一个 /v1 接口 = 一个 Zapier create（或 search）。
const http = require('./http');

function makeCreate({ key, noun, label, description, inputFields, path, method, body, sample }) {
  return {
    key, noun,
    display: { label, description },
    operation: {
      inputFields,
      perform: async (z, bundle) => http.call(z, bundle, method || 'POST', typeof path === 'function' ? path(bundle) : path,
        body ? body(bundle.inputData || {}) : undefined),
      sample,
    },
  };
}

module.exports = { makeCreate };
