"""企业显示名单一来源（去假数据：根治 13 处写死「健康药业演示集团」）。

报价单 / 合同 / 组合方案 / 价目表 / 跟进邮件 / 产品图 / 周期报表 / 晨报的抬头都从这里取。

E8（英文客户实测：所有客户的报价单抬头都是「我的企业」）：原来查 `SELECT name FROM enterprises ORDER BY id`，而企业表
主键叫 `enterprise_id`、没有 `id` 列 → 每次查都失败落兜底；也没有任何部署配过 COMPANY_NAME。现在：

- **这次调用属于哪家企业**：调用方显式给的 eid 优先；没给 → `tenant.current_eid`（会话号 dash:{企业}:… 可信优先 →
  发起人反查 → 单企业部署的本机企业）——与报价单 / 合同 / 晨报读业务数据用的是同一个判定（db_client._resolve_eid
  / 各能力自己的 current_eid），抬头与单据里的数据永远是同一家。
- **单企业部署（客户机）**：env COMPANY_NAME 最优先 → 本机企业那一行的名字 → 本机企业表第一行（钉的企业号在本机库里
  找不到、或本机库意外多出几行时——客户机上的企业表只有这一家客户自己的数据）。
- **中央多租户**：按当前企业取名；认不出是哪家企业 → 兜底文字，**绝不查别家的行**（不按「第一行」取）；
  COMPANY_NAME 只给中央自家企业（CENTRAL_HOME_ENTERPRISE_ID）用——托管企业的单据不能印中央的名字。
- **兜底文字按语种**：中「我的企业」（与原来逐字一样）/ 英「My Company」/ 马「Syarikat Saya」；没指定时按这份文件的语种
  （doc_lang.resolve·判不出 = 中文）。
- 缓存按企业分开（5 分钟）；库不可用 → 这家企业上一次查到的名字 → 兜底文字（fail-open，文档生成绝不因取名失败而崩）。
"""
from __future__ import annotations

import os
import time

_TTL = 300.0
_FIRST = "first"   # 单企业部署、认不出企业号时的缓存键（本机企业表第一行）
# 缓存键 → (名字, 查到的时刻)；键 = f"e{企业号}" / _FIRST
_CACHE: dict[str, tuple[str, float]] = {}
_CACHE_MAX = 2000

FALLBACK: dict[str, str] = {"zh": "我的企业", "en": "My Company", "ms": "Syarikat Saya"}


async def _ctx_eid() -> int | None:
    """本次调用归属的企业（会话号 / 发起人 / 本机企业）。认不出 → None。永不抛。"""
    try:
        from poc_pharma.shared import operator_context, tenant
        return await tenant.current_eid(operator=operator_context.get_operator() or None)
    except Exception:  # noqa: BLE001
        return None


async def _fallback(lang: str | None) -> str:
    try:
        from poc_pharma.shared import doc_lang
        lg = doc_lang.norm(lang) if lang else await doc_lang.resolve()
    except Exception:  # noqa: BLE001
        lg = "zh"
    return FALLBACK.get(lg) or FALLBACK["zh"]


async def _query(eid: int | None, multi: bool) -> str:
    """库里的企业名（查不到 / 空 → 空串）。多租户只按企业号精确查。查库出错原样抛给调用方。"""
    from poc_pharma.db.db_client import get_connection
    async with get_connection() as conn:
        name = ""
        if eid is not None:
            name = (await conn.fetchval(
                "SELECT name FROM enterprises WHERE enterprise_id = $1", int(eid))) or ""
        if not str(name).strip() and not multi:
            name = (await conn.fetchval(
                "SELECT name FROM enterprises ORDER BY enterprise_id LIMIT 1")) or ""
    return str(name or "").strip()


async def company_display_name(eid: int | None = None, lang: str | None = None) -> str:
    """取企业显示名（供报价单 / 合同 / 晨报 / 周期报表等抬头用）。

    eid：这份单据属于哪家企业（不给 = 按本次调用的上下文认）；lang：兜底文字的语种（不给 = 这份文件的语种）。"""
    from poc_pharma.shared import tenant
    multi = tenant.is_multi_tenant_sync()
    if eid is None:
        eid = await _ctx_eid()
    env_name = (os.getenv("COMPANY_NAME") or "").strip()
    if env_name and (not multi or (eid is not None and tenant.is_home(eid))):
        return env_name
    if multi and eid is None:
        return await _fallback(lang)                   # 认不出是哪家：不查库、不取「第一行」（那是别家）
    key = f"e{int(eid)}" if eid is not None else _FIRST
    now = time.time()
    hit = _CACHE.get(key)
    if hit and hit[0] and now - hit[1] < _TTL:
        return hit[0]
    try:
        name = await _query(eid, multi)
    except Exception:  # noqa: BLE001 - 库不可用/表未建 → 上一次的名字 / 兜底，绝不崩文档生成
        name = ""
    if name:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.clear()
        _CACHE[key] = (name, now)
        return name
    if hit and hit[0]:
        return hit[0]
    return await _fallback(lang)


def _reset_for_test() -> None:
    _CACHE.clear()
