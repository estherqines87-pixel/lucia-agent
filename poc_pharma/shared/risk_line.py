"""C6-5 风控大额审批线·界面化：老板能在界面上把大额线调**低**（更严），调高不能超过 env 值。

风控判定本身（shared/risk_control）一字不改，只是「读阈值」那一处改成问这里：
`effective(env 值)` = 这家企业设过更低的线 → 用更低的；没设 / 设得比 env 还高（数据被改坏）/ 认不出企业 → env 值（与原来一样）。

硬规矩：
- **只能调低**：写入口 `validate` 只认 0 < 值 ≤ env 值；调到等于 env = 删掉企业设置（回默认）。调高（放松）= 待定，这里不提供；
- 同步·零 IO：只读 shared/governance 的进程内缓存（各进程与组织 / 额度同一个版本号刷新·几秒内跟上）；
- 这个模块不碰额度 / 代批 / 判断模型 / 对话记录（风控判定保持纯确定性·锁 test_batch_a_security / test_quota_1112）。
企业号：请求上下文里的企业（同事进程按会话号登记）> 单租户唯一一家设过的 > 认不出 → env 值。
"""
from __future__ import annotations

import os
from typing import Any


def env_line() -> float:
    """env 值（与 risk_control.APPROVAL_AMOUNT_CNY 同一个来源）。"""
    try:
        return float(os.getenv("APPROVAL_AMOUNT_CNY", "50000"))
    except ValueError:
        return 50000.0


def _eid_now() -> int | None:
    try:
        from poc_pharma.shared.runtime_flags import _current_eid
        eid = _current_eid.get()
    except Exception:  # noqa: BLE001
        eid = None
    if eid is not None:
        return int(eid)
    try:
        from poc_pharma.shared import governance, tenant
        if tenant.is_multi_tenant_sync():
            return None
        ents = governance.known_eids("line")
        return ents[0] if len(ents) == 1 else None
    except Exception:  # noqa: BLE001
        return None


def enterprise_line(eid: int | None) -> float | None:
    try:
        from poc_pharma.shared import governance
        return governance.risk_line(eid)
    except Exception:  # noqa: BLE001
        return None


def effective(base: float, eid: int | None = None) -> float:
    """风控读阈值用：min(env 值, 企业设的更低值)。任何意外 → env 值（= 原来的行为）。"""
    try:
        e = eid if eid is not None else _eid_now()
        v = enterprise_line(e) if e is not None else None
        if v is not None and 0 < v < float(base):
            return float(v)
    except Exception:  # noqa: BLE001
        pass
    return float(base)


def validate(value: Any) -> float | None:
    """老板要设的线：None / 等于 env = 回默认（None）；0 < 值 < env = 认；其余 → GovError（调高 = 放松·不提供）。"""
    from poc_pharma.shared.governance import GovError
    if value in (None, "", "default"):
        return None
    if isinstance(value, bool):
        raise GovError("大额审批线要是一个金额")
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise GovError("大额审批线要是一个金额") from None
    top = env_line()
    if not (v == v) or v <= 0:
        raise GovError("大额审批线要大于 0")
    if v > top:
        raise GovError(f"大额审批线只能调低（不超过 ¥{top:,.0f}）；调高要服务方确认")
    return None if v == top else round(v, 2)


async def set_line(eid: int, value: Any, *, by_uid: int | None) -> dict[str, Any]:
    v = validate(value)
    from poc_pharma.shared import governance
    await governance.set_risk_line(int(eid), v, by_uid=by_uid)
    return view(int(eid))


def view(eid: int | None) -> dict[str, Any]:
    top = env_line()
    cur = enterprise_line(eid)
    eff = cur if cur is not None and 0 < cur < top else top
    return {"line": eff, "default": top, "custom": eff < top, "max": top}


__all__ = ["effective", "env_line", "set_line", "validate", "view"]
