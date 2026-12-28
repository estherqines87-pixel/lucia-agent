"""操作者上下文（碰钱操作可追溯到人）。

原状：合同/报价台账只记客户+金额+时间，不记「谁发起的」——出一份 19 万合同查不到经手人，
SOC2 CC 系列要求安全/财务相关操作可归因。本模块用 contextvar 把飞书发起人 open_id
从 /ask 入口透传到台账写入器深处（同 kb_tool.current_chat_id 模式，不改 4 个 Agent 的
ask 签名）。

数据流：main webhook 提取 event.sender.open_id → /ask body operator → service_base 入口
set 进 contextvar → 台账写入器 get_operator() 读出写「操作者」字段。
跨进程靠 HTTP body 透传（contextvar 不跨进程），各 Agent 进程入口各设各的。

存的是 open_id（ou_xxx）——飞书不可读 ID，但可经通讯录 API 反查到人，满足「可追溯」。
留痕正交：拿不到 operator（定时任务/晨会/无 sender）时为空串，写入器留空不报错。
"""

from __future__ import annotations

import contextvars

current_operator: contextvars.ContextVar[str] = contextvars.ContextVar(
    "current_operator", default=""
)

# 当前处理请求的 Agent 名（sales/client/cockpit/orchestrator/…）。/ask 入口设；子Agent 进度推送用它选「以哪个飞书身份」
# 往会话发进度卡。
current_agent: contextvars.ContextVar[str] = contextvars.ContextVar(
    "current_agent", default=""
)


# 网页登录用户 ID（app_users.user_id）。网页注册但**没绑飞书**的员工 open_id为空，RBAC 判定看到空 operator 会当成「系统
# 调用/定时任务」放行全部工具。这里补一条**独立的身份线**：只透传「他是谁」(user_id)，**绝不透传角色**——角色一律由各进
# 程自己查权威表（app_users），否则等于让调用方自报权限、可伪造。open_id 有值时本字段不参与判定。
current_web_uid: contextvars.ContextVar[str] = contextvars.ContextVar(
    "current_web_uid", default=""
)


def get_operator() -> str:
    """当前请求的发起人 open_id；拿不到（定时任务/无 sender）返回空串。"""
    return current_operator.get("") or ""


def get_web_uid() -> str:
    """当前请求的网页登录用户 ID；非网页会话/拿不到返回空串。"""
    return current_web_uid.get("") or ""


def get_agent() -> str:
    """当前处理请求的 Agent 名；拿不到返回空串。"""
    return current_agent.get("") or ""


def operator_open_id_for(app_id: str | None) -> str:
    """要拿 app_id 这个飞书应用的令牌按 open_id 调接口（写人员字段/拉进日程）时，当前发起人的 open_id 能不能用。

    open_id 按应用分命名空间：跨机器人认人后传下来的是「绑定所经那个应用」的 open_id，换了别的应用的令牌去写，
    飞书判 cross app、整行写不进（进死信永远重放不过）。确知属于别的应用 → ""（调用方留空）；不知道（老绑定没记、
    没绑定的原始 open_id、取不到应用号）→ 原样（与原来一致）。"""
    op = get_operator()
    if not op.startswith("ou_"):
        return ""
    aid = (app_id or "").strip()
    if not aid:
        return op
    try:
        from poc_pharma.shared import rbac
        bound = rbac.bind_app_of(op)
    except Exception:  # noqa: BLE001
        bound = ""
    return "" if bound and bound != aid else op


def operator_field_value() -> list[dict[str, str]] | None:
    """飞书「人员」字段(type 11)的值格式 [{"id": open_id}]；拿不到/非法 → None（留空不写）。

    人员字段会渲染成成员头像+姓名（比存 open_id 字符串友好）。但写入要求 open_id 是真实
    组织成员，非法值会让整行写入失败→防御性只接受 ou_ 开头的真 open_id（真实飞书 sender
    都满足；定时任务/测试/异常值 → None 留空，不拖垮台账写入）。
    """
    import os
    op = operator_open_id_for(os.getenv("FEISHU_APP_ID"))   # 台账写入用的是主应用（Nova）的令牌
    return [{"id": op}] if op.startswith("ou_") else None
