"""「越聊越懂」客户侧（#153）——老板确认过的经验沉淀送中央、进企业人设配置。

计费只按积分（「改成按照积分吧」）：原来靠它们开通的能力对所有企业放开、用了按积分扣（扣分在 usage_tracker /中央网关
_meter，与这里无关）。本模块从此只剩「搬运工」：
- push_insights：老板 confirm_report 之后把沉淀条目推中央 /soul/evolve；中央对所有企业照收、
  /soul 投射时照注入 team_experience。
- 网络失败 / 中央还没升级（旧中央会回 403 no_evolution_pack）→ 入 Redis 外发件重试
  （老板确认过的沉淀不能因为一次网络抖动或升级先后丢在路上）。
- experience_allowed / research_allowed 保留函数签名、恒 True（旧调用点与旧测试不炸；新代码别再调）。

安全：条目先过 injection_guard 中和再上送（中央还有白名单清洗=双保险）。
价格红线正交：沉淀是软行为提示，rx_filter/RBAC 硬闸不吃它。非投射客户端 no-op。
"""
from __future__ import annotations

import json
import os
from typing import Any

_OUTBOX = "soul:evo:outbox"          # Redis list：待重发的条目批（网络失败 / 旧中央 403 才入）

# 经验沉淀在两条检索通道里的来源标记（与 experience_engine.confirm_report 写入口对齐·单一真相）。检索不再按付费档位过滤；
# 标记仍用于知识库自测只考真实上传资料（kb_self_test）等。
EXPERIENCE_KB_PREFIX = "经验沉淀-"     # KB source_name 前缀（confirm_report 建库用）
EXPERIENCE_ASSET_AUTHOR = "经验引擎"   # team_assets.created_by（confirm_report 存资产用）


def _remote() -> str:
    from poc_pharma.shared import edition
    if edition.is_community():
        return ""
    return (os.getenv("SOUL_REMOTE_URL") or "").strip().rstrip("/")


def _token() -> str:
    return (os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or "").strip()


def _central_headers() -> dict[str, str]:
    """实例→中央标准头（Bearer 令牌 + 已配则带边缘通行证）。"""
    from poc_pharma.shared.central_headers import bearer_headers
    return bearer_headers(_token())


def _clean_items(items: list[Any]) -> list[str]:
    out: list[str] = []
    for it in items or []:
        s = str(it if not isinstance(it, dict) else (it.get("content") or it.get("title") or "")).strip()
        if not s:
            continue
        try:                                    # 洞察文本源自聊天=不可信 → 先中和再上送
            from poc_pharma.shared import injection_guard
            s = injection_guard.neutralize(s)
        except Exception:  # noqa: BLE001
            pass
        out.append(s[:300])
    return out[:10]


async def _post(items: list[str]) -> tuple[bool, str]:
    """(送达, 原因)。中央对所有企业照收；旧中央（还没 up -d gateway）会回 403——当作没送达、进外发件，中央升级后下一趟自动补送
    （原来 403 当「送达」直接丢）。"""
    try:
        import httpx
        async with httpx.AsyncClient(timeout=20) as hc:
            resp = await hc.post(f"{_remote()}/soul/evolve", json={"items": items},
                                 headers=_central_headers())
        if resp.status_code == 200:
            return True, "ok"
        return False, f"http {resp.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"网络:{type(exc).__name__}"


async def push_insights(items: list[Any]) -> dict[str, Any]:
    """老板确认后调用：把沉淀条目送中央。失败入外发件（soul_relay 循环顺带重发）。"""
    if not _remote():
        return {"skipped": "非投射客户端"}
    clean = _clean_items(items)
    if not clean:
        return {"skipped": "无条目"}
    ok, why = await _post(clean)
    if ok:
        return {"ok": True}
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.lpush(_OUTBOX, json.dumps(clean, ensure_ascii=False))
        await r.ltrim(_OUTBOX, 0, 49)           # 外发件封顶 50 批
    except Exception:  # noqa: BLE001
        pass
    return {"queued": True, "why": why}


async def flush_outbox() -> int:
    """重发外发件（soul_relay.loop 每趟顺带调）。返回送达批数。"""
    if not _remote():
        return 0
    sent = 0
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        for _ in range(10):
            raw = await r.rpop(_OUTBOX)
            if not raw:
                break
            items = json.loads(raw)
            ok, _why = await _post(items)
            if not ok:
                await r.rpush(_OUTBOX, raw)     # 放回队尾，下趟再试
                break
            sent += 1
    except Exception:  # noqa: BLE001
        pass
    return sent


async def experience_allowed() -> bool:
    """计费只按积分：恒 True。

    保留签名只为旧调用点与旧测试不炸（新代码别再调）。花钱的地方照常按积分扣（usage_tracker /
    中央网关 _meter）；积分用尽 / 透支封顶由 points.points_state 一处判定，与本函数无关。"""
    return True


RESEARCH_KB_PREFIX = "研究沉淀-"   # 深研自动沉淀的来源前缀（与经验沉淀分开标记·kb_self_test 等按它区分）


def is_experience_source(source_name: str = "", created_by: str = "") -> bool:
    """判定一条检索结果是否属于「经验沉淀」（AI 提炼产物·不是客户上传的原始资料）。

    研究沉淀件另立前缀，不算经验沉淀。检索不再按它过滤；kb_self_test 用它只考真实上传资料。"""
    name = str(source_name or "")
    if name.startswith(RESEARCH_KB_PREFIX):
        return False
    return (name.startswith(EXPERIENCE_KB_PREFIX)
            or str(created_by or "") == EXPERIENCE_ASSET_AUTHOR)


def is_research_source(source_name: str = "") -> bool:
    """判定是否深研自动沉淀件（AI 研究产物·不是客户上传的原始资料）。"""
    return str(source_name or "").startswith(RESEARCH_KB_PREFIX)


async def research_allowed() -> bool:
    """计费只按积分：恒 True。

    保留签名只为旧调用点与旧测试不炸（新代码别再调）。深研每次的模型用量与联网按次搜索照常按积分扣
    （usage_tracker.record / 网关 _meter 都按 server_tool_use.web_search_requests 计）。"""
    return True
