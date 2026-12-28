"""统一通道层（「WhatsApp / Facebook / Instagram / Meta 的所有，还有 Telegram 的接口都留」）。

与飞书（main.py `/webhook`）、企业微信（`poc_pharma/wecom/`）并列的海外 IM 通道。旧两条通道**零改动**，
本包只新增；以后企业微信要迁进来也是按同一套接口接，不是重写。

分层：
- base.py      统一消息模型（InboundMessage/MediaItem）、去重、24 小时窗口、长消息分段、
               按通道健康计数（令牌失效/验签失败/发送失败）、模式配置（staff / public）
- meta.py      Meta 共用：App Secret 验签（X-Hub-Signature-256）、hub.challenge 回调验证、
               Graph API 版本可配、一个入口按 object 分发（whatsapp_business_account / page / instagram）
- whatsapp.py  WhatsApp Business Cloud API（含 24 小时客服窗口 + 窗口外模板消息）
- messenger.py Facebook Messenger 与 Instagram 私信（同一套 Graph 发送协议·24 小时标准窗口·
               人工客服标签只给真人用，AI 路径结构上不带标签）
- telegram.py  Telegram Bot API（secret_token 校验·群里只在被 @ 或回复机器人时接话·4096 字分段）
- bindings.py  对内模式绑定（「绑定 <认领码>」写 app_users 各通道身份列）
- router.py    入站总编排：去重 → 窗口 → 读媒体 → 按模式分流（staff → Nova / public → Ann 对外面）→ 回复
- api.py       老板面板：通道状态 + 一键登记回调

默认全部关闭：凭证 env 配齐才点亮（同企业微信「五件 env 配齐」口径）；未配置时 webhook 路由 404。
价格红线正交：staff 走 Nova /ask（worker 层 filter_rx_price 照旧）；public 走 Ann 对外面
（_ask_once 末尾 filter_rx_price）；本层出口再过一道 rx_scrub（纯文本同现抹价·防御纵深）。
"""
