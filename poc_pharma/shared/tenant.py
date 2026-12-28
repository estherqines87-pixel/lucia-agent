"""企业租户隔离单一咽喉。

所有需按企业隔离的读写，enterprise_id 都从这里解析——杜绝历史上散落在 5 个文件里各写各的
`_eid_from_chat_id` 判定不一致（本身就是串流温床）。

**单租户客户实例 与 中央多租户栈 用同一套代码，靠"本机有几家企业"自动区分：**

- **客户实例**（部署出去的每台机器 = 恰好一家企业·bootstrap_local_boss 建一行 enterprises）：
  `own_eid()` 返回那唯一一家；历史无归属（enterprise_id IS NULL）数据经迁移 0010 回填到它；
  过滤 `WHERE enterprise_id = own_eid` 看得到自己全部 → **零破坏**。

- **中央多租户栈**（我们本机注册多家 demo/真企业共用一套库）：
  `own_eid()` 返回 None（有多行 enterprises）；每次调用必须靠 chat_id(`dash:{eid}`) 或 operator
  派生真实调用者 eid；派生不出 → 拒绝跨企业读（fail-closed·绝不回落全库）。

铁律：过滤条件用 `enterprise_id = $eid`，**绝不用 `OR enterprise_id IS NULL`**（那是串流口子）。
"""
from __future__ import annotations

import os
import re
from typing import Any

# own_eid / 租户模式 缓存（单租户实例恒定不变·避免每次查库）。
_OWN_EID: int | None = None
_MODE: str = ""   # "single" | "multi" | "empty"（未解析=""）
_OWN_EID_RESOLVED = False

# operator→eid 反查缓存（60s TTL·见 current_eid 注释）
_OP_EID_CACHE: dict[str, tuple[int | None, float]] = {}
_OP_EID_TTL = 60.0
_OP_EID_NEG_TTL = 5.0   # 负结果短缓存（瞬断不放大）


def eid_from_chat_id(chat_id: str | None) -> int | None:
    """从 Dashboard 后端派生的 chat_id `dash:{eid}:{uid}` 解析可信企业 ID（前端不可伪造）。

    非 dash 前缀（飞书原生 chat_id oc_… / 公网访客 sid）→ None：调用方再走 own_eid 兜底。
    这是全仓唯一权威实现——旧的 memory_context/model_registry/webauth/conversation_store
    各自的同名函数应逐步收敛到本函数。"""
    if chat_id and chat_id.startswith("dash:"):
        parts = chat_id.split(":")
        if len(parts) >= 3 and parts[1].isdigit():
            return int(parts[1])
    return None


# Esther 转达团队用的会话号（agents/secretary/capabilities/team_relay.relay_chat_id）：
# relay:{原会话}（网页 dash:… / 飞书 oc_… / 发起人）；原会话太长（>80 列宽）时收成 relay:h{24 位十六进制}。
RELAY_PREFIX = "relay:"
_RELAY_HASHED = re.compile(r"h[0-9a-f]{24}")


def unwrap_relay(chat_id: str | None) -> str | None:
    """剥掉 Esther 转达前缀，还原发起会话（relay:dash:{eid}:… 原来被当成「非网页会话」）。

    不是转达 → 原样返回；relay:{原会话} → 原会话（多层也剥）；收成哈希尾的 relay:h… → None（认不出原会话，
    调用方在多企业下按「归属不明」处理）。本函数不判企业，只还原会话号。"""
    c = str(chat_id or "")
    while c.startswith(RELAY_PREFIX):
        c = c[len(RELAY_PREFIX):]
        if _RELAY_HASHED.fullmatch(c):
            return None
    return c


def _env_instance_eid() -> int | None:
    """install 时可写 env INSTANCE_ENTERPRISE_ID 显式钉死本实例企业（最高优先·最稳）。"""
    v = (os.getenv("INSTANCE_ENTERPRISE_ID") or "").strip()
    return int(v) if v.isdigit() else None


async def _resolve() -> None:
    """一次性解析本实例 own_eid + 租户模式，缓存。查库失败不缓存（下次再试）。"""
    global _OWN_EID, _MODE, _OWN_EID_RESOLVED
    if _OWN_EID_RESOLVED:
        return
    env_eid = _env_instance_eid()
    if env_eid is not None:
        _OWN_EID, _MODE, _OWN_EID_RESOLVED = env_eid, "single", True
        return
    if is_multi_tenant_sync():
        # 同类兜底一并收：中央多租户绝不「库里只有一家就当它」——那一行只是眼下注册了的第一家，而且结果进程内永久缓存：第二家注
        # 册后，这个进程仍把所有认不出归属的调用算给第一家。
        _OWN_EID, _MODE, _OWN_EID_RESOLVED = None, "multi", True
        return
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT enterprise_id FROM enterprises LIMIT 2")
    except Exception:  # noqa: BLE001 - 库没起/无表 → 不缓存，下次再试
        return
    if len(rows) == 1:
        _OWN_EID, _MODE = int(rows[0]["enterprise_id"]), "single"
    elif len(rows) == 0:
        # 还没有企业（刚装好、第一家没注册）：不缓存。原来记死了，注册完也认不出自己是哪家，要重启才好——渠道 / CRM / 公司文件都
        # 回「本机还没有企业信息」（照开源版说明从头装一遍实测）。
        _OWN_EID, _MODE = None, "empty"
        return
    else:
        _OWN_EID, _MODE = None, "multi"
    _OWN_EID_RESOLVED = True


async def own_eid() -> int | None:
    """本实例"自己企业" eid：env 显式 > 恰好一行 enterprises > None（多租户/空）。
    单租户客户机恒返回自己的 eid；中央多租户返回 None。"""
    await _resolve()
    return _OWN_EID


async def nothing_registered() -> bool:
    """库里确实一家企业都没有（刚装好）。查不到库 / 判不出 → False。"""
    await _resolve()
    return _OWN_EID is None and not _OWN_EID_RESOLVED and _MODE == "empty"


def is_multi_tenant_sync() -> bool:
    """本实例是否多租户——**纯显式开关**（加固·铁令：绝不弄坏客户）。

    只认 env `FF_MULTI_TENANT=1` 且**未钉 INSTANCE_ENTERPRISE_ID**：
    - 客户机：install 从不设 FF_MULTI_TENANT（且会钉 INSTANCE_ENTERPRISE_ID）→ **恒 False=永远单租户**，
      KB 永不命名空间化、永不因"库里意外多出一行企业"而让客户知识库静默消失（旧版数行企业的启发式已弃）；
    - 中央栈：我们在 .env 显式设 FF_MULTI_TENANT=1 → True → 隔离引擎生效。
    这样"多租户"是一个我们主动打开的开关，绝无被动误触的可能。"""
    if _env_instance_eid() is not None:
        return False
    return os.getenv("FF_MULTI_TENANT", "0") == "1"


async def is_multi_tenant() -> bool:
    """异步壳（判定纯 env·不查库）。保留 async 签名兼容既有 await 调用点。"""
    return is_multi_tenant_sync()


def home_eid_sync() -> int | None:
    """中央多租户栈上「中央自己那家企业」（厂商自家）的 eid——只认显式 env `CENTRAL_HOME_ENTERPRISE_ID`。

    为什么不复用 INSTANCE_ENTERPRISE_ID：钉了它 = 单租户（见 is_multi_tenant_sync），中央不能设。
    中央的全局渠道（WorkBuddy 拉取 / 秘书主动汇报 / 企微群机器人 / 企微私信 / 值班群 / 飞书 bot /
    公网对外客服）都是「中央自家」的——多租户下只有这家企业的通知/状态可以进这些渠道。
    没配 → None：全局渠道一律不推（fail-closed·宁可中央自家少一条提醒，绝不把托管企业的内容抄送出去）。
    单租户不读它（调用方走 home_eid() → own_eid）。"""
    v = (os.getenv("CENTRAL_HOME_ENTERPRISE_ID") or "").strip()
    return int(v) if v.isdigit() and int(v) > 0 else None


async def home_eid() -> int | None:
    """「本机全局渠道归属的那家企业」：单租户 = own_eid（客户机就一家）；多租户 = home_eid_sync()。"""
    if not is_multi_tenant_sync():
        return await own_eid()
    return home_eid_sync()


def is_home(eid: Any) -> bool:
    """多租户下这个 eid 是不是中央自家企业（单租户恒 True：本机就一家·调用方别靠它判单租户）。"""
    if not is_multi_tenant_sync():
        return True
    home = home_eid_sync()
    try:
        return home is not None and eid is not None and int(eid) == home
    except (TypeError, ValueError):
        return False


# ── 通知归属（中央多租户下没带企业号的通知被通知链 fail-closed 整条丢掉）──
# 通知链（secretary_outbox / ops_notify）多租户下只认显式企业号；单租户本来就不看它。
# 下面两个给调用点拼关键字参数：单租户恒 {}——调用与原来逐字节一致（连参数形状都不变）。

def home_eid_kw() -> dict[str, Any]:
    """本机自家的通知（飞书台账死信 / 后台配额让路 / AI 团队群巡检 / 项目台账提醒 …）带的企业号参数。

    单租户 → {}；多租户 → {"eid": 中央自家企业}；没配 CENTRAL_HOME_ENTERPRISE_ID → {}（归属不明·通知链照旧不推）。"""
    if not is_multi_tenant_sync():
        return {}
    home = home_eid_sync()
    return {"eid": home} if home is not None else {}


async def request_eid() -> int | None:
    """本次请求归属的企业：会话号 dash:{eid}:…（含 Esther 转达 relay:dash:{eid}:…）优先 → 发起人反查 → own_eid。

    与 current_eid 的区别：先剥转达前缀；多租户下非网页会话（飞书 / 企微 / 定时任务·本机自家的渠道，
    与 feishu.workspace.session_is_home 同口径）发起人认不出时归中央自家企业。会话号与发起人都从请求上下文
    （kb_tool.current_chat_id / operator_context）现读。转达会话号收成哈希尾认不出 → 只看发起人。"""
    chat, op = "", ""
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        chat = current_chat_id.get("") or ""
    except Exception:  # noqa: BLE001
        chat = ""
    try:
        from poc_pharma.shared.operator_context import get_operator
        op = get_operator() or ""
    except Exception:  # noqa: BLE001
        op = ""
    inner = unwrap_relay(chat)
    eid = eid_from_chat_id(inner) if inner else None
    if eid is not None:
        return eid
    eid = await current_eid(chat_id=None, operator=op or None)
    if eid is None and is_multi_tenant_sync() and inner is not None and not inner.startswith("dash:"):
        eid = home_eid_sync()
    return eid


async def request_eid_kw() -> dict[str, int]:
    """某次请求触发的通知（出图完成 …）带的企业号参数：单租户 → {}；多租户 → 本次请求那家（认不出 → {}）。"""
    if not is_multi_tenant_sync():
        return {}
    eid = await request_eid()
    return {"eid": int(eid)} if eid is not None else {}


def reset_cache() -> None:
    """测试用：清 own_eid / 模式 缓存（不同租户拓扑间切换）。"""
    global _OWN_EID, _MODE, _OWN_EID_RESOLVED
    _OWN_EID, _MODE, _OWN_EID_RESOLVED = None, "", False


def _ctx_chat_id() -> str:
    """调用方没传会话号时，取本请求入口设好的会话号（`kb_tool.current_chat_id`·同事服务 /ask、/ask_stream 入口设）。

    网页 / 桌面登录、没绑飞书的账号，转给同事时 operator（飞书 open_id）是空的——只按 operator 认企业的二十来个能力（
    Atlas 销售分析 / 周期报表 / 晨报 / 库存建议、Iris 客户分析等）在中央多租户上认不出企业 → 按规矩读空（实测：托管企
    业问 Atlas「哪个客户买得最多」答「没有订单数据」）。`dash:{企业}:…` 会话号由后端派生、前端造不出来，与显式传
    chat_id 同一可信级别；非 dash 会话号照旧解析为 None。只读已加载的模块，不为此 import 知识库（网关等轻进程不受影响）。"""
    import sys as _sys
    kb = _sys.modules.get("poc_pharma.shared.kb_tool")
    if kb is None:
        return ""
    try:
        return str(kb.current_chat_id.get() or "")
    except Exception:  # noqa: BLE001
        return ""


async def current_eid(chat_id: str | None = None, operator: str | None = None) -> int | None:
    """解析【本次调用归属企业】：chat_id(dash) 可信优先 → operator 反查 app_users → own_eid 兜底。

    - 客户单租户实例：前两者常为空 → 落 own_eid = 自己企业（不破坏任何本机功能）。
    - 中央多租户：前两者派生出真实 eid；都派生不出 → own_eid 也 None → 返回 None，
      调用方据此 fail-closed（读空/拒绝），**绝不把别家数据带出**。
    """
    eid = eid_from_chat_id(chat_id or _ctx_chat_id())
    if eid is not None:
        return eid
    if operator:
        # operator→eid 进程内 TTL 缓存：db_client 七个 fetch_* 接上下文解析后，报价单多产品 gather 每条都会走到这里——没缓存=每
        # 次查价多一条 SQL。归属关系几乎不变（app_users 行不换企业），60s 缓存无害；查不到(None)也缓存，防对陌生 operator 反复
        # 打库。
        import time as _time
        now = _time.monotonic()
        hit = _OP_EID_CACHE.get(operator)
        # 负结果（None=查无此人 **或** 一次被吞掉的 DB 抖动）只缓存 5s——原来统一 60s 会把一次瞬断放大成「整整一分钟全线查空」，
        # 且自愈后无从排查。
        if hit is not None and now - hit[1] < (_OP_EID_TTL if hit[0] is not None else _OP_EID_NEG_TTL):
            eid = hit[0]
            return int(eid) if eid is not None else await own_eid()
        try:
            from poc_pharma.shared import webauth
            eid = await webauth.enterprise_id_of(operator=operator)
            if len(_OP_EID_CACHE) > 500:   # 上限防无界增长（陌生 operator 刷洗）
                _OP_EID_CACHE.clear()
            _OP_EID_CACHE[operator] = (int(eid) if eid is not None else None, now)
            if eid is not None:
                return int(eid)
        except Exception:  # noqa: BLE001
            pass
    return await own_eid()


async def require_eid(chat_id: str | None = None, operator: str | None = None) -> int | None:
    """同 current_eid，语义强调："解析不出就该 fail-closed"。返回 None 时调用方必须拒绝跨企业读。"""
    return await current_eid(chat_id, operator)


def scope_kb(base_scope: str, eid: int | None) -> str:
    """知识库 scope 企业命名空间化：`internal` → `internal:{eid}`（有 eid 时）。

    无 eid（未注册/中央无法归属）→ 保持裸 scope（向后兼容·单实例迁移前旧数据）。
    concierge_kb 等对外固定 scope 不在此处理（各自隔离）。"""
    s = (base_scope or "").strip()
    if eid is not None and s and ":" not in s:
        return f"{s}:{eid}"
    return s


def tenant_and(eid: int | None, params: list[Any], alias: str = "") -> str:
    """老业务表(products/customers/prices/orders/customer_agreements)按企业隔离的过滤片段(F3)。

    **单租户/未开多租户 → 返回空串、params 一字不动**（客户机查询逐字节不变=零改动铁律）。多租户 且 有 eid → 把 eid 压
    进 params、返回 ` AND {alias}enterprise_id = $N`。**多租户 且 eid=None → fail-closed 返回 ` AND FALSE`（匹配空集）
    **——与 kb_tool`_internal_scope` 同口径:解析不出归属(空 operator 的定时任务/晨报)宁可看不到数据,绝不读穿全部租户(此
    前返回空串=聚合所有企业的营收/库存,跨租户读泄漏)。alias 用于 JOIN 里指定表（如 "c." → "c.enterprise_id"）。

    价格红线正交：只缩「看哪家企业的行」，绝不改价格 null 逻辑——加 WHERE 只会让行更少，
    永不可能让某条被置 null 的 Rx 价重新出现。
    """
    if not is_multi_tenant_sync():
        return ""
    if eid is None:
        return " AND FALSE"
    params.append(int(eid))
    col = f"{alias}enterprise_id" if alias else "enterprise_id"
    return f" AND {col} = ${len(params)}"


def eid_of(row: Any) -> int | None:
    """从 DB 行安全取 enterprise_id（可能不存在/NULL）。"""
    try:
        v = row.get("enterprise_id") if hasattr(row, "get") else row["enterprise_id"]
        return int(v) if v is not None else None
    except (KeyError, TypeError, ValueError):
        return None
