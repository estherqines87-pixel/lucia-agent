"""飞书业务台账工作区配置（A·内部资产外置）。

我方内部飞书工作区的 base app_token / 租户子域 / 各台账 table_id 是**内部资产**，
**绝不硬编码进随客户镜像出厂的 .py**。真值只从环境变量读（我方 .env·gitignored + dockerignored），
客户镜像里这些 env 未配 → 返回空 → 台账蓝链优雅降级（不外泄我方工作区结构地图）。

- `FEISHU_LEDGER_APP_TOKEN`  我方业务台账 base 的 app_token
- `FEISHU_LEDGER_TENANT`     我方飞书租户子域（如 xxxxxx，用于拼 base URL）
- `FEISHU_TID_<SLUG>`        各台账数据表 table_id（SLUG 见 _SLUGS）

正交价格红线/计费：这里只是台账定位配置，与处方药价/积分口径无关。
"""
from __future__ import annotations

import os

# 各台账 slug（← ledger 名称一一对应；env 键 = FEISHU_TID_<SLUG 大写>）
_SLUGS = (
    "quotation", "contract", "follow_up", "combo", "product_image", "marketing_ppt",
    "enterprise_visual", "inventory", "periodic_report", "management_advice", "analytics",
    "sales_order", "customer_agreement",
)


_cached_ledger_token = ""


def _ledger_token_from_redis() -> str:
    """env 未配时从 Redis 回退读**客户自建** base token（同步·短超时·失败空·进程内缓存非空值）。

    客户自建台账 base token 存 Redis `feishu:ledger_base`（feishu_provision.save_ledger_base 写）。
    独立 worker/exec 进程 env 里没有它（只有建它的那个进程 setenv 了）→ 靠这里读到 →
    台账蓝链在所有进程都有效（修：自动建 base 后 worker 记账蓝链全空）。我方内部工作区 token 仍只在 env。
    """
    global _cached_ledger_token
    if _cached_ledger_token:
        return _cached_ledger_token
    try:
        import redis
        r = redis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                           decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
        _cached_ledger_token = str(r.get("feishu:ledger_base") or "").strip()
    except Exception:  # noqa: BLE001 - Redis 不可达 → 空（蓝链降级·绝不崩）
        pass
    return _cached_ledger_token


def ledger_app_token() -> str:
    """业务台账 base app_token：我方 env 优先（内部工作区）→ 客户自建 Redis 回退。"""
    return os.getenv("FEISHU_LEDGER_APP_TOKEN", "").strip() or _ledger_token_from_redis()


def session_is_home(chat_id: str | None) -> bool:
    """这个会话属不属于中央自家（台账链接 / 台账与看板写入 / 进 AI 团队群 共用这一个口径）。

    单租户 → 恒 True（逐字节不变）。中央多租户：
    - 网页会话 `dash:{eid}:…` → 只有中央自家企业算；企业号解析不出也不算；
    - Esther 转达 `relay:{原会话}` → 剥掉前缀按原会话判（原来 `relay:dash:7:…` 被当成非网页会话放行，
      托管企业经 Esther 转达就拿到了中央台账链接）；原会话收成哈希尾 `relay:h…` 认不出 → 不算；
    - 飞书 / 企微 / 定时任务 / 秘书接入等非网页会话 = 中央自家的渠道 → 算。"""
    from poc_pharma.shared import tenant
    if not tenant.is_multi_tenant_sync():
        return True
    inner = tenant.unwrap_relay(chat_id)
    if inner is None:
        return False
    if inner.startswith("dash:"):
        eid = tenant.eid_from_chat_id(inner)
        return eid is not None and tenant.is_home(eid)
    return True


def links_allowed() -> bool:
    """当前这次调用能不能拿到台账链接（链接里带 base app_token）。

    单租户 → 恒 True（逐字节不变）。中央多租户：台账是中央自家飞书里的——本次会话不属于中央自家企业（见 session_is_home）
    → False（蓝链降级成「暂不可用」·绝不把中央的app_token 给托管企业）。飞书/企微/定时任务等非网页会话 = 中央自家的渠
    道 → 放行。"""
    from poc_pharma.shared import tenant
    if not tenant.is_multi_tenant_sync():
        return True
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        chat = current_chat_id.get("") or ""
    except Exception:  # noqa: BLE001 - 判不了 = 不给（宁可蓝链降级）
        return False
    return session_is_home(chat)


def ledger_write_allowed(eid: object = None) -> bool:
    """能不能往业务台账 / 看板（中央自家飞书里的多维表格、云空间附件、云文档、日历）里写这家的数据。

    单租户 → 恒 True（逐字节不变）。中央多租户：与 links_allowed 同口径——本次会话不属于中央自家 → False；调用方另给了
    数据归属企业 eid（如面板改价后镜像价格台账·那条路没有会话号）且不是中央自家→ False。托管企业的业务数据一律只留本地
    库，不进中央的飞书。"""
    from poc_pharma.shared import tenant
    if not tenant.is_multi_tenant_sync():
        return True
    if not links_allowed():
        return False
    return eid is None or tenant.is_home(eid)


def ledger_base_url() -> str:
    """业务台账 base 的可点 URL（app_token 未配 → 空串，蓝链优雅降级不外泄）。
    中央多租户下托管企业的网页会话 → 空串（见 links_allowed）。"""
    if not links_allowed():
        return ""
    tok = ledger_app_token()
    if not tok:
        return ""
    tenant = os.getenv("FEISHU_LEDGER_TENANT", "").strip()
    host = f"https://{tenant}.feishu.cn" if tenant else "https://www.feishu.cn"
    return f"{host}/base/{tok}"


def table_id(slug: str) -> str:
    """某台账数据表 table_id（真值在 env FEISHU_TID_<SLUG>·客户镜像空）。"""
    return os.getenv(f"FEISHU_TID_{slug.strip().upper()}", "")


def table_url(slug: str) -> str:
    """某台账「精确到表」的可点 URL（base 或 table 缺 → 尽量降级，不崩）。"""
    base = ledger_base_url()
    tid = table_id(slug)
    if base and tid:
        return f"{base}?table={tid}"
    return base


# 原有 `LEDGER_APP_TOKEN = ledger_app_token()` 模块常量已删
# ①全仓零消费方(死代码)；②加了 Redis 回退后，它会在 import 时打一次阻塞 Redis 读并把结果固化，
# 正是本轮要根治的「import 时固化」病灶本身。要 token 请调 ledger_app_token() 现读。
