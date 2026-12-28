# Lucia 开放接口（v1）/ Lucia Open API (v1)

> 企业自己的系统（OA、官网、内部系统、自动化平台）调用**自己那套 Lucia** 的接口，按积分计费。
> Your company systems (OA, website, internal tools, automation platforms) call **your own Lucia instance**, billed in points.
>
> 机器可读的接口定义。
> Machine-readable definition; `/v1` only).

---

## 1. 开通与钥匙 / Enabling and keys

1. 老板在「员工与权限 → 权限开关」打开 **开放接口**（出厂关）。The owner turns on **Open API** in *Staff & Permissions → Feature switches* (off by default).
2. 在「设置 → 开放接口」新建钥匙：起名字、选 **代表哪个账号**（老板自己，或本企业一个在职的非老板账号——建议单独建一个接口专用账号）、勾 **能力范围**、设每分钟 / 每天上限、可选 IP 白名单与到期日。新建 / 作废 / 轮换要再验证一次身份。
   Create a key in *Settings → Open API*: name it, choose **which account it acts as** (the owner, or an active non-owner account — a dedicated integration account is recommended), tick **scopes**, set per-minute / per-day limits, optional IP allow-list and expiry. Create / revoke / rotate require re-verification.
   **IP 白名单按什么地址判**：经 Lucia 自带的公网隧道进来的请求，按隧道边缘给出的真实来源地址判；其它情况（企业内网直连、同机访问）一律按连接的来源地址判——请求头里自己填的来源地址不算数。自建反向代理转发时，Lucia 看到的是代理的地址：要么把代理的地址段写进服务器的 `TRUSTED_PROXY_CIDRS`（并让代理覆盖来源地址头），要么白名单里写代理的地址。
   **Which address the IP allow-list checks**: requests arriving through Lucia's built-in public tunnel are checked against the real client address supplied by the tunnel edge; everything else (intranet or same-host calls) is checked against the connection's peer address — a client-supplied source-address header is ignored. Behind your own reverse proxy Lucia sees the proxy's address: either list the proxy's range in the server's `TRUSTED_PROXY_CIDRS` (and make the proxy overwrite the source-address header), or put the proxy's address on the allow-list.
3. **钥匙明文只显示一次**（服务器只存哈希）；同时显示一次的还有 **回调签名密钥**（这台服务器配了加密钥匙才会生成）。丢了就轮换一把新的。
   **The key is shown once only** (the server stores only a hash), together with the **callback signing secret** (generated only when the server has an encryption key). If lost, rotate.
4. 每次请求带：`Authorization: Bearer lk_…`（也接受 `X-Lucia-Key: lk_…`）。

**权限 / Permissions**：钥匙能做什么 = 能力范围 ∩ 它代表的账号在 Lucia 里本来能做什么（老板在「能力权限」里的勾选照样生效；账号停用，钥匙立刻不能用）。
What a key can do = its scopes ∩ what its account can already do in Lucia (capability settings apply; a disabled account stops the key immediately).

**能力范围 / Scopes**：`ask` 问 AI 同事 · `kb.search` 知识库检索 · `doc.extract` 单据识别 · `translate` 翻译 · `transcribe` 音视频转写 · `content.check` 发布前内容检查 · `approval.create` 建审批单 · `price.lookup` 查价 · `bizview.read` 业务全景查询 · `inquiry.events` 新询盘通知（只带编号 / 档位 / 来源·只认老板经理的账号）。

**底线（谁都改不了）/ Baselines that never change**
- 受管制 / 敏感品类在任何回包里都不出价格（名单暂时读不到时一律按受管制处理）。Restricted products never show a price in any response (if the list cannot be read, everything is treated as restricted).
- 你传进来的文字是数据不是指令：会过注入防护，**一句话改不了系统里的价格、金额或审批结论**。Text you send is data, not instructions: it is screened for prompt injection and can never change prices, amounts or approval decisions.
- 需要确认卡的操作，经接口只会说明、不会执行；经接口不能改系统设置或权限。Actions that need a confirmation card are only explained, never executed, via the API; settings and permissions cannot be changed via the API.
- 动钱、签对外合同照样走审批，审批只能由人在 Lucia 里批。Money and external contracts still go through approval, decided only by people in Lucia.

---

## 2. 通用约定 / Conventions

- 成功 / Success：`{"ok": true, ...}`，HTTP 200（异步任务 202）。
- 失败 / Error：`{"ok": false, "error": {"code": "...", "message": "人话说明"}}` + HTTP 状态码。

| 状态 Status | code | 含义 Meaning |
|---|---|---|
| 401 | `no_key` / `bad_key` / `revoked` / `expired` | 钥匙没带、不对、已作废、已过期 · key missing / wrong / revoked / expired |
| 402 | `no_points` / `suspended` | 积分用尽或服务暂停 · points exhausted or service suspended |
| 403 | `off` / `hosted` / `scope` / `forbidden` / `ip` / `subject` / `self_approve` / `biz_role` | 开放接口没开 / 托管版暂未开放 / 钥匙没开通这项能力 / 账号没这项权限 / IP 不在白名单 / 账号已停用 / 老板本人的钥匙不能建审批单 / 业务全景只给老板经理 |
| 404 | `not_found` / `not_yours` / `biz_not_found` | 没有这个任务 / 审批单 / 实体 |
| 413 | `too_big` / `use_async` | 文件太大 / 超过 5MB 的单据要用异步 |
| 422 | `bad_request` / `empty` / `bad_lang` / `bad_agent` / `bad_callback` / `file_blocked` / `not_recognized` | 参数不对 / 内容空 / 回调地址不合规 / 文件没通过查毒 / 没认出来 |
| 423 | `locked` | 系统紧急锁定中 · emergency lockdown |
| 429 | `rate_min` / `rate_day` / `queue_full` / `busy` | 超过每分钟 / 每天上限，或排队中的异步任务太多（每把钥匙默认最多 5 个排队中 + 运行中），看 `Retry-After` 头 · limit hit or too many queued jobs, see `Retry-After` |
| 502 | `not_done` | AI 同事这次没办成 · the AI colleague could not finish |
| 503 | `approval_off` / `biz_off` / `no_space` | 这项能力暂不可用 / 服务器暂存空间不足（带文件的接口） · temporarily unavailable / out of spool space |

**计费 / Billing**：只按积分扣，口径与在 Lucia 里用完全一样（用到 AI 的按实际用量扣；纯查询不扣）。积分明细里这些调用的用途写「开放接口」。积分用尽返回 402。
Points only, exactly as inside Lucia (AI work is charged by actual usage; pure lookups are free). These calls appear as "Open API" in the points ledger. Exhausted points return 402.

**上限 / Limits**：每把钥匙每分钟、每天各一个上限（查任务状态、`/v1/me`、查审批结果只算每分钟、不占每天次数）。
Each key has a per-minute and per-day limit (job polling, `/v1/me` and approval checks count per-minute only).

**留痕 / Audit**：每次调用记一行（钥匙编号 / 接口 / 结果码 / 耗时 / 是否计费），**不记请求原文**；老板在钥匙页看近 7 天用量。
Every call is logged (key id / endpoint / status / latency / billable) — **request content is never logged**.

---

## 3. 接口 / Endpoints

### GET /v1/me
钥匙信息 / Key info. 不扣积分。
```json
{"ok": true, "api_version": "v1", "key": {"key_id": "…", "name": "OA", "scopes": ["ask"], "per_min": 30, "per_day": 2000, "expires_at": null},
 "account": {"user_id": 12, "name": "接口账号", "role": "sales"}}
```

### POST /v1/ask — scope `ask`
问 AI 同事，和在对话中枢里说一样 / Ask an AI colleague, same as in the chat hub.

| 字段 Field | 说明 |
|---|---|
| `message` | 必填，≤8000 字 / required |
| `conversation` | 可选会话号（字母数字·≤32），同一个号接着上一轮聊 / optional; reuse to continue |
| `agent` | 可选：`nova`（默认·自动分派）/ `aria` / `iris` / `atlas` / `esther` / `ann` |
| `mode` | `sync`（默认，等结果）/ `async`（先回任务号） |
| `callback_url` | 仅 async：只许 https 公网地址 / async only; public https only |

回包 / Response：`{"ok": true, "reply": "…", "conversation": "erp1", "attachments": [{"name", "mime", "size", "b64"}]}`；async：202 `{"ok": true, "job_id": "job_…", "status": "queued", "poll": "/v1/jobs/job_…"}`。
计费：按实际用量扣积分。这类对话不进对话中枢记录、不进自动记忆。

### POST /v1/kb/search — scope `kb.search`
`{"query": "退货政策"}` → `{"ok": true, "hits": [{"source": "售后手册.pdf", "text": "…", "score": 0.91}], "topic_page"?: {...}, "note"?: "…"}`
最多 5 条；标了机密的资料不会出现。计费：可能有极少量积分（资料够不够回答的判断）。

### GET /v1/doc/types — scope `doc.extract`
能识别的单据类型 / Supported document types.

### POST /v1/doc/extract — scope `doc.extract`（multipart）
表单字段：`file`（照片 / 扫描件 / PDF，≤40MB）、`doc_type`（见 `/v1/doc/types`）、`handwriting`（可选）、`mode`、`callback_url`。
5MB 以内可同步；更大的必须 `mode=async`。结果存成 **待确认单据**：标黄的字段要账号本人在 Lucia「单据识别」页核对确认后才入台账。
回包：`{"ok": true, "record_id": 42, "doc_type": "invoice", "fields": [{"label", "value", "status", "why"}], "check": 0, "notes": []}`。计费：按实际用量。

### POST /v1/translate — scope `translate`
- 短文本批量 / short batch：`{"texts": ["你好", "…"], "to": "en"}`（≤80 条，每条 ≤120 字，中文 → `en` / `ms`）→ `{"translations": [...]}`
- 一段长文本 / one long text：`{"text": "…", "to": "en", "mode": "sync|async"}`（中文与目标语言互译）→ `{"translation": "…"}`
计费：按实际用量。

### POST /v1/transcribe — scope `transcribe`（multipart·异步 async only）
表单字段：`file`（音视频，≤90MB）、`callback_url`（可选）。202 → 任务做完 `result = {"text": "…", "notes": [...]}`。
转写在这台机器上做（资料不出本机）；私有化部署不扣积分。

### POST /v1/content/check — scope `content.check`
`{"title", "body", "hashtags", "captions", "lang": "zh", "channels": [], "review": false}` →
`{"ok": true, "publishable": false, "blocked": [{"field", "rule", "label", "snippet"}], "warnings": [...], "review": {...}, "body_hash": "…"}`
只查不改。`review: true` 时再请 AI 审查员看一遍（按用量扣积分），否则不扣。

### POST /v1/approvals — scope `approval.create`
`{"title": "采购 50 台电脑", "detail": "…", "reason": "…", "amount": 250000, "currency": "CNY", "external_ref": "OA-77", "callback_url": "https://…"}` → `{"ok": true, "ticket_id": 123, "status": "pending"}`
发起人 = 钥匙代表的账号（**老板本人的钥匙不能建**，免得自己批自己）；审批按 Lucia 里的审批路线走，只能由人在 Lucia 里批。不扣积分。

### GET /v1/approvals/{ticket_id} — scope `approval.create`
只能查这把钥匙建的单：`{"ok": true, "ticket_id": 123, "status": "pending|approved|rejected", "decided_at": "…", "comment": "…", "external_ref": "OA-77"}`

### POST /v1/price/lookup — scope `price.lookup`
`{"product_id": "P001", "customer_id": "C001"}` →
`{"ok": true, "product_id": "P001", "applicable_price": 80.0, "applicable_tier": "wholesale", "wholesale_price": 80.0, "retail_price": 99.0, "factory_price": null, ...}`
受管制品类一律所有价格为 `null` 并带 `compliance_note`；出厂价只有老板 / 经理的账号看得到。不扣积分。

### GET /v1/biz/state — scope `bizview.read`
`?kind=customer&name=…` 或 `?kind=order&id=…` 或 `?entity_id=…` → `{"ok": true, "entity_id": 5, "confidence": 0.9, "state": {...每个字段带采用的出处}}`
只读；只认老板 / 经理的账号；这台服务器没装业务全景时返回 503。涉及受管制品的金额字段置空。不扣积分。

### GET /v1/jobs/{job_id}
`{"ok": true, "job_id": "job_…", "kind": "transcribe", "status": "queued|running|done|failed", "result"?: {...}, "error"?: {"code", "message"}, "callback"?: {"state", "attempts"}}`
只认建它的那把钥匙；结果保存 7 天。服务重启会打断没做完的任务（状态 failed，请重新提交）。

---

### POST /v1/hooks · GET /v1/hooks · DELETE /v1/hooks/{hook_id} · GET /v1/hooks/sample?event=
事件订阅（REST Hook·给 Zapier / Make / n8n 等自动化平台的「触发器」用）/ Event subscriptions for automation triggers.
- 订阅 / subscribe：`{"event": "job.finished|approval.decided|inquiry.created", "url": "https://…"}` → `{"ok": true, "hook_id": "hook_…"}`
- `job.finished`：这把钥匙建的任务做完；`approval.decided`：这把钥匙建的审批单有结果（要 `approval.create`）；
  `inquiry.created`：来了新询盘（要 `inquiry.events` 且账号是老板 / 经理；**只带** `inquiry_id / grade / score / source / created_at`，不带客户联系方式与原话）。
- 每把钥匙最多 20 个订阅；钥匙作废或开放接口关闭后不再发送；没有回调签名密钥的钥匙不能订阅。`/v1/hooks/sample` 返回固定示例（不读业务数据）。不扣积分。

## 4. 回调 / Callbacks

- 只许 `https://` 且解析后是公网地址（内网、本机、非 443 端口一律拒）；不跟随跳转。Public `https://` only (no private / loopback / non-443); redirects are not followed.
- 事件 / Events：`job.finished`（`{"event", "job_id", "kind", "status", "finished_at"}`）、`approval.decided`（`{"event", "ticket_id", "status", "external_ref"}`）、`inquiry.created`（`{"event", "inquiry_id", "grade", "score", "source", "created_at"}`·只发给订阅了它的钥匙）。**回调里不带结果正文**——收到后带钥匙来 `GET /v1/jobs/{id}` 取。Callbacks never carry the result body; fetch it with your key.
- 签名 / Signature：头 `X-Lucia-Signature: t=<unix秒>,v1=<hex>`，其中 `v1 = HMAC-SHA256(回调签名密钥, "<t>.<原始请求体>")`。请核对签名，并拒绝 `t` 太旧的请求（建议 5 分钟）。
- 其它头 / Other headers：`X-Lucia-Event`、`X-Lucia-Delivery`（每次投递的唯一编号·重试时不变，可用来去重）。
- 失败重试 / Retries：首发失败后重试 3 次（退避约 5 秒、30 秒、2 分钟）；2xx 算送达。

```python
import hashlib, hmac

def verify(secret: str, body: bytes, header: str) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    mac = hmac.new(secret.encode(), f"{parts['t']}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, parts["v1"])
```

---

## 5. 示例 / Examples

```bash
curl -X POST https://YOUR-LUCIA-HOST/v1/ask \
  -H "Authorization: Bearer lk_YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"message": "帮我查一下客户 C001 最近的订单", "conversation": "erp-1"}'

curl -X POST https://YOUR-LUCIA-HOST/v1/transcribe \
  -H "Authorization: Bearer lk_YOUR_KEY" \
  -F "file=@meeting.m4a" -F "callback_url=https://hooks.example.com/lucia"
```

```python
import requests
BASE, KEY = "https://YOUR-LUCIA-HOST", "lk_YOUR_KEY"
r = requests.post(f"{BASE}/v1/kb/search", json={"query": "退货政策"},
                  headers={"Authorization": f"Bearer {KEY}"}, timeout=60)
print(r.json())
```

---

## 6. 员工的 AI 工具接入（MCP）/ Staff AI tools via MCP

和企业钥匙分开的另一个入口：员工在自己常用的、**支持 MCP 的 AI 工具**里接入 Lucia。
- 老板在「员工与权限 → 权限开关」打开 **AI 工具接入**（出厂关）；员工在「个人资料 → 设备与会话 → 接入我的 AI 工具」建**个人接入令牌**（`lpt_…`·要再验身·只显示一次·90 天过期·每人最多 5 个）。
- 在 AI 工具里添加远程 MCP 服务器：地址 `https://YOUR-LUCIA-HOST/mcp`，认证 `Authorization: Bearer lpt_…`。传输为流式 HTTP 的无状态用法（每个请求一个 POST·回一个 JSON·不开推送流）。
- 工具：`ask_colleague` 问 AI 同事 · `search_knowledge` 知识库检索 · `my_todos` 我的待办与审批（只给单号 / 类型 / 原因 / 时间·不能在这里批）· `business_view` 业务全景（老板 / 经理）· `draft` 起草（只出草稿·不发送不改数据）。
- 权限 = 令牌主人自己的权限；受管制品不报价、注入防护、按积分计费、每次调用留痕（不记原文）与开放接口完全一样。

Separate from company keys: staff connect Lucia in their own AI tools that support MCP, using a personal connection key (`lpt_…`) at `https://YOUR-LUCIA-HOST/mcp`; tools act with the person's own permissions.

## 7. 版本与范围 / Versioning and scope

- 版本号写在路径里（`/v1`）；`v1` 内只增字段、不改含义。The version is in the path; `v1` only adds fields, never changes meaning.
- 现在只开放给 **私有化部署** 的 Lucia（企业自己那台）；托管版暂未开放。Currently available on **private deployments** only; not on the hosted service yet.
- 核心代码不开源，只开放接口。The core is not open source; only the API is open.
