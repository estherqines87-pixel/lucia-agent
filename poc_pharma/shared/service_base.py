"""4 Agent 共用 FastAPI 服务基类

Phase 1 沙箱隔离基础设施。
Phase 2 集成 Redis Pub/Sub 记忆中枢（4 Agent 互聊）。Phase 3 集成 APScheduler（4 Agent 自主工作）。
每个 Agent 独立 Docker 容器 / 独立 FastAPI 服务。
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, Protocol

import asyncpg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from poc_pharma.db.db_client import close_pool, get_pool, init_pool
from poc_pharma.shared.llm_client import AsyncAnthropic
from poc_pharma.shared.redis_bus import AgentMessage, AgentMessageBus
from poc_pharma.shared.scheduler_base import AgentScheduler


class AgentProtocol(Protocol):
    """4 Agent 必须符合的接口"""

    AGENT_ROLE: str
    system_prompt: str

    async def ask(self, message: str, session_id: str | None = None) -> str: ...

    def get_capabilities(self) -> list[dict[str, Any]]: ...


# 定时任务注册函数签名
JobsRegistrar = Callable[[AgentScheduler, AgentMessageBus | None], None]


class AskRequest(BaseModel):
    """请求模型（严格化：拒未知字段 + 长度/块数封顶 + 去 NUL——脏数据挡在入口）

    chat_id: 飞书会话/群 ID，用于反问会话状态（记住原始意图供下一轮回放）。
        可选——不传则退化为无状态（与历史行为一致，不破现有调用/测试）。
    """

    model_config = ConfigDict(extra="forbid")  # 未知字段直接 422（防拼错字段静默丢失）

    # 上限对齐摄取层：文件抽文 MAX_TEXT_CHARS=200k + 包装文案，给 250k 余量
    message: str = Field(max_length=250_000)
    chat_id: str | None = Field(default=None, max_length=200)
    # 多模态：Claude 内容块列表（图片/PDF document 等）。main 摄取层填；message 仍是 derived_text。
    content: list[dict[str, Any]] | None = None
    # 发起人 open_id（操作归因）。main 从飞书 event.sender 提取透传；入口设进 current_operator contextvar，台账写入器读出写
    # 「操作者」。可选，默认空。
    operator: str | None = Field(default=None, max_length=120)
    # 网页登录用户 ID（app_users.user_id）。没绑飞书的员工 operator 为空，光凭 operator 无法判 RBAC（会被当成系统调用放全权）。
    # 只传「他是谁」，角色由本进程查权威表——**绝不接受调用方自报角色**。飞书路径不带此字段，行为完全不变。
    web_uid: str | None = Field(default=None, max_length=40)
    # 「先出方案」：本轮只出方案（plan_mode·工具闸代码强制）。只在 True 时由 main 传，旧调用方不受影响。
    plan_only: bool = False

    @field_validator("message")
    @classmethod
    def _strip_nul(cls, v: str) -> str:
        return v.replace("\x00", "")  # Postgres TEXT 不收 NUL；进门就清

    @field_validator("content")
    @classmethod
    def _cap_blocks(cls, v: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
        # 摄取层帧上限 60 + 文本/文档块，120 已是宽余量；再多必是异常调用
        if v is not None and len(v) > 120:
            raise ValueError("content 块数超限（>120）")
        return v


class AskResponse(BaseModel):
    """响应模型"""

    agent_role: str
    message: str
    reply: str
    # Dashboard 出图=飞书：本轮生成的图/PDF/文档 base64 随响应带回（无共享卷时的跨容器方案）。[{name, mime, b64, size,
    # (too_large)}]；默认空=纯文字回复，前端向后兼容。
    attachments: list[dict[str, object]] = []


class CapabilityResponse(BaseModel):
    """能力清单响应"""

    agent_role: str
    capabilities: list[dict[str, Any]]


class SendMessageRequest(BaseModel):
    """发送 Agent 间消息请求"""

    to_agent: str
    msg_type: str
    payload: dict[str, Any]


class SendMessageResponse(BaseModel):
    """发送消息响应"""

    msg_id: str
    from_agent: str
    to_agent: str
    msg_type: str
    sent_at: str


# 全局接收的消息历史（用于演示，生产应入库）
_received_messages: list[dict[str, Any]] = []

_SOUL_REFRESH_SEC = float(os.getenv("SOUL_REMOTE_TTL", "600"))


_SOUL_TASKS: set = set()   # 强引用后台刷新任务，防 GC


def _refresh_agent_soul(agent: Any) -> None:
    """让运行中的 Agent 定期重建 system_prompt，跟上中央人设配置变化（换行业/企业企业专属配置）。

    根因（飞书/桌面端换装不生效·两审查员一致）：各 Agent 在 __init__ 把system_prompt 一次性烤死，Agent 又是进程单例 →
    中央改了人设配置也要重启容器才生效。重建含远程拉取（缓存过期时两次同步 HTTP·各 15s 上限）——绝不能在async 请求热路
    径里同步做（会卡整个 event loop）。故：**有事件循环 → 丢后台线程刷**（本次请求用旧 prompt，下一请求用新的·晚一轮无
    感）；无事件循环（同步/测试）→ 原地重建。价格红线正交：只换人设软层，价格 0 价仍由 rx_filter.so 兜底。任何异常沿用
    旧 prompt。"""
    import asyncio
    import time
    rebuild = getattr(agent, "_build_system_prompt", None)
    if not callable(rebuild):
        return
    now = time.monotonic()
    if now - getattr(agent, "_soul_refresh_ts", 0.0) < _SOUL_REFRESH_SEC:
        return
    agent._soul_refresh_ts = now      # 先占时戳，重建失败也不至于每请求都重试打爆

    def _do() -> None:
        try:
            agent.system_prompt = rebuild()   # GIL 下属性赋值原子，读侧无撕裂
        except Exception:  # noqa: BLE001 - 重建失败沿用旧 prompt，绝不影响服务
            pass
        # 复核①：Nova 进程内还持有 worker 副本（aria/iris/atlas/concierge·route_to_*/晨会用）——
        # 只重建 Nova 自己=编排主路径的 worker 人设永远停在启动时刻。级联重建。
        for w in (getattr(agent, "workers", {}) or {}).values():
            wr = getattr(w, "_build_system_prompt", None)
            if callable(wr):
                try:
                    w.system_prompt = wr()
                except Exception:  # noqa: BLE001
                    pass

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _do()                          # 同步上下文（测试/脚本）：原地重建
        return
    t = loop.create_task(asyncio.to_thread(_do))   # 请求路径零阻塞
    _SOUL_TASKS.add(t)
    t.add_done_callback(_SOUL_TASKS.discard)


_DISABLED_REPLY = "你的账号已被停用，暂时不能使用 AI 同事。如有疑问请联系老板。"


async def _prime_temp_policy(agent_name: str, request: Any) -> None:
    """组织架构（临时破例）：按会话号 + 本人预取「本对话临时口径」——对外客服面不接（破例只给内部员工）。绝不抛。"""
    try:
        from poc_pharma.shared import temp_exceptions as _tex
        if agent_name == "concierge":
            _tex.reset()
            return
        await _tex.prime(request.chat_id or "", request.operator or "", str(request.web_uid or ""))
    except Exception:  # noqa: BLE001 - 非承重
        pass


async def _prime_assistant(agent_name: str, request: Any) -> None:
    """专项小助手：会话号是助手对话 → 本轮收窄成助手挂的资料与能力（不是 → 清空·零影响）。读不到 → 不可用视角。绝不抛。"""
    try:
        from poc_pharma.shared import custom_assistants as _ca
        await _ca.prime(agent_name, request.chat_id or "")
    except Exception:  # noqa: BLE001 - prime 内部已 fail-closed；这里只防导入失败
        pass


def _rbac_disabled() -> bool:
    """当前请求的发起人是不是被老板停用的账号。判不了 → False（不误锁）。"""
    try:
        from poc_pharma.shared import rbac
        return rbac.subject_disabled()
    except Exception:  # noqa: BLE001
        return False


_WARM_ROLES_TIMEOUT = float(os.getenv("WARM_ROLES_TIMEOUT", "5"))   # 每步上限（库不通时启动最多多等两步）


async def _warm_roles(agent_name: str = "") -> None:
    """启动时先载一次账号表角色/停用名单 + 老板的能力设置，再开始接请求。

    权限管控出厂默认开之后：角色缓存在后台刷新循环跑完第一轮前是空的，这段时间里老板也会按只读判。
    每步各自限时、各自吞错——库连不上 / 慢都不阻塞启动（后台刷新循环 60 秒一轮照常补上）。"""
    import asyncio as _aio

    from poc_pharma.shared import capability_policy, rbac
    for name, fn in (("角色表", rbac.refresh_roles_from_app_users), ("能力设置", capability_policy.refresh)):
        try:
            await _aio.wait_for(fn(), timeout=_WARM_ROLES_TIMEOUT)
        except Exception as e:  # noqa: BLE001 - 预载失败不阻塞启动
            print(f"[PharmaPoC] {agent_name} 启动预载{name}跳过: {type(e).__name__}")


async def _blocked_until_activated(operator: str, chat_id: str) -> bool:
    """CDK 激活门：本请求所属企业是否**未激活**（→True 应拦下、Agent 不干活）。

    只在能确认企业存在且 status != 'active' 时返回 True；解析不到企业(单实例/未绑/demo)
    或任何异常 → False（放行·向后兼容·绝不误锁）。私有化部署里客户注册后 status=pending，
    兑 CDK 后转 active——这样『系统在客户机上跑着，但没激活就不干活』。"""
    try:
        from poc_pharma.shared import webauth
        eid = await webauth.enterprise_id_of(operator or "", chat_id or "")
        if eid is None:
            return False
        st = await webauth.enterprise_status(eid)
        return st is not None and st != "active"
    except Exception:  # noqa: BLE001 - 判定失败不误锁，照常服务
        return False


async def _blocked_by_points(operator: str, chat_id: str) -> bool:
    """积分硬停闸（fail-open）：欠费且缓冲已过 → True 应拦下。

    operator 有值走 operator→企业；否则 Dashboard 会话（dash:{eid}:...）按企业直查。
    解析不到企业 / 任何异常 → False（放行·绝不因积分逻辑误伤把 Agent 打哑）。
    """
    try:
        from poc_pharma.shared import points
        # 投射部署：中央网关是唯一计费权威（余额不足时中央 402），本地库=幽灵钱包，绝不用它拦人。
        if points.is_projection_client():
            return False
        if operator:
            return not (await points.operator_state(operator)).get("ok", True)
        cid = str(chat_id or "")
        if cid.startswith("dash:"):
            eid = int(cid.split(":")[1])
            return not (await points.points_state(eid)).get("ok", True)
    except Exception:  # noqa: BLE001
        pass
    return False


async def _apply_ent_currency(request: Any) -> None:
    """本次请求这家企业的本币 → shared/money（只换金额符号·不换算）。认不出企业 / 读不到 → 清掉＝按 PRICE_CURRENCY。永不抛。"""
    from poc_pharma.shared import money
    try:
        from poc_pharma.shared import ent_currency, tenant
        eid = await tenant.current_eid(chat_id=getattr(request, "chat_id", None) or None,
                                       operator=getattr(request, "operator", None) or None)
        r = await ent_currency.resolve(eid) if eid is not None else {}
        # 只有老板设过 / 新企业按地区推出的才覆盖；其余（本机 PRICE_CURRENCY / 默认）清掉＝money 照旧按 PRICE_CURRENCY，与改前逐字节一样
        money.use_request_currency(r.get("currency", "") if r.get("source") in ("set", "region") else "")
    except Exception:  # noqa: BLE001
        money.use_request_currency("")


def create_agent_service(
    agent_name: str,
    agent_factory: Callable[[AsyncAnthropic], AgentProtocol],
    port: int = 8000,
    jobs_registrar: JobsRegistrar | None = None,
) -> FastAPI:
    """创建 Agent FastAPI 服务

    Args:
        agent_name: Agent 名称
        agent_factory: 创建 Agent 实例的工厂函数
        port: 内部端口
        jobs_registrar: 定时任务注册函数（可选）

    Returns:
        FastAPI app
    """
    agent_instance: dict[str, AgentProtocol] = {}
    bus_instance: dict[str, AgentMessageBus] = {}
    scheduler_instance: dict[str, AgentScheduler] = {}

    async def _on_message_received(msg: AgentMessage) -> None:
        """收到任何消息时记录（演示用）"""
        record = {
            "msg_id": msg.msg_id,
            "from": msg.from_agent,
            "to": msg.to_agent,
            "type": msg.msg_type,
            "payload": msg.payload,
            "timestamp": msg.timestamp,
            "received_by": agent_name,
        }
        _received_messages.append(record)
        if len(_received_messages) > 50:
            _received_messages.pop(0)
        print(f"[{agent_name}] 📥 收到 [{msg.msg_type}] from {msg.from_agent}")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """启动/关闭生命周期"""
        from poc_pharma.shared.observability import init_sentry, setup_logging
        setup_logging()          # 结构化日志(JSON)
        init_sentry()            # SENTRY_DSN 配了才启
        print(f"[PharmaPoC] {agent_name} Agent 服务启动中...")
        # S-A-07：本进程 PR_SET_DUMPABLE=0——同 uid 的子进程（ffmpeg 等）读不到 /proc/<本进程>/environ 与 mem
        try:
            from poc_pharma.shared import media_subprocess
            media_subprocess.protect_process()
        except Exception as e:  # noqa: BLE001 设不上不影响启动
            print(f"[PharmaPoC] 进程自保跳过: {type(e).__name__}")

        # 1. Anthropic 客户端
        # timeout=90: 把"卡住"上限从默认 600s 压到 90s(仍够 4096 token 长回复),配合上层重试快速失败再试。
        # max_retries=2: 保留 SDK 对瞬时传输错误(429/5xx/连接/超时)的自动重试(纯传输层,不碰合规)。
        api_key = os.getenv("ANTHROPIC_API_KEY", "sk-mock-for-poc")
        _real_client = AsyncAnthropic(api_key=api_key, timeout=90.0, max_retries=2)
        # 透明降级+熔断：主模型过载/5xx/超时 → 自动换备用模型(Anthropic 内部,数据不出境);
        # 依赖持续挂 → 熔断快速失败走兜底。没配 LLM_FALLBACK_MODELS 则原样返回(零行为变化)。
        from poc_pharma.shared.llm_fallback import wrap_with_fallback
        anthropic_client = wrap_with_fallback(_real_client)

        # 2. Agent
        agent = agent_factory(anthropic_client)
        agent_instance["agent"] = agent
        # 注册到进程内注册表：定时任务（晨会互聊等）经此拿到 agent 实例
        from poc_pharma.shared.agent_registry import set_agent
        set_agent(agent_name, agent)

        # 3. MessageBus
        bus: AgentMessageBus | None = None
        try:
            bus = AgentMessageBus(agent_name=agent_name)
            await bus.connect()
            bus.on_message("*", _on_message_received)
            await bus.start_listening()
            bus_instance["bus"] = bus
            print(f"[PharmaPoC] ✅ {agent_name} MessageBus 就绪")
        except Exception as e:  # noqa: BLE001 —— 总线是辅助通道，启动失败必须优雅降级
            # redis.exceptions.ConnectionError 不是内置 ConnectionError 子类，原 (RuntimeError, ConnectionError, OSError) 网兜不住
            # → 启动即崩 → Docker重启策略无限拉 → 4 Agent 集体崩溃循环。总线挂只该少个互聊功能，绝不该死。
            print(f"[PharmaPoC] ⚠️ {agent_name} MessageBus 连接失败(降级运行): {e}")
            bus = None

        # 4. Scheduler（如果有注册函数）
        # 调度器单主守卫（为横向扩容铺路）：晨会/汇报/哨兵等定时任务**只能有一个进程跑**，否则多实例/多 worker 会重复触发（晨会
        # 发 N 遍）。默认 SCHEDULER_ENABLED=1（现状不变=单实例就是主）；将来横向扩容时，只让 1 个实例置 1、其余副本置 0，定时任
        # 务就不会重复。
        _sched_on = os.getenv("SCHEDULER_ENABLED", "1") != "0"
        if jobs_registrar and _sched_on:
            try:
                scheduler = AgentScheduler(agent_name=agent_name)
                jobs_registrar(scheduler, bus)
                scheduler.start()
                scheduler_instance["scheduler"] = scheduler
                print(f"[PharmaPoC] ✅ {agent_name} Scheduler 就绪")
            except (RuntimeError, ValueError) as e:
                print(f"[PharmaPoC] ⚠️ {agent_name} Scheduler 失败: {e}")
        elif jobs_registrar and not _sched_on:
            print(f"[PharmaPoC] ⏸ {agent_name} Scheduler 跳过(SCHEDULER_ENABLED=0·横向扩容副本)")

        # 5. DB 连接池（预热；失败不阻断启动，首次查询会惰性重建）
        try:
            await init_pool()
            print(f"[PharmaPoC] ✅ {agent_name} DB 连接池就绪")
        except (OSError, asyncpg.PostgresError) as e:
            print(f"[PharmaPoC] ⚠️ {agent_name} DB 连接池预热失败: {e}")

        # 5b. 接请求前先载一次角色表 + 能力设置：权限管控出厂默认开之后，进程刚起、后台刷新循环还没跑完第一轮时角色缓存是空的——
        #     老板也会被短暂当成只读。限时、任何失败都不阻塞启动（刷新循环照常补）。
        await _warm_roles(agent_name)

        # 6. 生成文件清理后台循环（generated_outputs 容器层无限增长）
        import asyncio as _aio

        async def _output_sweep_loop() -> None:
            from poc_pharma.shared.output_cleanup import SWEEP_INTERVAL_SEC, sweep_old_outputs
            while True:
                try:
                    st = await _aio.to_thread(sweep_old_outputs)
                    from poc_pharma.shared import output_cleanup as _oc
                    await _aio.to_thread(sweep_old_outputs, _oc.FALLBACK_ROOT)   # /tmp 回落目录同清
                    if st["deleted_files"]:
                        print(f"[PharmaPoC] {agent_name} 清理生成文件: "
                              f"删 {st['deleted_files']} 文件/{st['deleted_dirs']} 目录, "
                              f"释放 {st['freed_bytes'] // 1024}KB")
                except Exception as e:  # noqa: BLE001 - 清理失败不影响服务
                    print(f"[PharmaPoC] {agent_name} 生成文件清理异常(忽略): {type(e).__name__}")
                await _aio.sleep(SWEEP_INTERVAL_SEC)

        _sweep_task = _aio.create_task(_output_sweep_loop())

        # 7. RBAC 角色台账刷新后台循环：FF_RBAC 开时从飞书「员工权限台账」拉 open_id→角色进程内缓存（启动即载 + 每 5 分钟）；FF
        # 关→内部跳过零开销。读失败保留旧缓存，绝不影响判定。
        async def _rbac_refresh_loop() -> None:
            from poc_pharma.shared import rbac
            while True:
                try:
                    # 每步 15s 硬上限——飞书台账拉取慢不再拖住停用闸/信号落库
                    async def _step(coro):
                        try:
                            await _aio.wait_for(coro, timeout=15)
                        except Exception as e:  # noqa: BLE001
                            print(f"[PharmaPoC] {agent_name} 刷新步骤异常(忽略): {type(e).__name__}")
                    from poc_pharma.shared import (
                        feishu_provision,
                        go_live,
                        instance_gate,
                        runtime_flags,
                        rx_categories,
                        signals,
                        synthetic,
                    )
                    await _step(synthetic.refresh())                  # 巡检测试企业名单（不进统计）
                    await _step(rbac.refresh_roles_from_bitable())
                    await _step(rbac.refresh_roles_from_app_users())  # P1-e：注册员工 open_id→角色
                    from poc_pharma.shared import capability_policy
                    await _step(capability_policy.refresh())          # 权限设置（老板按角色/按人勾能力）
                    from poc_pharma.shared import governance
                    await _step(governance.refresh())                 # 企业规矩：大额线 / 动作分级 / 熔断
                    await _step(feishu_provision.apply_ledger_token_env())
                    await _step(runtime_flags.refresh())              # 老板后台开关同步
                    await _step(instance_gate.refresh())              # vendor 远程停用标志同步(4A)
                    await _step(signals.flush_to_db())                # 匿名统计信号缓冲落库
                    await _step(signals.flush_samples_to_db())        # P3-B：脱敏样本落库
                    await _step(rx_categories.refresh_extra())        # 价格红线企业叠加名单同步
                    await _step(go_live.refresh())                    # 上线开关同步
                except Exception as e:  # noqa: BLE001 - 刷新失败不影响服务
                    print(f"[PharmaPoC] {agent_name} RBAC 角色刷新异常(忽略): {type(e).__name__}")
                await _aio.sleep(60)   # 改角色 ≤1 分钟自动同步给各 AI（员工无需重绑/发码）

        _rbac_task = _aio.create_task(_rbac_refresh_loop())

        # 端到端深度健康探测——每 HEALTH_PROBE_SECS 真摸 DB/Redis(+Claude)，哑了经 ops_notify 报警(Redis 去重)。默认 600s·设 0
        # 关。best-effort 绝不影响服务。
        async def _health_probe_loop() -> None:
            try:
                interval = int(os.environ.get("HEALTH_PROBE_SECS", "600"))
            except ValueError:
                interval = 600
            if interval <= 0:
                return
            from poc_pharma.shared import health_probe
            # 私有化客户机默认不再每轮真调模型（每次按积分扣在客户企业·5 进程×每 10 分钟≈每台每月 2 万多分），改走免费的中央通路探
            # 测；中央 / 自托管照旧。env HEALTH_PROBE_LLM 显式写了以它为准。
            check_llm = health_probe.periodic_llm_default()
            check_central = (not check_llm) and not edition.is_community() and bool(os.environ.get("SOUL_REMOTE_URL", "").strip())
            await _aio.sleep(interval)   # 启动后等一轮再探，给依赖时间起来
            while True:
                try:
                    await health_probe.probe_and_alert(check_llm=check_llm, check_central=check_central)
                except Exception as e:  # noqa: BLE001 - 探测绝不反噬服务
                    print(f"[PharmaPoC] {agent_name} 健康探测异常(忽略): {type(e).__name__}")
                await _aio.sleep(interval)

        _health_task = _aio.create_task(_health_probe_loop())

        from poc_pharma.shared import edition

        # 计费真值拉取：客户端从中央拉一份积分单价/倍率进内存（真值不在客户 .so）。中央/开发机（env 已有真值·无 SOUL_REMOTE_URL）
        # 自动跳过。best-effort·失败沿用占位/env。
        async def _billing_pull_loop() -> None:
            from poc_pharma.shared import points
            ok = False
            while True:
                try:
                    ok = await points.refresh_billing_from_central()
                except Exception:  # noqa: BLE001
                    ok = False
                # 首次拉到前快速重试(60s)、拉到后慢刷(1h)。避免"中央启动瞬间不可达→客户端分析用占位符
                # 满1小时"（真实扣费在网关权威·不受影响；这里只保客户端分析统计口径尽快对齐真值）。
                await _aio.sleep(3600 if ok else 60)
        _billing_task = _aio.create_task(_billing_pull_loop())

        # 客户侧积分充值提醒（余额哨兵的客户半场）：实例每 6h 问中央要自己的余额,跌破阈值 → 企业自己的渠道提醒老板充值（只积分
        # 口径·每档每天一次·Redis 锁跨容器去重）。中央/开发机（无 SOUL_REMOTE_URL）静默不动。
        async def _points_remind_loop() -> None:
            from poc_pharma.shared import points_reminder
            while True:
                try:
                    await points_reminder.check_and_remind()
                except Exception:  # noqa: BLE001 - 提醒绝不反噬业务
                    pass
                # 计费只按积分
                await _aio.sleep(6 * 3600)
        _points_remind_task = _aio.create_task(_points_remind_loop())

        print(f"[PharmaPoC] ✅ {agent_name} Agent 全模块就绪 (role={agent.AGENT_ROLE})")
        yield

        # 关闭
        _sweep_task.cancel()
        _rbac_task.cancel()
        _health_task.cancel()
        _billing_task.cancel()
        _points_remind_task.cancel()
        if scheduler_instance.get("scheduler"):
            scheduler_instance["scheduler"].shutdown()
        if bus_instance.get("bus"):
            await bus_instance["bus"].disconnect()
        await close_pool()
        from poc_pharma.shared.http_client import aclose
        await aclose()  # 优雅释放共享 httpx 连接池
        print(f"[PharmaPoC] {agent_name} Agent 服务关闭中...")

    # worker 服务关 /docs /redoc /openapi.json（main/concierge 早已关，这里补齐口径——8101-8104 不该在局域网上裸露全部端点图
    # 纸）。
    _is_prod = os.environ.get("APP_ENV", "prod").lower() != "dev"
    app = FastAPI(
        title=f"Lucia AI 中控 - {agent_name.capitalize()} Agent",
        description=f"{agent_name} Agent 独立微服务",
        version="0.3.0",
        lifespan=lifespan,
        docs_url=None if _is_prod else "/docs",
        redoc_url=None,
        openapi_url=None if _is_prod else "/openapi.json",
    )

    from poc_pharma.shared.observability import install_observability
    install_observability(app, agent_name)  # trace_id + 指标 + /metrics

    # 请求体上限（复审·OOM 防护）：worker /ask 多模态块 base64，40MB content-length 预检拦在缓冲前
    from poc_pharma.shared.body_limit import WORKER_BODY_BYTES, add_body_limit
    add_body_limit(app, default_bytes=WORKER_BODY_BYTES)

    # ask、/ask_stream、/bus/*、/scheduler/* 原来零鉴权——端口虽只绑 127.0.0.1，宿主上任何本地账号、内网里任一被打穿的容器都
    # 能带老板 open_id 直接下指令。现在要带内部服务令牌（main 等调用方自动带；令牌 env 或 Redis 自动生成；两边都没有只在
    # APP_ENV=dev 放行）。判定只看请求头，在读 body 之前。
    @app.middleware("http")
    async def _internal_token_guard(request: Request, call_next):  # type: ignore[no-untyped-def]
        from poc_pharma.shared import internal_auth
        p = request.url.path
        if p.startswith(internal_auth.GUARDED_PREFIXES) and not p.startswith("/internal/"):
            if not await internal_auth.check(request.headers):
                return JSONResponse({"detail": "forbidden"}, status_code=403)
        return await call_next(request)

    @app.get("/")
    async def root() -> JSONResponse:
        """根路径"""
        agent = agent_instance.get("agent")
        bus_ok = bus_instance.get("bus") is not None
        scheduler_ok = scheduler_instance.get("scheduler") is not None
        return JSONResponse({
            "service": f"{agent_name}_service",
            "agent_role": agent.AGENT_ROLE if agent else "not_initialized",
            "version": "0.3.0",
            "port": port,
            "message_bus": "connected" if bus_ok else "disabled",
            "scheduler": "running" if scheduler_ok else "disabled",
            "endpoints": [
                "GET /",
                "GET /health",
                "POST /ask",
                "GET /capabilities",
                "POST /bus/send",
                "GET /bus/inbox",
                "DELETE /bus/inbox",
                "GET /scheduler/jobs (Phase 3)",
                "GET /scheduler/log (Phase 3)",
            ],
        })

    @app.get("/health")
    async def health() -> JSONResponse:
        """健康检查"""
        agent = agent_instance.get("agent")
        if not agent:
            return JSONResponse(
                {"status": "starting", "agent": agent_name},
                status_code=503,
            )
        # DB 真探活：从连接池取连接跑 SELECT 1，不通则判定 degraded
        db_ok = False
        try:
            pool = await get_pool()
            async with pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            db_ok = True
        except Exception:
            db_ok = False
        # Redis 真探活（遗留收尾）：实时 ping，不再只看启动时连没连。Redis 只承载互聊/预算账本（非核心问答链路）→ down 算
        # degraded、不触发 503。
        bus = bus_instance.get("bus")
        if bus is None or bus.redis is None:
            bus_state = "disabled"
        else:
            try:
                import asyncio as _aio
                await _aio.wait_for(bus.redis.ping(), timeout=2)
                bus_state = "connected"
            except Exception:
                bus_state = "down"
        overall = "ok" if (db_ok and bus_state != "down") else "degraded"
        payload = {
            "status": overall,
            "agent": agent_name,
            "agent_role": agent.AGENT_ROLE,
            "database": "connected" if db_ok else "down",
            "message_bus": bus_state,
            "scheduler": "running" if scheduler_instance.get("scheduler") else "disabled",
        }
        # DB 不通 = 服务不健康，返 503 让监控/编排能发现
        return JSONResponse(payload, status_code=200 if db_ok else 503)

    @app.get("/live")
    async def live() -> JSONResponse:
        """存活探针（liveness）：进程还在就 200。只用来判断「要不要重启容器」，
        不查任何外部依赖——DB 短暂抖动不该触发重启（那是 readiness 的事）。"""
        return JSONResponse({"status": "alive", "agent": agent_name})

    @app.get("/ready")
    async def ready() -> JSONResponse:
        """就绪探针（readiness）：Agent 已加载 + DB 可达才算 ready（200），否则 503——
        编排器据此「该不该把流量打进来」。与 /health 同源，但语义是流量门、不是重启门。"""
        agent = agent_instance.get("agent")
        if not agent:
            return JSONResponse({"status": "starting", "agent": agent_name}, status_code=503)
        try:
            pool = await get_pool()
            async with pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
        except Exception:
            return JSONResponse(
                {"status": "not_ready", "agent": agent_name, "database": "down"}, status_code=503
            )
        return JSONResponse({"status": "ready", "agent": agent_name})

    @app.get("/health/deep")
    async def health_deep(llm: int = 0) -> JSONResponse:
        """深度健康探测：真摸 DB+Redis（+?llm=1 时再真调一次 Claude）。任一不通 → 503。外部监控/watchdog 拉它判断「活着但哑了」，
        比 /health 真。"""
        from poc_pharma.shared import health_probe
        res = await health_probe.deep_check(check_llm=bool(llm))
        res["agent"] = agent_name
        return JSONResponse(res, status_code=200 if res.get("ok") else 503)

    @app.post("/ask", response_model=AskResponse)
    async def ask(request: AskRequest) -> AskResponse:
        """Agent 处理消息"""
        agent = agent_instance.get("agent")
        if not agent:
            raise HTTPException(status_code=503, detail="Agent 未就绪")
        _refresh_agent_soul(agent)   # 跟上中央人设配置变化（换行业/企业企业专属配置），无需重启容器
        # session_id=chat_id：让 Agent 在反问后记住原始意图（下一轮历史回放）。
        # content：多模态内容块（main 摄取层填）；传了就当 user content 喂 LLM。
        # 知识库作用域：把本会话 chat_id 放进 contextvar，供 search_knowledge_base 工具按群隔离检索。
        from poc_pharma.shared.kb_tool import current_chat_id
        current_chat_id.set(request.chat_id or "")
        from poc_pharma.shared.operator_context import (
            current_agent,
            current_operator,
            current_web_uid,
        )
        current_operator.set(request.operator or "")  # 操作归因：台账写入器读它
        current_web_uid.set(str(request.web_uid or ""))  # 网页会话身份线（RBAC 判定用）
        from poc_pharma.shared import approval_turn_note
        approval_turn_note.begin(request.message)   # E1：本轮「审批已通过」说明从空开始 + 登记原话（固定回复选语种·每请求必设）
        from poc_pharma.shared import plan_mode
        request.message = plan_mode.begin(request.plan_only, request.message)   # 先出方案（每请求必设·不串）
        current_agent.set(agent_name)  # 子Agent 进度推送选飞书身份用
        # 功能开关企业覆盖层：按 chat_id(dash:{eid}) 登记本请求归属企业，is_on() 先查企业覆盖。单租户没人写过企业键 → 恒 miss
        # 走全局=行为不变。
        try:
            from poc_pharma.shared import runtime_flags as _rf
            from poc_pharma.shared import tenant as _tn
            _rf.set_request_eid(_tn.eid_from_chat_id(request.chat_id or ""))
        except Exception:  # noqa: BLE001 - 登记失败不拦主流程（回落全局层）
            pass
        try:   # 权限设置：老板改完几秒内生效（按缓存库版本号·3 秒最多看一次）
            from poc_pharma.shared import capability_policy as _cp
            await _cp.maybe_refresh()
        except Exception:  # noqa: BLE001
            pass
        # CDK 激活门：企业未激活 → Agent 不干活。仅在能确认企业未激活(status!=active)时拦；解析不到 eid(单实例/未绑) → 放行(向
        # 后兼容·不误锁)。
        if await _blocked_until_activated(request.operator or "", request.chat_id or ""):
            return AskResponse(
                agent_role=getattr(agent, "AGENT_ROLE", agent_name),
                message=request.message,
                reply="系统尚未激活。请在「我的积分」输入激活码（CDK）后，各位 AI 同事即可上线为您服务。",
                attachments=[],
            )
        # 老板停用的账号（离职员工）——飞书/网页/绑定通道进来的一律不干活（名单随角色刷新·改完几秒生效）
        if _rbac_disabled():
            return AskResponse(
                agent_role=getattr(agent, "AGENT_ROLE", agent_name),
                message=request.message, reply=_DISABLED_REPLY, attachments=[],
            )
        # 积分硬停闸（fail-open）：原来只拦飞书 bot——欠费+缓冲过后 Dashboard 照用，「4h 缓冲后硬停」在主 UI 上不成立。现在直连
        # /ask 也停；解析不到企业/异常一律放行不误伤。
        if await _blocked_by_points(request.operator or "", request.chat_id or ""):
            return AskResponse(
                agent_role=getattr(agent, "AGENT_ROLE", agent_name),
                message=request.message,
                reply="本企业 AI 额度（积分）已用尽，请到「我的积分」充值或输入激活码后继续使用。",
                attachments=[],
            )
        from poc_pharma.shared import model_registry
        # P3-b 按企业选模型：chat_id(dash:{eid}) 优先→再 operator，确保「点什么=什么」不悄悄回落默认
        await model_registry.set_request_model(request.operator or "", request.chat_id or "")
        # 个人资料批：按当前操作者预取「用户个人偏好」块（网页/飞书/企业微信/海外通道同一咽喉）
        try:
            from poc_pharma.shared import user_profile as _up
            await _up.prime(agent_name, request.operator or "", str(request.web_uid or ""))
        except Exception:  # noqa: BLE001 - 个人偏好非承重
            pass
        await _prime_temp_policy(agent_name, request)   # 组织架构：本对话临时口径（没有 → 空·零影响）
        await _prime_assistant(agent_name, request)     # 专项小助手：助手对话收窄（不是 → 零影响）
        # （覆盖率补口）：网页会话原来从不体检也从不打标——注入借沉淀持久化在这条路敞着。只扫 dash: 面（飞书面 main.py 已扫·别双
        # 报）；log-only 不拦，恶意才打污染标记。
        if (request.chat_id or "").startswith("dash:"):
            try:
                from poc_pharma.shared import injection_guard
                await injection_guard.inspect(request.message or "", source="web",
                                              chat_id=request.chat_id or "")
            except Exception:  # noqa: BLE001 - 防线4 非承重
                pass
        from poc_pharma.shared import output_files
        output_files.reset()   # 本轮产出物从零收集（contextvar task 隔离·不串别的对话）
        try:   # 自动记忆新鲜度：登记本轮原话 → 过期记忆「需要的时候再拿出来」靠它判相关
            from poc_pharma.shared import auto_memory as _am
            _am.set_query(request.message or "")
        except Exception:  # noqa: BLE001 非承重
            pass
        # E3：报价单等对外文件按本轮原话语种（永不抛）
        from poc_pharma.shared import doc_lang as _dl
        _dl.note_turn(request.message, request.content, request.chat_id)
        await _apply_ent_currency(request)   # 合并：报价单 / 合同 / 回复金额符号按企业本币（没设＝与改前一样）
        # 续办那一轮 / 已批未核销的同一句又发来 → 本轮先记「审批已通过」（只读·不核销·没有 → 零影响）
        await approval_turn_note.prime(agent_name, request.chat_id or "", request.message or "")
        reply = await agent.ask(
            request.message, session_id=request.chat_id, content_blocks=request.content
        )
        # 输出审查员：老板开关 FF_REVIEWER 开→发出前多一轮质检；fail-open。放在出口硬闸之前：审后文本仍被 identity_guard 兜底（
        # 硬线永远最后一道）。
        try:
            from poc_pharma.shared import output_reviewer
            reply = await output_reviewer.review(request.message, reply, agent=agent_name)
        except Exception:  # noqa: BLE001
            pass
        # （P11＝B）：用到临时破例的回复末尾不再加「本单按临时口径（…）」——内部留痕在审批记录 / audit_log / 工具结果里 记忆引用
        # 闭环：回复正文里真出现资产标题 → 回写 cited_count（非承重·fail-open）
        try:
            from poc_pharma.shared.memory_usage import flush_citations
            await flush_citations(reply)
        except Exception:  # noqa: BLE001
            pass
        # 出口安全层（藏模型防扒）：抹掉大模型厂商/型号 + 内部术语。价格红线/文件正交不受影响。
        try:
            from poc_pharma.shared.identity_guard import scrub
            reply = scrub(reply)
        except Exception:  # noqa: BLE001
            pass
        # 生成的图/PDF/文档 base64 带回（价格红线安全文件·体积超限自动跳过）；出错绝不影响文字回复
        try:
            attachments = output_files.pack()
        except Exception:  # noqa: BLE001
            attachments = []
        return AskResponse(
            agent_role=agent.AGENT_ROLE,
            message=request.message,
            reply=reply,
            attachments=attachments,
        )

    @app.post("/ask_stream")
    async def ask_stream(request: AskRequest, http_request: Request):  # type: ignore[no-untyped-def]
        """流式版 /ask：SSE 推「安全全文快照」，最后一帧带完整回复。

        帧格式：data: {"snapshot": "..."}\n\n；终帧 data: {"done": true, "full": "..."}\n\n。快照已在 Agent 内帧帧过
        filter_rx_price（价格红线），上游可直接整卡 PATCH。FF_STREAMING=0 时退化：不推中间帧，只发终帧（行为=整段回复）。
        对话进度：请求带 `X-QK-Progress: 1` 头（只有 main 的对话中枢流式请求带）且会话号 dash: 开头 → 另发data:
        {"progress": {...}}\n\n 帧（固定标签·见 shared/progress）。飞书等其它调用方不带头 → 帧序逐字节不变。
        """
        import asyncio as _aio
        import json as _json

        from starlette.responses import StreamingResponse

        from poc_pharma.shared.feature_flags import ff

        agent = agent_instance.get("agent")
        if not agent:
            raise HTTPException(status_code=503, detail="Agent 未就绪")
        _refresh_agent_soul(agent)   # 复核①：飞书文本/Dashboard 主聊天走流式——这里不挂=主路径不换装
        from poc_pharma.shared.kb_tool import current_chat_id
        current_chat_id.set(request.chat_id or "")
        from poc_pharma.shared.operator_context import (
            current_agent,
            current_operator,
            current_web_uid,
        )
        current_operator.set(request.operator or "")  # 操作归因（流式路径同款）
        # 流式是 Dashboard 主聊天路径，原来漏了两条上下文线
        # ①网页身份线（web_uid 不设 → RBAC 判不出网页员工）②企业开关覆盖层 eid。
        current_web_uid.set(str(request.web_uid or ""))
        from poc_pharma.shared import approval_turn_note
        approval_turn_note.begin(request.message)   # E1：流式同款（_runner 任务继承本上下文）
        from poc_pharma.shared import plan_mode
        request.message = plan_mode.begin(request.plan_only, request.message)   # 先出方案（每请求必设·不串）
        try:   # 网页/桌面对话走的是流式——原来只有非流式登记原话，过期记忆捞回在主聊天路径不生效
            from poc_pharma.shared import auto_memory as _am
            _am.set_query(request.message or "")
        except Exception:  # noqa: BLE001 非承重
            pass
        # E3：报价单等对外文件按本轮原话语种（流式同款·永不抛）
        from poc_pharma.shared import doc_lang as _dl
        _dl.note_turn(request.message, request.content, request.chat_id)
        await _apply_ent_currency(request)   # 合并：报价单 / 合同 / 回复金额符号按企业本币（没设＝与改前一样）
        current_agent.set(agent_name)  # 子Agent 进度推送选飞书身份用（流式同款）
        try:
            from poc_pharma.shared import runtime_flags as _rf
            from poc_pharma.shared import tenant as _tn
            _rf.set_request_eid(_tn.eid_from_chat_id(request.chat_id or ""))
        except Exception:  # noqa: BLE001 - 登记失败不拦主流程（回落全局层）
            pass
        try:   # 权限设置（流式同款）
            from poc_pharma.shared import capability_policy as _cp
            await _cp.maybe_refresh()
        except Exception:  # noqa: BLE001
            pass
        # CDK 激活门（流式同款）：未激活 → 单帧回执 未激活提示，不启动 LLM。
        if await _blocked_until_activated(request.operator or "", request.chat_id or ""):
            async def _gate_gen():
                yield "data: " + _json.dumps(
                    {"done": True, "full": "系统尚未激活。请在「我的积分」输入激活码（CDK）后，"
                                           "各位 AI 同事即可上线为您服务。"}, ensure_ascii=False) + "\n\n"
            return StreamingResponse(_gate_gen(), media_type="text/event-stream")
        if _rbac_disabled():   # 停用账号（流式同款）
            async def _dis_gen():
                yield "data: " + _json.dumps({"done": True, "full": _DISABLED_REPLY},
                                             ensure_ascii=False) + "\n\n"
            return StreamingResponse(_dis_gen(), media_type="text/event-stream")
        # 积分硬停闸（流式同款·fail-open）
        if await _blocked_by_points(request.operator or "", request.chat_id or ""):
            async def _pts_gen():
                yield "data: " + _json.dumps(
                    {"done": True, "full": "本企业 AI 额度（积分）已用尽，请到「我的积分」充值"
                                           "或输入激活码后继续使用。"}, ensure_ascii=False) + "\n\n"
            return StreamingResponse(_pts_gen(), media_type="text/event-stream")
        from poc_pharma.shared import model_registry
        await model_registry.set_request_model(request.operator or "", request.chat_id or "")  # 按企业选模型（chat_id 优先）
        try:   # 个人资料批：用户个人偏好块（流式同款·_runner 任务继承本上下文）
            from poc_pharma.shared import user_profile as _up
            await _up.prime(agent_name, request.operator or "", str(request.web_uid or ""))
        except Exception:  # noqa: BLE001
            pass
        await _prime_temp_policy(agent_name, request)   # 组织架构（流式同款·_runner 任务继承本上下文）
        await _prime_assistant(agent_name, request)     # 专项小助手（流式同款）
        await approval_turn_note.prime(agent_name, request.chat_id or "", request.message or "")   # E1-1（流式同款）
        from poc_pharma.shared.identity_guard import scrub as _scrub  # 出口藏模型防扒（流式同款）

        queue: _aio.Queue = _aio.Queue()
        streaming_on = ff("STREAMING", default=True)
        from poc_pharma.shared import progress as _progress
        want_progress = (http_request.headers.get(_progress.HEADER) == "1"
                         and agent_name not in _progress.SILENT_AGENTS
                         and (request.chat_id or "").startswith("dash:"))
        _first_snap = [True]

        async def _on_snapshot(text: str) -> None:
            if _first_snap[0]:
                _first_snap[0] = False
                _progress.replying(agent_name)   # 对话进度：最终回答开始出字（没订阅=零开销）
            await queue.put(("snap", text))

        async def _runner() -> None:
            from poc_pharma.shared import output_files
            output_files.reset()   # 与 /ask 同款：本轮产出物从零收集（防带出上一轮旧附件）
            try:
                full = await agent.ask(
                    request.message, session_id=request.chat_id,
                    content_blocks=request.content,
                    on_stream=_on_snapshot if streaming_on else None,
                )
                # 输出审查员：原来只接在非流式 /ask，主聊天走的流式路径整个绕过——老板开了 FF_REVIEWER 以为全量质检。终帧本就是整段文本，
                # 审后再发不破坏流式（中间快照帧照旧，终帧以审后文本为准）。fail-open 同 /ask。
                try:
                    from poc_pharma.shared import output_reviewer
                    full = await output_reviewer.review(request.message, full, agent=agent_name)
                except Exception:  # noqa: BLE001
                    pass
                # （P11＝B）：流式同款——回复末尾不再加「本单按临时口径（…）」 记忆引用闭环（与 /ask 同款·流式终帧即全文）
                try:
                    from poc_pharma.shared.memory_usage import flush_citations
                    await flush_citations(full)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    atts = output_files.pack()   # 终帧带附件（生成的图/PDF 随流式回复带回）
                except Exception:  # noqa: BLE001
                    atts = []
                await queue.put(("done", (full, atts)))
            except Exception as exc:  # 异常也走终帧，连接不悬挂；对客只给大白话，细节进日志
                print(f"[{agent_name}] ask_stream 失败: {type(exc).__name__}: {exc}")
                await queue.put(("done", ("这件事我这边处理出了点状况，请稍后再试一次～", [])))

        # 对话进度：订阅挂在建任务之前（任务复制上下文·带着订阅；Nova 进程内派工的各件副本同一个订阅），建完立刻从本请求上下文
        # 摘掉。事件直接塞进同一个队列（与快照同序）；流结束后订阅作废，迟到的事件丢弃。
        _psink = None
        if want_progress:
            _psink, _ptok = _progress.attach(lambda evt: queue.put_nowait(("prog", evt)))
            _progress.think(agent_name)
            task = _aio.create_task(_runner())
            _progress.detach(_ptok)
        else:
            task = _aio.create_task(_runner())

        async def _gen():
            try:
                while True:
                    try:
                        item = await _aio.wait_for(queue.get(), timeout=15)
                    except TimeoutError:
                        # 慢工具期间 15s 发一次 SSE 注释行保活——前端闲置检测/隧道空闲超时都不会误判连接已死（注释行按 SSE 规范被客户端忽略）。
                        yield ": keepalive\n\n"
                        continue
                    kind = item[0]
                    if kind == "prog":   # 对话进度帧（出口再查一次：只放行固定表标签与花名册名字）
                        _pe = _progress.sanitize(item[1])
                        if _pe is not None:
                            yield "data: " + _json.dumps({"progress": _pe}, ensure_ascii=False) + "\n\n"
                        continue
                    if kind == "done":
                        text, atts = item[1]
                        try:
                            text = _scrub(text)
                        except Exception:  # noqa: BLE001
                            pass
                        yield "data: " + _json.dumps(
                            {"done": True, "full": text, "attachments": atts},
                            ensure_ascii=False) + "\n\n"
                        break
                    text = item[1]
                    try:
                        text = _scrub(text)   # 帧帧过身份清洗（藏模型/内部术语）——价格红线另在 Agent 内已过
                    except Exception:  # noqa: BLE001
                        pass
                    yield "data: " + _json.dumps(
                        {"snapshot": text}, ensure_ascii=False) + "\n\n"
            finally:
                if _psink is not None:
                    _psink.closed = True   # 流已结束：后台还在跑的步骤不再往队列里塞
                if not task.done():
                    task.cancel()

        return StreamingResponse(_gen(), media_type="text/event-stream")

    @app.get("/capabilities", response_model=CapabilityResponse)
    async def capabilities() -> CapabilityResponse:
        """获取能力清单"""
        agent = agent_instance.get("agent")
        if not agent:
            raise HTTPException(status_code=503, detail="Agent 未就绪")
        return CapabilityResponse(
            agent_role=agent.AGENT_ROLE,
            capabilities=agent.get_capabilities(),
        )

    # ===== Phase 2: 4 Agent 互聊 =====

    @app.post("/bus/send", response_model=SendMessageResponse)
    async def send_message(request: SendMessageRequest) -> SendMessageResponse:
        """发送消息到另一个 Agent"""
        bus = bus_instance.get("bus")
        if not bus:
            raise HTTPException(status_code=503, detail="MessageBus 未连接")
        msg = await bus.send(
            to_agent=request.to_agent,
            msg_type=request.msg_type,
            payload=request.payload,
        )
        return SendMessageResponse(
            msg_id=msg.msg_id,
            from_agent=msg.from_agent,
            to_agent=msg.to_agent,
            msg_type=msg.msg_type,
            sent_at=msg.timestamp,
        )

    @app.get("/bus/inbox")
    async def get_inbox() -> JSONResponse:
        """查看本 Agent 收件箱"""
        return JSONResponse({
            "agent": agent_name,
            "received_count": len(_received_messages),
            "messages": _received_messages,
        })

    @app.delete("/bus/inbox")
    async def clear_inbox() -> JSONResponse:
        """清空收件箱"""
        count = len(_received_messages)
        _received_messages.clear()
        return JSONResponse({
            "agent": agent_name,
            "cleared": count,
        })

    # ===== Phase 3: 4 Agent 自主工作 =====

    @app.get("/scheduler/jobs")
    async def get_scheduled_jobs() -> JSONResponse:
        """查看定时任务列表"""
        scheduler = scheduler_instance.get("scheduler")
        if not scheduler:
            return JSONResponse({
                "agent": agent_name,
                "scheduler": "disabled",
                "jobs": [],
            })
        return JSONResponse({
            "agent": agent_name,
            "scheduler": "running",
            # 先过一遍休眠守卫——宿主刚醒、守卫还没轮到时，巡检看到的也是重算后的下次时间
            "jobs": await scheduler.jobs_info_fresh(),
        })

    @app.get("/scheduler/log")
    async def get_scheduler_log() -> JSONResponse:
        """查看任务执行日志"""
        scheduler = scheduler_instance.get("scheduler")
        if not scheduler:
            return JSONResponse({
                "agent": agent_name,
                "scheduler": "disabled",
                "log": [],
            })
        return JSONResponse({
            "agent": agent_name,
            "scheduler": "running",
            "log": scheduler.get_job_log(),
        })

    @app.post("/internal/scheduler/retry-failed", include_in_schema=False)
    async def retry_failed_jobs(request: Request) -> JSONResponse:
        """运维自愈：main 的自愈端点扇出到这里——本服务失败过且还没重试的定时任务各重跑一次。鉴权同 main 内部端点（本机令牌 + 无转
        发头 + 私网来源），不过一律 403。"""
        from poc_pharma.shared import selfheal
        await selfheal.internal_guard(request)
        scheduler = scheduler_instance.get("scheduler")
        if not scheduler:
            return JSONResponse({"agent": agent_name, "retried": [], "skipped_soon": []})
        return JSONResponse(await selfheal.retry_failed_jobs(agent_name, scheduler))

    return app
