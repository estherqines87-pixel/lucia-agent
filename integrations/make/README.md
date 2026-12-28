# Lucia · Make 自定义应用 / Lucia custom app for Make

把企业**自己那套 Lucia** 接进 Make（原 Integromat）：模块 = Lucia 开放接口 `/v1` 的能力；即时触发器 = Lucia 的事件（REST Hook）。
权限、受管制品不报价、审批只能由人批、按积分计费，全在 Lucia 那边照旧执行——这里只是把请求转过去。

## 目录
- `makecomapp.json`：本地开发清单（Make 官方 VS Code 扩展「Make Apps Editor」的格式），列出所有组件与代码文件；
- `general/base.imljson`：公共部分——地址取连接里的 `base_url`、每个请求带 `Authorization: Bearer <钥匙>`、错误按 Lucia 回包的 `error.message` 显示、日志里抹掉钥匙；
- `connections/lucia_key/`：连接（Lucia 地址 + 接口钥匙），保存时调 `GET /v1/me` 校验；
- `modules/`：动作 `ask`、`translate`、`kb_search`、`doc_extract`（multipart 上传·超 5MB 自动异步）、`approval_create`、`content_check`、`price_lookup`，
  查找 `find_approval`、`find_job`，即时触发器 `watch_job_finished`、`watch_approval_decided`、`watch_inquiry_created`；
- `webhooks/`：三个事件的订阅（attach：`POST /v1/hooks` 带 Make 给的地址，存下 `hook_id`；detach：`DELETE /v1/hooks/{hook_id}`）；
- `groups.json`：模块分组。

每个订阅只订一个事件（服务端按事件分发）。回调不带结果正文——任务结果用「Find Job」去取；「新询盘」只有编号 / 档位 / 分数 / 来源。
Make 的即时触发器不方便校验 HMAC 签名：Make 生成的回调地址本身是随机的，且回调里没有业务正文；需要校验签名的企业请用自己的接收端。

## 校验
仓库的 pytest（`poc_pharma/tests/unit/test_c5_integrations.py`）核对：每个文件都是合法 JSON、用到的每个 `/v1` 路径都真实存在、不出现模型名厂商名。

## 发布（需要服务方的 Make 开发者账号·本仓库不发布）
1. 服务方在 Make 里开通自定义应用（Make → Custom apps → Create a new app，应用名 Lucia）。
2. VS Code 装 Make 官方「Make Apps Editor」扩展，登录服务方的 Make 账号，把本目录作为本地应用工程打开，用 `makecomapp.json` 部署到刚建的应用。
3. 在 Make 里用一家测试企业的 Lucia 地址与钥匙建连接，逐个模块试跑。
4. 要让所有 Make 用户能搜到，需要提交 Make 审核（应用说明、图标、隐私政策地址、测试账号）；只给自家客户用可以保持私有、按邀请链接分享。
5. Lucia 接口 `/v1` 只增不改，旧版应用照常能用。
注意：连接的是每家企业**自己的** Lucia 地址（私有化部署）；托管版暂未开放开放接口。
