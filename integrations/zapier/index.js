'use strict';
// Lucia 的 Zapier 应用（Zapier Platform CLI 结构）。发布要服务方的 Zapier 开发者账号——本仓库只放定义与离线单测，不发布。
const authentication = require('./authentication');
const http = require('./lib/http');
const creates = require('./creates');
const searches = require('./searches');
const triggers = require('./triggers');

function platformVersion() {
  try { return require('zapier-platform-core').version; } catch (e) { return '15.19.0'; }   // 离线单测时没装也能加载
}

const byKey = (list) => Object.fromEntries(list.map((x) => [x.key, x]));

module.exports = {
  version: require('./package.json').version,
  platformVersion: platformVersion(),
  authentication,
  beforeRequest: [http.addAuth],
  afterResponse: [http.handleErrors],
  triggers: byKey(Object.values(triggers).filter((x) => x && x.key)),
  creates: byKey(Object.values(creates)),
  searches: byKey(Object.values(searches)),
};
