"""飞书 Webhook 入口 - Mock 版本

飞书组件 2/18
业界对照: Slack Bolt Framework / 飞书事件订阅
"""

from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

# 事件类型 → 处理函数 映射
EventHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class FeishuWebhook:
    """飞书事件订阅入口"""

    def __init__(self, verification_token: str | None = None) -> None:
        # 验签 token：显式参数 > env FEISHU_VERIFICATION_TOKEN > ""(不校验)。公网 webhook 必须验明来源是飞书；本地/单测不配 env
        # 则保持宽松（行为不变）。支持逗号分隔多 token——5 个飞书 app（4 Agent+兜底）各有独立Verification Token，都推同一个
        # /webhook，任一匹配即放行。
        raw = (
            verification_token
            if verification_token is not None
            else os.environ.get("FEISHU_VERIFICATION_TOKEN", "")
        )
        self.verification_tokens = {t.strip() for t in raw.split(",") if t.strip()}
        self.handlers: dict[str, EventHandler] = {}

    def add_runtime_tokens(self, tokens: set[str]) -> None:
        """运行时追加验签 token（开箱自动化：客户配置助手回传的新应用 token 热生效，不用改 .env 重启）。只增不删——env 里的 token
        恒有效；token_ok 判定逻辑不变。"""
        self.verification_tokens |= {t.strip() for t in (tokens or set()) if t and t.strip()}

    def on(self, event_type: str) -> Callable[[EventHandler], EventHandler]:
        """注册事件处理器（装饰器）

        用法:
            @webhook.on("im.message.receive_v1")
            async def handle_message(event): ...
        """
        def decorator(func: EventHandler) -> EventHandler:
            self.handlers[event_type] = func
            return func
        return decorator

    def token_ok(self, event_data: dict[str, Any]) -> bool:
        """验签判定（提为公开方法：main 在去重/任何处理之前先调它）。

        - 未配 token：prod 口径（APP_ENV≠dev）fail-closed=False；dev 宽松=True。
        - 已配 token：恒定时间比较。url_verification/v1 token 在顶层，v2 在 header.token。
        """
        if not self.verification_tokens:
            return os.environ.get("APP_ENV", "prod").lower() == "dev"
        hdr = event_data.get("header") if isinstance(event_data.get("header"), dict) else {}
        token = str(event_data.get("token") or hdr.get("token", ""))
        # compare_digest 比 str 遇到非 ASCII 会抛 TypeError（公网未鉴权就能打出 500）→ 一律比字节
        tb = token.encode("utf-8", "surrogatepass")
        return any(hmac.compare_digest(tb, t.encode("utf-8", "surrogatepass")) for t in self.verification_tokens)

    async def receive(self, event_data: dict[str, Any]) -> dict[str, Any]:
        """接收飞书事件并路由"""
        # 1. 验签（修洞 + fail-closed/恒定时间比较，逻辑见 token_ok）
        if not self.token_ok(event_data):
            if not self.verification_tokens:
                return {"code": 1, "msg": "verification token not configured (prod fail-closed)"}
            return {"code": 1, "msg": "invalid verification token"}

        # 2. 处理 url_verification（飞书首次配置回调）
        if event_data.get("type") == "url_verification":
            return {"challenge": event_data.get("challenge", "")}

        # 3. 事件路由
        event_type = event_data.get("header", {}).get("event_type", "unknown")
        handler = self.handlers.get(event_type)
        if handler:
            result = await handler(event_data)
            return {
                "code": 0,
                "msg": "handled",
                "event_type": event_type,
                "result": result,
                "received_at": datetime.now().isoformat(),
            }
        return {
            "code": 1,
            "msg": f"no handler for {event_type}",
            "event_type": event_type,
        }


# 创建全局 webhook 实例（业务方使用）
default_webhook = FeishuWebhook()


def mock_message_event(
    user_id: str = "ou_mock_user_123",
    chat_id: str = "oc_mock_chat_456",
    text: str = "查产品价格",
) -> dict[str, Any]:
    """构造 Mock 飞书消息事件（用于测试）"""
    return {
        "schema": "2.0",
        "header": {
            "event_id": "evt_mock_001",
            "event_type": "im.message.receive_v1",
            "create_time": str(int(datetime.now().timestamp() * 1000)),
            "token": "mock_token",
            "app_id": "cli_mock_app",
            "tenant_key": "FBMNVBLZOYE",
        },
        "event": {
            "sender": {
                "sender_id": {"user_id": user_id},
                "sender_type": "user",
            },
            "message": {
                "message_id": "om_mock_msg_001",
                "chat_id": chat_id,
                "message_type": "text",
                "content": f"{{\"text\": \"{text}\"}}",
                "create_time": str(int(datetime.now().timestamp() * 1000)),
            },
        },
    }
