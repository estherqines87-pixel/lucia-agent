"""「隔离与演练」页的企业总开关：`FF_ISOLATION_CENTER`（企业级·出厂开·老板可在「员工与权限 › 功能开关」关）。

管的是只读、不扣积分的那几样：规则试算 / 以某人的视角看 / 开功能前算成本 / 群发预演 / 知识库影响预演 / 隔离区状态。
查毒（运维级 FF_VIRUS_SCAN）、试验场（FF_TRIAL_BENCH·试问扣积分）、攻防演练（FF_ATTACK_DRILL·出厂关）各有自己的开关。
"""
from __future__ import annotations

from typing import Any

FLAG = "FF_ISOLATION_CENTER"
MSG_OFF = "「隔离与演练」开关关着（在「隔离与演练」页顶部的开关里）"


def on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid) if eid is not None else None, FLAG, default=True))
    except Exception:  # noqa: BLE001
        return True


def require(user: dict[str, Any]) -> None:
    """接口里调：开关关着 → 403 + 人话。"""
    if not on(user.get("enterprise_id")):
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail=MSG_OFF)


__all__ = ["FLAG", "MSG_OFF", "on", "require"]
