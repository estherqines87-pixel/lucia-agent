"""Agent 消息总线 - Redis Pub/Sub 记忆中枢

Phase 2 落地。
4 Agent 通过 Redis Pub/Sub 互发消息。
第 6 条宪法（模块未来）预演。

业界对照: Stripe / Anthropic 内部 service mesh
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

import redis.asyncio as aioredis

# 消息频道命名规范
# - agent:{from}:to:{to}    点对点
# - agent:broadcast          广播
# - agent:{to}:inbox         汇聚（所有发往 to 的消息）

CHANNEL_BROADCAST = "agent:broadcast"


def get_p2p_channel(from_agent: str, to_agent: str) -> str:
    """点对点频道名"""
    return f"agent:{from_agent}:to:{to_agent}"


def get_inbox_channel(agent_name: str) -> str:
    """收件箱频道名（订阅所有发给我的消息）"""
    return f"agent:*:to:{agent_name}"


class AgentMessage:
    """Agent 间消息标准格式"""

    def __init__(
        self,
        from_agent: str,
        to_agent: str,
        msg_type: str,
        payload: dict[str, Any],
        msg_id: str | None = None,
        timestamp: str | None = None,
    ) -> None:
        self.msg_id = msg_id or str(uuid.uuid4())
        self.from_agent = from_agent
        self.to_agent = to_agent
        self.msg_type = msg_type
        self.payload = payload
        self.timestamp = timestamp or datetime.now().isoformat()

    def to_dict(self) -> dict[str, Any]:
        """序列化"""
        return {
            "msg_id": self.msg_id,
            "from_agent": self.from_agent,
            "to_agent": self.to_agent,
            "msg_type": self.msg_type,
            "payload": self.payload,
            "timestamp": self.timestamp,
        }

    def to_json(self) -> str:
        """JSON 字符串"""
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_json(cls, data: str) -> AgentMessage:
        """从 JSON 反序列化"""
        d = json.loads(data)
        return cls(
            msg_id=d["msg_id"],
            from_agent=d["from_agent"],
            to_agent=d["to_agent"],
            msg_type=d["msg_type"],
            payload=d["payload"],
            timestamp=d["timestamp"],
        )


# 消息处理回调签名
MessageHandler = Callable[[AgentMessage], Awaitable[None]]


class AgentMessageBus:
    """Agent 消息总线（Redis Pub/Sub 记忆中枢）"""

    def __init__(
        self,
        agent_name: str,
        redis_host: str | None = None,
        redis_port: int | None = None,
    ) -> None:
        self.agent_name = agent_name
        self.redis_host = redis_host or os.getenv("REDIS_HOST", "poc_redis")
        self.redis_port = redis_port or int(os.getenv("REDIS_PORT", "6379"))
        self.redis: aioredis.Redis | None = None
        self.pubsub: aioredis.client.PubSub | None = None
        self._handlers: dict[str, MessageHandler] = {}
        self._listen_task: asyncio.Task[None] | None = None

    async def connect(self) -> None:
        """连接 Redis"""
        self.redis = aioredis.from_url(
            f"redis://{self.redis_host}:{self.redis_port}",
            decode_responses=True,
        )
        # aioredis ping() 类型注解不准 (Awaitable[bool] | bool union)
        # 实际运行时是 coroutine，可以 await
        await self.redis.ping()  # type: ignore[misc]
        print(f"[MessageBus] {self.agent_name} 连接 Redis OK ({self.redis_host}:{self.redis_port})")

    async def disconnect(self) -> None:
        """断开 Redis"""
        if self._listen_task:
            self._listen_task.cancel()
        if self.pubsub:
            await self.pubsub.close()
        if self.redis:
            await self.redis.close()
        print(f"[MessageBus] {self.agent_name} 断开 Redis")

    async def send(
        self,
        to_agent: str,
        msg_type: str,
        payload: dict[str, Any],
    ) -> AgentMessage:
        """发送消息到指定 Agent

        Args:
            to_agent: 目标 Agent 名称 (sales / client / cockpit / orchestrator)
            msg_type: 消息类型 (task_assignment / report / query / response)
            payload: 业务数据

        Returns:
            发送的消息对象
        """
        if not self.redis:
            raise RuntimeError("MessageBus 未连接")

        msg = AgentMessage(
            from_agent=self.agent_name,
            to_agent=to_agent,
            msg_type=msg_type,
            payload=payload,
        )

        # 发布到点对点频道
        channel = get_p2p_channel(self.agent_name, to_agent)
        await self.redis.publish(channel, msg.to_json())

        print(f"[MessageBus] {self.agent_name} → {to_agent} [{msg_type}]")
        return msg

    async def broadcast(
        self,
        msg_type: str,
        payload: dict[str, Any],
    ) -> AgentMessage:
        """广播消息到所有 Agent"""
        if not self.redis:
            raise RuntimeError("MessageBus 未连接")

        msg = AgentMessage(
            from_agent=self.agent_name,
            to_agent="*",
            msg_type=msg_type,
            payload=payload,
        )

        await self.redis.publish(CHANNEL_BROADCAST, msg.to_json())
        print(f"[MessageBus] {self.agent_name} 广播 [{msg_type}]")
        return msg

    def on_message(self, msg_type: str, handler: MessageHandler) -> None:
        """注册消息处理器

        Args:
            msg_type: 消息类型（也可以用 "*" 处理所有）
            handler: async 处理函数
        """
        self._handlers[msg_type] = handler

    async def start_listening(self) -> None:
        """开始监听消息

        订阅:
        - agent:*:to:{self.agent_name}   所有发给我的消息（pattern subscribe）
        - agent:broadcast                广播消息
        """
        if not self.redis:
            raise RuntimeError("MessageBus 未连接")

        await self._subscribe()

        # 后台监听任务
        self._listen_task = asyncio.create_task(self._listen_loop())

    async def _subscribe(self) -> None:
        """建/重建 pubsub 并订阅两个频道（重连复用，原 start_listening 内联逻辑）。"""
        assert self.redis is not None
        if self.pubsub is not None:   # 重连时先关旧 pubsub，防连接/fd 累积泄漏
            try:
                await self.pubsub.aclose()
            except Exception:  # noqa: BLE001
                pass
        self.pubsub = self.redis.pubsub()
        pattern = f"agent:*:to:{self.agent_name}"
        await self.pubsub.psubscribe(pattern)   # 所有发往本 Agent 的消息
        await self.pubsub.subscribe(CHANNEL_BROADCAST)
        print(f"[MessageBus] {self.agent_name} 开始监听: {pattern} + {CHANNEL_BROADCAST}")

    async def _listen_loop(self) -> None:
        """监听循环。

        原实现 listen() 抛连接异常（如哨兵 docker restart Redis）会直接杀死本后台任务且无人发现——/health 仍报
        connected（ping 走的是会自动重连的另一条连接），4 Agent 互聊从此静默失效。现在断线→指数退避重订阅，监听和
        Redis 同生共死。
        """
        backoff = 1.0
        while True:
            if not self.pubsub:
                return
            try:
                async for raw_msg in self.pubsub.listen():
                    backoff = 1.0  # 有消息流动=连接健康，退避复位
                    await self._dispatch(raw_msg)
                return  # listen() 正常结束（unsubscribe/disconnect）→ 退出
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - 连接类异常：重连重订阅，绝不静默死亡
                print(f"[MessageBus] {self.agent_name} 监听断线({type(e).__name__})，"
                      f"{backoff:.0f}s 后重订阅")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                try:
                    await self._subscribe()
                except Exception as sub_exc:  # noqa: BLE001 - Redis 还没起来，下轮再试
                    print(f"[MessageBus] {self.agent_name} 重订阅失败({type(sub_exc).__name__})，继续重试")

    async def _dispatch(self, raw_msg: dict[str, Any]) -> None:
        """单条消息分发（从原 _listen_loop 体内提出，重连循环复用）。"""
        msg_kind = raw_msg.get("type")
        # 只处理实际消息（忽略 subscribe 确认）
        if msg_kind not in ("message", "pmessage"):
            return
        try:
            data = raw_msg.get("data")
            if not data:
                return
            msg = AgentMessage.from_json(data)
            # 调用对应类型的处理器
            handler = self._handlers.get(msg.msg_type) or self._handlers.get("*")
            if handler:
                await handler(msg)
            else:
                print(f"[MessageBus] {self.agent_name} 收到未处理消息 [{msg.msg_type}] from {msg.from_agent}")
        except (json.JSONDecodeError, KeyError) as e:
            print(f"[MessageBus] {self.agent_name} 消息解析失败: {e}")
        except (RuntimeError, ConnectionError) as e:
            print(f"[MessageBus] {self.agent_name} 处理消息错: {e}")
