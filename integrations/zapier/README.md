# Lucia · Zapier 应用 / Lucia for Zapier

把企业**自己那套 Lucia** 接进 Zapier：动作 = Lucia 开放接口 `/v1` 的能力；触发器 = Lucia 的事件（REST Hook）。
所有权限、受管制品不报价、审批只能由人批、按积分计费，都在 Lucia 那边照旧执行——这里只是把请求转过去。

## 内容
| 类型 | key | 对应接口 |
|---|---|---|
| 认证 | custom（Lucia 地址 + 接口钥匙 `lk_…` + 可选回调签名密钥 `whsec_…`） | 测试连接 `GET /v1/me` |
| 动作 | `ask` 问 AI 同事 | `POST /v1/ask` |
| 动作 | `kb_search` 知识库检索 | `POST /v1/kb/search` |
| 动作 | `doc_extract` 单据识别（下载文件 → multipart 上传，超 5MB 自动异步） | `POST /v1/doc/extract` |
| 动作 | `translate` 翻译 | `POST /v1/translate` |
| 动作 | `approval_create` 建审批单 | `POST /v1/approvals` |
| 动作 | `content_check` 发布前检查 | `POST /v1/content/check` |
| 动作 | `price_lookup` 查价 | `POST /v1/price/lookup` |
| 查找 | `find_approval` / `find_job` | `GET /v1/approvals/{id}` / `GET /v1/jobs/{id}` |
| 触发器 | `job_finished` / `approval_decided` / `inquiry_created` | `POST /v1/hooks` 订阅、`DELETE /v1/hooks/{id}` 取消、`GET /v1/hooks/sample` 样例 |

触发器收到回调时：填了回调签名密钥就校验 `X-Lucia-Signature`（HMAC-SHA256·5 分钟内），不对的丢弃。回调不带结果正文，任务结果用「Find Job」去取。
「新询盘」事件只有编号 / 档位 / 分数 / 来源（不带客户联系方式与原话），要钥匙开通 `inquiry.events` 且代表老板或经理的账号。

## 离线单测
```bash
cd integrations/zapier && node --test test/*.test.js     # 不需要装 zapier-platform-core，不连网
```
仓库的 pytest（`poc_pharma/tests/unit/test_c5_integrations.py`）有 node 时会顺带跑它，并核对这里用到的每个 `/v1` 路径都真实存在。

## 发布（需要服务方的 Zapier 开发者账号·本仓库不发布）
1. 服务方注册 Zapier 开发者账号（Zapier Platform），本机 `npm i -g zapier-platform-cli`，`zapier login`。
2. `cd integrations/zapier && npm install && zapier test`（会真装 `zapier-platform-core`）。
3. `zapier register "Lucia"` → `zapier push`；私有测试用 `zapier users:add`。
4. 公开上架要过 Zapier 的审核（应用说明、隐私政策地址、测试账号），审核材料见公司官网 `site/` 的隐私政策 / 服务条款。
5. 版本号改 `package.json` 的 `version`；Lucia 接口 `/v1` 只增不改，旧版应用照常能用。

注意：连接的是每家企业**自己的** Lucia 地址（私有化部署）；托管版暂未开放开放接口。
