# n8n-nodes-lucia · Lucia 的 n8n 社区节点

把企业**自己那套 Lucia** 接进 n8n：
- **Lucia** 节点：问 AI 同事 / 知识库检索 / 单据识别（二进制文件 multipart·超 5MB 自动异步）/ 翻译 / 建审批单 / 查审批单 / 发布前检查 / 查价 / 查任务——
  每个操作就是 Lucia 开放接口 `/v1` 的一个接口；
- **Lucia Trigger** 节点：任务做完 / 审批有结果 / 新询盘（REST Hook：激活时 `POST /v1/hooks`，停用时 `DELETE /v1/hooks/{hook_id}`）；
  填了回调签名密钥就校验 `X-Lucia-Signature`（HMAC-SHA256·5 分钟内），不对的不触发；回调不带结果正文，任务结果用 Get Job 去取；
- **Lucia API** 凭证：Lucia 地址（只许 https）+ 接口钥匙（Lucia「设置 → 开放接口」建·只显示一次）+ 可选回调签名密钥；测试连接调 `GET /v1/me`。

权限、受管制品不报价、审批只能由人批、按积分计费，全在 Lucia 那边照旧执行。

## 目录
| 路径 | 说明 | 状态 |
|---|---|---|
| `lib/requests.ts` | 纯函数：操作 → 请求、订阅 / 取消、签名校验、multipart | **离线单测通过**（`node --test test/*.test.ts`·Node 22.6+ 直接跑 TS）；strict 类型检查通过 |
| `credentials/LuciaApi.credentials.ts` | 凭证类型 | **未构建验证**（要 `n8n-workflow` 才能编译） |
| `nodes/Lucia/Lucia.node.ts` | 动作节点 | **未构建验证** |
| `nodes/LuciaTrigger/LuciaTrigger.node.ts` | 触发节点 | **未构建验证** |

本仓库**不往 frontend 加任何依赖**，也没有安装 `n8n-workflow`；节点文件按 n8n 社区节点的标准写法写成，但没在本机编译过、没在真实 n8n 里跑过。

## 构建与试用（需要联网装依赖·在仓库外做）
```bash
cd integrations/n8n
npm install            # 装 n8n-workflow / typescript / @types/node（devDependencies）
npm run build          # tsc → dist/
npm test               # 离线单测
# 本机试：在 ~/.n8n/custom 里 npm link 这个包，重启 n8n，节点面板里搜 Lucia
```

## 发布（需要服务方的 npm 账号·本仓库不发布）
1. 去掉 `package.json` 里的 `"private": true`，确定许可证（社区节点通常 MIT）后 `npm publish`（包名 `n8n-nodes-lucia`，关键字 `n8n-community-node-package`）。
2. 用户在 n8n「Settings → Community Nodes」输入包名安装。
3. 想进 n8n 官方「已验证节点」要另外提交审核。
4. Lucia 接口 `/v1` 只增不改，旧版节点照常能用。
注意：连接的是每家企业**自己的** Lucia 地址（私有化部署）；托管版暂未开放开放接口。
