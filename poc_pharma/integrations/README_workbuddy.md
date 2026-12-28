# WorkBuddy 秘书 ↔ 飞书团队 桥

**做什么**：你在腾讯 WorkBuddy 里跟「秘书」对话，秘书把你的指令转给飞书的 5 个 AI 同事
（小赵/小王/小李/老周/小安），拿回结果；飞书团队也能主动把消息推给秘书（出图完成/紧急提醒/审批待办）。

**架构**：WorkBuddy 自带 AI 当秘书 →（本 MCP 工具）→ 后端 `/api/secretary/ask` → 小赵 Nova 分诊 → 对应 Agent → 原路返回。
主动推：飞书侧 `ops_notify`/业务事件 → 出站队列（Redis）→ 秘书 `check_team_updates` 拉取（+ 可选实时推企微）。

价格红线/权限正交：转发经 `/ask` 进来照样过价格红线(处方药 0 价)+RBAC，与桥无关。

## 一、后端（我们这侧·已随代码上线）

`.env` 配两项后 rebuild：

```
SECRETARY_TOKEN=<生成一串强随机串>        # 桥鉴权（必填·否则端点 fail-closed 拒绝）
SECRETARY_OPERATOR=<老板的飞书 open_id>   # 秘书代办用谁的身份（必填·没配一律拒绝，绝不按「系统」身份执行）
# 可选：按来源分开（来源=桥上 SECRETARY_BRIDGE_SOURCE，如 WECHAT）——配了就只认这一把/这一个身份
# SECRETARY_TOKEN_WECHAT=<微信那座桥自己的令牌>
# SECRETARY_OPERATOR_WECHAT=<微信那座桥代办用的身份>
# SECRETARY_ALLOWED_SENDERS_WECHAT=<允许的发送人标识，逗号分隔>   # 配了名单=必须带发送人且在名单里
# 可选：飞书团队主动推消息实时进企微（不配则只能靠 check_team_updates 拉）
WECOM_SECRETARY_WEBHOOK=<企业微信群机器人 webhook 地址>
```

端点（经 app.example.com 暴露，需 `X-Secretary-Token` 头）：
- `POST /api/secretary/ask`   body `{"message": "...", "agent": "orchestrator", "source": "workbuddy", "sender": ""}` → `{"reply": "..."}`
  - 会话按来源（再按发送人）分开；同一来源+同一发送人+同一句话：正在办 → `{"pending": true}`，刚办完（默认 120 秒内·`SECRETARY_DEDUP_SECONDS`）→ 回同一结果 `{"deduped": true}`，不会重复执行
- `GET  /api/secretary/updates` → `{"updates": [{"from","text"}, ...]}`（取走即清）

## 二、WorkBuddy 所在机器（你这侧）

```bash
pip install mcp httpx
PHARMA_API_BASE=https://app.example.com \
SECRETARY_TOKEN=<与后端一致> \
SECRETARY_BRIDGE_SOURCE=workbuddy \
python poc_pharma/integrations/workbuddy_mcp_server.py
```

然后在 WorkBuddy 里「添加 MCP / 工具」(stdio)，指向这个脚本。秘书即获得三个工具：
`ask_team` / `list_agents` / `check_team_updates`。

## 三、用法示例（在 WorkBuddy 里对秘书说）

- “让小王给康民大药房出个感冒季组合方案” → 秘书调 `ask_team(message=..., agent="sales")`
- “这周销售额多少” → `ask_team(agent="cockpit")`（老周）
- “有没有人找我 / 有什么待办” → `check_team_updates()`

## 待办 / 已知边界

- WorkBuddy 侧「添加 MCP」是你在 WorkBuddy 界面操作（我无法代点）。
- 主动推目前接在 `ops_notify`（告警/审批咽喉）；要把"小王出图完成"这类也推给你，再在对应业务点加一行 `secretary_outbox.notify_secretary(...)`。
- 秘书脑子=WorkBuddy 自带 AI（你选的）；飞书团队的活仍是 Claude。
