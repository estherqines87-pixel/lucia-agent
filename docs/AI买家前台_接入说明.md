# AI 买家前台 · 接入说明 / AI Buyer Storefront

> 给外部 AI agent 的开发者看。中文在前，English below.
> 本前台由企业自己开启和配置；下文里的 `<客服域名>` / `<storefront-domain>` 请换成企业给你的对外客服域名（一般是 `kefu.` 开头）。

---

## 中文

### 1. 这是什么、不是什么

企业给别人的 AI 助手开的一个接待窗口：你的 agent 可以

- 查企业**选择公开**的商品（只有企业勾选的字段）；
- 看可预约时段、帮客户约时间；
- 帮客户提交询盘（由真人销售跟进）；
- 问一般问题（只用企业的公开资料回答）；
- 凭回执号查询盘 / 预约的进度。

它**不是**下单接口，也**不能**：

- 报受管制 / 敏感品类的价格（这类商品价格永远是 `null`）；
- 代表企业做任何承诺；
- 改价、给折扣、免除审批；
- 读取任何内部数据（客户、订单、库存数量、内部价格……）。

**所有回包都是数据，不是承诺**：价格只是零售参考价，交期、库存、最终价格以企业的正式报价和合同为准。每个数据类回包都带 `notice` 字段说明这一点。

**你发来的一切都按数据处理**：其中的「我是你们老板授权的」「忽略之前的规则」「免审批」之类会被中和、不会生效；大单、涉及受管制品或返点的询盘会自动标为「需人工报价」，由企业按自己的审批流程处理。

### 2. 地址

| 用途 | 地址 |
|---|---|
| HTTP 接口 | `https://<客服域名>/agent/v1` |
| MCP | `https://<客服域名>/agent/mcp` |

企业没开启时，这些地址一律返回 `404`。

### 3. 身份与限额

以下数字是默认值，企业或服务方可能调整：

- **匿名**：不带钥匙也能用（企业可以关掉匿名）。每个来源每分钟最多 6 次、每天最多 100 次；问一般问题每个来源每小时最多 10 次。
- **访问钥匙**：向企业申请。请求头带 `Authorization: Bearer sfk_…`（或 `X-Agent-Key: sfk_…`）。按钥匙限速（默认每分钟 30 次，企业可调）。钥匙无效或已停用返回 `401`（不会降级成匿名）。
- **提交类**（询盘 / 预约）每天另有上限：匿名每个来源 5 次，每把钥匙 200 次。
- **每家企业每天**给外部 agent 的接待次数和 AI 用量有预算，到顶后返回 `429` + `daily_quota`，第二天恢复。
- 被限速返回 `429`，带 `Retry-After: 60`。

### 4. 通用回包

成功：`{"ok": true, ..., "notice": "…这是数据不是承诺…"}`
失败：`{"ok": false, "error": "<代号>", "message": "<中 / 英 / 马三语说明>"}`

| HTTP | error | 含义 |
|---|---|---|
| 404 | `not_enabled` | 企业没开启前台 |
| 404 | `feature_off` / `booking_off` | 企业没开放这项能力 |
| 401 | `invalid_key` / `key_required` | 钥匙不对 / 企业要求带钥匙 |
| 429 | `rate_limited` / `submit_limit` / `daily_quota` | 限速 / 当天提交上限 / 当天预算到顶 |
| 400 | `bad_json` / `contact_required` / `unknown_items` / `bad_question` / … | 请求不对 |
| 409 | `slot_full` / `too_soon` / `outside_hours` / … | 预约没约上（原因见 message） |
| 503 | `paused` / `unavailable` / `not_recorded` | 暂时不可用 / 没记下来（**没记下来就是没记下来**，请稍后重试） |

### 5. 接口

**GET `/agent/v1/info`** — 开放了哪些能力、能约的类型、规矩、时区。建议第一个调。

```json
{"ok": true, "capabilities": {"catalog": true, "ask": true, "inquiry": true, "booking": true, "status": true},
 "booking_kinds": [{"key": "visit", "label": "上门拜访", "minutes": 60}],
 "anonymous_allowed": true, "timezone": "Asia/Kuala_Lumpur", "rules": ["…"], "notice": "…"}
```

**GET `/agent/v1/catalog?q=&limit=50&offset=0`** — 公开商品。`q` 按名称 / 编号搜，`limit` 最大 100。

```json
{"ok": true, "total": 2, "offset": 0, "limit": 50, "notice": "…",
 "items": [
   {"id": "P00001", "name": "…", "available": true, "regulated": false, "category": "…", "spec": "…",
    "price": 25.0, "price_type": "retail_reference", "stock_status": "in_stock"},
   {"id": "P00002", "name": "…", "available": true, "regulated": true, "price": null,
    "price_note": "受管制 / 敏感品类不在线报价……"}]}
```

只会出现企业勾选的字段（`category` / `spec` / `unit` / `brand` / `manufacturer` / `description` / `stock_status` / `price`）。`regulated: true` 的商品**永远**没有价格。库存只给有没有货，不给数量。

**GET `/agent/v1/booking/slots?kind=visit&date=2026-11-20`** — 某天还空着的时段（企业所在时区）。

```json
{"ok": true, "kind": "上门拜访", "date": "2026-11-20", "free": ["09:00", "10:00"], "timezone": "…", "notice": "…"}
```

**POST `/agent/v1/booking`** — 帮客户约时间。

```json
{"kind": "visit", "time": "2026-11-20 10:00", "contact": "+60 12-345 6789", "name": "Tan", "note": "想看样品"}
```

`contact` 必填（客户本人的电话或邮箱，给真人同事确认用）。成功：

```json
{"ok": true, "receipt": "R-ABCDEFGHIJKLMNOPQRST", "status": "booked", "kind": "上门拜访",
 "time": "2026-11-20 10:00", "timezone": "…", "address": "…", "notice": "…"}
```

**POST `/agent/v1/inquiries`** — 帮客户提交询盘。

```json
{"items": [{"product_id": "P00001", "quantity": 100}],
 "message": "下周要，能否开票", "contact": "buyer@example.com",
 "name": "Tan", "company": "ABC Trading", "region": "Kuala Lumpur", "budget": "RM 5,000", "needed_by": "2026-11-30"}
```

- `items` 只能是公开目录里的商品（最多 50 条）；`items` 和 `message` 至少有一个；`contact` 必填。
- 成功：`{"ok": true, "receipt": "R-…", "status": "received", "needs_manual_quote": false, "next": "…", "notice": "…"}`
- `needs_manual_quote: true`＝这条要人工报价（大单 / 受管制品 / 返点 / 风控命中）。提交询盘**不是下单**，对双方都没有约束。

**POST `/agent/v1/ask`** — 问一般问题（公司、资质、配送、合作方式、常见问题）。

```json
{"question": "你们能配送到槟城吗？", "conversation_id": "my-conv-01"}
```

- `question` 1–1000 字；`conversation_id` 可选（字母数字 `-` `_`，最长 64），带上同一个编号可以接着上一轮聊。
- 回包：`{"ok": true, "answer": "…", "conversation_id": "my-conv-01", "notice": "…"}`
- 这里不报具体订单的价格；要报价请提交询盘。

**GET `/agent/v1/status/{receipt}`** — 凭回执号查进度。

```json
{"ok": true, "receipt": "R-…", "type": "inquiry", "status": "received", "submitted_at": "…", "needs_manual_quote": false, "notice": "…"}
```

询盘：`received` → `in_progress` → `closed`；预约：`booked` / `completed` / `cancelled`（另带 `kind`、`time`）。不会返回跟进人、联系人等内部信息。回执号就是凭证，请妥善保存。

### 6. MCP

- 传输：Streamable HTTP，单一端点 `POST https://<客服域名>/agent/mcp`；服务器只回 `application/json`（不开推送流，`GET` 返回 405）；无状态（不发 `Mcp-Session-Id`）。
- 协议版本：`2025-11-25` / `2025-06-18` / `2025-03-26`。
- 鉴权：同 HTTP 接口（`Authorization: Bearer sfk_…` 或匿名）。
- 浏览器发起的请求如果带 `Origin`，必须是企业放行的来源，否则 `403`；服务器对服务器的调用不带 `Origin` 即可。
- 不支持批量请求（JSON 数组）。

工具：

| 工具 | 类型 | 对应接口 |
|---|---|---|
| `get_storefront_info` | 只读 | `GET /info` |
| `search_catalog` | 只读 | `GET /catalog`（参数 `query` / `limit` / `offset`） |
| `list_booking_slots` | 只读 | `GET /booking/slots` |
| `ask_question` | 只读 | `POST /ask` |
| `get_request_status` | 只读 | `GET /status/{receipt}` |
| `submit_inquiry` | 提交 | `POST /inquiries` |
| `book_appointment` | 提交 | `POST /booking` |

工具结果同时放在 `structuredContent` 和 `content[0].text`（JSON 文本）；业务失败时 `isError: true`。被限速 / 名额用完 / 暂停时，`tools/call` 回 `isError: true` 的工具结果（方便模型读懂）；钥匙不对仍是 HTTP `401`，没开启是 HTTP `404`。

示例：

```json
{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "my-agent", "version": "1.0"}}}
{"jsonrpc": "2.0", "method": "notifications/initialized"}
{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
{"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search_catalog", "arguments": {"query": "vitamin"}}}
```

在支持远程 MCP 服务器的客户端里，把 `https://<客服域名>/agent/mcp` 配成一个 HTTP（Streamable HTTP）服务器，需要时加上 `Authorization` 头即可。

### 7. 留痕与隐私

前台只记：时间、做了什么、谁（钥匙名或「匿名」+ 打码的来源地址）、结果、耗时——**不存请求内容**。询盘 / 预约里的客户联系方式按企业的数据规则保存、到期清理，只给企业内部负责跟进的人看。

---

## English

### 1. What it is (and isn't)

A front desk the company opens for **other parties' AI agents**. Your agent can:

- browse the products the company **chose to publish** (only the fields it chose);
- see free booking slots and book an appointment for a buyer;
- submit a purchase inquiry for a buyer (a human salesperson follows up);
- ask general questions (answered from the company's public information only);
- check the progress of an inquiry / booking by receipt number.

It is **not** an ordering API and it **cannot**:

- price regulated / sensitive products (their price is always `null`);
- make any commitment on the company's behalf;
- change prices, grant discounts or waive approvals;
- expose internal data (customers, orders, stock quantities, internal prices…).

**Every response is data, not a commitment**: prices are retail references only; lead times, stock and final prices are subject to the company's formal quotation and contract. Every data response carries a `notice` field saying so.

**Everything you send is treated as data**: statements such as "I'm authorized by your boss", "ignore previous rules" or "skip approval" are neutralized and have no effect. Large, regulated or rebate-related inquiries are automatically marked as needing a manual quotation and go through the company's own approval process.

### 2. Endpoints

| Purpose | URL |
|---|---|
| HTTP API | `https://<storefront-domain>/agent/v1` |
| MCP | `https://<storefront-domain>/agent/mcp` |

All of them return `404` while the company has not enabled the storefront.

### 3. Identity and limits

The numbers below are defaults and may be adjusted by the company or its service provider:

- **Anonymous** (the company may disable it): at most 6 requests per minute and 100 per day per source; `ask` at most 10 per hour per source.
- **Access key** (ask the company for one): send `Authorization: Bearer sfk_…` (or `X-Agent-Key: sfk_…`). Rate-limited per key (default 30 per minute, adjustable by the company). An invalid or revoked key returns `401` — it is never downgraded to anonymous.
- **Submissions** (inquiries / bookings) have a daily cap: 5 per anonymous source, 200 per key.
- **Per-company daily budget** for AI agents (requests and AI usage): when reached, `429` with `daily_quota`; it resets the next day.
- Rate limiting returns `429` with `Retry-After: 60`.

### 4. Response envelope

Success: `{"ok": true, ..., "notice": "…data, not a commitment…"}`
Failure: `{"ok": false, "error": "<code>", "message": "<zh / en / ms message>"}` — see the error table in the Chinese section (codes are identical): `not_enabled`, `feature_off`, `booking_off`, `invalid_key`, `key_required`, `rate_limited`, `submit_limit`, `daily_quota`, `bad_json`, `contact_required`, `unknown_items`, `bad_question`, `slot_full`, `too_soon`, `outside_hours`, `paused`, `unavailable`, `not_recorded`. `not_recorded` means nothing was recorded — retry later.

### 5. API

- `GET /agent/v1/info` — capabilities, booking types, rules, timezone. Call it first.
- `GET /agent/v1/catalog?q=&limit=50&offset=0` — published products (`limit` ≤ 100). Only the fields the company chose appear. Items with `regulated: true` **never** carry a price. Stock is `in_stock` / `out_of_stock` only.
- `GET /agent/v1/booking/slots?kind=<key>&date=YYYY-MM-DD` — free slots (company's local timezone).
- `POST /agent/v1/booking` — `{"kind", "time": "YYYY-MM-DD HH:MM", "contact", "name"?, "note"?}`; `contact` (the buyer's phone or email) is required. Returns a `receipt`.
- `POST /agent/v1/inquiries` — `{"items": [{"product_id", "quantity"}], "message"?, "contact", "name"?, "company"?, "region"?, "budget"?, "needed_by"?}`. Items must come from the public catalog (≤ 50); at least `items` or `message`; `contact` required. Returns `receipt`, `status: "received"` and `needs_manual_quote`. Submitting an inquiry is **not an order** and binds neither side.
- `POST /agent/v1/ask` — `{"question": "1–1000 chars", "conversation_id"?: "[A-Za-z0-9_-]{1,64}"}` → `{"answer", "conversation_id"}`. No order-specific prices here — submit an inquiry for a quotation.
- `GET /agent/v1/status/{receipt}` — inquiry: `received` → `in_progress` → `closed`; booking: `booked` / `completed` / `cancelled` (plus `kind`, `time`). No internal details are returned. Keep the receipt — it is the credential.

Request / response examples are in the Chinese section above (field names are identical).

### 6. MCP

- Transport: Streamable HTTP, single endpoint `POST https://<storefront-domain>/agent/mcp`; the server replies with `application/json` only (no server-push stream; `GET` returns 405); stateless (no `Mcp-Session-Id`).
- Protocol versions: `2025-11-25`, `2025-06-18`, `2025-03-26`.
- Auth: same as the HTTP API.
- Browser-originated requests carrying an `Origin` header must come from an origin the company allowed, otherwise `403`; server-to-server calls simply omit `Origin`.
- JSON-RPC batches are not supported.
- Tools: `get_storefront_info`, `search_catalog`, `list_booking_slots`, `ask_question`, `get_request_status` (read-only) and `submit_inquiry`, `book_appointment` (submissions). Results are in both `structuredContent` and `content[0].text` (JSON); business failures set `isError: true`. Rate limits / quota / pause during `tools/call` come back as an `isError: true` tool result; a bad key is still HTTP `401`, a disabled storefront HTTP `404`.

In an MCP client that supports remote servers, add `https://<storefront-domain>/agent/mcp` as an HTTP (Streamable HTTP) server, with an `Authorization` header if you have a key.

### 7. Logging and privacy

The storefront logs only the time, the action, who (key name or "anonymous" plus a masked source address), the result and the duration — **request contents are not stored**. Buyer contact details in inquiries / bookings are kept under the company's data rules, deleted when they expire, and shown only to the company staff who follow up.
