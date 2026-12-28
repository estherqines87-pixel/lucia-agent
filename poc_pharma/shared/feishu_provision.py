"""飞书开箱自动化：7 个 Agent 应用的规格（加第 7 位 Argus·安全值守） / 权限 JSON / 凭证校验 / 热生效存取。

私有化客户开箱链路的「飞书步骤」数据层：
  CDK 激活 → Esther 引导注册飞书 → 配置助手（桌面自动 / 网页手动）建 6 个自建应用
  → 凭证(app_id/app_secret/verification_token)回传端点校验 → 存 Redis（卷持久，键无 TTL）
  → main 分发器热加载（notify_change 立即 + 60s 刷新循环兜底）→ Agent 飞书身份上线。

铁律：权限清单**永不含 contact（通讯录）**——RBAC 运行时判定只用自己的角色表（决策5），测试有钉子。价格红线正交：这里只
管「接入」，消息链路上的 rx_filter/风控照旧。
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from poc_pharma.shared.feishu_domain import open_api_base

# ── 应用规格（配置助手/手动指引共用的单一真相）──
# scopes 只列基础套件（im/bitable/docx/drive/calendar），绝不含 contact。
_IM_SCOPES = [
    "im:message",              # 读消息事件
    "im:message:send_as_bot",  # 以机器人身份发消息
    "im:resource",             # 收多模态（图片/语音/文件/视频）
    "im:chat",                 # 建群/拉同事进群（内部群）
    # 新租户实战抓漏：im.message.receive_v1 按下面细粒度权限决定**推不推**——缺"群内所有消息"时不@的群消息根本不送达（对口路
    # 由/寒暄/晨会全哑），私聊却正常=极难察觉。
    "im:message.p2p_msg:readonly",       # 接收单聊消息
    "im:message.group_at_msg:readonly",  # 接收群内@机器人消息
    "im:message.group_msg",              # 获取群内所有消息（敏感·官方标识无 readonly 后缀·自建应用管理员可直接开通）
]
_SUITE_SCOPES = [
    "bitable:app",             # 多维表格台账（报价/合同/项目/画像等）
    "docx:document",           # 云文档
    "drive:drive",             # 云空间（生成物上传）
    "drive:drive:readonly",    # 云空间只读（Argus 安全值守：查系统知道的文档有没有对互联网公开·只看不改）
    "calendar:calendar",       # 日历——写（建拜访日程·实弹验证写闸可过）
    "calendar:calendar:readonly",  # 日历——读（查主日历·飞书读写分离，缺它查 primary 直接 99991672·实弹抓漏）
]
# 事件订阅清单：飞书后台「事件与回调 → 添加事件」要**逐个搜索添加**（平台无批量API）——这里给出每个应用要加的事件名，前
# 端做成可逐个复制的清单，客户照着搜、不用猜。我们的 webhook 实际只消费消息接收（+撤回只记日志），别让客户加一堆用不上
# 的事件。
_APP_EVENTS = [
    {"event": "im.message.receive_v1", "label": "接收消息"},
]

_ARGUS_SCOPES = [
    "im:message",                        # 读消息事件
    "im:message:send_as_bot",            # 以机器人身份发消息（私信老板）
    "im:message.p2p_msg:readonly",       # 接收单聊消息（老板私聊它）
    "im:message.group_at_msg:readonly",  # 接收群内 @ 它的消息（只回一句「请私聊我」）
]

APP_SPECS: list[dict[str, Any]] = [
    {"role": "orchestrator", "name": "Nova · 中控调度", "desc": "AI 团队中控：意图分诊、任务分派、风控把关、项目台账",
     "scopes": _IM_SCOPES + _SUITE_SCOPES},
    {"role": "sales", "name": "Aria · 销售助理", "desc": "报价单、推广话术、产品组合、合同起草、产品图",
     "scopes": _IM_SCOPES + _SUITE_SCOPES},
    {"role": "client", "name": "Iris · 客户管家", "desc": "客户跟进、线索记录、客户分析、拜访安排",
     "scopes": _IM_SCOPES + _SUITE_SCOPES},
    {"role": "cockpit", "name": "Atlas · 经营驾驶舱", "desc": "库存分析、经营建议、周期报表",
     "scopes": _IM_SCOPES + ["bitable:app", "drive:drive"]},
    {"role": "concierge", "name": "Ann · AI 客服", "desc": "产品咨询、服务问答（对内面）",
     "scopes": _IM_SCOPES},
    {"role": "secretary", "name": "Esther · 私人秘书", "desc": "老板私人秘书：转达团队、进展收拢",
     "scopes": _IM_SCOPES},
    # 第 7 位：安全与隐私值守，只和老板私聊——权限最小集（只收发文字消息），不建群、不碰台账/文档/日历，绝不含通讯录
    # optional=不接也不影响「全部接好」（老客户升级后多出这一张卡，不该一直显示没接完）；needs_encrypt_key=配置助手多收一项
    # Encrypt Key：没有它飞书里只能发起锁定 / 踢人，确认要到网页里点（签过名的推送才认确认）
    {"role": "argus", "name": "Argus · 安全值守", "desc": "安全与隐私值守：异常登录、数据去向、授权到期等只告诉老板",
     "scopes": _ARGUS_SCOPES, "optional": True, "needs_encrypt_key": True},
]

_ROLES = {s["role"] for s in APP_SPECS}


def permission_json(scopes: list[str]) -> str:
    """飞书开发者后台「权限管理 → 批量导入」认的 JSON 格式。"""
    return json.dumps({"scopes": {"tenant": list(scopes), "user": []}}, ensure_ascii=False)


def webhook_url() -> str:
    """事件订阅统一回调地址：显式 env 优先，其次本机公网子域 PUBLIC_BASE_URL 拼接。

    M2：**绝不回落到厂商中央域名**(app.example.com)——那是厂商自己的地址，客户误填进飞书事件订阅会把事件发到错地方
    且无提示。隧道没配好时返回空占位，前端据此提示"公网隧道配好后自动填"。"""
    explicit = os.getenv("FEISHU_WEBHOOK_URL", "").strip()
    if explicit:
        return explicit
    base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if base:
        return f"{base}/webhook"
    return ""   # 隧道未配 → 空，前端提示"隧道就绪后自动填"，绝不给厂商域名让客户误用


def app_specs() -> list[dict[str, Any]]:
    """给前端/配置助手的完整规格（含可直接粘贴的权限 JSON、事件清单与回调地址）。"""
    return [{**s, "permission_json": permission_json(s["scopes"]), "webhook_url": webhook_url(),
             "events": list(_APP_EVENTS)}
            for s in APP_SPECS]


# ── 凭证校验（真调飞书,不是格式检查）──

async def validate_credentials(app_id: str, app_secret: str) -> tuple[bool, str]:
    """拿 app_id/secret 真换一次 tenant_access_token：换得到=凭证有效。失败给人话原因。"""
    app_id, app_secret = (app_id or "").strip(), (app_secret or "").strip()
    if not app_id.startswith("cli_") or len(app_secret) < 16:
        return False, "格式不对：App ID 应以 cli_ 开头，App Secret 请完整复制"
    try:
        import httpx
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{open_api_base()}/auth/v3/tenant_access_token/internal",
                             json={"app_id": app_id, "app_secret": app_secret})
            data = r.json() or {}
        if data.get("code") == 0 and data.get("tenant_access_token"):
            return True, ""
        return False, f"飞书拒绝了该凭证（code={data.get('code')}：{data.get('msg', '未知原因')}）"
    except Exception as exc:  # noqa: BLE001 - 网络问题≠凭证错，如实说
        return False, f"暂时连不上飞书开放平台（{type(exc).__name__}），请稍后重试"


# ── Redis 存取（键无 TTL·poc_redis_data 卷持久）──

_redis: Any = None
_KEY = "feishu_creds"   # hash: role → json{app_id, app_secret, verify_token}


async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis
        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    return _redis


async def duplicate_role(role: str, app_id: str) -> str | None:
    """这个 App ID 是否已经用在别的同事身上（env ∪ 配置助手）→ 那位同事的显示名；没有 → None。每位同事必须是单独的飞书应用——
    把 Argus 填成 Nova 的 App ID，Argus 的消息会被当成 Nova 的处理（反之亦然）。"""
    aid = (app_id or "").strip()
    if not aid:
        return None
    try:
        creds = await all_configured()
    except Exception:  # noqa: BLE001 - 判不了 → 不拦（save_credentials 里还会再判一次）
        return None
    for other, c in creds.items():
        if other != role and str((c or {}).get("app_id") or "").strip() == aid:
            return _ROLE_CN.get(other, other)
    return None


async def save_credentials(role: str, app_id: str, app_secret: str, verify_token: str = "",
                           encrypt_key: str = "") -> bool:
    """存一组已校验凭证。未知 role / App ID 已被别的同事占用 → 拒绝。失败返回 False（调用方如实报错，不装成功）。
    encrypt_key 只在给了时才存（其余六位的存储形状逐字节不变）。"""
    if role not in _ROLES:
        return False
    if await duplicate_role(role, app_id):
        return False
    rec: dict[str, str] = {"app_id": app_id.strip(), "app_secret": app_secret.strip(),
                           "verify_token": (verify_token or "").strip()}
    if (encrypt_key or "").strip():
        rec["encrypt_key"] = encrypt_key.strip()
    try:
        r = await _get_redis()
        await r.hset(_KEY, role, json.dumps(rec, ensure_ascii=False))
        return True
    except Exception:  # noqa: BLE001
        return False


async def load_all() -> dict[str, dict[str, str]]:
    """读全部已存凭证 {role: {app_id, app_secret, verify_token}}。Redis 不可用 → 空（env 兜底仍在）。"""
    try:
        r = await _get_redis()
        raw = await r.hgetall(_KEY) or {}
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, dict[str, str]] = {}
    for role, blob in raw.items():
        try:
            d = json.loads(blob)
            if d.get("app_id") and d.get("app_secret"):
                out[str(role)] = {"app_id": str(d["app_id"]), "app_secret": str(d["app_secret"]),
                                  "verify_token": str(d.get("verify_token", ""))}
                if d.get("encrypt_key"):   # 只有 Argus 存这一项（其余同事的形状不变）
                    out[str(role)]["encrypt_key"] = str(d["encrypt_key"])
        except Exception:  # noqa: BLE001 - 单条坏数据跳过
            continue
    return out


async def configured_roles() -> set[str]:
    return set((await load_all()).keys())


# ── 飞书接入状态·单一真相──
# 历史根因：配置助手查【面板凭证库(Redis)】、系统健康查【env FEISHU_APP_ID】——
# 早期用 .env 配的 6 应用在面板库里没有 → 助手喊"未接入"而健康喊"正常"。
# 从此所有"飞书接没接入"判定只许走这里：env 或面板库任一有凭证=已配置；
# 真换一次 tenant_access_token 成功=连通（60s 缓存防打爆飞书）。

_ENV_ROLE_CREDS = {   # role → (app_id env, app_secret env)——与 main.py 多 bot 分发器同表
    "orchestrator": ("FEISHU_ORCHESTRATOR_APP_ID", "FEISHU_ORCHESTRATOR_APP_SECRET"),
    "sales": ("FEISHU_SALES_APP_ID", "FEISHU_SALES_APP_SECRET"),
    "client": ("FEISHU_CLIENT_APP_ID", "FEISHU_CLIENT_APP_SECRET"),
    "cockpit": ("FEISHU_COCKPIT_APP_ID", "FEISHU_COCKPIT_APP_SECRET"),
    "concierge": ("FEISHU_CONCIERGE_APP_ID", "FEISHU_CONCIERGE_APP_SECRET"),
    "secretary": ("FEISHU_SECRETARY_APP_ID", "FEISHU_SECRETARY_APP_SECRET"),
    "argus": ("FEISHU_ARGUS_APP_ID", "FEISHU_ARGUS_APP_SECRET"),
}


def env_configured_roles() -> dict[str, dict[str, str]]:
    """从环境变量读已配置的角色凭证（早期/私有化 .env 通道）。Nova 兼容原始 FEISHU_APP_ID。"""
    out: dict[str, dict[str, str]] = {}
    for role, (kid, ksec) in _ENV_ROLE_CREDS.items():
        aid, sec = os.getenv(kid, "").strip(), os.getenv(ksec, "").strip()
        if aid and sec:
            out[role] = {"app_id": aid, "app_secret": sec}
    if "orchestrator" not in out:
        aid, sec = os.getenv("FEISHU_APP_ID", "").strip(), os.getenv("FEISHU_APP_SECRET", "").strip()
        if aid and sec:
            out["orchestrator"] = {"app_id": aid, "app_secret": sec}
    return out


async def all_configured() -> dict[str, dict[str, str]]:
    """已配置角色全集：面板凭证库(Redis) 压过 env 同名角色（面板是后配的、更新）。"""
    merged: dict[str, dict[str, str]] = dict(env_configured_roles())
    merged.update(await load_all())
    return merged


_LIVE_CACHE: dict[str, Any] = {"at": 0.0, "ok": False, "why": "未探测"}
_ROLE_CN = {"orchestrator": "Nova", "sales": "Aria", "client": "Iris",
            "cockpit": "Atlas", "concierge": "Ann", "secretary": "Esther", "argus": "Argus"}
# 不能当「主凭证」（建台账 / 写台账 / 拉群）的应用：Argus 权限最小集（没有多维表格与云文档）、也不进 AI 团队群
NOT_PRIMARY = frozenset({"argus"})


def _is_net_error(why: str) -> bool:
    """探活失败原因是「网络类」（连不上飞书）而非「凭证真失效」——validate_credentials 的网络分支文案含这些词。网络类不该置黄/
    触发重建应用（老板断网点一键会重复建）。"""
    w = str(why or "")
    return any(k in w for k in ("连不上", "请稍后重试", "暂时"))


async def unified_status() -> dict[str, Any]:
    """{configured, roles, live, why}——configured=有凭证（env 或面板库）；
    live=真换 tenant_access_token 成功（60s 缓存·不打爆飞书）。

    原来只探一个角色——Nova 凭证吊销+其余5个正常→全黄，反之全绿误导。改成**全部已配置角色并发探**：全通=绿；谁失效点谁
    的名（客户一眼知道该改哪个应用）。"""
    import asyncio
    import time
    creds = await all_configured()
    if not creds:
        return {"configured": False, "roles": [], "live": False, "why": "未配置任何应用凭证",
                "role_status": {}}
    now = time.time()
    if now - float(_LIVE_CACHE["at"]) > 60:
        roles = sorted(creds)
        results = await asyncio.gather(
            *(validate_credentials(creds[r]["app_id"], creds[r]["app_secret"]) for r in roles),
            return_exceptions=True)
        bad: list[str] = []            # 真失效（飞书拒绝凭证/格式错）——置黄+计入可重配
        net = 0                        # 网络原因（连不上飞书）——不算失效，别误黄误触重建
        any_ok = False
        per_role: dict[str, str] = {}          # role → ""=连通/网络波动 / why=真失效原因（卡片级三态用）
        for role, res in zip(roles, results):
            if isinstance(res, BaseException):
                per_role[role] = ""            # 探活本身异常=网络类，不当凭证失效
                net += 1
            elif res[0]:
                per_role[role] = ""
                any_ok = True
            elif _is_net_error(res[1] or ""):
                # 网络抖动/飞书 5xx≠凭证失效——不置黄（否则老板断网点一键会重复建应用）
                per_role[role] = ""
                net += 1
            else:
                per_role[role] = res[1] or "未知原因"
                bad.append(f"{_ROLE_CN.get(role, role)}:{res[1] or '未知原因'}")
        if bad:
            ok = False
            why = "连通异常 → " + "；".join(bad[:3]) + (f"（另 {len(bad) - 3} 个）" if len(bad) > 3 else "")
        elif net and not any_ok:
            # 全是网络波动、没一个真连通也没真失效 → 保留上次已知状态，绝不误翻黄/绿
            ok = bool(_LIVE_CACHE.get("ok"))
            why = "暂时探测不到飞书（网络波动），保持上次状态"
        else:
            ok = True
            why = f"{len(roles)} 个应用全部连通正常"
        _LIVE_CACHE.update({"at": now, "ok": ok, "why": why, "per_role": per_role})
    return {"configured": True, "roles": sorted(creds), "live": bool(_LIVE_CACHE["ok"]),
            "why": str(_LIVE_CACHE["why"]),
            "role_status": dict(_LIVE_CACHE.get("per_role") or {})}


def bust_live_cache() -> None:
    """凭证刚保存/删除后调用——下一次状态查询立即真探活（别让 60s 缓存拖着黄灯/绿灯不变）。"""
    _LIVE_CACHE["at"] = 0.0


# ── 热生效通知：main 启动时注册回调；凭证保存后立即刷新路由（60s 循环仍兜底）──

_listeners: list[Callable[[], Any]] = []


def on_change(cb: Callable[[], Any]) -> None:
    if cb not in _listeners:
        _listeners.append(cb)


_CHANGE_CHANNEL = "feishu:provision:changed"


async def notify_change() -> None:
    # ① 本进程回调（同进程调用方·向后兼容）
    for cb in list(_listeners):
        try:
            res = cb()
            if hasattr(res, "__await__"):
                await res
        except Exception:  # noqa: BLE001 - 刷新失败不影响保存本身，循环兜底
            pass
    # ② 跨进程广播（容器化：feishu_config 现在在【常态Agent 容器】里存凭证→main 是别的进程，靠进程内 _listeners 收不到 → 经
    # Redis 广播，main 订阅后立即热刷 bot 路由/验签 token。60s 轮询仍兜底。）
    try:
        r = await _get_redis()
        await r.publish(_CHANGE_CHANNEL, "1")
    except Exception:  # noqa: BLE001
        pass


async def listen_changes(cb: Callable[[], Any]) -> None:
    """订阅跨进程凭证变更 → 触发 cb（main 启动挂一个后台任务调它）。断线自重连、永不抛。

    根治连接泄漏：本模块的 Redis 客户端带 socket_timeout=2，原实现用`pubsub.listen()` 阻塞读——频道平时没消息，2 秒就抛
    超时 → 落进 except → 重新订阅，而旧订阅从不关闭 = 每 7 秒漏一个连接，漏到进程句柄上限后主服务所有请求 500（Too
    many open files），靠健康巡检重启续命。现在：带超时轮询（没消息返回 None·不抛）+ 无论怎么退出都在 finally 里关掉本
    次订阅。"""
    import asyncio
    while True:
        pubsub = None
        try:
            r = await _get_redis()
            pubsub = r.pubsub()
            await pubsub.subscribe(_CHANGE_CHANNEL)
            while True:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg and msg.get("type") == "message":
                    try:
                        res = cb()
                        if hasattr(res, "__await__"):
                            await res
                    except Exception:  # noqa: BLE001
                        pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - Redis 抖动/断线 → 稍等重订阅（期间 60s 轮询兜底）
            await asyncio.sleep(5)
        finally:
            if pubsub is not None:
                try:
                    await pubsub.aclose()
                except Exception:  # noqa: BLE001
                    pass


# ── 业务台账 base：自动建/存取/注入（部署审计·台账链三重断根治之二三）────────────
# 私有部署里没人手工去飞书建多维表格 base 再抄 app_token——配置助手校验凭证通过后，
# 这里自动建一个、存 Redis、注入 env（FEISHU_LEDGER_APP_TOKEN）。13 个写入器与
# workspace.ledger_app_token() 全读 env → 单点注入，一行老代码不用改。

_LEDGER_KEY = "feishu:ledger_base"
_PRIMARY_ORDER = ("orchestrator", "sales", "client", "cockpit", "concierge", "secretary")


async def primary_credentials() -> tuple[str, str] | None:
    """挑一套「主」凭证（建 base/台账写入用）：按固定顺序取第一套已配置的。没有 → None。

    #14 根治：all_configured(env∪面板)——原只读 load_all(面板库),凭证在 .env 时建台账/
    建 base 全链取空 skip（状态却显示已接入=摆设）。与拉群/状态判定统一单一真相。"""
    creds = {r: c for r, c in (await all_configured()).items() if r not in NOT_PRIMARY}
    for role in _PRIMARY_ORDER:
        if role in creds:
            return creds[role]["app_id"], creds[role]["app_secret"]
    if creds:
        first = next(iter(creds.values()))
        return first["app_id"], first["app_secret"]
    return None


async def load_ledger_base() -> str:
    try:
        r = await _get_redis()
        return str(await r.get(_LEDGER_KEY) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


async def save_ledger_base(app_token: str) -> bool:
    try:
        r = await _get_redis()
        await r.set(_LEDGER_KEY, (app_token or "").strip())
        return True
    except Exception:  # noqa: BLE001
        return False


async def apply_ledger_token_env() -> str:
    """把台账 base token 注入本进程 env（env 已有真值则不动）。返回生效值（可空）。"""
    cur = os.getenv("FEISHU_LEDGER_APP_TOKEN", "").strip()
    if cur:
        return cur
    tok = await load_ledger_base()
    if tok:
        os.environ["FEISHU_LEDGER_APP_TOKEN"] = tok
    return tok


async def ensure_ledger_base() -> str:
    """确保业务台账 base 存在：env/Redis 已有 → 注入返回；都没有 → 用主凭证真建一个
    多维表格 base（名「经营数据台账」），存 Redis + 注入 env。建不了 → 空串（优雅降级）。"""
    tok = await apply_ledger_token_env()
    if tok:
        return tok
    cred = await primary_credentials()
    if not cred:
        return ""
    ok_t, tk = await tenant_consistency()
    if not ok_t:
        print(f"[Feishu] ⛔ 建台账拦截：六应用不在同一飞书租户({tk})——"
              "请在配置助手把六个应用统一成同一租户后重试（积压#105 bug② 防孤儿 base）")
        return ""
    app_id, secret = cred
    try:
        import httpx
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(
                f"{open_api_base()}/auth/v3/tenant_access_token/internal",
                json={"app_id": app_id, "app_secret": secret})
            tenant_tok = (r.json() or {}).get("tenant_access_token", "")
            if not tenant_tok:
                return ""
            r2 = await c.post(
                f"{open_api_base()}/bitable/v1/apps",
                headers={"Authorization": f"Bearer {tenant_tok}"},
                json={"name": "经营数据台账"})
            data = r2.json() or {}
            app_token = str(((data.get("data") or {}).get("app") or {}).get("app_token") or "")
        if not app_token:
            return ""
        await save_ledger_base(app_token)
        os.environ["FEISHU_LEDGER_APP_TOKEN"] = app_token
        return app_token
    except Exception:  # noqa: BLE001 - 建不了就降级（首次业务写入还有懒建兜底）
        return ""


async def _boss_open_id() -> str:
    """绑定了飞书的老板 open_id（enterprises.boss_user_id → app_users.feishu_open_id）。
    单企业实例恰一行；查不到/没绑 → 空串。"""
    oid, _ = await _boss_open_id_with_app()
    return oid


async def _boss_open_id_with_app() -> tuple[str, str]:
    """老板 (open_id, 绑定来源应用 app_id)（bug①）。老库无新列 → 来源空串。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            try:
                row = await conn.fetchrow(
                    "SELECT u.feishu_open_id, COALESCE(u.feishu_bind_app_id,'') AS bind_app "
                    "FROM enterprises e JOIN app_users u ON u.user_id=e.boss_user_id "
                    "ORDER BY e.enterprise_id LIMIT 1")
            except Exception:  # noqa: BLE001 - 老库无 feishu_bind_app_id 列
                row = await conn.fetchrow(
                    "SELECT u.feishu_open_id, '' AS bind_app FROM enterprises e "
                    "JOIN app_users u ON u.user_id=e.boss_user_id ORDER BY e.enterprise_id LIMIT 1")
            return (str((row or {}).get("feishu_open_id") or "").strip(),
                    str((row or {}).get("bind_app") or "").strip())
    except Exception:  # noqa: BLE001
        return "", ""


async def tenant_consistency() -> tuple[bool, str]:
    """六凭证同租户对账（bug②）。数据源=main webhook 顺手采集的事件头 tenant_key（Redis qk:feishu:tenant:{app_id}·零新增权限）。
    已配置应用中已知租户出现 ≥2 个不同值 →(False, "tkA≠tkB")；已知 0/1 个 → (True, "unverified")=校验不了宁可放行（维
    持既有行为），但**明知不一致时绝不放行**建群/建台账——那正是 的孤儿群/孤儿 base 根因。"""
    try:
        creds = await all_configured()
        if not creds:
            return True, "no_credentials"
        r = await _get_redis()
        seen: dict[str, str] = {}
        for _role, c in creds.items():
            aid = str(c.get("app_id") or "").strip()
            if not aid:
                continue
            v = await r.get(f"qk:feishu:tenant:{aid}")
            if v:
                seen[aid] = v if isinstance(v, str) else v.decode("utf-8")
        distinct = sorted(set(seen.values()))
        if len(distinct) >= 2:
            return False, "≠".join(distinct[:3])
        return True, distinct[0] if distinct else "unverified"
    except Exception:  # noqa: BLE001 - 对账系统自身故障不拦业务
        return True, "check_unavailable"


def _link_share_reason(code: int) -> str:
    """开链接分享失败的人话原因（销账）：1063002/1063003 = 应用**不是这份 base 的所有者**（人工建的台账特例），不是缺 scope——
    旧兜底写死「缺 drive 权限」曾连误导两轮排障。按真实错误码分场景说人话。"""
    if code in (1063002, 1063003):
        return ("应用不是这份台账的所有者（人工建的 base）——请所有者在飞书把应用加为"
                "「可管理」协作者后重试，或由所有者手工开链接分享")
    return f"开链接分享失败(code={code or '未知'})——应用可能缺 drive 权限或凭证失效"


async def share_ledger_base() -> dict[str, bool | str]:
    """把台账 base 分享出去：
    ①开租户内链接可读——员工点 AI 消息里的蓝链秒开、不用申请；
    ②老板加为协作者——17 张表在老板云文档「与我共享」直接可见。
    应用建的文档默认归应用所有、对人不可见，这两步就是补可见性。
    全程 best-effort：无 scope/没绑老板/失败 → 如实返回，绝不阻断建表主流程。"""
    out: dict[str, bool | str] = {"link_share": False, "boss_shared": False, "reason": ""}
    tok = await ensure_ledger_base()
    cred = await primary_credentials()
    if not tok or not cred:
        out["reason"] = "未接飞书或台账未建"
        return out
    app_id, secret = cred
    try:
        import httpx
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(
                f"{open_api_base()}/auth/v3/tenant_access_token/internal",
                json={"app_id": app_id, "app_secret": secret})
            ttok = (r.json() or {}).get("tenant_access_token", "")
            if not ttok:
                out["reason"] = "取租户token失败"
                return out
            headers = {"Authorization": f"Bearer {ttok}"}
            # ① 租户内链接可读（员工点蓝链免申请）
            r1 = await c.patch(
                f"{open_api_base()}/drive/v1/permissions/{tok}/public?type=bitable",
                headers=headers, json={"link_share_entity": "tenant_readable"})
            _d1 = r1.json() or {}
            out["link_share"] = _d1.get("code") == 0
            if not out["link_share"]:
                out["reason"] = _link_share_reason(int(_d1.get("code") or 0))
            # ② 老板加协作者（云文档「与我共享」可见·可管理）
            oid, bind_app = await _boss_open_id_with_app()
            if oid and bind_app and bind_app != app_id:
                # bug①：open_id 按应用隔离——老板经别的 bot 绑定时，用主应用 token 分享必然 cross app 失败。与其静默假成功，不如指条能走
                # 的路。
                out["reason"] = ("老板绑定经由其他 AI 同事完成（跨应用身份不通），请在后台重新生成"
                                 "绑定码、发给中控(Nova) 私聊重绑，再点一次「一键建台账」即可")
            elif oid:
                r2 = await c.post(
                    f"{open_api_base()}/drive/v1/permissions/{tok}/members"
                    "?type=bitable&need_notification=false",
                    headers=headers,
                    json={"member_type": "openid", "member_id": oid, "perm": "full_access"})
                _d2 = r2.json() or {}
                out["boss_shared"] = _d2.get("code") == 0
                if not out["boss_shared"]:
                    out["reason"] = f"加老板协作者失败(code={_d2.get('code')})"
            else:
                out["reason"] = "老板未绑飞书（后台「绑飞书」后重按一键建台账即可）"
        if not out["link_share"] and not out["reason"]:
            out["reason"] = _link_share_reason(0)
    except Exception as e:  # noqa: BLE001
        out["reason"] = f"分享失败:{type(e).__name__}"
    return out
