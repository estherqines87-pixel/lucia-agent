"""端到端深度健康探测——挡"容器活着但哑了"的雷。

普通 /health 只说"进程在"；这里**真摸一遍依赖**：DB SELECT 1 + Redis PING +（可选）一次极小 Claude
调用。任一不通 = 服务实际哑了 → 经 ops_notify 告警（Redis 去重·多进程同一故障窗口只报一次·不刷屏）。

设计：best-effort·绝不抛·绝不影响主流程。LLM 探测用最便宜 Haiku、max_tokens=2，每次成本可忽略
（≈¥0.001）。告警真送达取决于是否配了 FEISHU_ONCALL_WEBHOOK（②告警 webhook），未配则只探不报。
"""
from __future__ import annotations

import os
import time
from typing import Any

from poc_pharma.shared import brain_tiers as _bt


async def _check_db() -> tuple[bool, str]:
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await conn.fetchval("SELECT 1")
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


async def _check_redis() -> tuple[bool, str]:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.ping()
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


async def _check_llm() -> tuple[bool, str]:
    try:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        model = os.getenv("HEALTH_PROBE_MODEL") or _bt.LITE
        # internal=True：不进服务方后台对话日志（探针每几秒一次会淹没真实对话）。
        resp = await AsyncAnthropic(internal=True).messages.create(
            model=model, max_tokens=2, messages=[{"role": "user", "content": "ping"}])
        return bool(getattr(resp, "content", None)), ""
    except Exception as exc:  # noqa: BLE001
        # 带上 HTTP 状态（SDK 把 402 归 APIStatusError、CF 跳登录页归 302 之类）——装机自检靠它把「令牌错(401)/没积分(402)/通行
        # 证错(403)/连不上」各说各的一句人话。只进 detail，不进 ok。
        code = getattr(exc, "status_code", None)
        name = type(exc).__name__
        return False, (f"{name}:{code}" if isinstance(code, int) else name)


async def _check_central() -> tuple[bool, str]:
    """私有化客户机的「大脑通路」免费探测：带实例令牌 GET 中央 /client/points——能走通＝网络、边缘通行证、实例令牌、中央网关都
    在；**不调模型、不扣积分**（原来定时探针每次真调一次模型、每次扣分）。上游模型本身的可用性由中央自己的断粮 / 坏钥
    匙告警盯着。没配中央地址（中央 / 开发机）→ 视为通过。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        return True, ""
    base = (os.getenv("SOUL_REMOTE_URL") or "").strip().rstrip("/")
    tok = os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or ""
    if not base or not tok:
        return True, ""
    try:
        import httpx

        from poc_pharma.shared.central_headers import instance_headers
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{base}/client/points", headers=instance_headers(tok))
        if r.status_code == 200:
            return True, ""
        return False, f"central:{r.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


def periodic_llm_default() -> bool:
    """定时健康探针要不要真调模型（env HEALTH_PROBE_LLM 显式写了以它为准）：
    私有化客户机（配了 SOUL_REMOTE_URL）默认不调——每次调用都按积分扣在客户企业（5 个进程 × 每 10 分钟），改用免费的
    中央通路探测（_check_central）；中央 / 自托管照旧默认调。装机自检 / 升级体检的 /health/deep?llm=1 不受影响。"""
    raw = os.environ.get("HEALTH_PROBE_LLM", "").strip()
    if raw:
        return raw == "1"
    from poc_pharma.shared import edition
    if edition.is_community():   # 用的是用户自己的模型钥匙：默认不为探活花钱（要探就写 HEALTH_PROBE_LLM=1）
        return False
    return not bool(os.getenv("SOUL_REMOTE_URL", "").strip())


async def deep_check(check_llm: bool = False, check_central: bool = False) -> dict[str, Any]:
    """真摸一遍依赖。check_llm=True 多打一次极小 Claude（证明能真连到大模型·哑bot 就靠它发现）。
    check_central=True（私有化客户机定时探针·不调模型时）：改走免费的中央通路探测，结果仍放在 llm 字段（同一套告警）。"""
    t0 = time.monotonic()
    db_ok, db_e = await _check_db()
    rds_ok, rds_e = await _check_redis()
    if check_llm:
        llm_ok, llm_e = await _check_llm()
    elif check_central:
        llm_ok, llm_e = await _check_central()
    else:
        llm_ok, llm_e = True, ""
    check_llm = check_llm or check_central
    # #2(回滚循环根治)：llm 探测**不再参与 ok 判定**——大脑是「中央」的事(断粮/网关故障/网络抖动)，客户机升级体检因它被判失
    # 败→自动回滚，回滚治不了中央问题，只会造成版本漂移+指纹风暴。ok=本机局部真相(db+redis)；大脑状态如实放 llm 字段——监控/
    # 告警照读，但绝不再误导「回滚客户机」。
    return {
        "ok": db_ok and rds_ok,
        "db": db_ok, "redis": rds_ok, "llm": (llm_ok if check_llm else None),
        "llm_gates_ok": False,   # 显式声明语义:llm 不参与 ok(外部消费者一眼可知)
        "detail": {"db": db_e, "redis": rds_e, "llm": llm_e},
        "ms": int((time.monotonic() - t0) * 1000),
    }


def _instance() -> str:
    return os.getenv("INSTANCE_ID", "").strip() or "local"


async def _should_alert(key: str, window_secs: int = 1800) -> bool:
    """**边沿触发**去重（防持续故障刷屏）：只在故障【首次出现】报一次，之后持续故障**每次探测都刷新 TTL 保活键**→键不过期→不
    再报（探测间隔 600s < window 1800s，故障期间键恒在）。故障恢复后不再刷新→键 window 秒自然过期→下次真故障才再报一次。
    Redis 不可达 → 放行（宁可多报不漏报）。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        rk = f"healthalert:{key}"
        if await r.set(rk, "1", nx=True, ex=window_secs):
            return True                      # 首次故障：报一次
        await r.expire(rk, window_secs)      # 持续故障：续命保活→静默（不刷屏）
        return False
    except Exception:  # noqa: BLE001
        return True


async def probe_and_alert(check_llm: bool = True, check_central: bool = False) -> dict[str, Any]:
    """探测 + 失败告警（best-effort·绝不抛）。失败经 ops_notify 报 on-call（去重）。返回探测结果。"""
    try:
        res = await deep_check(check_llm=check_llm, check_central=check_central)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": {"probe": type(exc).__name__}}
    # #2:llm 失败不再拖垮 ok(防误杀回滚),但**告警照发**——大脑哑了必须有人知道。
    if not res.get("ok") or res.get("llm") is False:
        bad = [k for k in ("db", "redis", "llm") if res.get(k) is False]
        # 技术细节只进日志（供排查）——绝不进给客户看的告警文本（BadRequestError/db/redis/llm/实例名 这些内部术语不该甩给老板）。
        print(f"[health] deep check failed bad={bad} detail={res.get('detail')} instance={_instance()}")
        if await _should_alert(f"{_instance()}:{','.join(bad)}"):
            try:
                from poc_pharma.shared import tenant
                from poc_pharma.shared.ops_notify import notify_oncall
                # 中央多租户下这是中央自己的健康 → 记在中央自家企业名下（托管企业不收·全局渠道照收）；单租户调用形状不变
                _kw = {"eid": await tenant.home_eid()} if await tenant.is_multi_tenant() else {}
                # 客户可见文本=人话·零内部术语（不报 db/redis/llm/detail/实例名）。
                await notify_oncall(
                    "🩺 系统自检发现有后台服务暂时不稳，已在自动尝试恢复，稍后我再报平安。", **_kw)
                # 厂商通道再抄一份（只有中央配了厂商通道；客户机 VENDOR_* 都没配=原样什么也不发）
                from poc_pharma.shared.ops_notify import notify_vendor
                await notify_vendor(f"🩺 深度自检失败：{'、'.join(bad) or '未知'}（{_instance()}）——已在自动恢复")
            except Exception:  # noqa: BLE001
                pass
    return res
